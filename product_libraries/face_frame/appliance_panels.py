"""Appliance panels: the per-section model behind panel-ready appliances.

A panelled appliance (dishwasher, refrigerator, beverage centre, ...) is a
stack of panel SECTIONS per column -- door faces, drawer faces, a grille --
each with its own face size, its own optional backer, and its own place in
the run. Manufacturer panel guides are written exactly this way (one row per
opening: face W x H, backer W x H, thickness, weight cap), so the model
holds those numbers directly: a spec fills the section fields as HELD
values, and everything left auto shares the leftover the way the old
calculator did.

Data (``Object.appliance_panels`` on the appliance root):

    Appliance_Panel_Props
        config / panel_type          preset key; default backer type A / B / C
        toe_kick                     the run starts above it (under-counter)
        end_reveal / section_gap     margins to the run ends / between sections
        backer_reveal                auto backer = face + 2 x this, each way
        rail_width, rail_top / rail_bottom / rail_between   integral rails
        rail_top_width / rail_bottom_width   a run-end rail's own width
        rail_joint                   SEPARATE (a reveal off the panel) or
                                     JOINED (one piece with it, grooved)
        rail_sizes_from              typed sizes, or the cabinet style's rails
        rail_entered, rail_profile, rail_groove_width / _depth   joined rails
        loose_rail, loose_rail_size  a separate rail hung over the panels
        install_type, manufacturer, model, spec_url, weight_max_lb   record
        columns[]                    width, width_hold
        sections[]                   bottom-to-top; see Appliance_Panel_Section

    Appliance_Panel_Section
        label, kind (DOOR / DRAWER / PANEL), column (-1 = spans all columns)
        height (+hold), z_bottom (+hold)      vertical place in the run
        face_thickness
        backer (DEFAULT / NONE / B / C), backer_width (+hold), backer_height (+hold)
        rail_above_width             the between rail above it, its own width
        spec_note

Solve (``solve``): column widths share the appliance width between end
reveals and gaps; spanning sections listed before the first column section
are BOTTOM banners, after the last are TOP banners; banners and a "column
region" share the vertical run, then each column stacks its sections in
the region -- held heights keep, held bottoms pin (splitting the stack into
segments that share independently), the rest share. Integral rails ride
the column stacks like face-frame rails. Backers centre on their face.

Build (``rebuild``): fronts / backers / rails are parts under the appliance
root, reused in place by index when the structure is unchanged (live edits
resize instead of flickering); a structural change tears down and rebuilds.
Every property update calls rebuild.
"""

import json
import math

import bmesh
import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, IntProperty, PointerProperty,
                       StringProperty)
from bpy.types import PropertyGroup
from mathutils import Vector

from ... import hb_types, hb_utils
from ...units import inch
from ..common import door_profiles
from . import types_face_frame

_I = inch

# Under-counter appliances: the panel run starts above the toe kick, like the
# neighbouring base cabinets' frames.
KICK_APPLIANCE_TYPES = {'DISHWASHER', 'UNDER_COUNTER'}

FACE_THICKNESS = _I(0.75)
BACKER_THICKNESS = {'B': _I(0.25), 'C': _I(0.35)}
# Type C installation-flange rout: a recess around the back-face
# perimeter where the appliance mounting flange seats. Off the shop's
# own drawing of the joint -- 5/16" wide, .10" deep, which leaves .25"
# of the .35" backer under it. A run can carry its own numbers; these
# are the defaults and the fallback.
FLANGE_INSET = _I(5.0 / 16.0)
FLANGE_DEPTH = _I(0.10)
# Full-inset integral rails: face-frame members fastened across the panel run
# (top / bottom) and between stacked sections. 3/4" stock, face flush with
# the inset panel faces; a panel meeting a rail keeps the inset reveal.
RAIL_THICKNESS = _I(0.75)
RAIL_REVEAL = _I(0.125)
# A joined rail is one piece with the panel: a groove on the rail's side of
# each rail-to-face joint looks like the inset gap. Width x depth of that
# groove for each frame profile.
RAIL_PROFILE_GROOVE = {
    'SQUARE': (_I(0.09375), _I(0.125)),
    'BEADED': (_I(0.09375), _I(0.125)),
    'CHAMFER': (_I(0.09375), _I(0.1875)),
    'METRO': (_I(0.28125), _I(0.1875)),
}
# Profiles that shape the rail itself beside the groove. Metro is square, a
# wider groove and nothing more.
RAIL_SHAPED_PROFILES = ('BEADED', 'CHAMFER')
# Gap between panels when a manufacturer guide sizes them (the guides'
# faces span the appliance with this between them).
SPEC_PANEL_GAP = _I(0.25)

TAG_FRONT = 'IS_APPLIANCE_PANEL_FRONT'
TAG_BACKER = 'IS_APPLIANCE_PANEL_BACKER'
TAG_RAIL = 'IS_APPLIANCE_PANEL_RAIL'
TAG_LOOSE_RAIL = 'IS_APPLIANCE_PANEL_LOOSE_RAIL'
RAIL_EDGE_MOD = 'Rail Edge'

_SUSPEND = [0]      # > 0 while seeding: property updates don't rebuild


# ----------------------------------------------------------------------
# Presets (seed the section list; the user / spec edits from there)
# ----------------------------------------------------------------------
# A layout built or reshaped by hand carries this instead of a preset key:
# it no longer matches the preset it started from, so re-picking that preset
# seeds again rather than looking like a no-op.
CUSTOM_CONFIG = 'CUSTOM'
# Appliance_Panel_Section.column caps at 3.
MAX_COLUMNS = 4

# config -> columns of (label, kind, default_height, hold) bottom-to-top,
# plus optional full-width banners (bottom / top).
PRESETS = {
    'SINGLE': dict(cols=[[("Door", 'DOOR', 0.0, False)]]),
    'FRENCH_DOOR': dict(cols=[[("Left Door", 'DOOR', 0.0, False)],
                              [("Right Door", 'DOOR', 0.0, False)]]),
    'FRENCH_DOOR_BOTTOM_FREEZER': dict(
        cols=[[("Left Door", 'DOOR', 0.0, False)],
              [("Right Door", 'DOOR', 0.0, False)]],
        bottom=[("Freezer Drawer", 'DRAWER', _I(16), True)]),
    'BOTTOM_FREEZER': dict(cols=[[("Freezer Drawer", 'DRAWER', _I(24), True),
                                  ("Door", 'DOOR', 0.0, False)]]),
    'BOTTOM_FREEZER_2DRAWER': dict(cols=[[("Lower Drawer", 'DRAWER', _I(12), True),
                                          ("Upper Drawer", 'DRAWER', _I(12), True),
                                          ("Door", 'DOOR', 0.0, False)]]),
    'TOP_FREEZER': dict(cols=[[("Door", 'DOOR', 0.0, False),
                               ("Freezer", 'DOOR', _I(16), True)]]),
    'DRAWER_DOOR_DRAWER': dict(cols=[[("Bottom Drawer", 'DRAWER', _I(8), True),
                                      ("Door", 'DOOR', 0.0, False),
                                      ("Top Drawer", 'DRAWER', _I(8), True)]]),
    'SIDE_BY_SIDE_SPLIT': dict(cols=[[("Left Door", 'DOOR', 0.0, False),
                                      ("Left Top Drawer", 'DRAWER', _I(8), True)],
                                     [("Right Door", 'DOOR', 0.0, False)]]),
    'DW_DRAWER_DOOR': dict(cols=[[("Door", 'DOOR', 0.0, False),
                                  ("Drawer", 'DRAWER', _I(6), True)]]),
    'DW_3_DRAWER': dict(cols=[[("Bottom Drawer", 'DRAWER', 0.0, False),
                               ("Middle Drawer", 'DRAWER', 0.0, False),
                               ("Top Drawer", 'DRAWER', 0.0, False)]]),
    'DW_4_DRAWER': dict(cols=[[("Drawer 1", 'DRAWER', 0.0, False),
                               ("Drawer 2", 'DRAWER', 0.0, False),
                               ("Drawer 3", 'DRAWER', 0.0, False),
                               ("Drawer 4", 'DRAWER', 0.0, False)]]),
}

CONFIG_ITEMS = {
    'REFRIGERATOR': [
        ('FRENCH_DOOR', "French Door (Side-by-Side)", "Two tall side-by-side panels"),
        ('FRENCH_DOOR_BOTTOM_FREEZER', "French Door + Bottom Freezer",
         "Two french doors over a full-width freezer drawer"),
        ('SINGLE', "Single Door", "One full-height panel"),
        ('BOTTOM_FREEZER', "Bottom Freezer (1 Drawer)", "Door over a single freezer drawer"),
        ('BOTTOM_FREEZER_2DRAWER', "Bottom Freezer (2 Drawer)", "Door over two freezer drawers"),
        ('TOP_FREEZER', "Top Freezer", "Freezer face over a fridge door"),
        ('DRAWER_DOOR_DRAWER', "Drawer / Door / Drawer", "Drawer face, tall door, drawer face"),
        ('SIDE_BY_SIDE_SPLIT', "Side-by-Side, Split Left", "Tall right door, drawer over door on the left"),
        (CUSTOM_CONFIG, "Custom", "Columns and faces built by hand"),
    ],
    'DISHWASHER': [
        ('SINGLE', "Standard (Single)", "One full-height panel"),
        ('DW_DRAWER_DOOR', "Drawer / Door", "Drawer face over a door"),
        ('DW_3_DRAWER', "3-Drawer", "Three equal drawer faces"),
        ('DW_4_DRAWER', "4-Drawer", "Four equal drawer faces"),
        (CUSTOM_CONFIG, "Custom", "Columns and faces built by hand"),
    ],
}
DEFAULT_CONFIG_ITEMS = [('SINGLE', "Single", "One full-height panel"),
                        (CUSTOM_CONFIG, "Custom", "Columns and faces built by hand")]

PANEL_TYPE_ITEMS = [
    ('A', "Type A", "Face only, no backer"),
    ('B', "Type B", "Face applied to a 1/4\" backer"),
    ('C', "Type C", "Face on a .35\" backer routed for an install flange"),
]
# Icons so the kind reads as a picker in the section rows. The numbers are
# explicit and in the original order: they are what a .blend stores.
SECTION_KIND_ITEMS = [
    ('DOOR', "Door", "Door face", 'MESH_PLANE', 0),
    ('DRAWER', "Drawer", "Drawer face", 'SNAP_FACE', 1),
    ('PANEL', "Panel", "Fixed panel (grille, filler)", 'MOD_LATTICE', 2),
]
SECTION_BACKER_ITEMS = [
    ('DEFAULT', "Default", "Follow the appliance's panel type"),
    ('NONE', "None", "Face only"),
    ('B', "Type B", "1/4\" backer"),
    ('C', "Type C", ".35\" backer routed for the install flange"),
]
# Which edge a door face hinges on. AUTO follows the appliance: a
# dishwasher door tilts down, a fridge door swings (see pull_side).
SECTION_HINGE_ITEMS = [
    ('AUTO', "Auto", "Follow the appliance: a dishwasher door tilts down, "
     "a lone fridge door hinges on the right, a pair on the outside", 0),
    ('LEFT', "Left", "Hinged on the left; the pull sits on the right edge", 1),
    ('RIGHT', "Right", "Hinged on the right; the pull sits on the left edge", 2),
    ('BOTTOM', "Tilt Down", "Hinged along the bottom; a horizontal pull "
     "across the top", 3),
]
# Where a swing door's pull sits up the face -- the same choices, and the
# same rules, as Set Pull Location on a cabinet door.
SECTION_PULL_LOCATION_ITEMS = [
    ('AUTO', "Automatic", "The cabinet-type rule for the appliance"),
    ('TOP', "Top of Door", "Measured down from the top of the door"),
    ('MIDDLE', "Middle of Door", "Centered on the door height"),
    ('BOTTOM', "Bottom of Door", "Measured up from the bottom of the door"),
    ('TALL', "Tall Reach Height", "The tall vertical offset up from the door bottom"),
]
# What fills a door / panel face's frame: the door style's panel, or
# nothing (the frame alone, so a glass appliance door shows through).
SECTION_CENTER_ITEMS = [
    ('PANEL', "Panel", "The door style's center panel"),
    ('OPEN', "Open Frame", "Stiles and rails only, no center panel and no "
     "backer: the appliance shows through"),
]
INSTALL_TYPE_ITEMS = [
    ('OVERLAY', "Overlay", "Panels overlay the appliance frame"),
    ('FLUSH_INSET', "Flush Inset", "Panels flush with the surrounding cabinetry"),
]
# How the run's width is decided: from the left / right gaps (the panels
# fill what is between them), or from a typed panel width (the gaps are
# what is left, split evenly so the panels stay centred).
WIDTH_MODE_ITEMS = [
    ('GAPS', "Set Gaps", "Type the left and right gaps; the panel width follows"),
    ('WIDTH', "Set Width", "Type the panel width; the left and right gaps follow"),
]

RAIL_JOINT_ITEMS = [
    ('JOINED', "Joined to Panel", "Rail and face are one panel, with a groove "
     "on the rail side of the joint that looks like the inset gap"),
    ('SEPARATE', "Separate Rail", "The rail is its own piece, a 1/8\" reveal "
     "away from the face"),
]
# Which face a joined between rail is one piece with. The other face opens
# on its own, so the rail keeps the inset reveal to it.
RAIL_BETWEEN_JOINT_ITEMS = [
    ('BELOW', "Face Below", "Each rail is the top of the panel under it, "
     "with a real 1/8\" gap to the panel above"),
    ('ABOVE', "Face Above", "Each rail is the bottom of the panel over it, "
     "with a real 1/8\" gap to the panel below"),
    ('BOTH', "Both Faces", "The faces and the rails between them are all one "
     "panel"),
]
RAIL_END_GROOVE_ITEMS = [
    ('ON', "On", "A groove where the rail meets the face"),
    ('OFF', "Off", "The rail meets the face with no groove"),
]
RAIL_BETWEEN_GROOVE_ITEMS = [
    ('BOTH', "Every Joint", "A groove wherever the rail meets its face"),
    ('LOWER', "Lower Edge Only", "A groove on the rail's bottom edge only"),
    ('UPPER', "Upper Edge Only", "A groove on the rail's top edge only"),
    ('NONE', "Off", "The rail meets its faces with no groove"),
]
RAIL_SIZES_FROM_ITEMS = [
    ('STYLE', "Cabinet Style", "The top, mid and bottom rails of the cabinet "
     "style. The top one is less the gap over the panels, so it lines up "
     "with the cabinets' top rail"),
    ('TYPED', "Rail Width", "Every rail is Rail Width"),
]
RAIL_ENTERED_ITEMS = [
    ('SIM', "Simulated", "Rail sizes are how wide the rail looks; its grooves "
     "are added to them"),
    ('ACT', "Actual", "Rail sizes are the real width, grooves included"),
]
RAIL_PROFILE_ITEMS = [
    ('SQUARE', "Square", "Groove 0.09375\" wide x 0.125\" deep"),
    ('BEADED', "Beaded", "Groove 0.09375\" wide x 0.125\" deep, and a 1/4\" "
     "bead on the rail"),
    ('CHAMFER', "Chamfer", "Groove 0.09375\" wide x 0.1875\" deep, and a "
     "3/16\" chamfer on the rail"),
    ('METRO', "Metro", "Groove 0.28125\" wide x 0.1875\" deep"),
]

# What the panels of a refrigerator in a face frame opening are sized
# from. Any other appliance has only its own front to go by.
SIZE_FROM_ITEMS = [
    ('DOORS', "Line Up With Doors", "Size the panels like the door the opening "
     "would take, so they line up with the doors above"),
    ('APPLIANCE', "Appliance Size", "Size the panels from the appliance itself"),
]
# Between two panels side by side, the gap a pair of doors is hung with.
DOOR_PAIR_GAP = _I(0.125)


# ----------------------------------------------------------------------
# Property groups
# ----------------------------------------------------------------------
def _on_change(self, context):
    if _SUSPEND[0]:
        return
    obj = self.id_data
    if isinstance(obj, bpy.types.Object) and obj.get('IS_APPLIANCE'):
        rebuild(obj)


def _on_rail_switch(edge):
    """The first rail switched on in a run starts out joined to the panel,
    at the cabinet style's rail sizes. A run that already has rails keeps
    what it was built with."""
    name = 'rail_' + edge

    def update(self, context):
        if _SUSPEND[0]:
            return
        if (getattr(self, name) and self.rail_joint != 'JOINED'
                and sum((self.rail_top, self.rail_bottom,
                         self.rail_between)) == 1):
            with suspended():
                self.rail_joint = 'JOINED'
                self.rail_sizes_from = 'STYLE'
        _on_change(self, context)
    return update


def _on_loose_rail(self, context):
    """The loose rail stands in the gap over the panels. Where that gap was
    typed big enough to hold it, the rail takes its height out of the gap
    and the panels stay as they are; otherwise the panels make room.
    Switching it off gives back what it took."""
    if _SUSPEND[0]:
        return
    with suspended():
        if self.loose_rail:
            if self.reveal_top >= self.loose_rail_size - 1e-6:
                self.loose_rail_took = self.loose_rail_size
                self.reveal_top = max(
                    0.0, self.reveal_top - self.loose_rail_size)
        elif self.loose_rail_took > 0.0:
            if self.reveal_top >= 0.0:
                self.reveal_top += self.loose_rail_took
            self.loose_rail_took = 0.0
    _on_change(self, context)


def _on_shape_change(self, context):
    """A section edit that changes the layout's shape rather than a size:
    the run stops being the preset it was seeded from (sizes don't - a
    resized preset is still that preset)."""
    if _SUSPEND[0]:
        return
    obj = self.id_data
    if isinstance(obj, bpy.types.Object) and obj.get('IS_APPLIANCE'):
        obj.appliance_panels.config = CUSTOM_CONFIG
    _on_change(self, context)


def _on_width_mode(self, context):
    """Switching to Set Width starts the width at what the panels measure
    now, so the run does not jump; switching back keeps the gaps."""
    if _SUSPEND[0]:
        return
    obj = self.id_data
    if (self.width_mode == 'WIDTH' and isinstance(obj, bpy.types.Object)
            and obj.get('IS_APPLIANCE')):
        try:
            dim_x = run_size(obj)[0]
        except Exception:
            dim_x = 0.0
        if dim_x > 0.0:
            measured = dim_x - reveal(self, 'left') - reveal(self, 'right')
            if measured > 0.0:
                with suspended():
                    self.panel_width = measured
    _on_change(self, context)


def _on_size_from(self, context):
    if _SUSPEND[0]:
        return
    if self.size_from == 'DOORS':
        _door_gaps(self)
    _on_change(self, context)


class Appliance_Panel_Column(PropertyGroup):
    width: FloatProperty(name="Width", unit='LENGTH', default=_I(18), min=_I(1),
                         update=_on_change)  # type: ignore
    width_hold: BoolProperty(name="Hold", default=False, update=_on_change)  # type: ignore


class Appliance_Panel_Section(PropertyGroup):
    label: StringProperty(name="Label", default="Door",
                          update=_on_change)  # type: ignore
    kind: EnumProperty(name="Kind", items=SECTION_KIND_ITEMS, default='DOOR',
                       update=_on_shape_change)  # type: ignore
    column: IntProperty(name="Column", default=0, min=-1, max=3,
                        description="Column index; -1 spans every column "
                                    "(a full-width banner)",
                        update=_on_change)  # type: ignore
    height: FloatProperty(name="Height", unit='LENGTH', default=_I(8), min=_I(0.5),
                          update=_on_change)  # type: ignore
    height_hold: BoolProperty(name="Hold", default=False, update=_on_change)  # type: ignore
    z_bottom: FloatProperty(name="Bottom", unit='LENGTH', default=0.0, min=0.0,
                            description="Bottom of this section above the floor",
                            update=_on_change)  # type: ignore
    z_hold: BoolProperty(name="Hold", default=False, update=_on_change)  # type: ignore
    face_thickness: FloatProperty(name="Thickness", unit='LENGTH', default=FACE_THICKNESS,
                                  min=_I(0.25), update=_on_change)  # type: ignore
    backer: EnumProperty(name="Backer", items=SECTION_BACKER_ITEMS, default='DEFAULT',
                         update=_on_change)  # type: ignore
    backer_width: FloatProperty(name="Backer W", unit='LENGTH', default=_I(24), min=_I(1),
                                update=_on_change)  # type: ignore
    backer_width_hold: BoolProperty(name="Hold", default=False, update=_on_change)  # type: ignore
    backer_height: FloatProperty(name="Backer H", unit='LENGTH', default=_I(24), min=_I(1),
                                 update=_on_change)  # type: ignore
    backer_height_hold: BoolProperty(name="Hold", default=False, update=_on_change)  # type: ignore
    hinge: EnumProperty(name="Hinge", items=SECTION_HINGE_ITEMS, default='AUTO',
                        description="Which edge this door hinges on, which "
                                    "sets where its pull goes",
                        update=_on_change)  # type: ignore
    # A pull for this face alone, same meaning as a cabinet opening's
    # override: empty follows the cabinetry's pulls, 'NONE' is no pull.
    pull_override: StringProperty(name="Pull", default="",
                                  update=_on_change)  # type: ignore
    pull_override_category: StringProperty(name="Pull Category", default="",
                                           update=_on_change)  # type: ignore
    pull_location: EnumProperty(name="Pull Location",
                                items=SECTION_PULL_LOCATION_ITEMS,
                                default='AUTO',
                                update=_on_change)  # type: ignore
    # The between rail over this face. -1 follows the run's Rail Width,
    # so stacked rails can differ without every one needing a size.
    rail_above_width: FloatProperty(name="Rail Above", unit='LENGTH', default=-1.0,
                                    min=-1.0, update=_on_change)  # type: ignore
    face_center: EnumProperty(name="Center", items=SECTION_CENTER_ITEMS,
                              default='PANEL',
                              description="What fills this face's frame",
                              update=_on_change)  # type: ignore
    spec_note: StringProperty(name="Note", default="")  # type: ignore


class Appliance_Panel_Props(PropertyGroup):
    config: StringProperty(name="Configuration", default="")  # type: ignore
    panel_type: EnumProperty(name="Panel Type", items=PANEL_TYPE_ITEMS, default='A',
                             update=_on_change)  # type: ignore
    toe_kick: FloatProperty(name="Toe Kick", unit='LENGTH', default=0.0, min=0.0,
                            update=_on_change)  # type: ignore
    end_reveal: FloatProperty(name="End Reveal", unit='LENGTH', default=_I(1.0), min=0.0,
                              description="Margin from the run's ends to the first / last panel",
                              update=_on_change)  # type: ignore
    # Per-edge gaps. -1 means "follow End Reveal", which is what every
    # end did before they could be set apart -- so a file saved without
    # these solves exactly as it did, and an edge only goes its own way
    # once someone gives it a size.
    reveal_left: FloatProperty(name="Left", unit='LENGTH', default=-1.0, min=-1.0,
                               update=_on_change)  # type: ignore
    reveal_right: FloatProperty(name="Right", unit='LENGTH', default=-1.0, min=-1.0,
                                update=_on_change)  # type: ignore
    reveal_top: FloatProperty(name="Top", unit='LENGTH', default=-1.0, min=-1.0,
                              update=_on_change)  # type: ignore
    reveal_bottom: FloatProperty(name="Bottom", unit='LENGTH', default=-1.0, min=-1.0,
                                 update=_on_change)  # type: ignore
    size_from: EnumProperty(name="Size From", items=SIZE_FROM_ITEMS, default='DOORS',
                            description="What the panels of a refrigerator in a cabinet "
                                        "opening are sized from",
                            update=_on_size_from)  # type: ignore
    width_mode: EnumProperty(name="Width", items=WIDTH_MODE_ITEMS, default='GAPS',
                             update=_on_width_mode)  # type: ignore
    panel_width: FloatProperty(name="Panel Width", unit='LENGTH', default=_I(22.5),
                               min=_I(1),
                               description="Overall width of the panels when the "
                                           "width is set rather than the gaps",
                               update=_on_change)  # type: ignore
    column_gap: FloatProperty(name="Between Columns", unit='LENGTH', default=-1.0,
                              min=-1.0,
                              description="Gap between columns; follows Gap when unset",
                              update=_on_change)  # type: ignore
    section_gap: FloatProperty(name="Gap", unit='LENGTH', default=_I(1.0), min=0.0,
                               description="Gap between adjacent panels",
                               update=_on_change)  # type: ignore
    backer_reveal: FloatProperty(name="Backer Reveal", unit='LENGTH', default=_I(1.0),
                                 min=-_I(2.0),
                                 description="An auto backer is the face plus this each "
                                             "side (negative = smaller than the face)",
                                 update=_on_change)  # type: ignore
    install_type: EnumProperty(name="Install", items=INSTALL_TYPE_ITEMS, default='OVERLAY')  # type: ignore
    # The Type C flange rout. Defaults are the constants this was built
    # with; the shop's own drawing of the joint is narrower and
    # shallower (see the backer detail), so this is per run rather than
    # a number in the code.
    flange_inset: FloatProperty(name="Flange Rout Width", unit='LENGTH',
                                default=FLANGE_INSET, min=0.0,
                                description="How far in from the backer's "
                                            "edge the flange rout runs",
                                update=_on_change)  # type: ignore
    flange_depth: FloatProperty(name="Flange Rout Depth", unit='LENGTH',
                                default=FLANGE_DEPTH, min=0.0,
                                description="How deep the backer is routed "
                                            "for the appliance's flange",
                                update=_on_change)  # type: ignore
    rail_width: FloatProperty(name="Rail Width", unit='LENGTH', default=_I(1.5), min=_I(0.5),
                              update=_on_change)  # type: ignore
    rail_top: BoolProperty(name="Top", default=False,
                           update=_on_rail_switch('top'))  # type: ignore
    rail_bottom: BoolProperty(name="Bottom", default=False,
                              update=_on_rail_switch('bottom'))  # type: ignore
    rail_between: BoolProperty(name="Between", default=False,
                               update=_on_rail_switch('between'))  # type: ignore
    # Runs saved before joined rails existed read SEPARATE and solve as
    # they did; a new run's first rail sets JOINED (_on_rail_switch).
    rail_sizes_from: EnumProperty(name="Sizes From",
                                  items=RAIL_SIZES_FROM_ITEMS,
                                  default='TYPED',
                                  description="Where a rail without a size of "
                                              "its own gets it",
                                  update=_on_change)  # type: ignore
    # The style's rails as last read (_settle_style_rails); -1 = none.
    rail_style_top: FloatProperty(unit='LENGTH', default=-1.0,
                                  options={'HIDDEN'})  # type: ignore
    rail_style_mid: FloatProperty(unit='LENGTH', default=-1.0,
                                  options={'HIDDEN'})  # type: ignore
    rail_style_bottom: FloatProperty(unit='LENGTH', default=-1.0,
                                     options={'HIDDEN'})  # type: ignore
    rail_joint: EnumProperty(name="Joint", items=RAIL_JOINT_ITEMS,
                             default='SEPARATE',
                             update=_on_change)  # type: ignore
    rail_between_joint: EnumProperty(name="Between Joined To",
                                     items=RAIL_BETWEEN_JOINT_ITEMS,
                                     default='BELOW',
                                     update=_on_change)  # type: ignore
    rail_top_groove: EnumProperty(name="Top Rail Groove",
                                  items=RAIL_END_GROOVE_ITEMS, default='ON',
                                  update=_on_change)  # type: ignore
    rail_bottom_groove: EnumProperty(name="Bottom Rail Groove",
                                     items=RAIL_END_GROOVE_ITEMS, default='ON',
                                     update=_on_change)  # type: ignore
    rail_between_groove: EnumProperty(name="Between Groove",
                                      items=RAIL_BETWEEN_GROOVE_ITEMS,
                                      default='BOTH',
                                      update=_on_change)  # type: ignore
    rail_entered: EnumProperty(name="Rail Sizes", items=RAIL_ENTERED_ITEMS,
                               default='SIM',
                               update=_on_change)  # type: ignore
    rail_profile: EnumProperty(name="Profile", items=RAIL_PROFILE_ITEMS,
                               default='SQUARE',
                               description="Sets the size of the groove",
                               update=_on_change)  # type: ignore
    # -1 follows the profile's groove.
    rail_groove_width: FloatProperty(name="Groove Width", unit='LENGTH',
                                     default=-1.0, min=-1.0, precision=5,
                                     update=_on_change)  # type: ignore
    rail_groove_depth: FloatProperty(name="Groove Depth", unit='LENGTH',
                                     default=-1.0, min=-1.0, precision=5,
                                     update=_on_change)  # type: ignore
    # The top / bottom rail's own width; -1 follows Rail Width.
    rail_top_width: FloatProperty(name="Top Rail", unit='LENGTH', default=-1.0,
                                  min=-1.0, update=_on_change)  # type: ignore
    rail_bottom_width: FloatProperty(name="Bottom Rail", unit='LENGTH', default=-1.0,
                                     min=-1.0, update=_on_change)  # type: ignore
    loose_rail: BoolProperty(name="Loose Rail", default=False,
                             description="A separate rail across the opening, "
                                         "hung from what is above, with the "
                                         "top gap between it and the panels",
                             update=_on_loose_rail)  # type: ignore
    loose_rail_size: FloatProperty(name="Loose Rail Height", unit='LENGTH',
                                   default=_I(2.0), min=_I(0.25), precision=5,
                                   update=_on_change)  # type: ignore
    # What the rail took out of the top gap when it was switched on.
    loose_rail_took: FloatProperty(unit='LENGTH', default=0.0,
                                   options={'HIDDEN'})  # type: ignore
    weight_max_lb: FloatProperty(name="Max Panel Weight (lb)", default=0.0, min=0.0)  # type: ignore
    manufacturer: StringProperty(name="Manufacturer", default="")  # type: ignore
    model: StringProperty(name="Model", default="")  # type: ignore
    spec_url: StringProperty(name="Spec", default="")  # type: ignore
    columns: CollectionProperty(type=Appliance_Panel_Column)  # type: ignore
    sections: CollectionProperty(type=Appliance_Panel_Section)  # type: ignore

    def has_rails(self):
        return bool(self.rail_width > 0.0
                    and (self.rail_top or self.rail_bottom or self.rail_between))


# ----------------------------------------------------------------------
# Seeding
# ----------------------------------------------------------------------
class suspended:
    def __enter__(self):
        _SUSPEND[0] += 1

    def __exit__(self, *exc):
        _SUSPEND[0] -= 1


# ----------------------------------------------------------------------
# Which cabinet library dresses the panels
# ----------------------------------------------------------------------
# The panels take their finish, door style and pulls from the cabinetry
# around the appliance. An appliance housed in a cabinet belongs to that
# cabinet's library; a standalone one carries the library that placed it
# (HB_LIBRARY). One placed before that stamp existed is frameless only in
# a file that has frameless styles and no face frame ones.
LIBRARY_KEY = 'HB_LIBRARY'


def panel_library(appliance_obj):
    obj = appliance_obj.parent if appliance_obj is not None else None
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            return 'FRAMELESS'
        if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            return 'FACE_FRAME'
        obj = obj.parent
    lib = appliance_obj.get(LIBRARY_KEY) if appliance_obj is not None else None
    if lib:
        return lib
    from ... import hb_project
    scene = hb_project.get_main_scene()
    fl = getattr(scene, 'hb_frameless', None)
    ff = getattr(scene, 'hb_face_frame', None)
    if (fl is not None and len(fl.cabinet_styles)
            and (ff is None or not len(ff.cabinet_styles))):
        return 'FRAMELESS'
    return 'FACE_FRAME'


def _is_frameless(appliance_obj):
    return panel_library(appliance_obj) == 'FRAMELESS'


def _frameless_styles(appliance_obj):
    """(cabinet style, door style) for a frameless appliance: the housing
    cabinet's style, else the one stamped at placement, else the active
    one."""
    from ... import hb_project
    fl = hb_project.get_main_scene().hb_frameless
    index = None
    obj = appliance_obj
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE') or obj is appliance_obj:
            if 'CABINET_STYLE_INDEX' in obj:
                index = int(obj['CABINET_STYLE_INDEX'])
                if obj is not appliance_obj:
                    break
        obj = obj.parent
    if index is None:
        index = fl.active_cabinet_style_index
    cab = None
    if len(fl.cabinet_styles):
        cab = fl.cabinet_styles[index if 0 <= index < len(fl.cabinet_styles) else 0]
    door = None
    if len(fl.door_styles):
        d = fl.active_door_style_index
        door = fl.door_styles[d if 0 <= d < len(fl.door_styles) else 0]
    return cab, door


def _paint_frameless(obj, face_mat, edge_mat):
    part = hb_types.GeoNodeObject(obj)
    for name, mat in (('Top Surface', face_mat), ('Bottom Surface', face_mat),
                      ('Edge W1', edge_mat), ('Edge W2', edge_mat),
                      ('Edge L1', edge_mat), ('Edge L2', edge_mat)):
        try:
            part.set_input(name, mat)
        except Exception:
            pass


# Clearance between a frameless door and the carcass it hangs on.
FRAMELESS_DOOR_GAP = _I(0.125)


def _front_plane(appliance_obj, dim_y):
    """Local Y the panel run stands on. The front of the cage, except
    beside frameless base cabinets, whose doors hang a gap in front of a
    carcass shallower than the appliance: the run steps back so the
    panels finish flush with those doors."""
    if (appliance_obj.get('APPLIANCE_TYPE') in KICK_APPLIANCE_TYPES
            and _is_frameless(appliance_obj)):
        fl = getattr(bpy.context.scene, 'hb_frameless', None)
        depth = getattr(fl, 'base_cabinet_depth', 0.0) if fl else 0.0
        if depth > 0.0:
            back = depth + FRAMELESS_DOOR_GAP
            if back < dim_y:
                return -back
    return -dim_y


def _ff_neighbour_front(appliance_obj, dim_y):
    """(frame_front_y, door_thickness, inset_amount) of the face frame base
    cabinet standing beside a standalone appliance, in the appliance's own
    space; None when no floor cabinet touches either end on the same wall."""
    parent = appliance_obj.parent
    if parent is None:
        return None
    x_lo = appliance_obj.location.x
    x_hi = x_lo + _cage_dims(appliance_obj)[0]
    tol = _I(1.0)
    best = None
    for sib in parent.children:
        if sib is appliance_obj or not sib.get('IS_FACE_FRAME_CABINET_CAGE'):
            continue
        if abs(sib.location.z - appliance_obj.location.z) > tol:
            continue
        if abs(sib.rotation_euler.z - appliance_obj.rotation_euler.z) > 1e-3:
            continue
        cage = hb_types.GeoNodeCage(sib)
        sx0 = sib.location.x
        sx1 = sx0 + (cage.get_input('Dim X') or 0.0)
        gap = min(abs(sx1 - x_lo), abs(sx0 - x_hi))
        if gap > tol or (best is not None and gap >= best[0]):
            continue
        front = (sib.location.y - (cage.get_input('Dim Y') or 0.0)
                 - appliance_obj.location.y)
        cp = getattr(sib, 'face_frame_cabinet', None)
        if cp is None:
            continue
        best = (gap, front, cp.door_thickness, cp.default_door_inset_amount)
    return best[1:] if best else None


def ff_door_face(appliance_obj, dim_y):
    """Local Y of the door faces a standalone face frame appliance's panels
    line up with: the neighbouring base cabinet's doors (overlay doors
    stand a gap and a door off the frame, inset doors finish flush with
    it), on that cabinet's frame -- or the appliance front when the
    appliance is the deeper of the two, so a panel never sinks into it.
    With no cabinet beside it, the style's overlay on the appliance
    front. Panels lined up with the doors of the face frame opening they
    stand in take the face of the door that opening would hang. None for
    frameless and other housed appliances (they keep their own rule)."""
    run = _door_run(appliance_obj)
    if run is not None:
        return run[4]
    if _is_frameless(appliance_obj) or _is_housed(appliance_obj):
        return None
    from . import solver_face_frame as solver
    gap = solver.DOOR_TO_FRAME_GAP
    nb = _ff_neighbour_front(appliance_obj, dim_y)
    if nb is not None:
        front, door_t, inset = nb
        front = min(front, -dim_y)
    else:
        front, door_t = -dim_y, FACE_THICKNESS
        cs = face_frame_style(appliance_obj)
        kind = getattr(cs, 'door_overlay_type', '') if cs is not None else ''
        full = door_t + gap
        inset = (full if kind == 'FULL_INSET'
                 else full / 2.0 if kind == 'PARTIAL_INSET' else 0.0)
    return front - gap - door_t + inset


def _opening_run(appliance_obj):
    """(x0, x1, z0, z1, face_y) in the appliance's own space of the door
    the face frame opening housing it would take -- the frame opening
    with its fillers, plus the cabinet's overlays -- or None for any
    other appliance. The cabinet stamps it on the opening each recalc."""
    opening = appliance_obj.parent
    run = opening.get(types_face_frame.APPLIANCE_DOOR_RUN) if opening else None
    if run is None or len(run) != 5:
        return None
    lx, ly, lz = appliance_obj.location
    x0, x1, z0, z1, face_y = (float(v) for v in run)
    return (x0 - lx, x1 - lx, z0 - lz, z1 - lz, face_y - ly)


def _lined_up(appliance_obj):
    """Whether the panels are sized like doors. Panels built before there
    was a choice are read from what they are: wider than the appliance is
    a door layout. New panels line up."""
    props = appliance_obj.appliance_panels
    if props.is_property_set('size_from'):
        return props.size_from == 'DOORS'
    if not appliance_obj.get('APPLIANCE_PANEL_STRUCTURE'):
        return True
    fronts = [c for c in appliance_obj.children if c.get(TAG_FRONT)]
    return (not fronts
            or min(c.location.x for c in fronts) < -_I(1.0 / 16.0))


def _door_run(appliance_obj):
    """The opening's door run when the panels line up with the doors."""
    run = _opening_run(appliance_obj)
    return run if run is not None and _lined_up(appliance_obj) else None


def can_line_up(appliance_obj):
    """Whether Size From means anything for this appliance."""
    return _opening_run(appliance_obj) is not None


def _door_gaps(props):
    """Door-sized panels fill the run: the ends and the pair gap that were
    never given a size take a door's."""
    with suspended():
        for key, gap in (('reveal_left', 0.0), ('reveal_right', 0.0),
                         ('reveal_top', 0.0), ('column_gap', DOOR_PAIR_GAP)):
            if getattr(props, key) < 0.0:
                setattr(props, key, gap)


def _settle_size_from(appliance_obj, props):
    """Store what the panels are sized from the first time a refrigerator
    in a face frame opening is built or edited, so a later default never
    resizes them."""
    opening = appliance_obj.parent
    if (opening is None or appliance_obj.get('APPLIANCE_TYPE') != 'REFRIGERATOR'
            or not opening.get(types_face_frame.TAG_OPENING_CAGE)):
        return
    if (types_face_frame.APPLIANCE_DOOR_RUN not in opening
            and _lined_up(appliance_obj)):
        # An opening saved before it carried its door run.
        root = types_face_frame.find_cabinet_root(opening)
        if root is not None:
            types_face_frame.recalculate_face_frame_cabinet(root)
    if props.is_property_set('size_from') or not can_line_up(appliance_obj):
        return
    lined_up = _lined_up(appliance_obj)
    with suspended():
        props.size_from = 'DOORS' if lined_up else 'APPLIANCE'
    if lined_up and not appliance_obj.get('APPLIANCE_PANEL_STRUCTURE'):
        _door_gaps(props)


def _style_rails(appliance_obj):
    """(top, mid, bottom) rail widths of the style an appliance wears, from
    its base sizes (a tall cabinet's for one housed in it). None when it
    has no face frame style."""
    if _is_frameless(appliance_obj):
        return None
    cs = face_frame_style(appliance_obj)
    if cs is None:
        return None
    column = 'base'
    root = types_face_frame.find_cabinet_root(appliance_obj)
    cab = getattr(root, 'face_frame_cabinet', None) if root else None
    if cab is not None and cab.cabinet_type == 'TALL':
        column = 'tall'
    return tuple(getattr(cs, 'ff_%s_rail_width_%s' % (row, column), -1.0)
                 for row in ('top', 'mid', 'bottom'))


def _settle_style_rails(appliance_obj, props):
    """Read the style's rail sizes onto the run, for the solver. Returns
    whether they changed."""
    if props.rail_sizes_from != 'STYLE':
        return False
    sizes = _style_rails(appliance_obj)
    if sizes is None:
        return False
    changed = False
    for place, size in zip(('top', 'mid', 'bottom'), sizes):
        name = 'rail_style_' + place
        if abs(getattr(props, name) - size) > 1e-6:
            setattr(props, name, size)
            changed = True
    return changed


def run_size(appliance_obj):
    """(width, height) of the run the panels are laid out over."""
    dim_x, _dim_y, dim_z = _cage_dims(appliance_obj)
    x0, x1, z0, z1 = _flush_run(appliance_obj, dim_x, dim_z)
    return x1 - x0, z1 - z0


def _flush_run(appliance_obj, dim_x, dim_z):
    """(x_lo, x_hi, z_lo, z_hi) of the panel run in the appliance's own
    space. The appliance's front, except for a unit set flush in a
    frameless cabinet opening (the opening says how proud): there the run
    covers the opening the way a door would, over the cabinet sides to a
    reveal, from the floor to a door gap under the doors above; and a
    refrigerator in a face frame opening whose panels line up with the
    doors, laid out over the door the opening would take."""
    run = _door_run(appliance_obj)
    if run is not None:
        return run[:4]
    opening = appliance_obj.parent
    if (opening is None or opening.get('APPLIANCE_PROUD') is None
            or not opening.get('IS_FRAMELESS_OPENING_CAGE')):
        return 0.0, dim_x, 0.0, dim_z
    root = opening
    while root is not None and not root.get('IS_FRAMELESS_CABINET_CAGE'):
        root = root.parent
    mt = float(root.get('Material Thickness', _I(0.75))) if root else _I(0.75)
    wrap = hb_types.GeoNodeCage(opening)
    open_w, open_h = wrap.get_input('Dim X'), wrap.get_input('Dim Z')
    x0 = appliance_obj.location.x
    side = mt - _I(0.0625)
    over_top = (mt - _I(0.125)) / 2.0
    return (-x0 - side, open_w - x0 + side, 0.0, open_h + over_top)


def default_toe_kick(appliance_obj):
    """Under-counter appliances start above the toe kick: the project toe
    kick default (scene hb_face_frame, or hb_frameless for a frameless
    appliance), else the per-cabinet property default."""
    if appliance_obj is None or appliance_obj.get('APPLIANCE_TYPE') not in KICK_APPLIANCE_TYPES:
        return 0.0
    if _is_frameless(appliance_obj):
        fl = getattr(bpy.context.scene, 'hb_frameless', None)
        tk = getattr(fl, 'default_toe_kick_height', None) if fl is not None else None
        if tk is not None:
            return tk
    ff = getattr(bpy.context.scene, 'hb_face_frame', None)
    tk = getattr(ff, 'default_toe_kick_height', None) if ff is not None else None
    if tk is not None:
        return tk
    from . import props_hb_face_frame as props
    try:
        return props.Face_Frame_Cabinet_Props.bl_rna.properties['toe_kick_height'].default
    except Exception:
        return _I(4.0)


def default_rail_width():
    """The active cabinet style's base top rail width, so the rails mimic
    the cabinetry around the appliance."""
    from . import props_hb_face_frame as props
    ff = props.get_style_props()
    try:
        cs = ff.cabinet_styles[ff.active_cabinet_style_index]
        w = getattr(cs, 'ff_top_rail_width_base', 0.0)
        return w if w > 0.0 else _I(1.5)
    except Exception:
        return _I(1.5)


def seed_preset(appliance_obj, config, keep_options=True):
    """Reset the section / column lists to a preset. Appliance-level options
    (toe kick, reveals, rails, panel type) are kept unless keep_options is
    False, in which case they seed from the defaults.

    CUSTOM keeps the layout that is there (it IS the layout); on an empty
    appliance it falls back to the single panel, so the dialog always opens
    on something to edit."""
    props = appliance_obj.appliance_panels
    if config == CUSTOM_CONFIG:
        if props.sections:
            with suspended():
                props.config = CUSTOM_CONFIG
            return
        config = 'SINGLE'
    preset = PRESETS.get(config, PRESETS['SINGLE'])
    with suspended():
        props.config = config
        if not keep_options or not props.columns and not props.sections:
            props.toe_kick = default_toe_kick(appliance_obj)
            props.rail_width = default_rail_width()
        props.columns.clear()
        props.sections.clear()
        for _ in preset['cols']:
            props.columns.add()
        for label, kind, h, hold in preset.get('bottom', ()):
            sec = props.sections.add()
            sec.label, sec.kind, sec.column = label, kind, -1
            sec.height, sec.height_hold = (h if h > 0 else _I(8)), hold
        for ci, col in enumerate(preset['cols']):
            for label, kind, h, hold in col:
                sec = props.sections.add()
                sec.label, sec.kind, sec.column = label, kind, ci
                sec.height, sec.height_hold = (h if h > 0 else _I(8)), hold
        for label, kind, h, hold in preset.get('top', ()):
            sec = props.sections.add()
            sec.label, sec.kind, sec.column = label, kind, -1
            sec.height, sec.height_hold = (h if h > 0 else _I(8)), hold


# ----------------------------------------------------------------------
# Hand editing (the dialog's add / remove / reorder buttons)
# ----------------------------------------------------------------------
# The solver reads the section list's ORDER: sections before the first
# column section are bottom banners, after the last are top banners, and a
# column stacks its own sections bottom-to-top. So every insert has to land
# in the right place in the list, not just at the end.
def column_bounds(props):
    """(first, last) list index of the column sections; (n, -1) when there
    are none."""
    idx = [i for i, s in enumerate(props.sections) if s.column >= 0]
    return (idx[0], idx[-1]) if idx else (len(props.sections), -1)


def peer_indices(props, index):
    """The sections ``index`` stacks with: its own column, or the banners at
    its end of the run. In list order, so bottom-to-top."""
    first, last = column_bounds(props)
    sec = props.sections[index]
    if sec.column >= 0:
        return [i for i, s in enumerate(props.sections) if s.column == sec.column]
    if index < first:
        return [i for i, s in enumerate(props.sections) if s.column < 0 and i < first]
    return [i for i, s in enumerate(props.sections) if s.column < 0 and i > last]


def _auto_label(props, kind):
    """A free display name for a new face: Door, Door 2, ..."""
    base = kind.title()
    used = {s.label for s in props.sections}
    if base not in used:
        return base
    n = 2
    while "%s %d" % (base, n) in used:
        n += 1
    return "%s %d" % (base, n)


def _swap(coll, a, b):
    """Swap two entries of a collection, leaving everything else in place."""
    lo, hi = (a, b) if a < b else (b, a)
    if lo == hi:
        return
    coll.move(lo, hi)
    coll.move(hi - 1, lo)


def add_section(appliance_obj, column, kind='DOOR', where='BOTTOM'):
    """Add a face and return its index (-1 if it could not be added).

    ``column`` >= 0 puts it in that column, at the bottom of the stack or on
    top of it; ``column`` < 0 makes it a full-width face below every column
    (where='BOTTOM') or above them ('TOP').

    A drawer or fixed panel comes in holding its height so the door beside
    it absorbs the change, and a door comes in sharing whatever is left -
    the way the presets are written. A column with nothing sharing yet gets
    a sharing face whatever its kind, or the stack would leave a gap."""
    props = appliance_obj.appliance_panels
    if column >= len(props.columns):
        return -1
    first, last = column_bounds(props)
    if column >= 0:
        col_idx = [i for i, s in enumerate(props.sections) if s.column == column]
        if col_idx:
            dst = col_idx[0] if where == 'BOTTOM' else col_idx[-1] + 1
        else:
            dst = (last + 1) if last >= 0 else first
        shares = any(not props.sections[i].height_hold for i in col_idx)
        hold = kind != 'DOOR' and shares
    else:
        dst = first if where == 'BOTTOM' else len(props.sections)
        hold = True
    label = _auto_label(props, kind)
    with suspended():
        sec = props.sections.add()
        sec.label, sec.kind, sec.column = label, kind, max(-1, column)
        sec.height, sec.height_hold = _I(8), hold
        props.sections.move(len(props.sections) - 1, dst)
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    return dst


def split_section(appliance_obj, index, height=None):
    """Cut a face in two and return the new face's index (-1 if it
    could not be cut).

    The new face is the same kind, in the same place in the run, and
    goes directly BELOW the one that was split -- the pair between them
    occupy what the one had. A face that holds its height splits that
    height; a face that shares keeps sharing, and both halves do, which
    is the same thing one level down. `height` is what the face
    measures now, for the caller that has already solved the run.
    """
    props = appliance_obj.appliance_panels
    if not (0 <= index < len(props.sections)):
        return -1
    sec = props.sections[index]
    kind, column, backer = sec.kind, sec.column, sec.backer
    held, own_height = sec.height_hold, sec.height
    label = _auto_label(props, kind)
    current = own_height if held else (height or own_height)
    half = max(_I(0.5), (current - props.section_gap) / 2.0)
    with suspended():
        new = props.sections.add()
        new.label, new.kind, new.column = label, kind, column
        new.backer = backer
        new.height, new.height_hold = half, held
        props.sections.move(len(props.sections) - 1, index)
        if held:
            # The one that was split keeps the other half; a sharing
            # face is left alone, because sharing is what sizes it.
            props.sections[index + 1].height = half
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    return index


def split_section_across(appliance_obj, index, height=None):
    """Cut a face in two side by side. Returns (index to select, None),
    or (-1, why) when the run's shape can't take it.

    A run is columns of stacked faces with full-width faces above and
    below, so two cuts fit it:
      - a face alone in its column: the column splits in two, the new
        one right of it with a face of the same kind;
      - a full-width face next to the columns, when there are two or
        more: it becomes one face at that end of every column (doors
        over a full-width drawer become a door over a drawer in each
        column), holding the height it has now.
    `height` is what the face measures now, for the caller that has
    already solved the run."""
    props = appliance_obj.appliance_panels
    if not (0 <= index < len(props.sections)):
        return -1, None
    sec = props.sections[index]
    kind, backer = sec.kind, sec.backer
    ncol = len(props.columns)

    if sec.column >= 0:
        ci = sec.column
        if len(peer_indices(props, index)) > 1:
            return -1, ("Only a face alone in its column splits side by side "
                        "- split the full-width face or the column's other "
                        "faces instead")
        if ncol >= MAX_COLUMNS:
            return -1, "Panels are limited to %d columns" % MAX_COLUMNS
        col = props.columns[ci]
        with suspended():
            for other in props.sections:
                if other.column > ci:
                    other.column += 1
            new_col = props.columns.add()
            props.columns.move(len(props.columns) - 1, ci + 1)
            if col.width_hold:
                half = max(_I(1), (col.width - column_gap(props)) / 2.0)
                col.width = half
                new_col.width, new_col.width_hold = half, True
            else:
                new_col.width_hold = False
            new = props.sections.add()
            new.label, new.kind, new.column = _auto_label(props, kind), kind, ci + 1
            new.backer = backer
            new.height, new.height_hold = sec.height, sec.height_hold
            props.sections.move(len(props.sections) - 1, index + 1)
            props.config = CUSTOM_CONFIG
        rebuild(appliance_obj)
        return index + 1, None

    first, last = column_bounds(props)
    below = index < first
    adjacent = (index == first - 1) if below else (index == last + 1)
    if ncol < 2 or last < 0:
        return -1, ("Split a face above or below it side by side first, so "
                    "there are columns for it to split into")
    if not adjacent:
        return -1, ("Split the full-width face next to the columns first")
    own = height if (height and not sec.height_hold) else sec.height
    label = sec.label
    with suspended():
        props.sections.remove(index)
        for ci in range(ncol):
            peers = [i for i, s in enumerate(props.sections) if s.column == ci]
            if peers:
                dst = peers[0] if below else peers[-1] + 1
            else:
                first, last = column_bounds(props)
                dst = (last + 1) if last >= 0 else first
            new = props.sections.add()
            new.label = label if ci == 0 else _auto_label(props, kind)
            new.kind, new.column, new.backer = kind, ci, backer
            new.height, new.height_hold = own, True
            props.sections.move(len(props.sections) - 1, dst)
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    pick = next((i for i, s in enumerate(props.sections)
                 if s.column == 0 and s.label == label), 0)
    return pick, None


def remove_section(appliance_obj, index):
    """Remove a face. A face alone in its column takes the column with
    it (the others share the width); the last column keeps its last
    face, and so does the appliance."""
    props = appliance_obj.appliance_panels
    if not (0 <= index < len(props.sections)) or len(props.sections) <= 1:
        return False
    sec = props.sections[index]
    if sec.column >= 0 and len(peer_indices(props, index)) <= 1:
        return remove_column(appliance_obj, sec.column)
    with suspended():
        props.sections.remove(index)
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    return True


def move_section(appliance_obj, index, delta):
    """Move a face up (delta > 0) or down within its own column, or among
    the full-width faces at its end of the run."""
    props = appliance_obj.appliance_panels
    if not (0 <= index < len(props.sections)):
        return False
    peers = peer_indices(props, index)
    target = peers.index(index) + (1 if delta > 0 else -1)
    if not 0 <= target < len(peers):
        return False
    with suspended():
        _swap(props.sections, index, peers[target])
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    return True


def add_column(appliance_obj, kind='DOOR'):
    """Add a column on the right of the run with one face in it, and return
    the new column's index (-1 when the run is already at MAX_COLUMNS). The
    new column shares the appliance width with the others until it is held."""
    props = appliance_obj.appliance_panels
    if len(props.columns) >= MAX_COLUMNS:
        return -1
    with suspended():
        col = props.columns.add()
        col.width_hold = False
    ci = len(props.columns) - 1
    if add_section(appliance_obj, ci, kind) < 0:      # rebuilds
        return -1
    return ci


def remove_column(appliance_obj, index):
    """Remove a column and every face in it; the rest share the width. The
    last column stays, and so does the last face on the appliance."""
    props = appliance_obj.appliance_panels
    if not (0 <= index < len(props.columns)) or len(props.columns) <= 1:
        return False
    doomed = [i for i, s in enumerate(props.sections) if s.column == index]
    if len(doomed) >= len(props.sections):
        return False
    with suspended():
        for i in reversed(doomed):
            props.sections.remove(i)
        for sec in props.sections:
            if sec.column > index:
                sec.column -= 1
        props.columns.remove(index)
        props.config = CUSTOM_CONFIG
    rebuild(appliance_obj)
    return True


# ----------------------------------------------------------------------
# Preset preview
# ----------------------------------------------------------------------
# What a preset WOULD build, without building it: enough of a run for
# the solver to lay out, so a picture of a preset is drawn by the same
# code that draws the real thing and cannot show a layout the preset
# does not produce.

class _PreviewSection:
    def __init__(self, label, kind, column, height, hold):
        self.label, self.kind, self.column = label, kind, column
        self.height, self.height_hold = height, hold
        self.z_bottom, self.z_hold = 0.0, False
        self.backer = 'NONE'            # a preview needs faces, not backers
        self.backer_width = self.backer_height = _I(24)
        self.backer_width_hold = self.backer_height_hold = False
        self.hinge = 'AUTO'


class _PreviewColumn:
    def __init__(self):
        self.width, self.width_hold = _I(18), False


class _PreviewProps:
    """A stand-in run: the preset's columns and sections, with the gaps
    and toe kick of the run it would replace."""

    def __init__(self, config, like=None):
        preset = PRESETS.get(config, PRESETS['SINGLE'])
        self.columns = [_PreviewColumn() for _ in preset['cols']]
        self.sections = []
        for label, kind, h, hold in preset.get('bottom', ()):
            self.sections.append(_PreviewSection(label, kind, -1,
                                                 h if h > 0 else _I(8), hold))
        for ci, col in enumerate(preset['cols']):
            for label, kind, h, hold in col:
                self.sections.append(_PreviewSection(label, kind, ci,
                                                     h if h > 0 else _I(8), hold))
        for label, kind, h, hold in preset.get('top', ()):
            self.sections.append(_PreviewSection(label, kind, -1,
                                                 h if h > 0 else _I(8), hold))
        for name, default in (('toe_kick', 0.0), ('end_reveal', _I(1)),
                              ('section_gap', _I(1)), ('backer_reveal', _I(1)),
                              ('panel_type', 'A'), ('rail_width', _I(1.5)),
                              ('reveal_top', -1.0), ('reveal_bottom', -1.0),
                              ('reveal_left', -1.0), ('reveal_right', -1.0),
                              ('column_gap', -1.0),
                              ('loose_rail', False),
                              ('loose_rail_size', 0.0)):
            setattr(self, name, getattr(like, name, default) if like is not None
                    else default)
        self.rail_top = self.rail_bottom = self.rail_between = False
        owner = getattr(like, 'id_data', None)
        self.appliance_type = (owner.get('APPLIANCE_TYPE')
                               if owner is not None else None)

    def has_rails(self):
        return False


def preview_faces(config, dim_x, dim_z, like=None):
    """(sections, {index: (x0, x1, z0, z1)}) for a preset at this size.
    Nothing is touched; the appliance does not have to be panelled."""
    props = _PreviewProps(config, like)
    try:
        faces = solve(props, dim_x, dim_z)[0]
    except Exception:
        return [], {}
    return props.sections, faces


def seed_from_legacy(appliance_obj):
    """Files built before the section model: rebuild the lists from the
    APPLIANCE_PANEL_LAYOUT stamp so the appliance edits without a reset.
    Returns True when a legacy stamp was consumed."""
    props = appliance_obj.appliance_panels
    cfg = appliance_obj.get('APPLIANCE_PANEL_CONFIG')
    raw = appliance_obj.get('APPLIANCE_PANEL_LAYOUT')
    if not cfg or not raw or props.sections:
        return False
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return False
    seed_preset(appliance_obj, cfg, keep_options=False)
    with suspended():
        props.panel_type = appliance_obj.get('APPLIANCE_PANEL_TYPE') or 'A'
        props.toe_kick = float(data.get('toe_kick', props.toe_kick))
        rw = float(data.get('rail_width', 0.0) or 0.0)
        if rw > 0.0:
            props.rail_width = rw
        props.rail_top = bool(data.get('rail_top', False))
        props.rail_bottom = bool(data.get('rail_bottom', False))
        props.rail_between = bool(data.get('rail_between', False))
        sizes = list(data.get('front_sizes', []))
        holds = list(data.get('front_holds', []))
        # Legacy order: column fronts (column-then-front) then bottom banners;
        # seed_preset lists bottom banners FIRST, so map by (column, order).
        col_secs = [s for s in props.sections if s.column >= 0]
        ban_secs = [s for s in props.sections if s.column < 0]
        ordered = col_secs + ban_secs
        for sec, size, hold in zip(ordered, sizes, holds):
            if size > 0:
                sec.height = size
            sec.height_hold = bool(hold)
        for col, w, hold in zip(props.columns, data.get('col_widths', []),
                                data.get('col_holds', [])):
            col.width = w
            col.width_hold = bool(hold)
    return True


# ----------------------------------------------------------------------
# Solver
# ----------------------------------------------------------------------
# ---- The run's gaps ---------------------------------------------------
# One number used to set every end of the run, and one every gap inside
# it. Both are still the fallback; an edge or the column gap can now
# carry its own size. Read through getattr so a property group that
# predates them -- an older file, or a card mirroring the fields it knew
# about -- solves on the single value the way it always did.

GAP_EDGES = ('top', 'bottom', 'left', 'right')


def reveal(props, edge):
    """The gap at one end of the run: that edge's own size, or the End
    Reveal every end follows until it is given one."""
    value = getattr(props, 'reveal_' + edge, -1.0)
    return value if value >= 0.0 else props.end_reveal


def side_gaps(props, dim_x):
    """(left, right) gaps of the run. With the width set, the panels are
    that wide (never wider than the appliance) and centred, so each side
    gets half of what is left; otherwise each side is its own gap."""
    if getattr(props, 'width_mode', 'GAPS') == 'WIDTH':
        width = min(max(0.0, props.panel_width), dim_x)
        gap = (dim_x - width) / 2.0
        return gap, gap
    return reveal(props, 'left'), reveal(props, 'right')


def rail_offset(props, edge):
    """How far an integral rail at a run end sits in from that end: the
    edge's own size when it has one, else 0 (the rail is the end)."""
    value = getattr(props, 'reveal_' + edge, -1.0)
    return value if value >= 0.0 else 0.0


def _clear_opening_top(appliance_obj):
    """Where the frame over an appliance housed in a face frame opening
    starts, in the appliance's own space; None for any other."""
    opening = appliance_obj.parent
    if opening is None or not opening.get('IS_FACE_FRAME_OPENING_CAGE'):
        return None
    height = hb_types.GeoNodeCage(opening).get_input('Dim Z') or 0.0
    return height - appliance_obj.location.z


def takes_loose_rail(appliance_obj):
    """Whether there is room for a loose rail over the panels: not where
    they lap over the frame, the way overlay doors do."""
    top = _clear_opening_top(appliance_obj)
    if top is None:
        return True
    dim_x, _dim_y, dim_z = _cage_dims(appliance_obj)
    return _flush_run(appliance_obj, dim_x, dim_z)[3] <= top + 1e-5


def loose_rail_height(props):
    """The height of the loose rail over the panels, 0 without one."""
    if not getattr(props, 'loose_rail', False):
        return 0.0
    owner = getattr(props, 'id_data', None)
    if isinstance(owner, bpy.types.Object) and not takes_loose_rail(owner):
        return 0.0
    return max(0.0, getattr(props, 'loose_rail_size', 0.0))


def rail_default(props, place):
    """The width of a rail ('top', 'mid' or 'bottom') that has none of its
    own: the cabinet style's, or Rail Width."""
    if getattr(props, 'rail_sizes_from', 'TYPED') != 'STYLE':
        return props.rail_width
    value = getattr(props, 'rail_style_' + place, -1.0)
    if value <= 0.0:
        return props.rail_width
    if place == 'top' and not loose_rail_height(props):
        # The cabinets' rail starts at the top of the run; this one sits
        # below the gap there, and their bottom edges line up.
        less = value - rail_offset(props, 'top')
        value = less if less >= _I(0.5) else value
    return value


def rail_size(props, edge):
    """The width of the rail at one end of the run: its own, or the
    default until it is given one."""
    value = getattr(props, 'rail_%s_width' % edge, -1.0)
    return value if value > 0.0 else rail_default(props, edge)


def rail_above(props, section):
    """The width of the between rail over ``section``."""
    value = getattr(section, 'rail_above_width', -1.0)
    return value if value > 0.0 else rail_default(props, 'mid')


def rails_joined(props):
    """Whether the run's rails are one piece with their panels."""
    return getattr(props, 'rail_joint', 'SEPARATE') == 'JOINED'


def rail_meets(props, place):
    """(face below, face above): which faces a joined rail is one piece
    with, for the 'top', 'bottom' or a 'between' rail."""
    if not rails_joined(props):
        return False, False
    if place == 'top':
        return True, False
    if place == 'bottom':
        return False, True
    to = getattr(props, 'rail_between_joint', 'BELOW')
    return to in ('BELOW', 'BOTH'), to in ('ABOVE', 'BOTH')


def rail_grooves(props, place):
    """(lower edge, upper edge): which edges of a joined rail are grooved.
    Only an edge that meets a face can be."""
    below, above = rail_meets(props, place)
    if place == 'between':
        on = getattr(props, 'rail_between_groove', 'BOTH')
        return (below and on in ('BOTH', 'LOWER'),
                above and on in ('BOTH', 'UPPER'))
    on = getattr(props, 'rail_%s_groove' % place, 'ON') == 'ON'
    return below and on, above and on


def rail_groove(props):
    """(width, depth) of a joined rail's groove: its own size, or the
    frame profile's."""
    width, depth = RAIL_PROFILE_GROOVE.get(
        getattr(props, 'rail_profile', 'SQUARE'), RAIL_PROFILE_GROOVE['SQUARE'])
    own_w = getattr(props, 'rail_groove_width', -1.0)
    own_d = getattr(props, 'rail_groove_depth', -1.0)
    return (own_w if own_w >= 0.0 else width,
            own_d if own_d >= 0.0 else depth)


def rail_open_edges(props, place):
    """(lower edge, upper edge): which edges of a joined rail stand at a
    real gap to the next panel. They carry the frame profile's shape too,
    with no groove. The edges at the ends of the run stay square."""
    if place != 'between' or not rails_joined(props):
        return False, False
    below, above = rail_meets(props, place)
    return not below, not above


def rail_edge_outline(props, gw, gd):
    """What a joined rail loses along one edge: [(u, v)], u into the rail
    from that edge and v into the thickness from its front, starting at
    the bottom of the groove and ending on the rail's face. ``gw`` 0 is an
    edge with no groove. None for a profile that is only a groove."""
    run = door_profiles.inset_frame_run(
        getattr(props, 'rail_profile', 'SQUARE'))
    if not run or props.rail_profile not in RAIL_SHAPED_PROFILES:
        return None
    out = [(u + gw, v) for u, v in reversed(run)]
    if gw > 0.0 and gd > 0.0:
        # The groove runs at least as deep as the shape beside it.
        depth = max(gd, out[0][1])
        shaped = [] if depth - out[0][1] < 1e-6 else [(gw, depth)]
        out = [(0.0, depth)] + shaped + out
    return out


def rail_actual(props, width, place):
    """The built width of a rail entered as ``width``: a joined rail
    entered at its simulated size carries its grooves on top of it."""
    if rails_joined(props) and getattr(props, 'rail_entered', 'SIM') == 'SIM':
        return width + sum(rail_grooves(props, place)) * rail_groove(props)[0]
    return width


def rail_place(faces, rail):
    """'top', 'bottom' or 'between': where a solved rail sits among the
    faces of its column."""
    x0, x1, z0, z1 = rail
    mid = (z0 + z1) / 2.0
    over = [(fz0 + fz1) / 2.0 for fx0, fx1, fz0, fz1 in faces.values()
            if fx1 > x0 + 1e-6 and fx0 < x1 - 1e-6]
    if not any(z < mid for z in over):
        return 'bottom'
    if not any(z > mid for z in over):
        return 'top'
    return 'between'


def rail_joints(props, faces, rails):
    """[(face index below or None, face index above or None)] for each
    rail: the faces it is one piece with. All None for separate rails."""
    out = []
    for x0, x1, z0, z1 in rails:
        below = above = None
        if rails_joined(props):
            for i, (fx0, fx1, fz0, fz1) in faces.items():
                if fx1 <= x0 + 1e-6 or fx0 >= x1 - 1e-6:
                    continue
                if abs(fz1 - z0) < 1e-5:
                    below = i
                elif abs(fz0 - z1) < 1e-5:
                    above = i
        out.append((below, above))
    return out


def column_gap(props):
    """The gap between columns: its own size, or the section gap."""
    value = getattr(props, 'column_gap', -1.0)
    return value if value >= 0.0 else props.section_gap


def _share(total, holds, sizes, gap):
    """``gap`` is one size for every gap, or a list of the n - 1 gaps."""
    n = len(holds)
    gaps = list(gap) if isinstance(gap, (list, tuple)) else [gap] * max(0, n - 1)
    usable = total - sum(gaps)
    held = sum(sizes[i] for i in range(n) if holds[i])
    autos = [i for i in range(n) if not holds[i]]
    share = (usable - held) / len(autos) if autos else 0.0
    return [sizes[i] if holds[i] else max(0.0, share) for i in range(n)]


def _stack(z_lo, z_hi, secs, props, bottom_free=True, top_free=True):
    """Stack ``secs`` (dicts: h, h_hold, z, z_hold, idx) bottom-to-top inside
    [z_lo, z_hi]. Held heights keep; a held bottom pins the section and
    starts a new segment; autos share each segment. A FREE end is the
    appliance's own end: it takes the end reveal (or an integral rail plus
    the inset reveal, none when it is joined to the face); a bounded end (a banner sits there, a gap away)
    takes no margin and no rail. A section's ``rail`` is the width of the
    between rail over it. Returns ({idx: (z0, z1)}, [rail (z0, z1)])."""
    rw = props.rail_width if props.has_rails() else 0.0
    r_top = bool(rw and props.rail_top and top_free)
    r_bot = bool(rw and props.rail_bottom and bottom_free)
    r_mid = bool(rw and props.rail_between)
    w_bot = rail_actual(props, rail_size(props, 'bottom'), 'bottom') if r_bot else 0.0
    w_top = rail_actual(props, rail_size(props, 'top'), 'top') if r_top else 0.0
    rail_gap = 0.0 if rails_joined(props) else RAIL_REVEAL
    # What a between rail keeps from the face under it and the one over it.
    mid_lo, mid_hi = (0.0 if meets else RAIL_REVEAL
                      for meets in rail_meets(props, 'between'))
    # A railed end puts the rail on the end, unless that edge was given its
    # own size: then the rail sits that far in from it.
    bot_off = rail_offset(props, 'bottom') if r_bot else 0.0
    top_off = rail_offset(props, 'top') if r_top else 0.0
    bottom_margin = ((bot_off + w_bot + rail_gap) if r_bot
                     else reveal(props, 'bottom')) if bottom_free else 0.0
    top_margin = ((top_off + w_top + rail_gap) if r_top
                  else reveal(props, 'top')) if top_free else 0.0

    def gap_after(sec):
        if r_mid:
            return (rail_actual(props, sec.get('rail', rw), 'between')
                    + mid_lo + mid_hi)
        return props.section_gap

    run_lo, run_hi = z_lo + bottom_margin, z_hi - top_margin

    # Segments split at held bottoms.
    segments = []          # (start_z, [secs])
    for s in secs:
        if s['z_hold'] or not segments:
            start = s['z'] if s['z_hold'] else run_lo
            segments.append([max(start, run_lo) if s['z_hold'] else run_lo, [s]])
        else:
            segments[-1][1].append(s)
    spans, rails = {}, []
    if r_bot:
        rails.append((z_lo + bot_off, z_lo + bot_off + w_bot))
    for si, (start, group) in enumerate(segments):
        end = ((segments[si + 1][0] - gap_after(group[-1]))
               if si + 1 < len(segments) else run_hi)
        heights = _share(max(0.0, end - start), [g['h_hold'] for g in group],
                         [g['h'] for g in group],
                         [gap_after(g) for g in group[:-1]])
        z = start
        for k, g in enumerate(group):
            spans[g['idx']] = (z, z + heights[k])
            z += heights[k]
            last = (si + 1 == len(segments)) and (k + 1 == len(group))
            if not last and r_mid:
                w = rail_actual(props, g.get('rail', rw), 'between')
                rails.append((z + mid_lo, z + mid_lo + w))
            if k + 1 < len(group):
                z += gap_after(g)
    if r_top:
        rails.append((z_hi - top_off - w_top, z_hi - top_off))
    return spans, rails


def solve(props, dim_x, dim_z):
    """Return (faces, backers, rails):
        faces   {section_index: (x0, x1, z0, z1)}
        backers {section_index: (x0, x1, z0, z1, thickness)}
        rails   [(x0, x1, z0, z1)]
    all in appliance-local X (across) / Z (up), metres."""
    # A loose rail has the top of the run; the panels stop under it.
    dim_z -= loose_rail_height(props)
    ncol = max(1, len(props.columns))
    left, right = side_gaps(props, dim_x)
    col_gap = column_gap(props)
    col_w = _share(dim_x - left - right,
                   [c.width_hold for c in props.columns] or [False],
                   [c.width for c in props.columns] or [dim_x], col_gap)
    col_x = []
    x = left
    for w in col_w:
        col_x.append((x, x + w))
        x += w + col_gap
    z_lo, z_hi = max(0.0, props.toe_kick), dim_z

    secs = list(props.sections)
    col_idx = [i for i, s in enumerate(secs) if 0 <= s.column < ncol]
    first_col = col_idx[0] if col_idx else len(secs)
    last_col = col_idx[-1] if col_idx else -1
    bottom = [i for i, s in enumerate(secs) if s.column < 0 and i < first_col]
    top = [i for i, s in enumerate(secs) if s.column < 0 and i > last_col]
    others = [i for i, s in enumerate(secs) if s.column >= ncol]   # orphaned columns: skip

    faces = {}
    # Vertical: bottom banners + [column region] + top banners share the run.
    v_holds = [secs[i].height_hold for i in bottom] + [False] + [secs[i].height_hold for i in top]
    v_sizes = [secs[i].height for i in bottom] + [0.0] + [secs[i].height for i in top]
    v = _share(z_hi - z_lo - reveal(props, 'bottom') - reveal(props, 'top'),
               v_holds, v_sizes, props.section_gap)
    z = z_lo + reveal(props, 'bottom')
    for k, i in enumerate(bottom):
        faces[i] = (left, dim_x - right, z, z + v[k])
        z += v[k] + props.section_gap
    region_lo = z
    region_h = v[len(bottom)]
    z = region_lo + region_h + props.section_gap
    for k, i in enumerate(top):
        h = v[len(bottom) + 1 + k]
        faces[i] = (left, dim_x - right, z, z + h)
        z += h + props.section_gap
    # Columns stack inside the region. With no banners the region IS the run
    # (its margins are the end reveals / rails); with a banner at an end the
    # region already sits a gap away from it, so that end has no margin.
    rails = []
    for ci in range(ncol):
        col_secs = [dict(h=secs[i].height, h_hold=secs[i].height_hold,
                         z=secs[i].z_bottom, z_hold=secs[i].z_hold, idx=i,
                         rail=rail_above(props, secs[i]))
                    for i in col_idx if secs[i].column == ci]
        if not col_secs:
            continue
        spans, rl = _stack(region_lo if bottom else z_lo,
                           (region_lo + region_h) if top else z_hi,
                           col_secs, props,
                           bottom_free=not bottom, top_free=not top)
        x0, x1 = col_x[ci] if ci < len(col_x) else col_x[-1]
        for i, (za, zb) in spans.items():
            faces[i] = (x0, x1, za, zb)
        rails.extend((x0, x1, za, zb) for za, zb in rl)

    backers = {}
    owner = getattr(props, 'id_data', None)
    for i, rect in faces.items():
        s = secs[i]
        if section_open_frame(owner, s):
            continue
        btype = props.panel_type if s.backer == 'DEFAULT' else s.backer
        t = BACKER_THICKNESS.get(btype)
        if not t:
            continue
        fx0, fx1, fz0, fz1 = rect
        fw, fh = fx1 - fx0, fz1 - fz0
        bw = s.backer_width if s.backer_width_hold else fw + 2.0 * props.backer_reveal
        bh = s.backer_height if s.backer_height_hold else fh + 2.0 * props.backer_reveal
        cx, cz = (fx0 + fx1) / 2.0, (fz0 + fz1) / 2.0
        backers[i] = (cx - bw / 2.0, cx + bw / 2.0, cz - bh / 2.0, cz + bh / 2.0, t)
    return faces, backers, rails


# ----------------------------------------------------------------------
# Build
# ----------------------------------------------------------------------
def _cage_dims(appliance_obj):
    cage = hb_types.GeoNodeCage(appliance_obj)
    return (cage.get_input('Dim X') or 0.0, cage.get_input('Dim Y') or 0.0,
            cage.get_input('Dim Z') or 0.0)


def _parts(appliance_obj, tag, index_key):
    out = [c for c in appliance_obj.children if c.get(tag)]
    out.sort(key=lambda o: o.get(index_key, 0))
    return out


def _new_part(appliance_obj, name, tag, index_key, index, thickness):
    part = types_face_frame.CabinetPart()
    part.create(name)
    obj = part.obj
    obj[tag] = True
    obj[index_key] = index
    obj['Finish Top'] = True
    obj['Finish Bottom'] = True
    obj.parent = appliance_obj
    obj.rotation_euler = (math.radians(90), math.radians(-90), 0)
    part.set_input('Thickness', thickness)
    part.set_input('Mirror Y', True)
    return obj


def _place(obj, x0, x1, z0, z1, y, thickness=None):
    part = hb_types.GeoNodeCutpart(obj)
    obj.location = (x0, y, z0)
    part.set_input('Width', x1 - x0)
    part.set_input('Length', z1 - z0)
    if thickness is not None:
        part.set_input('Thickness', thickness)


def face_frame_style(appliance_obj):
    """The face frame cabinet style an appliance's panels wear: the
    housing cabinet's, else the one assigned to the appliance itself,
    else the active one. None when the file has no face frame styles."""
    from . import props_hb_face_frame as props
    ff = props.get_style_props()
    if ff is None or not len(ff.cabinet_styles):
        return None
    by_name = {cs.name: cs for cs in ff.cabinet_styles}
    obj = appliance_obj.parent if appliance_obj is not None else None
    while obj is not None:
        if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            cs = by_name.get(obj.get('STYLE_NAME'))
            if cs is not None:
                return cs
            break
        obj = obj.parent
    if appliance_obj is not None:
        cs = by_name.get(appliance_obj.get('STYLE_NAME'))
        if cs is not None:
            return cs
    idx = ff.active_cabinet_style_index
    if not (0 <= idx < len(ff.cabinet_styles)):
        return None
    return ff.cabinet_styles[idx]


def _is_housed(appliance_obj):
    obj = appliance_obj.parent
    while obj is not None:
        if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            return True
        obj = obj.parent
    return False


def loose_rail_box(appliance_obj, props, dim_x, run_top):
    """(x0, x1, z0, z1) of the loose rail in the appliance's own space, or
    None without one. It spans the opening and hangs from its top: the
    counter over an under-counter appliance, the frame over one housed in
    a face frame opening."""
    height = loose_rail_height(props)
    if height <= 0.0:
        return None
    x0, x1, top = 0.0, dim_x, run_top
    clear = _clear_opening_top(appliance_obj)
    if clear is not None:
        top = clear
        door = _opening_run(appliance_obj)
        if door is not None:
            # An inset door stands in from the frame alike all round.
            inset = clear - door[3]
            x0, x1 = door[0] - inset, door[1] + inset
    return x0, x1, top - height, top


def _build_loose_rail(appliance_obj, box, y):
    parts = _parts(appliance_obj, TAG_LOOSE_RAIL, 'AP_RAIL_INDEX')
    for extra in parts[0 if box is None else 1:]:
        mesh = extra.data
        bpy.data.objects.remove(extra, do_unlink=True)
        if isinstance(mesh, bpy.types.Mesh) and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    if box is None:
        return
    if parts:
        rail = parts[0]
    else:
        rail = _new_part(appliance_obj, 'Appliance Loose Rail',
                         TAG_LOOSE_RAIL, 'AP_RAIL_INDEX', 0, RAIL_THICKNESS)
        rail['hb_part_role'] = types_face_frame.PART_ROLE_TOP_RAIL
    _place(rail, *box, y)
    _finish_part(rail)


def _finish_part(obj):
    """Backers / rails take the active cabinet style's finish (surface +
    rotated edges), the way the other non-cabinet products do."""
    if obj.parent is not None and _is_frameless(obj.parent):
        cab, _door = _frameless_styles(obj.parent)
        if cab is not None:
            finish, _ = cab.get_finish_material()
            edge, _front_edge = cab.get_edge_materials()
            _paint_frameless(obj, finish, edge)
            _finish_cutters(obj, finish)
            obj['CABINET_STYLE_NAME'] = cab.name
        return
    cs = face_frame_style(obj.parent)
    if cs is None:
        return
    finish_mat, finish_mat_rotated = cs.get_finish_material()
    if finish_mat is None:
        return
    cs._set_part_surfaces(obj, finish_mat, finish_mat_rotated)
    _finish_cutters(obj, finish_mat)
    obj['STYLE_NAME'] = cs.name


def _finish_cutters(obj, finish_mat):
    """The faces a cutter leaves take the cutter's material."""
    for child in obj.children:
        if (child.get('hb_part_role')
                == types_face_frame.PART_ROLE_FRAME_PROFILE_CUTTER):
            child.data.materials.clear()
            child.data.materials.append(finish_mat)


def _rout_flange(backer_obj, w, h, backer_t, inset=None, depth=None):
    """Type C: rout a recess around the appliance-facing perimeter for the
    installation flange, as four CPM_CUTOUT edge strips (a rabbet frame).
    The run says how wide and deep; the module constants are only the
    fallback for a caller that has no run to ask."""
    part = hb_types.GeoNodeCutpart(backer_obj)
    for mod in list(backer_obj.modifiers):
        if mod.name.startswith('Flange '):
            backer_obj.modifiers.remove(mod)
    inset = FLANGE_INSET if inset is None else inset
    depth = FLANGE_DEPTH if depth is None else depth
    if inset <= 0.0 or depth <= 0.0:
        return              # no rout asked for; the strips would be empty
    strips = (('Flange Left', 0.0, 0.0, h, inset),
              ('Flange Right', 0.0, w - inset, h, w),
              ('Flange Bottom', 0.0, 0.0, inset, w),
              ('Flange Top', h - inset, 0.0, h, w))
    for name, x0, y0, x1, y1 in strips:
        cpm = part.add_part_modifier('CPM_CUTOUT', name)
        cpm.set_input('X', x0)
        cpm.set_input('Y', y0)
        cpm.set_input('End X', x1)
        cpm.set_input('End Y', y1)
        cpm.set_input('Route Depth', depth)
        cpm.set_input('Flip Z', True)
        cpm.mod.show_viewport = True
        cpm.mod.show_render = True


def _clear_rail_edges(rail_obj):
    """Take the shaped edges off a rail, with the cutter they came from."""
    mod = rail_obj.modifiers.get(RAIL_EDGE_MOD)
    if mod is not None:
        rail_obj.modifiers.remove(mod)
    for child in list(rail_obj.children):
        if child.get('hb_part_role') != types_face_frame.PART_ROLE_FRAME_PROFILE_CUTTER:
            continue
        mesh = child.data
        bpy.data.objects.remove(child, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _shape_rail_edges(rail_obj, w, h, outlines):
    """Mill the front of a rail along its (lower, upper) edges to the given
    rail_edge_outline, None leaving that edge square. One hidden cutter
    does both. Returns False, cutting nothing, when they don't fit."""
    if sum(max(u for u, _v in o) for o in outlines if o) >= h:
        return False
    pad = inch(0.05)
    verts, polys = [], []
    for outline, edge, into in ((outlines[0], 0.0, 1.0),
                                (outlines[1], h, -1.0)):
        if not outline:
            continue
        # Run past the edge, the face and both ends, so nothing the
        # cutter meets is flush with it.
        ring = ([(-pad, outline[0][1])] + outline
                + [(outline[-1][0], -pad), (-pad, -pad)])
        if into < 0.0:
            ring.reverse()
        n, at = len(ring), len(verts)
        for x in (-pad, w + pad):
            verts.extend((x, edge + into * u, v) for u, v in ring)
        polys.append([at + i for i in reversed(range(n))])
        polys.append([at + n + i for i in range(n)])
        for i in range(n):
            j = (i + 1) % n
            polys.append([at + i, at + j, at + n + j, at + n + i])
    mesh = bpy.data.meshes.new('Rail Edge Cutter')
    cutter = hb_utils.new_object('Rail Edge Cutter', mesh)
    cutter['hb_part_role'] = types_face_frame.PART_ROLE_FRAME_PROFILE_CUTTER
    cutter.parent = rail_obj
    # Written square to the appliance (across, up, in from the front) and
    # turned into the rail's own axes. The board is placed by its back.
    to_local = rail_obj.matrix_basis.to_3x3().inverted()
    mesh.from_pydata([to_local @ Vector((x, v - RAIL_THICKNESS, z))
                      for x, z, v in verts], [], polys)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(mesh)
    bm.free()
    for coll in rail_obj.users_collection:
        coll.objects.link(cutter)
        break
    cutter.display_type = 'WIRE'
    cutter.hide_render = True
    cutter.hide_viewport = True
    mod = rail_obj.modifiers.new(name=RAIL_EDGE_MOD, type='BOOLEAN')
    mod.operation = 'DIFFERENCE'
    mod.solver = 'EXACT'
    mod.material_mode = 'TRANSFER'
    mod.object = cutter
    return True


def _cut_rail_edges(rail_obj, props, w, h, grooved, opened):
    """Cut a joined rail's (lower, upper) edges: the groove where it meets a
    face, and the frame profile's shape beside it or at a real gap."""
    gw, gd = rail_groove(props)
    _clear_rail_edges(rail_obj)
    outlines = [rail_edge_outline(props, gw if groove else 0.0, gd)
                if groove or at_gap else None
                for groove, at_gap in zip(grooved, opened)]
    shaped = any(outlines) and _shape_rail_edges(rail_obj, w, h, outlines)
    _cut_rail_grooves(rail_obj, w, h, grooved[0] and not shaped,
                      grooved[1] and not shaped, (gw, gd))


def _cut_rail_grooves(rail_obj, w, h, below, above, groove):
    """Groove the front of a joined rail along each edge that meets a face."""
    part = hb_types.GeoNodeCutpart(rail_obj)
    for mod in list(rail_obj.modifiers):
        if mod.name.startswith('Groove '):
            rail_obj.modifiers.remove(mod)
    gw, gd = groove
    cuts = [(name, x0) for name, on, x0 in (('Groove Bottom', below, 0.0),
                                            ('Groove Top', above, h - gw))
            if on]
    if not cuts or gw <= 0.0 or gd <= 0.0 or gw * len(cuts) >= h:
        return
    for name, x0 in cuts:
        cpm = part.add_part_modifier('CPM_CUTOUT', name)
        cpm.set_input('X', x0)
        cpm.set_input('Y', 0.0)
        cpm.set_input('End X', x0 + gw)
        cpm.set_input('End Y', w)
        cpm.set_input('Route Depth', gd)
        cpm.set_input('Flip Z', True)
        cpm.mod.show_viewport = True
        cpm.mod.show_render = True


def _model_out_of_step(appliance_obj):
    """Whether the appliance's own model still has to catch up with the
    panels. Its doors, drawer fronts and handles are built only when it
    is NOT panelled, so a run that has just appeared (or gone) leaves
    the model a step behind -- the factory fronts standing behind the
    cabinet ones, or missing after the panels are taken off."""
    try:
        from ..common import appliance_geo
    except Exception:
        return False
    built_for = appliance_obj.get(appliance_geo.MODEL_PANEL_READY_FLAG)
    # No flag: built before the model recorded what it was built for, so
    # it cannot say it agrees. One rebuild settles it.
    if built_for is None:
        return True
    return bool(built_for) != bool(appliance_obj.get('Panel Ready'))


def _sync_model(appliance_obj):
    """Build the appliance's own model again so its front matches
    whether it is panelled. Panels are not model parts, so the run
    itself survives the rebuild untouched."""
    try:
        from ..common import appliance_geo
    except Exception:
        return
    try:
        appliance_geo.build_geometry(appliance_obj)
    except Exception as ex:      # a model problem must not break the run
        print('Home Builder: appliance model rebuild failed: %s' % ex)


def _appliance_type(props):
    owner = getattr(props, 'id_data', None)
    if owner is not None:
        return owner.get('APPLIANCE_TYPE')
    return getattr(props, 'appliance_type', None)


def door_hinge(props, section):
    """The edge a door face hinges on: 'LEFT', 'RIGHT' or 'BOTTOM'.
    A face set to Auto follows the appliance: a dishwasher door tilts
    down; a pair of doors hinges on the outside so the pulls meet in
    the middle; a lone door hinges on the right."""
    hinge = getattr(section, 'hinge', 'AUTO')
    if hinge != 'AUTO':
        return hinge
    if _appliance_type(props) == 'DISHWASHER':
        return 'BOTTOM'
    column = getattr(section, 'column', -1)
    ncol = len(props.columns)
    if column < 0 or ncol <= 1:
        return 'RIGHT'
    return 'RIGHT' if column == ncol - 1 else 'LEFT'


def pull_side(props, section):
    """Which edge a door's pull sits on -- the opening edge, away from
    its hinge: 'L' / 'R', or 'T' across the top of a tilt-down door.
    The drawn elevation and the built pull both ask this, so the
    picture and the model cannot disagree about which way a door
    opens."""
    if getattr(section, 'kind', '') != 'DOOR':
        return 'R'
    return {'LEFT': 'R', 'RIGHT': 'L', 'BOTTOM': 'T'}.get(
        door_hinge(props, section), 'L')


# An appliance's panels are cabinet fronts, so they wear the cabinetry's
# hardware: the same pull, from the same settings, placed by the same
# rules. Which set of rules depends on how the appliance stands -- a
# fridge is a tall run, a dishwasher a base one.
_PULL_CABINET_TYPE = {'REFRIGERATOR': 'TALL', 'DISHWASHER': 'BASE',
                      'UNDER_COUNTER': 'BASE'}


def _drop_pulls(front_obj):
    for child in list(front_obj.children):
        if child.get('IS_CABINET_PULL'):
            bpy.data.objects.remove(child, do_unlink=True)


def _build_pulls(appliance_obj, props, fronts, order, faces):
    """Put a pull on every door and drawer face. Fixed panels -- a
    grille, a filler -- get none, the way an inset panel does not.

    Placement is in the front part's own space, exactly as it is for a
    cabinet door: X runs up the face, Y across it (the face lying on
    the -Y side of the origin), Z out of its front. Measured: a pull at
    local Y lands at the face's low world edge plus -Y, so across-face
    distances are negative here as they are on a cabinet front -- the
    Mirror Y these parts are built with does not move this axis.
    """
    from . import pulls as pull_lib
    scene_props = getattr(bpy.context.scene, 'hb_face_frame', None)
    resolve = pull_lib.resolve_pull_for
    if _is_frameless(appliance_obj):
        scene_props, resolve = _frameless_pull_settings()
    for front in fronts:
        _drop_pulls(front)
    if scene_props is None:
        return
    cabinet_type = _PULL_CABINET_TYPE.get(appliance_obj.get('APPLIANCE_TYPE'),
                                          'TALL')
    h_offset = scene_props.pull_horizontal_offset
    for k, i in enumerate(order):
        if k >= len(fronts):
            break
        section = props.sections[i]
        if section.kind == 'PANEL':
            continue
        kind = 'drawer' if section.kind == 'DRAWER' else 'door'
        override = getattr(section, 'pull_override', '')
        if override == 'NONE':
            continue
        pull_obj = None
        if override:
            pull_obj = pull_lib.resolve_pull_override(
                section.pull_override_category, override, scene_props)
        if pull_obj is None:
            pull_obj = resolve(scene_props, kind, cabinet_type)
        if pull_obj is None:
            continue
        box = faces.get(i)
        if box is None:
            continue
        width, length = box[1] - box[0], box[3] - box[2]
        half = pull_lib.pull_length(pull_obj) / 2.0
        side = pull_side(props, section) if kind == 'door' else None
        if side == 'T':
            # A tilt-down door: centred across the top, a horizontal
            # bar, the way a cabinet's flip-down door takes its pull.
            x = length - scene_props.pull_vertical_location_base
            y = -width / 2.0
        elif kind == 'drawer':
            x = (length / 2.0 if scene_props.center_pulls_on_drawer_front
                 else length - scene_props.pull_vertical_location_base - half)
            y = -width / 2.0
        else:
            # The same zones a cabinet door follows, measured from the
            # appliance's own base -- which is the floor for the
            # appliances that take panels. A pinned location (Set Pull
            # Location) wins, with the cabinet door's own formulas.
            tall = scene_props.pull_vertical_location_tall
            base = scene_props.pull_vertical_location_base
            loc = getattr(section, 'pull_location', 'AUTO')
            if loc == 'TOP':
                x = length - base - half
            elif loc == 'MIDDLE':
                x = length / 2.0
            elif loc == 'BOTTOM':
                x = scene_props.pull_vertical_location_upper + half
            elif loc == 'TALL':
                x = min(tall + half, length - base - half)
            elif box[2] >= tall:
                x = scene_props.pull_vertical_location_upper + half
            elif length >= tall + 2.0 * half:
                x = tall + half
            else:
                x = length - scene_props.pull_vertical_location_base - half
            # 'L' is the pull on the face's left edge -- nearest the
            # part's origin -- and 'R' the far one.
            near_origin = side == 'L'
            y = -h_offset if near_origin else -(width - h_offset)
        instance = bpy.data.objects.new("Pull - %s" % fronts[k].name,
                                        pull_obj.data)
        bpy.context.scene.collection.objects.link(instance)
        instance.parent = fronts[k]
        instance.location = (x, y, section.face_thickness)
        instance.rotation_euler = (math.radians(-90.0), 0.0,
                                   math.radians(90.0)
                                   if kind == 'drawer' or side == 'T'
                                   else 0.0)
        instance['hb_part_role'] = 'PULL'
        instance['IS_CABINET_PULL'] = True


def _frameless_pull_settings():
    """The frameless pull picks, shaped like the face frame settings the
    pull placement reads, and the lookup for the pull object."""
    from types import SimpleNamespace
    fl = getattr(bpy.context.scene, 'hb_frameless', None)
    if fl is None:
        return None, None
    settings = SimpleNamespace(
        pull_horizontal_offset=fl.pull_dim_from_edge,
        pull_vertical_location_base=fl.pull_vertical_location_base,
        pull_vertical_location_tall=fl.pull_vertical_location_tall,
        pull_vertical_location_upper=fl.pull_vertical_location_upper,
        center_pulls_on_drawer_front=fl.center_pulls_on_drawer_front,
        pull_finish=getattr(fl, 'pull_finish', ''),
        door_pull=fl.current_door_pull_object,
        drawer_pull=fl.current_drawer_front_pull_object)

    def resolve(sp, kind, _cabinet_type):
        return sp.drawer_pull if kind == 'drawer' else sp.door_pull
    return settings, resolve


def section_open_frame(appliance_obj, section):
    """True when this face builds as an open frame: a door or panel face
    set to Open Frame on a face frame appliance (frameless fronts have
    no open-frame build)."""
    if getattr(section, 'face_center', 'PANEL') != 'OPEN':
        return False
    if section.kind == 'DRAWER':
        return False
    if isinstance(appliance_obj, bpy.types.Object) and _is_frameless(appliance_obj):
        return False
    return True


def _structure_key(props, backers):
    # Kinds are in it so a face changed between door and drawer is built
    # fresh with the other role and style, rather than keeping the old one;
    # centers so a face switched to or from Open Frame is restyled.
    return json.dumps({'config': props.config, 'n': len(props.sections),
                       'kinds': [s.kind for s in props.sections],
                       'centers': [getattr(s, 'face_center', 'PANEL')
                                   for s in props.sections],
                       'backers': sorted(int(i) for i in backers)})


# A style picked for one face, stored on its section (the part itself is
# rebuilt whenever the run's shape changes). One per pool, so a face
# switched between door and drawer keeps what it had in each.
SECTION_DOOR_STYLE_KEY = 'hb_front_door_style'
SECTION_DRAWER_STYLE_KEY = 'hb_front_drawer_style'


def front_role(section):
    """The part role a face is built with: drawer faces are drawer
    fronts, so they read the drawer front style; the rest are doors."""
    return (types_face_frame.PART_ROLE_DRAWER_FRONT
            if section.kind == 'DRAWER' else types_face_frame.PART_ROLE_DOOR)


def _apply_front_style_frameless(front_obj, appliance_obj):
    """A frameless appliance's face is dressed as a frameless front: the
    door style's profile over the cabinet style's fronts material, and
    tagged so a later door style edit restyles it with the cabinets."""
    cab, door = _frameless_styles(appliance_obj)
    is_drawer = (front_obj.get('hb_part_role')
                 == types_face_frame.PART_ROLE_DRAWER_FRONT)
    front_obj['IS_CABINET_FRONT'] = True
    front_obj['IS_DRAWER_FRONT' if is_drawer else 'IS_DOOR_FRONT'] = True
    if cab is not None:
        front_mat, _ = cab.get_front_material()
        _carcass_edge, front_edge = cab.get_edge_materials()
        _paint_frameless(front_obj, front_mat, front_edge)
        front_obj['CABINET_STYLE_NAME'] = cab.name
    if door is None:
        return
    from ... import hb_project
    fl = hb_project.get_main_scene().hb_frameless
    front_obj['DOOR_STYLE_INDEX'] = next(
        (k for k, s in enumerate(fl.door_styles)
         if s.as_pointer() == door.as_pointer()), 0)
    door.assign_style_to_front(front_obj)
    if cab is None:
        return
    # A standalone appliance has no cabinet for the style to read its
    # member materials from, so they are set here.
    from ..frameless import props_hb_frameless as fl_props
    from ... import hb_utils
    front_mat, _ = cab.get_front_material()
    for mod in front_obj.modifiers:
        if mod.type != 'NODES' or mod.node_group is None:
            continue
        items = mod.node_group.interface.items_tree
        for name, mat in (
                ('Stile Material', front_mat),
                ('Rail Material',
                 fl_props._sheet_materials().vertical_variant(front_mat)),
                ('Panel Material',
                 fl_props.front_panel_material(front_obj, front_mat))):
            if name in items:
                hb_utils.set_gn_input(mod, items[name].identifier, mat)


def repaint_frameless(appliance_obj):
    """Repaint a frameless appliance's built panels from its cabinet
    style, after the style's materials change. Nothing moves."""
    for child in appliance_obj.children:
        if child.get(TAG_FRONT):
            _apply_front_style_frameless(child, appliance_obj)
        elif child.get(TAG_BACKER) or child.get(TAG_RAIL):
            _finish_part(child)


def _apply_front_style(front_obj, section):
    """Style a face the way a cabinet styles its fronts: the face's own
    pick, else the panel's cabinet style's door or drawer front style
    (face_frame_style), then that cabinet style's finish."""
    if front_obj.parent is not None and _is_frameless(front_obj.parent):
        _apply_front_style_frameless(front_obj, front_obj.parent)
        return
    cs = face_frame_style(front_obj.parent)
    role = front_obj.get('hb_part_role')
    key = (SECTION_DRAWER_STYLE_KEY
           if role == types_face_frame.PART_ROLE_DRAWER_FRONT
           else SECTION_DOOR_STYLE_KEY)
    ds = types_face_frame.active_front_style_for_role(
        role, section.get(key), cabinet_style=cs)
    if ds is not None:
        ds.assign_style_to_front(front_obj)
    if cs is None:
        return
    front_obj['STYLE_NAME'] = cs.name
    # A cabinet's fronts take its finish in the cabinet's material walk;
    # a panel has no cabinet walking it, so the finish is set here.
    finish_mat, finish_mat_rotated = cs.get_finish_material()
    if finish_mat is None:
        return
    face_mat = finish_mat
    if (cs._door_style_grain(front_obj) == 'HORIZONTAL'
            and finish_mat_rotated is not None):
        face_mat = finish_mat_rotated
    cs._set_part_surfaces(front_obj, face_mat, finish_mat_rotated)
    cs._set_door_modifier_materials(front_obj, finish_mat, finish_mat_rotated)


def repaint(appliance_obj):
    """Restyle an appliance's built panels from the cabinet style they
    wear now (after a style is assigned to the appliance or its
    housing cabinet, or the style itself changes). Nothing moves, unless
    the rails take their sizes from the style."""
    if _is_frameless(appliance_obj):
        repaint_frameless(appliance_obj)
        return
    props = appliance_obj.appliance_panels
    if props.has_rails() and _settle_style_rails(appliance_obj, props):
        rebuild(appliance_obj)
    for child in list(appliance_obj.children):
        if child.get(TAG_FRONT):
            i = child.get('AP_SECTION_INDEX', -1)
            if 0 <= i < len(props.sections):
                _apply_front_style(child, props.sections[i])
        elif child.get(TAG_BACKER) or child.get(TAG_RAIL):
            _finish_part(child)


def panel_appliance_for(obj):
    """The appliance whose built panel run `obj` belongs to (a panel,
    backer, rail or pull, or the appliance itself), else None."""
    cur = obj
    while cur is not None:
        if cur.get('IS_APPLIANCE'):
            if cur.get('APPLIANCE_PANEL_STRUCTURE'):
                return cur
            return None
        cur = cur.parent
    return None


def front_sections(objs):
    """{(appliance name, section index): appliance} for the panel faces
    among ``objs`` -- the faces a per-front pull choice lands on, the
    way a cabinet front's lands on its opening."""
    out = {}
    for obj in objs:
        if obj is None or not obj.get(TAG_FRONT):
            continue
        appliance_obj = panel_appliance_for(obj)
        index = obj.get('AP_SECTION_INDEX', -1)
        if appliance_obj is None:
            continue
        if 0 <= index < len(appliance_obj.appliance_panels.sections):
            out[(appliance_obj.name, index)] = appliance_obj
    return out


def set_front_pull_location(objs, location):
    """Pin where the pull sits up the panel doors among ``objs`` (drawer
    faces keep theirs, as cabinet drawers do). Returns how many doors
    took it; each run is rebuilt once."""
    targets = front_sections(objs)
    runs = {}
    count = 0
    with suspended():
        for (_name, index), appliance_obj in targets.items():
            sec = appliance_obj.appliance_panels.sections[index]
            if sec.kind != 'DOOR':
                continue
            sec.pull_location = location
            runs[appliance_obj.name] = appliance_obj
            count += 1
    for appliance_obj in runs.values():
        rebuild(appliance_obj)
    return count


def set_front_pull(objs, override, category):
    """Give the panel faces among ``objs`` their own pull ('' follows
    the cabinetry, 'NONE' takes it off). Returns how many faces took
    it; each run is rebuilt once."""
    targets = front_sections(objs)
    runs = {}
    with suspended():
        for (_name, index), appliance_obj in targets.items():
            sec = appliance_obj.appliance_panels.sections[index]
            sec.pull_override_category = '' if override == 'NONE' else category
            sec.pull_override = override
            runs[appliance_obj.name] = appliance_obj
    for appliance_obj in runs.values():
        rebuild(appliance_obj)
    return len(targets)


def _label_height(label):
    """How high the label sits on its appliance, from its own location
    (its drivers ride on delta_location): a hidden label's matrix_world
    isn't kept up to date."""
    offset = label.location + label.delta_location
    return (label.matrix_parent_inverse @ offset).z


def _refresh_label(appliance_obj):
    """The appliance's label says whether it wears panels."""
    from ..common import appliance_geo
    appliance_geo.refresh_label_text(appliance_obj)


def show_label_clear_of_panels(appliance_obj):
    """The appliance's own label is hidden where it would print over the
    panels (on the face) and kept where it sits clear of them, below the
    unit, as a dishwasher's or range's does."""
    for child in appliance_obj.children:
        # Only its own label: a drawing's notes for the appliance hang
        # off it too, and those have to print.
        if not child.get('IS_APPLIANCE_TEXT'):
            continue
        hide = _label_height(child) >= 0.0
        if child.hide_viewport != hide:
            child.hide_viewport = hide
        if child.hide_render != hide:
            child.hide_render = hide


def rebuild(appliance_obj):
    """Build / resize the appliance's fronts, backers and rails from the
    property groups. In place when the structure is unchanged; teardown +
    rebuild otherwise. Stamps the cage for downstream consumers."""
    props = appliance_obj.appliance_panels
    if not props.sections:
        return
    _settle_size_from(appliance_obj, props)
    # A standalone appliance keeps the style its panels were first built
    # in, so picking another active style later doesn't restyle it.
    if (not _is_frameless(appliance_obj) and not _is_housed(appliance_obj)
            and not appliance_obj.get('STYLE_NAME')):
        cs = face_frame_style(appliance_obj)
        if cs is not None:
            appliance_obj['STYLE_NAME'] = cs.name
    _settle_style_rails(appliance_obj, props)
    dim_x, dim_y, dim_z = _cage_dims(appliance_obj)
    run_x0, run_x1, run_z0, run_z1 = _flush_run(appliance_obj, dim_x, dim_z)
    faces, backers, rails = solve(props, run_x1 - run_x0, run_z1 - run_z0)
    if (run_x0, run_z0) != (0.0, 0.0):
        faces = {i: (a + run_x0, b + run_x0, c + run_z0, d + run_z0)
                 for i, (a, b, c, d) in faces.items()}
        backers = {i: (a + run_x0, b + run_x0, c + run_z0, d + run_z0, t)
                   for i, (a, b, c, d, t) in backers.items()}
        rails = [(a + run_x0, b + run_x0, c + run_z0, d + run_z0)
                 for (a, b, c, d) in rails]
    order = sorted(faces)                       # section index order
    plane = _front_plane(appliance_obj, dim_y)
    # Face frame: the run moves as a whole so the panel faces land on the
    # door-face plane (rails keep their place relative to the panels).
    door_face = ff_door_face(appliance_obj, dim_y)
    if door_face is not None:
        plane = door_face + FACE_THICKNESS
    key = _structure_key(props, backers)
    fronts = _parts(appliance_obj, TAG_FRONT, 'AP_PANEL_INDEX')
    in_place = (appliance_obj.get('APPLIANCE_PANEL_STRUCTURE') == key
                and len(fronts) == len(order))
    if not in_place:
        # A face's own frame (Set Door Frame / Modify Door) is kept on the
        # face itself, which a restructure replaces: carry it to the new
        # face of the same section.
        frames = {}
        for child in appliance_obj.children:
            if child.get(TAG_FRONT):
                frames[child.get('AP_SECTION_INDEX', -1)] = {
                    k: child[k] for k in child.keys()
                    if k.startswith('HB_FRAME_')}
        for child in list(appliance_obj.children):
            if child.get(TAG_FRONT) or child.get(TAG_BACKER):
                for sub in list(child.children):
                    bpy.data.objects.remove(sub, do_unlink=True)
                bpy.data.objects.remove(child, do_unlink=True)
        fronts = []
        for k, i in enumerate(order):
            obj = _new_part(appliance_obj, 'Appliance Panel', TAG_FRONT,
                            'AP_PANEL_INDEX', k, FACE_THICKNESS)
            obj['AP_SECTION_INDEX'] = i
            obj['hb_part_role'] = front_role(props.sections[i])
            for k, v in frames.get(i, {}).items():
                obj[k] = v
            fronts.append(obj)
        for i, (bx0, bx1, bz0, bz1, t) in backers.items():
            b = _new_part(appliance_obj, 'Appliance Panel Backer', TAG_BACKER,
                          'AP_SECTION_INDEX', i, t)
            b['APPLIANCE_PANEL_BACKER_TYPE'] = (
                props.panel_type if props.sections[i].backer == 'DEFAULT'
                else props.sections[i].backer)

    # Position everything (in place or fresh).
    face_y = {}
    backer_objs = {b.get('AP_SECTION_INDEX'): b for b in _parts(appliance_obj, TAG_BACKER, 'AP_SECTION_INDEX')}
    for k, i in enumerate(order):
        sec = props.sections[i]
        x0, x1, z0, z1 = faces[i]
        b = backers.get(i)
        if door_face is not None:
            # The face on the door plane, the backer behind it.
            y = door_face + sec.face_thickness
            back_plane = y + (b[4] if b else 0.0)
        else:
            y = plane - (b[4] if b else 0.0)
            back_plane = plane
        face_y[i] = y
        obj = fronts[k]
        obj['AP_SECTION_INDEX'] = i
        obj['AP_SECTION_LABEL'] = sec.label
        obj['AP_SECTION_KIND'] = sec.kind
        from . import props_hb_face_frame as _ffp
        obj[_ffp.FRONT_OPEN_FRAME_STAMP] = section_open_frame(appliance_obj, sec)
        _place(obj, x0, x1, z0, z1, y, sec.face_thickness)
        if 'HB_DOOR_FRAME' in obj and not _is_frameless(appliance_obj):
            from .operators import ops_part_commands
            ops_part_commands._reapply_front_style(obj)
        if b:
            bobj = backer_objs.get(i)
            if bobj is not None:
                bx0, bx1, bz0, bz1, t = b
                _place(bobj, bx0, bx1, bz0, bz1, back_plane, t)
                _finish_part(bobj)
                if bobj.get('APPLIANCE_PANEL_BACKER_TYPE') == 'C':
                    _rout_flange(bobj, bx1 - bx0, bz1 - bz0, t,
                                 getattr(props, 'flange_inset', None),
                                 getattr(props, 'flange_depth', None))

    _build_pulls(appliance_obj, props, fronts, order, faces)

    # Rails: reuse by index, drop extras.
    rail_objs = _parts(appliance_obj, TAG_RAIL, 'AP_RAIL_INDEX')
    for extra in rail_objs[len(rails):]:
        _clear_rail_edges(extra)
        bpy.data.objects.remove(extra, do_unlink=True)
    rail_objs = rail_objs[:len(rails)]
    joints = rail_joints(props, faces, rails)
    for k, (x0, x1, z0, z1) in enumerate(rails):
        if k < len(rail_objs):
            r = rail_objs[k]
        else:
            r = _new_part(appliance_obj, 'Appliance Panel Rail', TAG_RAIL,
                          'AP_RAIL_INDEX', k, RAIL_THICKNESS)
            r['hb_part_role'] = types_face_frame.PART_ROLE_TOP_RAIL
        # A joined rail is flush with the face it is part of, which sits
        # forward of the run's plane when it has a backer.
        below, above = joints[k]
        face = below if below is not None else above
        _place(r, x0, x1, z0, z1, face_y.get(face, plane))
        place = rail_place(faces, rails[k])
        lower, upper = rail_grooves(props, place)
        _cut_rail_edges(r, props, x1 - x0, z1 - z0,
                        (lower and below is not None,
                         upper and above is not None),
                        rail_open_edges(props, place))
        _finish_part(r)

    # The loose rail lines up with the topmost face.
    highest = max(faces, key=lambda i: faces[i][3], default=None)
    _build_loose_rail(appliance_obj,
                      loose_rail_box(appliance_obj, props, dim_x, run_z1),
                      face_y.get(highest, plane))

    if not in_place:
        # Door style needs the real dims live before it is applied (mid-rail
        # on tall doors keys off height).
        bpy.context.view_layer.update()
        for obj in fronts:
            _apply_front_style(obj, props.sections[obj['AP_SECTION_INDEX']])
    show_label_clear_of_panels(appliance_obj)

    _stamp(appliance_obj, props, key, faces, backers, rails)
    _refresh_label(appliance_obj)
    # Panels can be built from the panel tab, the command or the prompts
    # dialog; only the dialog used to rebuild the model afterwards, so
    # the appliance kept its own doors and handles behind the panels.
    # Checked against what the model was built for rather than against a
    # transition, so an appliance panelled before this existed sorts
    # itself out the first time its run is built.
    if _model_out_of_step(appliance_obj):
        _sync_model(appliance_obj)


def remove(appliance_obj):
    """Tear the built panels off an appliance and clear the stamp that
    tells downstream consumers it is panelled.

    The section model on the appliance is deliberately left alone, so
    turning panels back on comes back to the same layout rather than a
    fresh preset. Returns the number of parts removed.
    """
    removed = 0
    meshes = []
    for child in list(appliance_obj.children):
        if not (child.get(TAG_FRONT) or child.get(TAG_BACKER)
                or child.get(TAG_RAIL) or child.get(TAG_LOOSE_RAIL)):
            continue
        for sub in list(child.children):
            meshes.append(sub.data)
            bpy.data.objects.remove(sub, do_unlink=True)
            removed += 1
        meshes.append(child.data)
        bpy.data.objects.remove(child, do_unlink=True)
        removed += 1
    for mesh in meshes:
        if isinstance(mesh, bpy.types.Mesh) and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    for key in ('APPLIANCE_PANEL_STRUCTURE', 'APPLIANCE_PANEL_CONFIG',
                'APPLIANCE_PANEL_TYPE', 'APPLIANCE_PANEL_LAYOUT',
                'APPLIANCE_PANEL_RAILS', 'APPLIANCE_PANEL_RAIL_WIDTH',
                'APPLIANCE_PANEL_RAIL_COUNT'):
        if key in appliance_obj:
            del appliance_obj[key]
    if 'Panel Ready' in appliance_obj:
        appliance_obj['Panel Ready'] = False
    _refresh_label(appliance_obj)
    # The appliance wears its own front again, so the model has to build
    # the doors and handles it left out while it was panelled.
    if _model_out_of_step(appliance_obj):
        _sync_model(appliance_obj)
    return removed


def _stamp(appliance_obj, props, key, faces, backers, rails):
    appliance_obj['APPLIANCE_PANEL_STRUCTURE'] = key
    appliance_obj['APPLIANCE_PANEL_CONFIG'] = props.config
    appliance_obj['APPLIANCE_PANEL_TYPE'] = props.panel_type
    # Legacy stamp kept for readers of the flat layout (sizes bottom-to-top
    # in section order, plus the options).
    appliance_obj['APPLIANCE_PANEL_LAYOUT'] = json.dumps({
        'sections': [{'label': s.label, 'kind': s.kind, 'column': s.column,
                      'height': s.height, 'height_hold': s.height_hold,
                      'z_bottom': s.z_bottom, 'z_hold': s.z_hold,
                      'backer': s.backer,
                      'backer_width': s.backer_width, 'backer_width_hold': s.backer_width_hold,
                      'backer_height': s.backer_height, 'backer_height_hold': s.backer_height_hold,
                      'rail_above_width': s.rail_above_width}
                     for s in props.sections],
        'columns': [{'width': c.width, 'width_hold': c.width_hold} for c in props.columns],
        'toe_kick': props.toe_kick, 'end_reveal': props.end_reveal,
        'section_gap': props.section_gap, 'backer_reveal': props.backer_reveal,
        'rail_width': props.rail_width, 'rail_top': props.rail_top,
        'rail_bottom': props.rail_bottom, 'rail_between': props.rail_between,
        'rail_top_width': props.rail_top_width,
        'rail_bottom_width': props.rail_bottom_width,
        'rail_sizes_from': props.rail_sizes_from,
        'rail_joint': props.rail_joint, 'rail_entered': props.rail_entered,
        'rail_profile': props.rail_profile,
        'rail_between_joint': props.rail_between_joint,
        'rail_top_groove': props.rail_top_groove,
        'rail_bottom_groove': props.rail_bottom_groove,
        'rail_between_groove': props.rail_between_groove,
        'rail_groove_width': props.rail_groove_width,
        'rail_groove_depth': props.rail_groove_depth,
        'loose_rail': loose_rail_height(props),
        'width_mode': props.width_mode, 'panel_width': props.panel_width,
        'size_from': props.size_from,
        'faces': {str(i): list(r) for i, r in faces.items()},
        'backers': {str(i): list(r) for i, r in backers.items()}})
    if props.has_rails() and rails:
        appliance_obj['APPLIANCE_PANEL_RAILS'] = ','.join(
            k for k, on in (('TOP', props.rail_top), ('BOTTOM', props.rail_bottom),
                            ('BETWEEN', props.rail_between)) if on)
        appliance_obj['APPLIANCE_PANEL_RAIL_WIDTH'] = props.rail_width
        appliance_obj['APPLIANCE_PANEL_RAIL_COUNT'] = len(rails)
    else:
        for k in ('APPLIANCE_PANEL_RAILS', 'APPLIANCE_PANEL_RAIL_WIDTH',
                  'APPLIANCE_PANEL_RAIL_COUNT'):
            if k in appliance_obj:
                del appliance_obj[k]
    if 'Panel Ready' in appliance_obj:
        appliance_obj['Panel Ready'] = True


# ----------------------------------------------------------------------
# Manufacturer spec -> sections
# ----------------------------------------------------------------------
def apply_spec(appliance_obj, spec):
    """Fill the section model from a resolved manufacturer spec (see the
    appliance spec registry). The spec's per-opening face and backer sizes
    become HELD section values; anything the guide leaves open stays auto.
    Each spec panel carries ``position``: TOP / BOTTOM (full-width banners),
    LEFT / RIGHT (columns of a side-by-side), BOTH (one panel per column),
    or MAIN (the single column). Returns a list of notes."""
    props = appliance_obj.appliance_panels
    notes = []
    cfg = spec.get('operator_config') or 'SINGLE'
    seed_preset(appliance_obj, cfg, keep_options=True)
    with suspended():
        ptype = spec.get('operator_panel_type')
        if ptype in ('A', 'B', 'C'):
            props.panel_type = ptype
        props.manufacturer = spec.get('manufacturer') or ''
        props.model = spec.get('model') or ''
        props.spec_url = spec.get('source_url') or ''
        w = spec.get('weight_max_lb')
        props.weight_max_lb = float(w) if isinstance(w, (int, float)) else 0.0
        it = (spec.get('install_type') or '').lower()
        props.install_type = 'FLUSH_INSET' if 'inset' in it and 'overlay' not in it else 'OVERLAY'
        if can_line_up(appliance_obj):
            # The guide's sizes are the appliance's own, spaced by the
            # guide, so the gaps a door run filled in give way to it.
            if _lined_up(appliance_obj):
                for key, gap in (('reveal_left', 0.0), ('reveal_right', 0.0),
                                 ('reveal_top', 0.0),
                                 ('column_gap', DOOR_PAIR_GAP)):
                    if abs(getattr(props, key) - gap) < 1e-6:
                        setattr(props, key, -1.0)
            props.size_from = 'APPLIANCE'
        dim_x = spec.get('appliance_dim_x_m')
        if dim_x:
            try:
                hb_types.GeoNodeCage(appliance_obj).set_input('Dim X', dim_x)
            except Exception:
                pass

        ncol = len(props.columns)
        col_secs = [s for s in props.sections if s.column >= 0]
        by_col = {ci: [s for s in col_secs if s.column == ci] for ci in range(ncol)}

        def _fill(sec, panel, held_width_col=None):
            fw, fh = panel.get('face_w_m'), panel.get('face_h_m')
            bw, bh = panel.get('backer_w_m'), panel.get('backer_h_m')
            if fh:
                sec.height, sec.height_hold = fh, True
            if fw and held_width_col is not None and held_width_col < ncol:
                props.columns[held_width_col].width = fw
                props.columns[held_width_col].width_hold = True
            if bw and bh:
                sec.backer_width, sec.backer_width_hold = bw, True
                sec.backer_height, sec.backer_height_hold = bh, True
                if sec.backer == 'DEFAULT' and props.panel_type == 'A':
                    sec.backer = 'B'
            sec.spec_note = ' / '.join(x for x in (
                panel.get('opening'), panel.get('routing')) if x)

        for panel in spec.get('panels') or []:
            pos = (panel.get('position') or 'MAIN').upper()
            opening = panel.get('opening') or 'Panel'
            if pos == 'TOP':
                sec = props.sections.add()
                sec.label, sec.kind, sec.column = opening, 'PANEL', -1
                _fill(sec, panel)
            elif pos == 'BOTTOM' and ncol == 1:
                # Single column: the bottom section of the column.
                secs = by_col.get(0) or []
                if secs:
                    _fill(secs[0], panel, held_width_col=0)
                    secs[0].label = opening
            elif pos == 'BOTTOM':
                # The preset's bottom banner if it has one (a spanning
                # section listed before any column section), else a fresh
                # one moved to the front of the list.
                first_col = next((k for k, s in enumerate(props.sections)
                                  if s.column >= 0), len(props.sections))
                banner = next((s for k, s in enumerate(props.sections)
                               if s.column < 0 and k < first_col), None)
                if banner is None:
                    banner = props.sections.add()
                    banner.label, banner.kind, banner.column = opening, 'DRAWER', -1
                    props.sections.move(len(props.sections) - 1, 0)
                    banner = props.sections[0]
                _fill(banner, panel)
            elif pos == 'BOTH':
                for ci in range(ncol):
                    secs = by_col.get(ci) or []
                    if secs:
                        _fill(secs[0], panel, held_width_col=ci)
            elif pos in ('LEFT', 'RIGHT'):
                ci = 0 if pos == 'LEFT' else min(1, ncol - 1)
                secs = by_col.get(ci) or []
                if secs:
                    _fill(secs[0], panel, held_width_col=ci)
                    secs[0].label = opening
            else:   # MAIN
                secs = by_col.get(0) or []
                target = None
                for s in secs:
                    if s.kind == ('DRAWER' if 'drawer' in opening.lower() else 'DOOR'):
                        target = s
                        break
                if target is None and secs:
                    target = secs[0]
                if target is not None:
                    _fill(target, panel, held_width_col=0)
        # A guide that gives face sizes also fixes the spacing: the faces
        # span the appliance width with the guide's own gap between them
        # (Sub-Zero: 1/4"), so the horizontal margins fall out of the
        # numbers; vertically the stack hangs from the TOP of the appliance
        # (the grille hides the upper frame) and the leftover is the bottom
        # clearance. Only when every column width / section height is held.
        try:
            dim_x, _dy, dim_z = _cage_dims(appliance_obj)
        except Exception:
            dim_x = dim_z = 0.0
        if dim_x and props.columns and all(c.width_hold for c in props.columns):
            gap = SPEC_PANEL_GAP
            widths = sum(c.width for c in props.columns)
            margin = (dim_x - widths - gap * (len(props.columns) - 1)) / 2.0
            if margin >= -1e-6:
                props.section_gap = gap
                props.end_reveal = max(0.0, margin)
        if dim_z and props.sections and all(s.height_hold for s in props.sections):
            secs = list(props.sections)
            ncol_ = len(props.columns)
            col_idx = [i for i, s_ in enumerate(secs) if 0 <= s_.column < ncol_]
            fc = col_idx[0] if col_idx else len(secs)
            lc = col_idx[-1] if col_idx else -1
            bottom_h = [secs[i].height for i, s_ in enumerate(secs) if s_.column < 0 and i < fc]
            top_h = [secs[i].height for i, s_ in enumerate(secs) if s_.column < 0 and i > lc]
            col_h = 0.0
            for ci in range(ncol_):
                hs = [secs[i].height for i in col_idx if secs[i].column == ci]
                if hs:
                    col_h = max(col_h, sum(hs) + props.section_gap * (len(hs) - 1))
            stack = sum(bottom_h) + sum(top_h) + col_h
            stack += props.section_gap * ((1 if bottom_h else 0) + (1 if top_h else 0)
                                          + max(0, len(bottom_h) - 1) + max(0, len(top_h) - 1))
            leftover = dim_z - stack - 2.0 * props.end_reveal
            if leftover > 0.0:
                props.toe_kick = leftover
                notes.append("Panels hung from the top; %.2f\" left at the "
                             "bottom (verify against the guide)."
                             % (leftover / _I(1.0)))
        for f in spec.get('flags') or []:
            notes.append(f)
    return notes


# ----------------------------------------------------------------------
# Registration
# ----------------------------------------------------------------------
classes = (Appliance_Panel_Column, Appliance_Panel_Section, Appliance_Panel_Props)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.appliance_panels = PointerProperty(type=Appliance_Panel_Props)


def unregister():
    if hasattr(bpy.types.Object, 'appliance_panels'):
        del bpy.types.Object.appliance_panels
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
