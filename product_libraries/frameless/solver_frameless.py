"""Python solver for frameless cabinets and products.

A cabinet's parts used to hold their position, size and visibility in
Blender drivers reading the cage's dimensions and prompts. Drivers evaluate
in an order the cabinet cannot control, need a forced re-evaluation pass to
settle after a prompt edit, and only come back from a saved file once every
target they reference has -- so a saved cabinet could reopen with parts
collapsed onto the origin or missing. The solver reads the same inputs and
writes the same values as plain object data that a file round-trips
unchanged.

``recalculate_cabinet`` solves the carcass: sides, bottom, back, toe kick,
top and stretchers, the bay cage and the toe kick extras. Everything below
the bay is still driven from the bay's dimensions, which the solver writes,
so the two mechanisms meet at the bay.

Shared helpers here are also used by the product solvers in
``types_products``.
"""

import bpy
import copy
import math
import re
import traceback
from mathutils import Euler, Matrix, Vector
from ... import hb_utils
from ...hb_types import GeoNodeCage, GeoNodeCutpart, CabinetPartModifier
from ...units import inch


# Role tag written on every solved part. The solver finds its parts by role
# each pass, which survives a rename or a duplicate where matching on the
# object name does not.
PART_ROLE_KEY = 'hb_part_role'
# Set on a part made from its own board and banding, whatever the cabinet
# is made from (the front on a bought roll-out box): the style passes leave
# its materials alone.
OWN_BOARD_KEY = 'hb_own_board'

# Which carcass a cabinet cage was built as: BASE, TALL, UPPER or
# LAP_DRAWER. Cages from before the tag are typed from CABINET_TYPE.
CARCASS_KEY = 'CARCASS'

# Corner notch modifier on a notched side.
NOTCH_MOD_NAME = 'Notch'

# Cabinets built before the role tag are matched on the names their parts
# were created with, so an older job upgrades in place on first solve. A
# legacy part has to carry the tag its kind was created with and a driver
# -- an untouched part of some other kind that happens to share a name is
# left alone.
CARCASS_LEGACY_NAMES = {
    'Left Side': ('LEFT_SIDE', 'CABINET_PART'),
    'Right Side': ('RIGHT_SIDE', 'CABINET_PART'),
    'Bottom': ('BOTTOM', 'CABINET_PART'),
    'Back': ('BACK', 'CABINET_PART'),
    'Toe Kick': ('TOE_KICK', 'CABINET_PART'),
    'Top': ('TOP', 'CABINET_PART'),
    'Front Stretcher': ('FRONT_STRETCHER', 'CABINET_PART'),
    'Back Stretcher': ('BACK_STRETCHER', 'CABINET_PART'),
    'Sink Apron': ('SINK_APRON', 'CABINET_PART'),
    'Sink Sub Front': ('SINK_APRON', 'CABINET_PART'),
    'Bay': ('BAY', 'IS_FRAMELESS_BAY_CAGE'),
    'Ladder Base': ('LADDER_BASE', 'IS_FRAMELESS_LADDER_CAGE'),
    'Leg Leveler FL': ('LEG_LEVELER_FL', 'IS_LEG_LEVELER'),
    'Leg Leveler FR': ('LEG_LEVELER_FR', 'IS_LEG_LEVELER'),
    'Leg Leveler BL': ('LEG_LEVELER_BL', 'IS_LEG_LEVELER'),
    'Leg Leveler BR': ('LEG_LEVELER_BR', 'IS_LEG_LEVELER'),
    # Corner cabinets
    'Left Back': ('LEFT_BACK', 'CABINET_PART'),
    'Right Back': ('RIGHT_BACK', 'CABINET_PART'),
    'Left Toe Kick': ('LEFT_TOE_KICK', 'CABINET_PART'),
    'Right Toe Kick': ('RIGHT_TOE_KICK', 'CABINET_PART'),
    'Left Door': ('LEFT_DOOR', 'IS_DOOR_FRONT'),
    'Right Door': ('RIGHT_DOOR', 'IS_DOOR_FRONT'),
    'Corner Overlay Calc': ('CORNER_OVERLAY', None),
}

# Corner shape modifier on a corner cabinet's top and bottom (one of these).
CORNER_SHAPE_MODS = ('Chamfer', 'Corner Notch')

# Applied end panels hang off the cabinet cage by side.
APPLIED_END_TAGS = (
    ('IS_APPLIED_END_LEFT', 'APPLIED_END_LEFT'),
    ('IS_APPLIED_END_RIGHT', 'APPLIED_END_RIGHT'),
    ('IS_APPLIED_END_BACK', 'APPLIED_END_BACK'),
)
# A slab end runs past the carcass front to sit flush with the fronts:
# the door gap plus the front thickness.
APPLIED_END_EXTENSION = inch(0.875)
# An applied end or back either runs to the floor or stops at the toe
# kick, leaving the toe space open.
PANEL_TO_FLOOR_KEY = 'Panel To Floor'
# A slab end's own sizes, when it carries them: how far it runs past the
# carcass front (APPLIED_END_EXTENSION when unset) and past the back, and
# its height (0 or unset: the cabinet's).
END_FRONT_EXTENSION_KEY = 'End Front Extension'
END_BACK_EXTENSION_KEY = 'End Back Extension'
END_HEIGHT_KEY = 'End Height'
# An applied back stands behind the cabinet's own back and stops this
# far short of each side, the way the fronts do, so a run of backs
# reads as a run of fronts.
APPLIED_BACK_REVEAL = inch(0.0625)

# Base Top Construction prompt: index into ["Full Top", "Stretchers", "Sink"].
TOP_FULL, TOP_STRETCHERS, TOP_SINK = 0, 1, 2


def back_tongue_length():
    """How far the back runs into the grooves in the sides, bottom and
    top: the tongue on each captured edge of the back. Zero builds the
    butt back, set between the sides on top of the bottom with a base's
    top in front of it."""
    props = getattr(bpy.context.scene, 'hb_frameless', None)
    return max(float(getattr(props, 'back_tongue_length', 0.0)), 0.0)


def back_inset():
    """How far a captured back stands in from the back edge of the sides,
    bottom and top. The grooves follow the back."""
    props = getattr(bpy.context.scene, 'hb_frameless', None)
    return max(float(getattr(props, 'back_inset', 0.0)), 0.0)


def corner_back_inset():
    """How far a corner cabinet's captured backs stand in from the back
    of the case. Corners carry their own setting because shops commonly
    set corner backs deeper than straight cabinets."""
    props = getattr(bpy.context.scene, 'hb_frameless', None)
    return max(float(getattr(props, 'corner_back_inset', 0.0)), 0.0)


# ---------------------------------------------------------------------------
# Shared part writers
# ---------------------------------------------------------------------------

def clear_drivers(obj):
    """Drop every driver on ``obj``.

    A part built before the solver carries a driver on its location, each
    geometry-node size input and its visibility. The solver writes those
    same values directly, and a leftover driver would overwrite the written
    value on the next depsgraph evaluation -- so the old drivers have to go
    before the first solve. Parts built by the solver have no animation
    data at all, which makes this a no-op.
    """
    anim = obj.animation_data
    if anim is None:
        return
    for fcurve in list(anim.drivers):
        try:
            anim.drivers.remove(fcurve)
        except (RuntimeError, ReferenceError):
            pass
    if anim.action is None and not anim.nla_tracks:
        obj.animation_data_clear()


def has_drivers(obj):
    anim = obj.animation_data
    return anim is not None and len(anim.drivers) > 0


def set_part(part_obj, location, length=None, width=None, thickness=None,
             visible=True):
    """Write one part's position, size and visibility.

    Sizes are clamped at zero: a board whose neighbours eat more than the
    span it sits in has nothing left, and a negative length would build
    the part inside out rather than not at all.
    """
    part = GeoNodeCutpart(part_obj)
    part_obj.location = location
    if length is not None:
        part.set_input('Length', max(length, 0.0))
    if width is not None:
        part.set_input('Width', max(width, 0.0))
    if thickness is not None:
        part.set_input('Thickness', max(thickness, 0.0))
    part_obj.hide_viewport = not visible
    part_obj.hide_render = not visible


def set_cage(cage_obj, location, dim_x=None, dim_y=None, dim_z=None):
    """Write a cage's position and dimensions."""
    cage = GeoNodeCage(cage_obj)
    cage_obj.location = location
    if dim_x is not None:
        cage.set_input('Dim X', max(dim_x, 0.0))
    if dim_y is not None:
        cage.set_input('Dim Y', max(dim_y, 0.0))
    if dim_z is not None:
        cage.set_input('Dim Z', max(dim_z, 0.0))


def set_modifier(part_obj, mod_name, inputs=(), visible=None):
    """Write a part modifier's node inputs and visibility. No-op when the
    part has no such modifier (an older build, or an applied part)."""
    mod = part_obj.modifiers.get(mod_name)
    if mod is None or mod.type != 'NODES' or mod.node_group is None:
        return
    cpm = CabinetPartModifier(part_obj)
    cpm.mod = mod
    for name, value in inputs:
        try:
            cpm.set_input(name, value)
        except (KeyError, AttributeError, ValueError):
            pass
    if visible is not None:
        mod.show_viewport = visible
        mod.show_render = visible


def clear_modifier_drivers(obj, mod_name):
    """Drop the drivers on one modifier's inputs, leaving the rest."""
    anim = obj.animation_data
    if anim is None:
        return
    prefix = 'modifiers["%s"]' % mod_name
    for fcurve in list(anim.drivers):
        if fcurve.data_path.startswith(prefix):
            try:
                anim.drivers.remove(fcurve)
            except (RuntimeError, ReferenceError):
                pass
    if not anim.drivers and anim.action is None and not anim.nla_tracks:
        obj.animation_data_clear()


def set_array(part_obj, mod_name, count, offset_z):
    """Lay a part out ``count`` times along its own Z."""
    array_mod = part_obj.modifiers.get(mod_name)
    if array_mod is None or array_mod.type != 'ARRAY':
        return
    array_mod.use_relative_offset = False
    array_mod.use_constant_offset = True
    array_mod.constant_offset_displace = (0.0, 0.0, offset_z)
    array_mod.count = max(count, 1)


def prompt(obj, name, default):
    value = obj.get(name, default)
    return default if value is None else value


# ---------------------------------------------------------------------------
# Cabinet lookup
# ---------------------------------------------------------------------------

def cabinet_root(obj):
    """The frameless cabinet cage at or above ``obj``, or None."""
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            return obj
        obj = obj.parent
    return None


def carcass_kind(root):
    kind = root.get(CARCASS_KEY)
    if kind:
        return kind
    cabinet_type = root.get('CABINET_TYPE')
    if 'CORNER_TYPE' in root:
        return 'CORNER_UPPER' if cabinet_type == 'UPPER' else 'CORNER_BASE'
    if cabinet_type == 'UPPER':
        return 'UPPER'
    if cabinet_type == 'TALL':
        return 'TALL'
    if cabinet_type == 'BASE':
        # A lap drawer is a base cabinet without a toe kick.
        return 'BASE' if 'Toe Kick Height' in root else 'LAP_DRAWER'
    return None


def is_solved_cabinet(obj):
    """True for a cabinet cage whose carcass the solver owns."""
    return (obj is not None
            and bool(obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and carcass_kind(obj) in _SOLVERS)


# Carcass parts right-click to their finish condition.
CARCASS_MENU_ROLES = ('LEFT_SIDE', 'RIGHT_SIDE', 'BACK', 'TOP', 'BOTTOM')
CARCASS_PART_MENU = 'HOME_BUILDER_MT_carcass_part_commands'


def carcass_parts(root):
    """``{role: object}`` for the carcass parts of one cabinet."""
    parts = {}
    for child in root.children:
        role = child.get(PART_ROLE_KEY)
        if role is None:
            entry = CARCASS_LEGACY_NAMES.get(child.name.split('.')[0])
            if (entry is not None and has_drivers(child)
                    and (entry[1] is None or child.get(entry[1]))):
                role = entry[0]
        if role is None:
            for tag, end_role in APPLIED_END_TAGS:
                if child.get(tag):
                    role = end_role
                    break
        if role is not None and role not in parts:
            parts[role] = child
    return parts


# How far the box stands in from the cabinet's left face, as last solved
# (the thickness of an applied left end).
CARCASS_SHIFT_KEY = 'hb_carcass_shift'

# An applied end never squeezes the box narrower than this.
APPLIED_END_MIN_BOX = inch(3.0)


def applied_end_insets(root, parts, kind, dim_x, dim_y):
    """(left, right) width the applied end panels take out of the box.

    An applied end is part of the cabinet's width: the box is made
    narrower by the panel's thickness and the panel stands inside the
    width the cabinet was given. Cabinets with an angled front or back
    keep their panels outside.

    A corner's right end shortens its width the same way; its left end,
    at the far end of the left wing, shortens its depth.
    """
    corner = kind in CORNER_KINDS
    if not corner and kind not in STRAIGHT_KINDS:
        return 0.0, 0.0
    if not corner and int(prompt(root, ANGLED_BACK_KEY, 0) or 0):
        return 0.0, 0.0
    mt = float(prompt(root, 'Material Thickness', inch(0.75)))
    depths = None if corner else angled_front_depths(root, dim_y, mt)
    if depths is not None and any(abs(d - dim_y) > 1e-6 for d in depths):
        return 0.0, 0.0
    insets = []
    for role in ('APPLIED_END_LEFT', 'APPLIED_END_RIGHT'):
        part = parts.get(role)
        t = 0.0
        if part is not None and not part.hide_viewport:
            try:
                t = max(float(GeoNodeCutpart(part).get_input('Thickness')),
                        0.0)
            except Exception:
                t = 0.0
        insets.append(t)
    if corner:
        # Each wing keeps its face past the other wing's depth.
        wings = (dim_y - float(prompt(root, 'Right Depth', dim_y)),
                 dim_x - float(prompt(root, 'Left Depth', dim_y)))
        return tuple(t if w - t >= APPLIED_END_MIN_BOX else 0.0
                     for t, w in zip(insets, wings))
    if dim_x - insets[0] - insets[1] < APPLIED_END_MIN_BOX:
        return 0.0, 0.0
    return insets[0], insets[1]


def box_dims(root, kind, dims, insets):
    """The cabinet's size less the applied ends standing inside it."""
    left_in, right_in = insets
    if kind in CORNER_KINDS:
        return dims[0] - right_in, dims[1] - left_in, dims[2]
    return dims[0] - left_in - right_in, dims[1], dims[2]


def default_end_extension(root):
    """How far an applied end runs past the carcass front when it is not
    set: flush with the doors. A diagonal corner's door angles away over
    the end, so the panel stops at the side's front edge there."""
    if root is not None and root.get('CORNER_TYPE') == 'DIAGONAL':
        return 0.0
    return APPLIED_END_EXTENSION


def _solve_applied_ends(root, parts, p, dim_x, dim_y, dim_z):
    """Applied end panels on the box's outside faces."""
    corner = carcass_kind(root) in CORNER_KINDS
    # An applied back stands behind the cabinet, so an applied end runs
    # back over its edge, and the back meets that end instead of
    # stopping short of it.
    back_part = parts.get('APPLIED_END_BACK')
    wrap = 0.0
    if back_part is not None and not back_part.hide_viewport:
        wrap = max(float(GeoNodeCutpart(back_part).get_input('Thickness')), 0.0)

    def wrapped(role):
        end = parts.get(role)
        return wrap > 0.0 and end is not None and not end.hide_viewport

    for role, side in (('APPLIED_END_LEFT', 'LEFT'), ('APPLIED_END_RIGHT', 'RIGHT'),
                       ('APPLIED_END_BACK', 'BACK')):
        part = parts.get(role)
        if part is None:
            continue
        if side == 'BACK':
            # To the floor unless it is told to stop at the toe kick.
            to_floor = bool(part.get(PANEL_TO_FLOOR_KEY, True))
            z = 0.0 if to_floor else p.tkh
            x0 = 0.0 if wrapped('APPLIED_END_LEFT') else APPLIED_BACK_REVEAL
            x1 = dim_x - (0.0 if wrapped('APPLIED_END_RIGHT')
                          else APPLIED_BACK_REVEAL)
            set_part(part, (x0, 0.0, z), length=x1 - x0, width=dim_z - z,
                     visible=not part.hide_viewport)
            continue
        # What the end is as deep as, and whether the back stands behind
        # it: a corner's two ends are its wings', and the back is behind
        # the right one.
        end_depth, end_wrap = dim_y, wrap
        if corner:
            end_depth = float(prompt(root, side.title() + ' Depth', dim_y))
            if side == 'LEFT':
                end_wrap = 0.0
        if part.get('IS_APPLIED_PANEL_5PIECE'):
            if PANEL_TO_FLOOR_KEY not in part:
                # An older panel recorded the choice only in where it
                # was built.
                part[PANEL_TO_FLOOR_KEY] = part.location.z <= 1e-6
            to_floor = bool(part.get(PANEL_TO_FLOOR_KEY))
            z = 0.0 if to_floor else p.tkh
            length = dim_z if to_floor else dim_z - p.tkh
            # Runs back from the cabinet's back face over an applied back.
            y = end_wrap
            width = end_depth - inch(0.75) + end_wrap
        else:
            # To the floor unless it is told to stop at the toe kick.
            z = 0.0 if bool(part.get(PANEL_TO_FLOOR_KEY, True)) else p.tkh
            height = float(part.get(END_HEIGHT_KEY, 0.0) or 0.0)
            length = height if height > 0.0 else dim_z - z
            front = float(part.get(END_FRONT_EXTENSION_KEY,
                                   default_end_extension(root)))
            # Runs back past the cabinet from its back face: as far as
            # it is set to, and at least over an applied back.
            y = max(float(part.get(END_BACK_EXTENSION_KEY, 0.0)), end_wrap)
            width = end_depth + front + y
        visible = not part.hide_viewport
        loc = (0.0 if side == 'LEFT' else dim_x, y, z)
        if corner and side == 'LEFT':
            # The left wing's end: turned to face along the wall the wing
            # runs on, its back edge at the corner's left wall.
            part.rotation_euler = (0.0, math.radians(-90), math.radians(90))
            loc = (-y, -dim_y, z)
        set_part(part, loc, length=length, width=width, visible=visible)


# ---------------------------------------------------------------------------
# Carcass solve
# ---------------------------------------------------------------------------

# A flush toe kick stands in the plane of the doors: the board comes
# forward under them, across the full width of the cabinet, and the sides
# run straight to the floor with no notch.
FLUSH_TOE_KICK_KEY = 'Flush Toe Kick'


def _front_plane(root):
    """(inset, front thickness, door gap) of the first front insert in
    the cabinet -- where its doors and drawer fronts stand. A corner
    cabinet carries its door prompts on the cabinet itself."""
    if 'Front Thickness' in root:
        return (bool(root.get('Inset Front', False)),
                float(prompt(root, 'Front Thickness', inch(0.75))),
                float(prompt(root, 'Door to Cabinet Gap', inch(0.125))))
    bay = next((c for c in root.children if c.get('IS_FRAMELESS_BAY_CAGE')),
               None)
    for obj in (bay.children_recursive if bay is not None else ()):
        if 'Inset Front' in obj and 'Front Thickness' in obj:
            return (bool(obj.get('Inset Front', False)),
                    float(prompt(obj, 'Front Thickness', inch(0.75))),
                    float(prompt(obj, 'Door to Cabinet Gap', inch(0.125))))
    return False, inch(0.75), inch(0.125)


def kick_front_setback(root):
    """How far the toe kick's face stands back from the carcass front:
    the setback, or for a flush toe kick the negative of how far the
    fronts stand forward of it (none for inset fronts)."""
    if not prompt(root, FLUSH_TOE_KICK_KEY, False):
        return float(prompt(root, 'Toe Kick Setback', 0.0))
    inset, front_t, gap = _front_plane(root)
    return 0.0 if inset else -(gap + front_t)


# A finished panel on the toe kick's face (a veneered or laminated skin),
# and a kick held in from the cabinet's ends so the cabinet reads as
# floating, with finished returns running back to the wall.
KICK_PANEL_KEY = 'Toe Kick Panel'
KICK_PANEL_THICKNESS_KEY = 'Toe Kick Panel Thickness'
KICK_END_INSET_KEY = 'Toe Kick End Inset'
_KICK_EXTRA_PARTS = {
    # role: (name, rotation, mirror) -- the toe kick's own orientation
    # for the panel, the sides' for the returns.
    'TOE_KICK_PANEL': ("Toe Kick Panel", (-90, 0, 0), 'Y'),
    'TOE_KICK_RETURN_LEFT': ("Toe Kick Return Left", (0, -90, 0), 'YZ'),
    'TOE_KICK_RETURN_RIGHT': ("Toe Kick Return Right", (0, -90, 0), 'Y'),
}


def _kick_part(root, parts, role, wanted):
    """The toe kick panel or return ``role``, made when it is wanted and
    taken away when it is not."""
    part = parts.get(role)
    if not wanted:
        if part is not None:
            bpy.data.objects.remove(part, do_unlink=True)
            parts.pop(role, None)
        return None
    if part is None:
        from . import types_frameless
        name, rotation, mirror = _KICK_EXTRA_PARTS[role]
        part = types_frameless.Cabinet(root)._add_carcass_part(
            name, role, rotation=rotation, mirror=mirror,
            finish=(True, True)).obj
        parts[role] = part
        _paint_like_cabinet(root, part)
    return part


def _paint_like_cabinet(root, part_obj):
    """A part made after the cabinet was styled takes the style's finish."""
    from ... import hb_project
    styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
    if not len(styles):
        return
    index = root.get('CABINET_STYLE_INDEX', 0)
    style = styles[index] if 0 <= index < len(styles) else styles[0]
    finish, _ = style.get_finish_material()
    edge, _front_edge = style.get_edge_materials()
    part = GeoNodeCutpart(part_obj)
    for name, mat in (('Top Surface', finish), ('Bottom Surface', finish)):
        try:
            part.set_input(name, mat)
        except Exception:
            pass
    from . import edgebanding_frameless
    edgebanding_frameless.apply_edges(part_obj, edge)


def _solve_toe_kick(root, parts, p, dim_x, dim_y):
    part = parts.get('TOE_KICK')
    if part is None:
        return
    visible = not p.rb
    inner = dim_x - p.lt - p.rt
    # Where the kick's visible face stands, and the span it runs.
    x0, length = p.lt, inner
    if p.flush:
        inset, front_t, gap = _front_plane(root)
        if inset:
            # Inset fronts face the carcass front, so the kick does too.
            face = -dim_y
        else:
            face = -dim_y - gap - front_t
            x0, length = 0.0, dim_x
    else:
        face = -dim_y + p.tks
        if p.kick_end_inset > 0.0:
            x0 = p.kick_end_inset
            length = max(dim_x - 2.0 * p.kick_end_inset, 0.0)
    panel_t = p.kick_panel_t if p.kick_panel else 0.0

    panel = _kick_part(root, parts, 'TOE_KICK_PANEL', p.kick_panel)
    if panel is not None:
        set_part(panel, (x0, face, 0.0), length=length, width=p.tkh,
                 thickness=panel_t, visible=visible)
    # The board stands behind the panel.
    set_part(part, (x0, face + panel_t, 0.0), length=length, width=p.tkh,
             thickness=p.kick_t, visible=visible)

    held_in = p.kick_end_inset > 0.0
    back_of_kick = face + panel_t + p.kick_t
    for role, x in (('TOE_KICK_RETURN_LEFT', x0),
                    ('TOE_KICK_RETURN_RIGHT', x0 + length)):
        ret = _kick_part(root, parts, role, held_in)
        if ret is not None:
            set_part(ret, (x, 0.0, 0.0), length=p.tkh,
                     width=max(-back_of_kick, 0.0), thickness=p.kick_t,
                     visible=visible)


class _Prompts:
    def __init__(self, root):
        self.mt = float(prompt(root, 'Material Thickness', inch(0.75)))
        self.tkh = float(prompt(root, 'Toe Kick Height', 0.0))
        self.tks = float(prompt(root, 'Toe Kick Setback', 0.0))
        self.rb = bool(prompt(root, 'Remove Bottom', False))
        self.btc = int(prompt(root, 'Base Top Construction', TOP_FULL))
        self.sw = float(prompt(root, 'Stretcher Width', inch(4)))
        self.saw = float(prompt(root, 'Sink Apron Width', inch(7)))
        self.lli = float(prompt(root, 'Leg Leveler Inset', 0.0))
        self.flush = bool(prompt(root, FLUSH_TOE_KICK_KEY, False))
        self.kick_panel = bool(prompt(root, KICK_PANEL_KEY, False))
        self.kick_panel_t = float(prompt(root, KICK_PANEL_THICKNESS_KEY,
                                         inch(0.375)))
        # Holding the kick in from the ends only means something when it
        # stands back from the fronts.
        self.kick_end_inset = (0.0 if self.flush else
                               max(float(prompt(root, KICK_END_INSET_KEY, 0.0)), 0.0))
        # A sink base keeps the butt back.
        self.tongue = 0.0 if self.btc == TOP_SINK else back_tongue_length()
        # A captured back stands in, and so does a sink base's butt back;
        # any other butt back stays flush.
        self.back_inset = (back_inset()
                           if self.tongue > 0.0 or self.btc == TOP_SINK
                           else 0.0)
        # The boards' own thicknesses (left side, right side, bottom,
        # top, back): Material Thickness until board_thicknesses() finds
        # one cut from an exterior material of another thickness.
        self.ext = float(prompt(root, EXTERIOR_THICKNESS_KEY, self.mt))
        # The toe kick boards' stock (structural plywood).
        self.kick_t = float(prompt(root, KICK_BOARD_THICKNESS_KEY, self.mt))
        self.lt = self.rt = self.bt = self.tt = self.bk = self.mt
        # A corner's two backs, left wing and right wing.
        self.lbk = self.rbk = self.mt
        # The board across a sink base's front, under its top.
        self.sf = self.mt

    def board_thicknesses(self, root, parts, kind, dim_y):
        """A carcass board cut from the exterior material is that
        material's thickness (Exterior Thickness), every other board the
        interior's (Material Thickness). The cabinet keeps its outside
        size; the parts between the boards take up the difference.
        Straight cabinets (angled fronts and backs included) and
        corners."""
        if abs(self.ext - self.mt) <= 1e-9:
            return
        if kind not in STRAIGHT_KINDS and kind not in CORNER_KINDS:
            return
        two_sided, ply_lined = _style_boards(root)

        def board(role):
            part = parts.get(role)
            if part is not None and cut_from_exterior(
                    root, part, two_sided, ply_lined):
                return self.ext
            return self.mt
        self.lt = board('LEFT_SIDE')
        self.rt = board('RIGHT_SIDE')
        self.bt = board('BOTTOM')
        self.tt = board('TOP')
        self.bk = board('BACK')
        self.lbk = board('LEFT_BACK')
        self.rbk = board('RIGHT_BACK')
        self.angled_back = board('ANGLED_BACK')
        self.sf = board('SINK_APRON')


# A cabinet's exterior-material thickness (props_hb_frameless writes it
# from the cabinet style); missing = every board at Material Thickness.
EXTERIOR_THICKNESS_KEY = 'Exterior Thickness'
# The toe kick boards' thickness (props_hb_frameless writes it from the
# structural plywood); missing = Material Thickness.
KICK_BOARD_THICKNESS_KEY = 'Toe Kick Board Thickness'
CORNER_KINDS = ('CORNER_BASE', 'CORNER_UPPER')
# (left, right) side board thicknesses, kept on the cabinet while either
# differs from Material Thickness.
SIDE_BOARDS_KEY = 'hb_side_boards'


def side_board_thickness(insert_obj):
    """(left, right) thickness of the cabinet side an opening stands
    against, None for a side of the opening that meets something else
    (a partition, another opening) or when both sides are Material
    Thickness."""
    x = 0.0
    obj = insert_obj
    while obj is not None and not obj.get('IS_FRAMELESS_BAY_CAGE'):
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            return None, None
        x += obj.location.x
        obj = obj.parent
    if obj is None or obj.parent is None:
        return None, None
    boards = obj.parent.get(SIDE_BOARDS_KEY)
    if not boards:
        return None, None
    try:
        width = float(GeoNodeCage(insert_obj).get_input('Dim X'))
        bay_width = float(GeoNodeCage(obj).get_input('Dim X'))
    except Exception:
        return None, None
    tol = inch(1.0 / 32.0)
    left = float(boards[0]) if abs(x) <= tol else None
    right = float(boards[1]) if abs(x + width - bay_width) <= tol else None
    return left, right


def _style_boards(root):
    """(exterior made the same both faces, box lined with a prefinished
    plywood) for the style a cabinet wears."""
    try:
        from ... import hb_project
        styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
        if not len(styles):
            return False, False
        index = root.get('CABINET_STYLE_INDEX', 0)
        style = styles[index if 0 <= index < len(styles) else 0]
        return style.exterior_two_sided(), style.interior_is_prefinished_ply()
    except Exception:
        return False, False


def cut_from_exterior(root, part, two_sided=False, ply_lined=False):
    """True when a carcass board is cut from the exterior material: a
    finished face (Finish Top / Finish Bottom), a part given the finish
    or front material on its page, or any board of a Finished Interior
    cabinet. A part given the interior material on its page is not."""
    from . import part_material
    from . import sheet_faces
    choice = part_material.choice(part)
    if choice == 'INTERIOR':
        return False
    if choice in ('FINISH', 'FRONT'):
        return True
    if root.get('Finished Interior', False):
        return True
    top, bottom = sheet_faces.finished_faces(part, two_sided, ply_lined)
    return top or bottom


def board_material_thickness(part, owner, mt):
    """The thickness of an inside board (a shelf, a fixed shelf, a
    divider) from the material it is cut from: the exterior's for a
    board given the finish material on its page, or any board of a
    Finished Interior cabinet; the fronts' for one given the door
    material; else Material Thickness."""
    if part is None:
        return mt
    root = cabinet_root(owner)
    if root is None:
        return mt
    from . import part_material
    choice = part_material.choice(part)
    if choice == 'INTERIOR':
        return mt
    if choice == 'FRONT':
        return float(prompt(root, 'Front Thickness', mt))
    if choice == 'FINISH' or root.get('Finished Interior', False):
        return float(prompt(root, EXTERIOR_THICKNESS_KEY, mt))
    return mt


def _set_back(part, p, inner, z0, z1, bottom, top):
    """The back between the sides, from z0 up to z1 - the faces of what
    it stands between. With a tongue it runs that far on into the grooves
    in the sides, and into the bottom and top wherever `bottom` / `top`
    say that panel captures it."""
    t = p.tongue
    if bottom:
        z0 -= t
    if top:
        z1 += t
    set_part(part, (p.lt - t, -p.back_inset, z0), length=z1 - z0,
             width=inner + t * 2.0, thickness=p.bk)


def _solve_sides(parts, p, dim_x, dim_y, dim_z, tkh):
    for role, x, t in (('LEFT_SIDE', 0.0, p.lt), ('RIGHT_SIDE', dim_x, p.rt)):
        part = parts.get(role)
        if part is None:
            continue
        if part.modifiers.get(NOTCH_MOD_NAME) is not None:
            # A notched side runs to the floor with the toe kick cut out
            # of its front bottom corner.
            set_part(part, (x, 0.0, 0.0), length=dim_z, width=dim_y,
                     thickness=t)
            if p.flush:
                notch_y = 0.0
            elif p.kick_end_inset > 0.0:
                # The kick stands in from the ends, so the side stops at
                # the top of it all the way back.
                notch_y = dim_y
            else:
                notch_y = p.tks
            set_modifier(part, NOTCH_MOD_NAME,
                         (('X', tkh), ('Y', notch_y), ('Route Depth', t)))
        else:
            set_part(part, (x, 0.0, tkh), length=dim_z - tkh, width=dim_y,
                     thickness=t)


def _solve_top_options(parts, p, dim_x, dim_y, dim_z, back_stretcher_y):
    inner = dim_x - p.lt - p.rt
    part = parts.get('FRONT_STRETCHER')
    if part is not None:
        set_part(part, (p.lt, -dim_y, dim_z), length=inner, width=p.sw,
                 thickness=p.mt, visible=p.btc == TOP_STRETCHERS)
    part = parts.get('BACK_STRETCHER')
    if part is not None:
        set_part(part, (p.lt, back_stretcher_y, dim_z), length=inner,
                 width=p.sw, thickness=p.mt, visible=p.btc == TOP_STRETCHERS)
    part = parts.get('SINK_APRON')
    if part is not None:
        set_part(part, (p.lt, -dim_y, dim_z), length=inner, width=p.saw,
                 thickness=p.sf, visible=p.btc == TOP_SINK)


def _solve_toe_kick_extras(parts, p, dim_x, dim_y, root=None):
    part = parts.get('LADDER_BASE')
    if part is not None:
        tks = kick_front_setback(root) if root is not None else p.tks
        set_cage(part, (0.0, -dim_y + tks, 0.0), dim_x=dim_x,
                 dim_y=dim_y - tks, dim_z=p.tkh)
    lli = p.lli
    for role, x, y in (('LEG_LEVELER_FL', lli, -(dim_y - lli)),
                       ('LEG_LEVELER_FR', dim_x - lli, -(dim_y - lli)),
                       ('LEG_LEVELER_BL', lli, -lli),
                       ('LEG_LEVELER_BR', dim_x - lli, -lli)):
        part = parts.get(role)
        if part is not None:
            part.location = (x, y, 0.0)


def _solve_base(root, parts, p, dim_x, dim_y, dim_z):
    tkh, rb = p.tkh, p.rb
    lt, bt, tt, bk = p.lt, p.bt, p.tt, p.bk
    inner = dim_x - lt - p.rt
    _solve_sides(parts, p, dim_x, dim_y, dim_z, tkh)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (lt, 0.0, tkh), length=inner, width=dim_y,
                 thickness=bt, visible=not rb)

    # A captured back stops under a full top, which then runs the full
    # depth over it like the bottom; otherwise the back runs to the top
    # of the cabinet and a full top sits in front of it.
    top_captures = p.btc == TOP_FULL and p.tongue > 0.0
    part = parts.get('BACK')
    if part is not None:
        _set_back(part, p, inner, 0.0 if rb else tkh + bt,
                  dim_z - tt if top_captures else dim_z,
                  bottom=not rb, top=top_captures)

    _solve_toe_kick(root, parts, p, dim_x, dim_y)

    part = parts.get('TOP')
    if part is not None:
        top_y = 0.0 if top_captures else -bk
        set_part(part, (lt, top_y, dim_z), length=inner,
                 width=dim_y + top_y, thickness=tt,
                 visible=p.btc == TOP_FULL)
        _solve_hand_hole(root, part, p, dim_x, dim_y, dim_z,
                         length=inner, width=dim_y + top_y)

    _solve_top_options(parts, p, dim_x, dim_y, dim_z,
                       -p.sw - bk - p.back_inset)

    bottom_t = 0.0 if rb else bt
    part = parts.get('BAY')
    if part is not None:
        set_cage(part, (lt, -dim_y, tkh + bottom_t), dim_x=inner,
                 dim_y=dim_y - bk - p.back_inset,
                 dim_z=dim_z - tkh - bottom_t - tt)
        _sync_bay_sink(root, part, dim_z - tkh - bottom_t)

    _solve_toe_kick_extras(parts, p, dim_x, dim_y, root)


# Hand hole: a rectangle cut through a base cabinet's full top, leaving
# the margin of material on every side - something to grab when the
# cabinet is moved and a way to reach in and fasten it to the wall.
HAND_HOLE_MOD_NAME = 'Hand Hole'
HAND_HOLE_MIN_CASE = inch(16)    # narrower or shallower cases skip it
HAND_HOLE_MAX_HEIGHT = inch(60)  # taller cases skip it
HAND_HOLE_MIN_OPENING = inch(1)  # less than this left over is no hole
# Cases too small for the margin hole get a fixed hole centred in the
# top instead, as long as this much material is left around it.
HAND_HOLE_SMALL_LENGTH = inch(5)   # across the cabinet width
HAND_HOLE_SMALL_WIDTH = inch(3)    # front to back
HAND_HOLE_SMALL_MIN_EDGE = inch(1)


def _hand_hole_rect(dim_x, dim_y, length, width, margin):
    """(x, end_x, y, end_y) on the top, or None when no hole fits."""
    if (dim_x >= HAND_HOLE_MIN_CASE and dim_y >= HAND_HOLE_MIN_CASE
            and length - margin * 2.0 >= HAND_HOLE_MIN_OPENING
            and width - margin * 2.0 >= HAND_HOLE_MIN_OPENING):
        return (margin, length - margin, margin, width - margin)
    hl, hw = HAND_HOLE_SMALL_LENGTH, HAND_HOLE_SMALL_WIDTH
    edge = HAND_HOLE_SMALL_MIN_EDGE * 2.0
    if length - hl < edge or width - hw < edge:
        return None
    x, y = (length - hl) / 2.0, (width - hw) / 2.0
    return (x, x + hl, y, y + hw)


def _solve_hand_hole(root, top, p, dim_x, dim_y, dim_z, length, width):
    props = getattr(bpy.context.scene, 'hb_frameless', None)
    margin = float(getattr(props, 'base_top_hand_hole_margin', inch(5)))
    rect = _hand_hole_rect(dim_x, dim_y, length, width, margin)
    want = (bool(getattr(props, 'base_top_hand_hole', False))
            and p.btc == TOP_FULL
            and not root.get('Finished Interior', False)
            and dim_z <= HAND_HOLE_MAX_HEIGHT
            and rect is not None)
    if rect is None:
        rect = (margin, length - margin, margin, width - margin)
    mod = top.modifiers.get(HAND_HOLE_MOD_NAME)
    if want and mod is None:
        GeoNodeCutpart(top).add_part_modifier('CPM_CUTOUT', HAND_HOLE_MOD_NAME)
        mod = top.modifiers.get(HAND_HOLE_MOD_NAME)
    if mod is None:
        return
    # Through the board: the route runs a little past its thickness.
    set_modifier(top, HAND_HOLE_MOD_NAME,
                 (('X', rect[0]), ('End X', rect[1]),
                  ('Y', rect[2]), ('End Y', rect[3]),
                  ('Route Depth', p.tt + inch(0.0625))),
                 visible=want)


def _sync_bay_sink(root, bay_obj, top_z, max_depth=None):
    """A sink base carries the sink model in its bay, hung from the
    cabinet top; the Show Appliance Models switch decides whether it
    comes in modeled or as a cage."""
    if not root.get('IS_SINK_CABINET'):
        return
    from ..common import appliance_geo
    appliance_geo.sync_bay_sink(bay_obj, top_z, max_depth)


def _solve_tall(root, parts, p, dim_x, dim_y, dim_z):
    tkh, rb = p.tkh, p.rb
    lt, bt, tt, bk = p.lt, p.bt, p.tt, p.bk
    inner = dim_x - lt - p.rt
    _solve_sides(parts, p, dim_x, dim_y, dim_z, tkh)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (lt, 0.0, tkh), length=inner, width=dim_y,
                 thickness=bt, visible=not rb)

    part = parts.get('BACK')
    if part is not None:
        _set_back(part, p, inner, 0.0 if rb else tkh + bt, dim_z - tt,
                  bottom=not rb, top=True)

    _solve_toe_kick(root, parts, p, dim_x, dim_y)

    part = parts.get('TOP')
    if part is not None:
        set_part(part, (lt, 0.0, dim_z), length=inner, width=dim_y,
                 thickness=tt)

    bottom_t = 0.0 if rb else bt
    part = parts.get('BAY')
    if part is not None:
        set_cage(part, (lt, -dim_y, tkh + bottom_t), dim_x=inner,
                 dim_y=dim_y - bk - p.back_inset,
                 dim_z=dim_z - tkh - bottom_t - tt)

    _solve_toe_kick_extras(parts, p, dim_x, dim_y, root)


def _solve_upper(root, parts, p, dim_x, dim_y, dim_z):
    lt, bt, tt, bk = p.lt, p.bt, p.tt, p.bk
    inner = dim_x - lt - p.rt
    # A panel applied under the cabinet, and a light valance, are part of
    # its height: the box stands on them.
    fb = under_box_height(root)
    _solve_sides(parts, p, dim_x, dim_y, dim_z, fb)
    # Finished sides come down past the box to capture the valance.
    drops = light_valance_end_drops(root, parts)
    for role, x, drop in (('LEFT_SIDE', 0.0, drops[0]),
                          ('RIGHT_SIDE', dim_x, drops[1])):
        if drop > 0.0:
            set_part(parts[role], (x, 0.0, 0.0), length=dim_z, width=dim_y,
                     thickness=drop)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (lt, 0.0, fb), length=inner, width=dim_y,
                 thickness=bt)

    part = parts.get('BACK')
    if part is not None:
        _set_back(part, p, inner, fb + bt, dim_z - tt, bottom=True, top=True)

    part = parts.get('TOP')
    if part is not None:
        set_part(part, (lt, 0.0, dim_z), length=inner, width=dim_y,
                 thickness=tt)

    part = parts.get('BAY')
    if part is not None:
        set_cage(part, (lt, -dim_y, fb + bt), dim_x=inner,
                 dim_y=dim_y - bk - p.back_inset,
                 dim_z=dim_z - fb - bt - tt)


# Finished bottom on an upper: an applied panel of finished stock under
# the carcass, full width to the outside of the sides, with an optional
# LED groove routed in its underside behind the front. The panel is
# inside the cabinet's height (the box is that much shorter), and the
# bottom fronts come down over its front edge unless told not to.
FINISHED_BOTTOM_KEY = 'Finished Bottom'      # 0 none, 1 1/4 in, 2 3/4 in
FINISHED_BOTTOM_THICKNESS = {1: inch(0.25), 2: inch(0.75)}
FB_DOORS_COVER_KEY = 'Finished Bottom Doors Cover'


def finished_bottom_thickness(root):
    """Thickness of the panel applied under an upper cabinet, 0 with
    none."""
    if root is None or carcass_kind(root) != 'UPPER':
        return 0.0
    try:
        number = int(prompt(root, FINISHED_BOTTOM_KEY, 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    return _finished_bottom_t(root, number) or 0.0


def _finished_bottom_t(root, number):
    """Thickness of finished bottom ``number``, or None for none. The
    3/4 in panel is a board of the exterior material, so it is that
    material's thickness; the 1/4 in skin keeps its own."""
    t = FINISHED_BOTTOM_THICKNESS.get(number)
    if t is not None and number == 2:
        mt = float(prompt(root, 'Material Thickness', inch(0.75)))
        t = float(prompt(root, EXTERIOR_THICKNESS_KEY, mt))
    return t


# Light valance on an upper: a strip of finished stock under the front
# of the cabinet (under the applied bottom panel when there is one),
# banded on both long edges. Like the panel it is inside the cabinet's
# height, so the box is that much shorter, and the bottom fronts come
# down over it unless told not to.
LV_KEY = 'Light Valance'
LV_DEPTH_KEY = 'Light Valance Depth'
LV_DOORS_COVER_KEY = 'Light Valance Doors Cover'
LV_THICKNESS = inch(0.75)
LV_DEPTH_DEFAULT = inch(2.5)

# Whether the cabinet's adjustable shelves are notched over their pins
# where they could slide off them: no door in front, or a shelf held back
# from the front. A cabinet without the prompt has them.
SHELF_PIN_NOTCH_KEY = 'Shelf Pin Notches'


def light_valance_thickness(root):
    """Thickness of the light valance under an upper cabinet, 0 with
    none."""
    if root is None or carcass_kind(root) not in ('UPPER', 'CORNER_UPPER'):
        return 0.0
    return LV_THICKNESS if bool(prompt(root, LV_KEY, False)) else 0.0


def under_box_height(root):
    """How far an upper's box stands above the bottom of the cabinet:
    the applied bottom panel and the light valance under it."""
    return finished_bottom_thickness(root) + light_valance_thickness(root)


def light_valance_end_drops(root, parts):
    """(left, right) thickness of the finished sides that run down past
    the box to the bottom of the cabinet, capturing the ends of the
    light valance (and of an applied bottom panel above it). 0 for a
    side that is unfinished or covered by an applied end -- an applied
    end already runs the full height -- or with no valance."""
    if light_valance_thickness(root) <= 0.0:
        return 0.0, 0.0
    drops = []
    for role, applied in (('LEFT_SIDE', 'APPLIED_END_LEFT'),
                          ('RIGHT_SIDE', 'APPLIED_END_RIGHT')):
        side = parts.get(role)
        end = parts.get(applied)
        t = 0.0
        if (side is not None and not side.hide_viewport
                and side.modifiers.get(NOTCH_MOD_NAME) is None
                and (end is None or end.hide_viewport)
                # A side's outside face counts as finished unless it
                # has been marked otherwise.
                and bool(side.get('Finish Bottom', True))):
            try:
                t = max(float(GeoNodeCutpart(side).get_input('Thickness')), 0.0)
            except Exception:
                t = 0.0
        drops.append(t)
    return drops[0], drops[1]
FB_LED_KEY = 'Finished Bottom LED Route'
FB_LED_WIDTH_KEY = 'LED Route Width'
FB_LED_DEPTH_KEY = 'LED Route Depth'
FB_LED_INSET_KEY = 'LED Route Inset'
FB_LED_MOD_NAME = 'LED Route'


# Panels applied under uppers that stand side by side are cut as one
# part: the leftmost cabinet of the run carries a panel as long as the
# run and the others keep theirs hidden. A run longer than the material
# breaks at a cabinet joint.
FB_OWNER_KEY = 'hb_finished_bottom_owner'    # on a hidden panel
FB_RUN_KEY = 'hb_finished_bottom_run'        # on a cabinet: who it shares with
FB_MAX_LENGTH = inch(96.0)
_FB_TOL = inch(0.0625)


def _live_world(obj):
    """World matrix from the transforms as they stand now (matrix_world
    lags a cabinet that has just been moved)."""
    if obj.parent is None:
        return obj.matrix_basis.copy()
    return _live_world(obj.parent) @ obj.matrix_parent_inverse @ obj.matrix_basis


def _finished_bottom_max_length(root):
    for scene in root.users_scene:
        props = getattr(scene, 'hb_frameless', None)
        value = float(getattr(props, 'finished_bottom_max_length', 0.0) or 0.0)
        if value > 0.0:
            return value
    return FB_MAX_LENGTH


# Light valances under uppers in line are cut as one strip the same way,
# with keys of their own so the two runs never mix.
LV_OWNER_KEY = 'hb_light_valance_owner'     # on a hidden valance
LV_RUN_KEY = 'hb_light_valance_run'         # on a cabinet: who it shares with
LV_LEFT_RUN_KEY = 'hb_light_valance_left_run'    # the same, a corner's left wing

_FB_RUN = {'role': 'FINISHED_BOTTOM', 'key': FINISHED_BOTTOM_KEY,
           'owner': FB_OWNER_KEY, 'run': FB_RUN_KEY, 'led': True}
_LV_RUN = {'role': 'LIGHT_VALANCE', 'key': LV_KEY,
           'owner': LV_OWNER_KEY, 'run': LV_RUN_KEY, 'led': False}
# A pie-cut corner has a valance on each wing: the right wing's is the
# LIGHT_VALANCE, the left wing's runs with the cabinets on the other wall.
_LV_LEFT_RUN = dict(_LV_RUN, role='LIGHT_VALANCE_LEFT', run=LV_LEFT_RUN_KEY)


def _corner_valance_entries(root):
    """A pie-cut corner's two valances as they join their neighbours'.
    Each reads as a straight cabinet standing on its wing's wall. A
    diagonal corner's runs along its angled face and stays its own."""
    t = light_valance_thickness(root)
    if (t <= 0.0 or root.get('CORNER_TYPE') != 'PIECUT'
            or not is_solved_cabinet(root)):
        return []
    parts = carcass_parts(root)
    cage = GeoNodeCage(root)
    kind = carcass_kind(root)
    dims = (cage.get_input('Dim X'), cage.get_input('Dim Y'),
            cage.get_input('Dim Z'))
    dim_x, dim_y, _z = box_dims(root, kind, dims, applied_end_insets(
        root, parts, kind, dims[0], dims[1]))
    world = _live_world(root)
    rot = world.to_3x3()
    entries = []
    for spec, along, back in ((_LV_RUN, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
                              (_LV_LEFT_RUN, (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0))):
        panel = parts.get(spec['role'])
        if panel is None:
            continue
        left = spec is _LV_LEFT_RUN
        loc, length, width = _corner_valance_strip(
            root, parts, dim_x, dim_y, left)
        entries.append({
            'root': root, 'panel': panel, 'kind': spec, 't': t,
            'dim_y': float(prompt(root, 'Left Depth' if left else 'Right Depth',
                                  dim_y)),
            'width': width,
            'start': loc[1] + dim_y if left else loc[0], 'length': length,
            'origin': world @ Vector((0.0, -dim_y if left else 0.0, 0.0)),
            'x': (rot @ Vector(along)).normalized(),
            'y': (rot @ Vector(back)).normalized(),
            'led': None,
            'material': tuple(s.material.name if s.material else ''
                              for s in panel.material_slots),
        })
    return entries


def _run_entries(root, kind):
    """Every panel (or valance) of a cabinet that can join a run."""
    if root is None:
        return []
    if carcass_kind(root) == 'CORNER_UPPER':
        return _corner_valance_entries(root) if kind is _LV_RUN else []
    entry = _run_entry(root, kind)
    return [entry] if entry is not None else []


def _run_keys(kind):
    """Where a cabinet keeps who it shares with, for ``kind``."""
    return ((LV_RUN_KEY, LV_LEFT_RUN_KEY) if kind is _LV_RUN
            else (kind['run'],))


def _run_entry(root, kind):
    """Where a cabinet's applied bottom panel (or light valance) runs,
    for joining it to its neighbours'. None for a cabinet without one,
    or one that keeps its own (a stacked or angled cabinet).

    A cage's hide_viewport follows the selection mode, not whether the
    cabinet is shown, so it is not looked at here."""
    if root is None or not is_solved_cabinet(root):
        return None
    lv = kind is _LV_RUN
    t = light_valance_thickness(root) if lv else finished_bottom_thickness(root)
    if t <= 0.0:
        return None
    if root.parent is not None and cabinet_root(root.parent) is not None:
        return None
    if root.get(ANGLED_BACK_KEY):
        return None
    parts = carcass_parts(root)
    panel = parts.get(kind['role'])
    if panel is None:
        return None
    cage = GeoNodeCage(root)
    dim_x, dim_y = cage.get_input('Dim X'), cage.get_input('Dim Y')
    depths = angled_front_depths(root, dim_y, inch(0.75))
    if depths is not None and min(depths) < dim_y - _FB_TOL:
        return None
    # Applied ends take their thickness out of the box, and finished
    # sides that come down past a valance take theirs out of both.
    left_in, right_in = applied_end_insets(root, parts, 'UPPER', dim_x, dim_y)
    left_drop, right_drop = light_valance_end_drops(root, parts)
    left_in += left_drop
    right_in += right_drop
    width = GeoNodeCutpart(panel).get_input('Width') if lv else dim_y
    world = _live_world(root)
    rot = world.to_3x3()
    led = None
    if not lv and bool(prompt(root, FB_LED_KEY, False)):
        led = tuple(round(float(prompt(root, key, default)), 5)
                    for key, default in ((FB_LED_WIDTH_KEY, inch(0.875)),
                                         (FB_LED_DEPTH_KEY, inch(0.375)),
                                         (FB_LED_INSET_KEY, inch(1.5))))
    slots = panel.material_slots
    return {
        'root': root, 'panel': panel, 'kind': kind, 't': t, 'dim_y': dim_y,
        'width': width,
        'start': left_in, 'length': max(dim_x - left_in - right_in, 0.0),
        'origin': world.translation.copy(),
        'x': (rot @ Vector((1.0, 0.0, 0.0))).normalized(),
        'y': (rot @ Vector((0.0, 1.0, 0.0))).normalized(),
        'led': led,
        'material': tuple(s.material.name if s.material else '' for s in slots),
    }


def _finished_bottoms_join(a, b):
    """Two panels (or valances) are one piece of material in one line."""
    if abs(a['t'] - b['t']) > 1e-6 or abs(a['dim_y'] - b['dim_y']) > _FB_TOL:
        return False
    if abs(a['width'] - b['width']) > _FB_TOL:
        return False
    if a['led'] != b['led'] or a['material'] != b['material']:
        return False
    if a['x'].dot(b['x']) < 0.999:
        return False
    off = b['origin'] - a['origin']
    return abs(off.dot(a['y'])) < _FB_TOL and abs(off.z) < _FB_TOL


def _finished_bottom_chain(entry):
    """The panels touching end to end in a line with ``entry``'s, left to
    right, its own included."""
    root = entry['root']
    kind = _FB_RUN if entry['kind'] is _FB_RUN else _LV_RUN
    line = [(entry['start'], entry)]
    for scene in root.users_scene[:1]:
        for obj in scene.objects:
            if (obj is root or not obj.get('IS_FRAMELESS_CABINET_CAGE')
                    or not obj.get(kind['key'])):
                continue
            for other in _run_entries(obj, kind):
                if not _finished_bottoms_join(entry, other):
                    continue
                along = (other['origin'] - entry['origin']).dot(entry['x'])
                line.append((along + other['start'], other))
    line.sort(key=lambda item: item[0])
    at = next(i for i, item in enumerate(line) if item[1] is entry)
    first = last = at
    while first > 0 and abs(line[first - 1][0] + line[first - 1][1]['length']
                            - line[first][0]) < _FB_TOL:
        first -= 1
    while last < len(line) - 1 and abs(line[last][0] + line[last][1]['length']
                                       - line[last + 1][0]) < _FB_TOL:
        last += 1
    return [item[1] for item in line[first:last + 1]]


def _apply_finished_bottom_chain(chain):
    """Cut a line of touching panels into as few parts as the material
    length allows, breaking only at cabinet joints."""
    if not chain:
        return
    kind = chain[0]['kind']
    limit = _finished_bottom_max_length(chain[0]['root'])
    pieces = [[chain[0]]]
    for entry in chain[1:]:
        if sum(e['length'] for e in pieces[-1]) + entry['length'] > limit + 1e-6:
            pieces.append([entry])
        else:
            pieces[-1].append(entry)
    names = '\n'.join(e['root'].name for e in chain)
    for piece in pieces:
        owner = piece[0]
        total = sum(e['length'] for e in piece)
        panel = owner['panel']
        GeoNodeCutpart(panel).set_input('Length', total)
        panel.hide_viewport = panel.hide_render = False
        if kind['owner'] in panel:
            del panel[kind['owner']]
        if kind['led']:
            set_modifier(panel, FB_LED_MOD_NAME, (('End X', total + 0.01),))
        for entry in piece[1:]:
            GeoNodeCutpart(entry['panel']).set_input('Length', entry['length'])
            entry['panel'].hide_viewport = entry['panel'].hide_render = True
            entry['panel'][kind['owner']] = owner['root'].name
    for entry in chain:
        run = entry['kind']['run']
        if len(chain) > 1:
            entry['root'][run] = names
        elif run in entry['root']:
            del entry['root'][run]


def _refresh_finished_bottom_run(root, kind=_FB_RUN):
    """Join ``root``'s applied bottom (or light valance) to its
    neighbours' as they stand now, and put right the cabinets it shared
    one with before."""
    before = [name for key in _run_keys(kind)
              for name in str(root.get(key, '')).split('\n')
              if name and name != root.name]
    now, used = set(), set()
    for entry in _run_entries(root, kind):
        chain = _finished_bottom_chain(entry)
        _apply_finished_bottom_chain(chain)
        now.update(e['root'].name for e in chain)
        used.add(entry['kind']['run'])
    for key in _run_keys(kind):
        if key not in used and key in root:
            del root[key]
    for name in before:
        if name in now:
            continue
        for other in _run_entries(bpy.data.objects.get(name), kind):
            _apply_finished_bottom_chain(_finished_bottom_chain(other))


def refresh_finished_bottoms(scene):
    """Re-join every applied bottom panel and light valance in the room
    (after a cabinet has gone, say). Returns how many lines were looked
    at."""
    count = 0
    for kind in (_FB_RUN, _LV_RUN):
        done = set()
        for obj in list(scene.objects):
            if (not obj.get('IS_FRAMELESS_CABINET_CAGE')
                    or not obj.get(kind['key'])):
                continue
            for entry in _run_entries(obj, kind):
                if entry['panel'].name in done:
                    continue
                chain = _finished_bottom_chain(entry)
                _apply_finished_bottom_chain(chain)
                done.update(e['panel'].name for e in chain)
                count += 1
    return count


def _valance_part(root, parts, wanted, role='LIGHT_VALANCE'):
    """The valance strip with ``role``, made when ``wanted`` and taken
    away when not."""
    part = parts.get(role)
    if not wanted:
        if part is not None:
            parts.pop(role)
            bpy.data.objects.remove(part, do_unlink=True)
        return None
    if part is None:
        from . import types_frameless
        # Built from the front back like the applied panel, so its long
        # edges are the front and the back.
        part = types_frameless.Cabinet(root)._add_carcass_part(
            'Light Valance', role, finish=(False, True)).obj
        parts[role] = part
        _paint_like_cabinet(root, part)
        from . import finish_cues
        finish_cues.mark_part(part)
    return part


def _solve_light_valance(root, parts, dim_x, dim_y):
    """The valance strip under the front of the cabinet, full width,
    at the very bottom (any applied panel sits on top of it)."""
    t = light_valance_thickness(root)
    part = _valance_part(root, parts, t > 0.0)
    if part is None:
        return
    depth = float(prompt(root, LV_DEPTH_KEY, LV_DEPTH_DEFAULT))
    depth = min(max(depth, inch(0.25)), dim_y)
    # Between the finished sides that come down to capture it.
    left, right = light_valance_end_drops(root, parts)
    set_part(part, (left, -dim_y, 0.0), length=max(dim_x - left - right, 0.0),
             width=depth, thickness=t)


def _corner_valance_strip(root, parts, dim_x, dim_y, left_wing):
    """``(location, length, width)`` of a pie-cut corner's valance on one
    wing. Each runs from the wing's end right through the inside corner,
    so the two cross there and can be mitred or butted on site."""
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    depth = float(prompt(root, LV_DEPTH_KEY, LV_DEPTH_DEFAULT))
    depth = min(max(depth, inch(0.25)), ld, rd)
    left, right = light_valance_end_drops(root, parts)
    if left_wing:
        return ((ld, -dim_y + left, 0.0),
                max(dim_y - left - rd + depth, 0.0), depth)
    return ((ld - depth, -rd, 0.0), max(dim_x - right - ld + depth, 0.0), depth)


def _solve_corner_light_valance(root, parts, dim_x, dim_y):
    """A corner upper's valance: a strip on each wing of a pie cut, one
    along the angled face of a diagonal."""
    t = light_valance_thickness(root)
    pie_cut = root.get('CORNER_TYPE') == 'PIECUT'
    main = _valance_part(root, parts, t > 0.0)
    left = _valance_part(root, parts, t > 0.0 and pie_cut,
                         'LIGHT_VALANCE_LEFT')
    if main is None:
        return
    if pie_cut:
        for part, on_left in ((main, False), (left, True)):
            loc, length, width = _corner_valance_strip(
                root, parts, dim_x, dim_y, on_left)
            part.rotation_euler = (0.0, 0.0,
                                   math.radians(90.0) if on_left else 0.0)
            set_part(part, loc, length=length, width=width, thickness=t)
        return
    frame = _diagonal_frame(root, dim_x, dim_y)
    if frame is None:
        return
    (ax, ay), u, _n, face = frame
    depth = float(prompt(root, LV_DEPTH_KEY, LV_DEPTH_DEFAULT))
    depth = min(max(depth, inch(0.25)), dim_y)
    # Between the finished sides that come down to capture it, measured
    # along the angled face.
    drop_l, drop_r = light_valance_end_drops(root, parts)
    start = drop_l / u[1] if abs(u[1]) > 1e-6 else 0.0
    end = face - (drop_r / u[0] if abs(u[0]) > 1e-6 else 0.0)
    main.rotation_euler = (0.0, 0.0, math.atan2(u[1], u[0]))
    set_part(main, (ax + u[0] * start, ay + u[1] * start, 0.0),
             length=max(end - start, 0.0), width=depth, thickness=t)


def _refresh_corner_valance_run(root):
    if LV_KEY in root or any(key in root for key in _run_keys(_LV_RUN)):
        try:
            _refresh_finished_bottom_run(root, _LV_RUN)
        except Exception:
            traceback.print_exc()


def _solve_finished_bottom(root, parts, p, dim_x, dim_y, dim_z):
    try:
        _solve_light_valance(root, parts, dim_x, dim_y)
        _solve_own_finished_bottom(root, parts, p, dim_x, dim_y, dim_z)
    finally:
        for kind in (_FB_RUN, _LV_RUN):
            if kind['key'] in root or kind['run'] in root:
                try:
                    _refresh_finished_bottom_run(root, kind)
                except Exception:
                    traceback.print_exc()


def _solve_own_finished_bottom(root, parts, p, dim_x, dim_y, dim_z):
    t = _finished_bottom_t(root, int(prompt(root, FINISHED_BOTTOM_KEY, 0)))
    panel = parts.get('FINISHED_BOTTOM')
    if t is None:
        if panel is not None:
            parts.pop('FINISHED_BOTTOM')
            bpy.data.objects.remove(panel, do_unlink=True)
        return
    if panel is None:
        from . import types_frameless
        # Built from the front back, like the floating shelf's bottom, so
        # its underside is the Bottom Surface and a route's inset counts
        # from the front.
        panel = types_frameless.Cabinet(root)._add_carcass_part(
            'Finished Bottom', 'FINISHED_BOTTOM', finish=(False, True)).obj
        parts['FINISHED_BOTTOM'] = panel
        _paint_like_cabinet(root, panel)
        from . import finish_cues
        finish_cues.mark_part(panel)
    # A light valance goes under the panel, and finished sides that come
    # down to capture the valance capture the panel too.
    left, right = light_valance_end_drops(root, parts)
    length = max(dim_x - left - right, 0.0)
    set_part(panel, (left, -dim_y, light_valance_thickness(root)),
             length=length, width=dim_y, thickness=t)

    led = bool(prompt(root, FB_LED_KEY, False))
    mod = panel.modifiers.get(FB_LED_MOD_NAME)
    if led and mod is None:
        cpm = GeoNodeCutpart(panel).add_part_modifier('CPM_CUTOUT', FB_LED_MOD_NAME)
        cpm.set_input('Flip Z', False)
    if led or mod is not None:
        width = float(prompt(root, FB_LED_WIDTH_KEY, inch(0.875)))
        inset = float(prompt(root, FB_LED_INSET_KEY, inch(1.5)))
        # Always leave 1/16 in of the panel above the groove.
        depth = min(float(prompt(root, FB_LED_DEPTH_KEY, inch(0.375))),
                    t - inch(0.0625))
        set_modifier(panel, FB_LED_MOD_NAME,
                     (('X', -0.01), ('Y', inset), ('End X', length + 0.01),
                      ('End Y', inset + width), ('Route Depth', max(depth, 0.0))),
                     visible=led)


def _solve_lap_drawer(root, parts, p, dim_x, dim_y, dim_z):
    lt, bt, tt, bk = p.lt, p.bt, p.tt, p.bk
    inner = dim_x - lt - p.rt
    _solve_sides(parts, p, dim_x, dim_y, dim_z, 0.0)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (lt, 0.0, 0.0), length=inner, width=dim_y,
                 thickness=bt)

    part = parts.get('BACK')
    if part is not None:
        # Under a sink apron the back runs up to the top of the box.
        top_t = 0.0 if p.btc == TOP_SINK else tt
        _set_back(part, p, inner, bt, dim_z - top_t,
                  bottom=True, top=p.btc == TOP_FULL)

    part = parts.get('TOP')
    if part is not None:
        set_part(part, (lt, 0.0, dim_z), length=inner, width=dim_y,
                 thickness=tt, visible=p.btc == TOP_FULL)

    _solve_top_options(parts, p, dim_x, dim_y, dim_z, -p.sw)

    part = parts.get('BAY')
    if part is not None:
        set_cage(part, (lt, -dim_y, bt), dim_x=inner,
                 dim_y=dim_y - bk - p.back_inset,
                 dim_z=dim_z - bt - tt)


def _solve_corner_shape(root, parts, p, dim_x, dim_y, dim_z):
    """The L-shaped top and bottom, and the pie-cut notch on the cage."""
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    for role in ('TOP', 'BOTTOM'):
        part = parts.get(role)
        if part is None:
            continue
        for mod_name in CORNER_SHAPE_MODS:
            set_modifier(part, mod_name,
                         (('X', dim_x - ld - p.rt), ('Y', dim_y - rd - p.lt),
                          ('Route Depth', max(p.tt, p.bt) + 0.01)))
    # A pie-cut cage carries the same notch so its wireframe reads as an L.
    # The cage keeps whatever else is on it; only the notch's own drivers
    # go, so they cannot overwrite the written values.
    clear_modifier_drivers(root, 'Corner Notch')
    set_modifier(root, 'Corner Notch',
                 (('X', dim_x - ld), ('Y', dim_y - rd), ('Route Depth', dim_z + 0.01)))


def _solve_corner_doors(root, parts, p, dim_x, dim_y, dim_z):
    """Pie-cut doors: one on each face of the notch, hinged at the
    notch corner. Top and bottom overlay the horizontal boards; the outer
    edge overlays the side panel; the two doors meet at the corner."""
    left = parts.get('LEFT_DOOR')
    right = parts.get('RIGHT_DOOR')
    if left is None and right is None:
        return
    mt, tkh = p.mt, p.tkh
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    ft = float(prompt(root, 'Front Thickness', inch(0.75)))
    gap = float(prompt(root, 'Door to Cabinet Gap', inch(0.125)))
    inset = bool(root.get('Inset Front', False))
    inset_reveal = float(prompt(root, 'Inset Reveal', inch(0.125)))
    vg = float(prompt(root, 'Vertical Gap', inch(0.125)))

    # Each edge overlays its own board: the top, the bottom, and the
    # side at the door's outer end.
    def overlay(half_key, reveal_key, reveal_default, board):
        if inset:
            return -inset_reveal
        if root.get(half_key, False):
            return (board - vg) / 2.0
        return board - float(prompt(root, reveal_key, reveal_default))

    top = overlay('Half Overlay Top', 'Top Reveal', inch(0.0625), p.tt)
    bottom = (overlay('Half Overlay Bottom', 'Bottom Reveal', 0.0, p.bt)
              + _corner_valance_cover(root, inset))
    outer = overlay('Half Overlay Outer', 'Outer Reveal', inch(0.0625), p.lt)
    outer_r = overlay('Half Overlay Outer', 'Outer Reveal', inch(0.0625), p.rt)

    calc = parts.get('CORNER_OVERLAY')
    if calc is not None:
        calc['Overlay Top'] = top
        calc['Overlay Bottom'] = bottom
        calc['Overlay Outer'] = outer

    bottom_t = 0.0 if p.rb else p.bt
    y = -rd + ft if inset else -rd - gap
    z = tkh + bottom_t - bottom
    length = dim_z - tkh - bottom_t - p.tt + top + bottom
    swing = int(prompt(root, 'Door Swing', 0))
    from . import edge_pulls

    if left is not None:
        x = ld - ft if inset else ld + gap
        width = (dim_y - rd + outer if inset
                 else dim_y - rd - p.lt + outer - gap)
        left_y = y
        if _corner_doors_fold(root, swing):
            # Folds with the right door: a door thickness off the corner.
            back = ft + (vg if inset else gap)
            left_y, width = y - back, width - back
        set_part(left, (x, left_y, z), length=length, width=width, thickness=ft,
                 visible=not left.hide_viewport)
        for pull in left.children:
            if pull.get('IS_CABINET_PULL'):
                _solve_pull(left, pull, length, width, ft, swing == 0
                            or edge_pulls.handle_type(left) == 'NONE')

    if right is not None:
        x = ld + mt - ft - outer_r if inset else ld + gap * 2.0 + mt
        width = (dim_x - ld - mt + outer_r * 2.0 if inset
                 else dim_x - ld - mt + outer_r - gap * 2.0 - p.rt)
        set_part(right, (x, y, z), length=length, width=width, thickness=ft,
                 visible=not right.hide_viewport)
        for pull in right.children:
            if pull.get('IS_CABINET_PULL'):
                _solve_pull(right, pull, length, width, ft, swing == 1
                            or edge_pulls.handle_type(right) == 'NONE')


# An angled front: any straight cabinet can run its front from a left
# depth to a right depth; the angle follows from the two. The cabinet's
# Depth is the deeper of them.
FRONT_LEFT_DEPTH_KEY = 'Front Left Depth'
FRONT_RIGHT_DEPTH_KEY = 'Front Right Depth'
STRAIGHT_KINDS = ('BASE', 'TALL', 'UPPER', 'LAP_DRAWER')
# Parts that run along the front: carried onto the angle, their straight
# rotation kept here to put back when the front goes square again.
ANGLED_FRONT_ROLES = ('TOE_KICK', 'TOE_KICK_PANEL', 'FRONT_STRETCHER',
                      'SINK_APRON')
BASE_ROTATION_KEY = 'hb_square_rotation'


def angled_front_depths(root, dim_y, mt):
    """``(left, right)`` depths of an angled front, or None for a square
    one."""
    if FRONT_LEFT_DEPTH_KEY not in root and FRONT_RIGHT_DEPTH_KEY not in root:
        return None
    lo = mt * 2.0
    ld = min(max(float(prompt(root, FRONT_LEFT_DEPTH_KEY, dim_y)), lo), dim_y)
    rd = min(max(float(prompt(root, FRONT_RIGHT_DEPTH_KEY, dim_y)), lo), dim_y)
    return ld, rd


def _front_frame(ax, ay, bx, by):
    length = math.hypot(bx - ax, by - ay)
    if length <= 1e-6:
        return None
    ux, uy = (bx - ax) / length, (by - ay) / length
    return (ax, ay), (ux, uy), (uy, -ux), length


def _diagonal_frame(root, dim_x, dim_y):
    """The angled face of a diagonal corner: its left end A, the unit
    vector u from A to its right end, the outward normal n, and its
    length."""
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    ax, ay = ld, -dim_y
    bx, by = dim_x, -rd
    length = math.hypot(bx - ax, by - ay)
    if length <= 1e-6:
        return None
    ux, uy = (bx - ax) / length, (by - ay) / length
    return (ax, ay), (ux, uy), (uy, -ux), length


def _diagonal_matrix(u, n, origin):
    """A part's placement on the angled face: length up, across along
    -u (so a Mirror Y part runs +u from ``origin``), thickness out along
    n."""
    m = Matrix(((0.0, -u[0], n[0]), (0.0, -u[1], n[1]), (1.0, 0.0, 0.0)))
    return m.to_euler('XYZ'), Vector(origin)


ANGLED_CUTTER_ROLE = 'ANGLED_CUTTER'
ANGLED_CUT_MOD_NAME = 'Angled Cut'


def _solve_angled_cut(root, targets, frame, dim_y, dim_z,
                      role=ANGLED_CUTTER_ROLE, mod_name=ANGLED_CUT_MOD_NAME):
    """Trim ``targets`` along an angled face -- ``frame`` as from
    ``_diagonal_frame`` -- with a boolean off one hidden cage covering
    everything on the outside of it. (The chamfer part modifier's cutter
    no longer cuts.)"""
    if frame is None:
        return
    (ax, ay), u, _n, face = frame
    cutter = next((c for c in root.children
                   if c.get(PART_ROLE_KEY) == role), None)
    if cutter is None:
        cage = GeoNodeCage()
        cage.create('Angled Cutter')
        cutter = cage.obj
        cutter.parent = root
        cutter[PART_ROLE_KEY] = role
        cage.set_input('Show Cage', True)
        cutter.hide_viewport = cutter.hide_render = True
    # Local X runs along the face; a Mirror Y cage reaches out along the
    # outward normal from it.
    margin = inch(2.0)
    cutter.rotation_euler = (0.0, 0.0, math.atan2(u[1], u[0]))
    set_cage(cutter, (ax - u[0] * margin, ay - u[1] * margin, -margin),
             dim_x=face + margin * 2.0, dim_y=dim_y + margin,
             dim_z=dim_z + margin * 2.0)
    GeoNodeCage(cutter).set_input('Mirror Y', True)
    for part in targets:
        mod = part.modifiers.get(mod_name)
        if mod is None:
            mod = part.modifiers.new(name=mod_name, type='BOOLEAN')
            mod.operation = 'DIFFERENCE'
        if mod.object is not cutter:
            mod.object = cutter
        set_modifier(part, 'Chamfer', (('Turn On', False),))


def _solve_diagonal_door(root, parts, p, dim_x, dim_y, dim_z):
    """A diagonal corner's door: square to the angled face, a door gap
    off it, the width of the face less a reveal each side."""
    door = parts.get('DIAGONAL_DOOR')
    if door is None:
        return
    frame = _diagonal_frame(root, dim_x, dim_y)
    if frame is None:
        return
    (ax, ay), u, n, face = frame
    mt, tkh = p.mt, p.tkh
    ft = float(prompt(root, 'Front Thickness', inch(0.75)))
    gap = float(prompt(root, 'Door to Cabinet Gap', inch(0.125)))
    reveal = float(prompt(root, 'Outer Reveal', inch(0.0625)))
    top = p.tt - float(prompt(root, 'Top Reveal', inch(0.0625)))
    bottom = (p.bt - float(prompt(root, 'Bottom Reveal', 0.0))
              + _corner_valance_cover(root))
    bottom_t = 0.0 if p.rb else p.bt
    z = tkh + bottom_t - bottom
    length = dim_z - tkh - bottom_t - p.tt + top + bottom
    width = max(face - 2.0 * reveal, 0.0)
    ox = ax + n[0] * gap + u[0] * reveal
    oy = ay + n[1] * gap + u[1] * reveal
    euler, loc = _diagonal_matrix(u, n, (ox, oy, z))
    clear_drivers(door)
    door.rotation_euler = euler
    set_part(door, loc, length=length, width=width, thickness=ft,
             visible=not door.hide_viewport)
    swing = int(prompt(root, 'Door Swing', 0))
    from . import edge_pulls
    # A touch latch door, or one set to no handle, carries no pull.
    bare = edge_pulls.handle_type(door) == 'NONE'
    for pull in door.children:
        if pull.get('IS_CABINET_PULL'):
            _solve_pull(door, pull, length, width, ft, bare)
            if swing == 1:
                # Hinged on the right: the pull goes to the left end.
                offset = float(prompt(door, 'Handle Horizontal Location', inch(2.0)))
                pull.location.y = -offset


def _solve_diagonal_toe_kick(root, parts, p, dim_x, dim_y):
    """A diagonal corner's kick runs along the angled face at the setback,
    between the two sides; the wing kicks of a pie cut are not used."""
    kick = parts.get('LEFT_TOE_KICK') or parts.get('TOE_KICK')
    other = parts.get('RIGHT_TOE_KICK')
    if other is not None:
        other.hide_viewport = other.hide_render = True
    if kick is None:
        return
    frame = _diagonal_frame(root, dim_x, dim_y)
    if frame is None:
        return
    (ax, ay), u, n, _face = frame
    mt, tks = p.kick_t, p.tks
    # The kick's face line, and where it meets the two sides' inside faces.
    fx, fy = ax - n[0] * tks, ay - n[1] * tks
    t0 = ((-dim_y + p.lt) - fy) / u[1] if abs(u[1]) > 1e-6 else 0.0
    t1 = ((dim_x - p.rt) - fx) / u[0] if abs(u[0]) > 1e-6 else 0.0
    length = max(t1 - t0, 0.0)
    sx, sy = fx + u[0] * t0 - n[0] * mt, fy + u[1] * t0 - n[1] * mt
    # Length along u, height up, thickness out along n to the face.
    m = Matrix(((u[0], 0.0, n[0]), (u[1], 0.0, n[1]), (0.0, 1.0, 0.0)))
    clear_drivers(kick)
    # Built for a pie cut's wing, flipped; along the angle it stands up.
    GeoNodeCutpart(kick).set_input('Mirror Y', False)
    kick.rotation_euler = m.to_euler('XYZ')
    set_part(kick, (sx, sy, 0.0), length=length, width=p.tkh, thickness=mt,
             visible=not p.rb)
    kick.hide_viewport = kick.hide_render = p.rb


def _square_rotation(part, rot_z):
    """Turn a front-running part ``rot_z`` about Z from its straight
    rotation (0 puts it back)."""
    if rot_z == 0.0:
        if BASE_ROTATION_KEY in part:
            part.rotation_euler = tuple(part[BASE_ROTATION_KEY])
            del part[BASE_ROTATION_KEY]
        return
    if BASE_ROTATION_KEY not in part:
        part[BASE_ROTATION_KEY] = list(part.rotation_euler)
    base = Euler(tuple(part[BASE_ROTATION_KEY])).to_matrix()
    part.rotation_euler = (Matrix.Rotation(rot_z, 3, 'Z') @ base).to_euler('XYZ')


def _clear_cut(root, parts, cutter_role, mod_name):
    obj = parts.pop(cutter_role, None)
    if obj is not None:
        bpy.data.objects.remove(obj, do_unlink=True)
    for child in root.children_recursive:
        mod = child.modifiers.get(mod_name)
        if mod is not None:
            child.modifiers.remove(mod)


def _solve_angled_front(root, parts, p, dim_x, dim_y, dim_z):
    """A front run from the left depth to the right: each side takes its
    own depth, the bay turns to the angle (so every door and drawer in it
    follows), the parts along the front are carried onto it and the top,
    bottom and back stretcher are cut to it."""
    mt = p.mt
    bay = parts.get('BAY')
    depths = angled_front_depths(root, dim_y, mt)
    frame = None
    if depths is not None:
        frame = _front_frame(0.0, -depths[0], dim_x, -depths[1])
    if frame is None:
        # Square: put back anything a past angle turned.
        for role in ('BAY', 'LADDER_BASE'):
            cage = parts.get(role)
            if cage is not None and cage.rotation_euler.z != 0.0:
                cage.rotation_euler = (0.0, 0.0, 0.0)
        for role in ANGLED_FRONT_ROLES:
            part = parts.get(role)
            if part is not None:
                _square_rotation(part, 0.0)
        if parts.get(ANGLED_CUTTER_ROLE) is not None:
            _clear_cut(root, parts, ANGLED_CUTTER_ROLE, ANGLED_CUT_MOD_NAME)
        return
    ld, rd = depths
    (ax, ay), (ux, uy), _n, face = frame
    theta = math.atan2(uy, ux)
    # Back, square to the front, into the cabinet.
    bx, by = -uy, ux

    for role, depth in (('LEFT_SIDE', ld), ('RIGHT_SIDE', rd)):
        side = parts.get(role)
        if side is not None:
            GeoNodeCutpart(side).set_input('Width', depth)

    for role in ANGLED_FRONT_ROLES:
        part = parts.get(role)
        if part is None:
            continue
        # How far behind the front the straight solve put it, laid onto
        # the angle at the same x.
        x, y, z = part.location
        behind = y + dim_y
        along = (x - bx * behind) / ux
        part.location = (x, ay + uy * along + by * behind, z)
        cut = GeoNodeCutpart(part)
        cut.set_input('Length', float(cut.get_input('Length')) / ux)
        _square_rotation(part, theta)

    ladder = parts.get('LADDER_BASE')
    if ladder is not None:
        # A ladder stays square -- turned, its back corner would swing out
        # past a side -- and stands the setback behind the shallow end.
        tks = kick_front_setback(root)
        shallow = min(ld, rd)
        ladder.location.x, ladder.location.y = 0.0, -shallow + tks
        ladder.rotation_euler = (0.0, 0.0, 0.0)
        GeoNodeCage(ladder).set_input('Dim Y', max(shallow - tks, 0.0))
    for role, x in (('LEG_LEVELER_FL', p.lli), ('LEG_LEVELER_FR', dim_x - p.lli)):
        part = parts.get(role)
        if part is not None:
            part.location.x = x
            part.location.y = ay + uy * ((x - bx * p.lli) / ux) + by * p.lli

    targets = [parts[r] for r in ('TOP', 'BOTTOM', 'BACK_STRETCHER',
                                  'LEFT_SIDE', 'RIGHT_SIDE', 'FINISHED_BOTTOM')
               if r in parts]
    if bay is not None:
        # The bay stays square, so shelves, dividers and drawer boxes stay
        # square to the back; they are cut to the front with the carcass. Only the
        # fronts turn onto the angle (see angled_front_placement).
        targets += [o for o in bay.children_recursive
                    if o.get('IS_DRAWER_BOX')
                    or o.get('IS_FRAMELESS_INTERIOR_PART')
                    or o.get(PART_ROLE_KEY) == 'SPLITTER'
                    or 'SHELF' in (o.get(PART_ROLE_KEY) or '')]
    _solve_angled_cut(root, targets, frame, dim_y, dim_z)


def angled_front_placement(insert_obj):
    """``(frame, offset, dim_y)`` for laying an insert's fronts onto its
    cabinet's angled front, or None when the front is square. ``offset``
    is the insert's origin in cabinet space -- the cages between run
    square, so their locations add up."""
    root = cabinet_root(insert_obj)
    if root is None or carcass_kind(root) not in STRAIGHT_KINDS:
        return None
    dim_x, dim_y, _dz = cage_dims(root)
    mt = float(prompt(root, 'Material Thickness', inch(0.75)))
    depths = angled_front_depths(root, dim_y, mt)
    if depths is None:
        return None
    frame = _front_frame(0.0, -depths[0], dim_x, -depths[1])
    if frame is None:
        return None
    offset = Vector((0.0, 0.0, 0.0))
    obj = insert_obj
    while obj is not None and obj is not root:
        offset += Vector(obj.location)
        obj = obj.parent
    return frame, offset, dim_y


def angle_front(front_obj, placement):
    """Carry one front, placed square by the insert solve (open or
    closed), onto the angled front: turned about its hinge edge -- the
    edge its origin sits on -- and stretched along the angle so side by
    side fronts still meet. Returns the stretch factor."""
    (ax, ay), (ux, uy), (nx, ny), _face = placement[0]
    offset, dim_y = placement[1], placement[2]
    theta = math.atan2(uy, ux)
    # The hinge edge in cabinet space, and how far in front of the
    # square carcass front its back face stood.
    origin = offset + Vector(front_obj.location)
    ahead = -dim_y - origin.y
    along = (origin.x - nx * ahead) / ux
    target = Vector((ax + ux * along + nx * ahead,
                     ay + uy * along + ny * ahead, origin.z))
    rot = Matrix.Rotation(theta, 4, 'Z')
    move = (Matrix.Translation(target) @ rot @ Matrix.Translation(-origin))
    local = (Matrix.Translation(-offset) @ move @ Matrix.Translation(offset))
    front_obj.matrix_basis = local @ front_obj.matrix_basis
    return 1.0 / ux


ANGLED_BACK_KEY = 'Angled Back'              # 0 none, 1 left, 2 right
ANGLED_BACK_WIDTH_KEY = 'Angled Back Width'  # along the back from the side
ANGLED_BACK_DEPTH_KEY = 'Angled Back Depth'  # down the side from the back
ANGLED_BACK_CUTTER_ROLE = 'ANGLED_BACK_CUTTER'
ANGLED_BACK_CUT_MOD_NAME = 'Angled Back Cut'


def _angled_back_frame(root, dim_x, dim_y, mt):
    """The angled back across one back corner, run so the frame's normal
    points out of the cabinet: A on the side, B on the back."""
    hand = int(prompt(root, ANGLED_BACK_KEY, 0))
    cx = min(max(float(prompt(root, ANGLED_BACK_WIDTH_KEY, inch(12.0))), mt),
             dim_x - mt * 2.0)
    cy = min(max(float(prompt(root, ANGLED_BACK_DEPTH_KEY, inch(12.0))), mt),
             dim_y - mt * 2.0)
    if hand == 2:
        ax, ay, bx, by = dim_x, -cy, dim_x - cx, 0.0
    else:
        ax, ay, bx, by = cx, 0.0, 0.0, -cy
    length = math.hypot(bx - ax, by - ay)
    if length <= 1e-6:
        return None, cx, cy
    ux, uy = (bx - ax) / length, (by - ay) / length
    return ((ax, ay), (ux, uy), (uy, -ux), length), cx, cy


def _clear_angled_back(root, parts):
    """Take an angled back off: its panel, its cutter and the cuts."""
    for role in ('ANGLED_BACK', ANGLED_BACK_CUTTER_ROLE):
        obj = parts.pop(role, None)
        if obj is not None:
            bpy.data.objects.remove(obj, do_unlink=True)
    for obj in root.children_recursive:
        mod = obj.modifiers.get(ANGLED_BACK_CUT_MOD_NAME)
        if mod is not None:
            obj.modifiers.remove(mod)


def _solve_angled_back(root, parts, p, dim_x, dim_y, dim_z):
    """One back corner cut off across an angled wall: the side on that
    hand stops short of the back, the back stops short of the side, a
    panel closes the angle and the rest is trimmed to it."""
    hand = int(prompt(root, ANGLED_BACK_KEY, 0))
    if hand not in (1, 2):
        if parts.get('ANGLED_BACK') or parts.get(ANGLED_BACK_CUTTER_ROLE):
            _clear_angled_back(root, parts)
        return
    mt = p.mt
    frame, cx, cy = _angled_back_frame(root, dim_x, dim_y, mt)
    if frame is None:
        return
    side = parts.get('RIGHT_SIDE' if hand == 2 else 'LEFT_SIDE')
    if side is not None:
        # Short of its own depth, which an angled front may have cut.
        cut = GeoNodeCutpart(side)
        side.location.y = -cy
        cut.set_input('Width', max(float(cut.get_input('Width')) - cy, 0.0))
    back = parts.get('BACK')
    back_z, back_len = mt, dim_z - mt * 2.0
    if back is not None:
        back_z = back.location.z
        back_len = float(GeoNodeCutpart(back).get_input('Length'))
        if hand == 1:
            back.location.x = cx
        # Still captured in the groove of the side it keeps.
        kept = p.rt if hand == 1 else p.lt
        GeoNodeCutpart(back).set_input(
            'Width', max(dim_x - kept - cx + p.tongue, 0.0))
    panel = parts.get('ANGLED_BACK')
    if panel is None:
        from . import types_frameless
        panel = types_frameless.Cabinet(root)._add_carcass_part(
            'Angled Back', 'ANGLED_BACK', mirror='YZ').obj
        parts['ANGLED_BACK'] = panel
        _paint_like_cabinet(root, panel)
    (ax, ay), u, n, face = frame
    # Outer face on the angle, thickness in towards the cabinet.
    euler, loc = _diagonal_matrix(u, n, (ax, ay, back_z))
    panel.rotation_euler = euler
    set_part(panel, loc, length=back_len, width=face,
             thickness=getattr(p, 'angled_back', mt))
    targets = [parts[r] for r in ('TOP', 'BOTTOM', 'FRONT_STRETCHER',
                                  'BACK_STRETCHER', 'SINK_APRON',
                                  'FINISHED_BOTTOM')
               if r in parts]
    targets += [o for o in root.children_recursive
                if 'SHELF' in (o.get(PART_ROLE_KEY) or '')]
    _solve_angled_cut(root, targets, frame, dim_y, dim_z,
                      role=ANGLED_BACK_CUTTER_ROLE,
                      mod_name=ANGLED_BACK_CUT_MOD_NAME)


def _set_corner_backs(parts, p, dim_x, dim_y, z0, z1, bottom=True):
    """A corner's two backs, between the bottom (z0) and the top (z1).
    With no ``bottom`` panel to stand on they run down to z0 itself.

    With a captured back (a tongue), both backs stand in by the Corner
    Back Inset. The left wing's back runs from the rear of the case to the
    left side, into a groove there, and sits between the bottom and the
    top. The right wing's back is captured on all four edges: in grooves
    in the bottom, the top and the right side, and in the face of the
    left back. Without a tongue the two backs butt, flush with the rear.
    """
    t = p.tongue
    ins = corner_back_inset() if t > 0.0 else 0.0
    height = z1 - z0
    # How far the right back runs into a groove in the bottom.
    low = t if bottom else 0.0
    # The left back stops in line with the rear of the right back, not
    # at the rear of the case, so neither back stands proud of the other.
    part = parts.get('LEFT_BACK')
    if part is not None:
        set_part(part, (ins, -ins, z0), length=height,
                 width=dim_y - p.lt + t - ins, thickness=p.lbk)
    part = parts.get('RIGHT_BACK')
    if part is not None:
        x0 = ins + p.lbk - t
        set_part(part, (x0, -ins, z0 - low),
                 length=dim_x - p.rt + t - x0, width=height + low + t,
                 thickness=p.rbk)


def _solve_corner_base(root, parts, p, dim_x, dim_y, dim_z):
    mt, tkh = p.mt, p.tkh
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    # How far each wing's kick stands back from its carcass front; a
    # flush kick stands forward, in the plane of the doors.
    tks = kick_front_setback(root)
    lt, rt, bt, tt = p.lt, p.rt, p.bt, p.tt
    # A flush kick runs out over the side panel at each wing's outer end,
    # and the left one across the inside corner.
    end = mt if p.flush else 0.0
    end_l = lt if p.flush else 0.0
    end_r = rt if p.flush else 0.0

    # Sides: the left wing runs back along -Y, the right wing along +X.
    for role, loc, width, t in (('LEFT_SIDE', (0.0, -dim_y), ld, lt),
                                ('RIGHT_SIDE', (dim_x, 0.0), rd, rt)):
        part = parts.get(role)
        if part is None:
            continue
        if part.modifiers.get(NOTCH_MOD_NAME) is not None:
            set_part(part, (loc[0], loc[1], 0.0), length=dim_z, width=width,
                     thickness=t)
            set_modifier(part, NOTCH_MOD_NAME,
                         (('X', tkh), ('Y', 0.0 if p.flush else p.tks),
                          ('Route Depth', t)))
        else:
            set_part(part, (loc[0], loc[1], tkh), length=dim_z - tkh,
                     width=width, thickness=t)

    # With the bottom taken out the backs run down to the floor, and the
    # kicks go with it, like a straight cabinet's.
    rb = p.rb
    bottom_t = 0.0 if rb else bt
    _set_corner_backs(parts, p, dim_x, dim_y, 0.0 if rb else tkh + bt,
                      dim_z - tt, bottom=not rb)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (0.0, 0.0, tkh), length=dim_x - rt, width=dim_y - lt,
                 thickness=bt, visible=not rb)

    # A corner sink leaves the top off: the bowl drops in from above.
    part = parts.get('TOP')
    if part is not None:
        set_part(part, (0.0, 0.0, dim_z), length=dim_x - rt, width=dim_y - lt,
                 thickness=tt, visible=not root.get('IS_SINK_CABINET'))

    part = parts.get('LEFT_TOE_KICK')
    if part is not None:
        # Flush, the left kick also runs on across the inside corner,
        # the way the left door does, so the two kicks close the corner.
        set_part(part, (ld - tks, -dim_y + lt - end_l, 0.0),
                 length=dim_y - rd - lt + tks + end_l + end, width=tkh,
                 thickness=p.kick_t, visible=not rb)

    part = parts.get('RIGHT_TOE_KICK')
    if part is not None:
        set_part(part, (dim_x - rt + end_r, -rd + tks, 0.0),
                 length=dim_x - ld - rt + tks + end_r, width=tkh,
                 thickness=p.kick_t, visible=not rb)

    part = parts.get('LADDER_BASE')
    if part is not None:
        set_cage(part, (0.0, 0.0, 0.0), dim_x=dim_x, dim_y=dim_y, dim_z=tkh)

    lli = p.lli
    for role, x, y in (('LEG_LEVELER_BL', lli, -(dim_y - lli)),
                       ('LEG_LEVELER_BR', dim_x - lli, -lli),
                       ('LEG_LEVELER_FL', ld, -(dim_y - lli)),
                       ('LEG_LEVELER_FR', dim_x - lli, -rd)):
        part = parts.get(role)
        if part is not None:
            part.location = (x, y, 0.0)

    _solve_corner_shape(root, parts, p, dim_x, dim_y, dim_z)
    _solve_corner_doors(root, parts, p, dim_x, dim_y, dim_z)
    _solve_pie_cut_shelves(root, p, dim_x, dim_y, tkh + bottom_t, dim_z - tt)
    if root.get('CORNER_TYPE') == 'DIAGONAL':
        _solve_angled_cut(root, [parts[r] for r in ('TOP', 'BOTTOM') if r in parts],
                          _diagonal_frame(root, dim_x, dim_y), dim_y, dim_z)
        _solve_diagonal_toe_kick(root, parts, p, dim_x, dim_y)
        _solve_diagonal_door(root, parts, p, dim_x, dim_y, dim_z)
        _solve_diagonal_bay(root, parts, p, dim_x, dim_y, dim_z)
    _solve_pie_cut_bay(root, parts, p, dim_x, dim_y,
                       tkh + bottom_t, dim_z - tt)
    _solve_corner_susan(root, p, dim_x, dim_y, dim_z)


def _solve_diagonal_bay(root, parts, p, dim_x, dim_y, dim_z):
    """A diagonal corner's bay: turned square to the angled face, so
    every front built in it lands on the face like the single diagonal
    door did. Its width runs between the two side boards (the fronts
    overlay them less the reveal), its depth to the inside corner.
    Shelves in it are laid back over the whole corner (see
    _corner_shelf)."""
    bay = parts.get('BAY')
    if bay is None:
        return
    frame = _diagonal_frame(root, dim_x, dim_y)
    if frame is None:
        return
    (ax, ay), u, n, face = frame
    bottom_t = 0.0 if p.rb else p.bt
    z0 = p.tkh + bottom_t
    # The inside corner, at the inner faces of the two backs.
    ins = corner_back_inset() if p.tongue > 0.0 else 0.0
    cx, cy = ins + p.lbk, -(ins + p.rbk)
    depth = max((ax - cx) * n[0] + (ay - cy) * n[1], 0.0)
    bay.rotation_euler = (0.0, 0.0, math.atan2(u[1], u[0]))
    set_cage(bay, (ax + u[0] * p.lt, ay + u[1] * p.lt, z0),
             dim_x=max(face - p.lt - p.rt, 0.0), dim_y=depth,
             dim_z=dim_z - z0 - p.tt)
    # The sink stands at the front, as deep as a wing, not back into
    # the corner.
    wing = min(float(prompt(root, 'Left Depth', dim_y)),
               float(prompt(root, 'Right Depth', dim_y)))
    _sync_bay_sink(root, bay, dim_z - z0, max_depth=wing)


def diagonal_corner_root(obj):
    """The diagonal corner cabinet ``obj`` sits in, when it has a bay."""
    root = cabinet_root(obj)
    if (root is None or root.get('CORNER_TYPE') != 'DIAGONAL'
            or carcass_kind(root) not in CORNER_KINDS):
        return None
    return root


def _root_matrix(obj, root):
    """``obj``'s placement in ``root``'s space from the local
    transforms (matrix_world is stale mid-solve)."""
    m = Matrix.Identity(4)
    node = obj
    while node is not None and node is not root:
        m = node.matrix_parent_inverse @ node.matrix_basis @ m
        node = node.parent
    return m


CORNER_SHELF_CUT_MOD = 'Corner Shelf Cut'


def _corner_shelf(root, interior_obj, shelf, z):
    """Lay a shelf solved in a diagonal corner's turned bay back over
    the whole corner, between the side boards and the backs, and cut it
    along the angled face like the bottom: a shelf the shape of the
    corner, not a strip behind the door."""
    kind, parts = carcass_kind(root), carcass_parts(root)
    dims = cage_dims(root)
    dim_x, dim_y, dim_z = box_dims(root, kind, dims, applied_end_insets(
        root, parts, kind, dims[0], dims[1]))
    p = _Prompts(root)
    p.board_thicknesses(root, parts, kind, dim_y)
    clip = float(prompt(interior_obj, 'Shelf Clip Gap', inch(0.0625)))
    ins = corner_back_inset() if p.tongue > 0.0 else 0.0
    x0, x1 = ins + p.lbk + clip, dim_x - p.rt - clip
    y0, y1 = -dim_y + p.lt + clip, -(ins + p.rbk)
    parent = _root_matrix(interior_obj, root) @ shelf.matrix_parent_inverse
    world_z = (parent @ Vector((0.0, 0.0, z))).z
    want = Matrix.Translation((x0, y0, world_z))
    shelf.matrix_basis = parent.inverted() @ want
    cut = GeoNodeCutpart(shelf)
    cut.set_input('Length', max(x1 - x0, 0.0))
    cut.set_input('Width', max(y1 - y0, 0.0))
    cutter = next((c for c in root.children
                   if c.get(PART_ROLE_KEY) == ANGLED_CUTTER_ROLE), None)
    if cutter is None:
        return
    mod = shelf.modifiers.get(CORNER_SHELF_CUT_MOD)
    if mod is None:
        mod = shelf.modifiers.new(name=CORNER_SHELF_CUT_MOD, type='BOOLEAN')
        mod.operation = 'DIFFERENCE'
    if mod.object is not cutter:
        mod.object = cutter


def _solve_corner_upper(root, parts, p, dim_x, dim_y, dim_z):
    mt = p.mt
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))

    lt, rt, bt, tt = p.lt, p.rt, p.bt, p.tt
    # The box stands on a light valance; finished sides come down past
    # it to capture the ends.
    lv = light_valance_thickness(root)
    drops = light_valance_end_drops(root, parts)
    if lv > 0.0:
        # Everything below that measures from the box's floor goes by
        # the toe kick height, which an upper has none of.
        p = copy.copy(p)
        p.tkh = lv
    z_left, z_right = (0.0 if drop > 0.0 else lv for drop in drops)

    part = parts.get('LEFT_SIDE')
    if part is not None:
        set_part(part, (0.0, -dim_y, z_left), length=dim_z - z_left, width=ld,
                 thickness=lt)

    part = parts.get('RIGHT_SIDE')
    if part is not None:
        set_part(part, (dim_x, 0.0, z_right), length=dim_z - z_right, width=rd,
                 thickness=rt)

    # With the bottom taken out the backs run down to the box's lower edge.
    rb = p.rb
    z0 = lv + (0.0 if rb else bt)
    _set_corner_backs(parts, p, dim_x, dim_y, z0, dim_z - tt, bottom=not rb)

    part = parts.get('BOTTOM')
    if part is not None:
        set_part(part, (0.0, 0.0, lv), length=dim_x - rt, width=dim_y - lt,
                 thickness=bt, visible=not rb)

    part = parts.get('TOP')
    if part is not None:
        set_part(part, (0.0, 0.0, dim_z), length=dim_x - rt, width=dim_y - lt,
                 thickness=tt)

    _solve_corner_shape(root, parts, p, dim_x, dim_y, dim_z)
    _solve_corner_doors(root, parts, p, dim_x, dim_y, dim_z)
    _solve_pie_cut_shelves(root, p, dim_x, dim_y, z0, dim_z - tt)
    if root.get('CORNER_TYPE') == 'DIAGONAL':
        _solve_angled_cut(root, [parts[r] for r in ('TOP', 'BOTTOM') if r in parts],
                          _diagonal_frame(root, dim_x, dim_y), dim_y, dim_z)
        _solve_diagonal_door(root, parts, p, dim_x, dim_y, dim_z)
        _solve_diagonal_bay(root, parts, p, dim_x, dim_y, dim_z)
    _solve_pie_cut_bay(root, parts, p, dim_x, dim_y, z0, dim_z - tt)
    _solve_corner_susan(root, p, dim_x, dim_y, dim_z)
    _solve_corner_light_valance(root, parts, dim_x, dim_y)
    _refresh_corner_valance_run(root)


def _corner_valance_cover(root, inset=False):
    """How far a corner upper's own doors reach below the box to cover
    its light valance (doors in a bay go by finished_bottom_door_drop)."""
    if inset or not bool(root.get(LV_DOORS_COVER_KEY, True)):
        return 0.0
    return light_valance_thickness(root)


# Adjustable shelves in a pie-cut corner: how many, and the tag on the
# one shelf part the solver arrays up the case.
CORNER_SHELF_QTY_KEY = 'Corner Shelf Quantity'
CORNER_SHELF_TAG = 'IS_CORNER_SHELF'
CORNER_SHELF_SETBACK = inch(0.25)
CORNER_SHELF_CLIP_GAP = inch(0.0625)


def corner_shelf_part(root):
    return next((c for c in root.children if c.get(CORNER_SHELF_TAG)), None)


def _solve_pie_cut_shelves(root, p, dim_x, dim_y, z0, z1):
    """A pie-cut corner's adjustable shelves: one L-shaped shelf filling
    the corner between the side boards and the backs, notched like the
    bottom but standing back from the doors, arrayed up the case at
    equal spacing between the bottom (z0) and the top (z1)."""
    shelf = corner_shelf_part(root)
    if root.get('CORNER_TYPE') != 'PIECUT' or _corner_bay(root) is not None:
        # A corner with a bay keeps its shelves in the bay's interior.
        if shelf is not None:
            set_part(shelf, shelf.location, visible=False)
        return
    qty = max(int(root.get(CORNER_SHELF_QTY_KEY, 0) or 0), 0)
    if shelf is None:
        if qty == 0:
            return
        from . import types_frameless
        shelf = types_frameless.add_corner_shelf_part(root)
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    mt = p.mt
    clip, setback = CORNER_SHELF_CLIP_GAP, CORNER_SHELF_SETBACK
    ins = corner_back_inset() if p.tongue > 0.0 else 0.0
    x0, x1 = ins + p.lbk + clip, dim_x - p.rt - clip
    y0, y1 = -(ins + p.rbk), -dim_y + p.lt + clip
    spacing = (z1 - z0 - mt * qty) / (qty + 1) if qty else 0.0
    shelf.rotation_euler = (0.0, 0.0, 0.0)
    set_part(shelf, (x0, y0, z0 + spacing), length=x1 - x0,
             width=y0 - y1, thickness=mt, visible=qty > 0)
    set_modifier(shelf, 'Corner Notch',
                 (('X', max(x1 - (ld - setback), 0.0)),
                  ('Y', max(-y1 - (rd - setback), 0.0)),
                  ('Route Depth', mt + 0.01)))
    set_array(shelf, SHELF_ARRAY_MOD, qty, spacing + mt)


def _corner_bay(root):
    return next((c for c in root.children
                 if c.get('IS_FRAMELESS_BAY_CAGE')), None)


def corner_shelf_interiors(root):
    """The shelf interiors in a corner's bay (empty when it has no bay,
    or nothing but open space and other interiors in it)."""
    bay = _corner_bay(root)
    if bay is None:
        return []
    return [o for o in bay.children_recursive
            if o.get('IS_FRAMELESS_INTERIOR_CAGE') and 'Shelf Quantity' in o]


def corner_shelf_count(root):
    """How many adjustable shelves a pie-cut corner has (in each of its
    openings, when its bay is split)."""
    if _corner_bay(root) is not None:
        interiors = corner_shelf_interiors(root)
        return int(interiors[0].get('Shelf Quantity', 0)) if interiors else 0
    return max(int(root.get(CORNER_SHELF_QTY_KEY, 0) or 0), 0)


def set_corner_shelf_count(root, qty):
    qty = max(int(qty), 0)
    if _corner_bay(root) is None:
        root[CORNER_SHELF_QTY_KEY] = qty
        return
    for interior in corner_shelf_interiors(root):
        interior['Shelf Quantity'] = qty
        interior[SHELF_QTY_AUTO_KEY] = False


# On a pie-cut corner's bay: the inside corner of its two faces, in the
# bay's own space. Everything past it (more X, less Y) is the notch.
PIE_CUT_NOTCH_KEY = 'HB_PIE_CUT_NOTCH'
PIE_CUT_NOTCH_MOD = 'Corner Notch'


def _solve_pie_cut_bay(root, parts, p, dim_x, dim_y, z0, z1):
    """A pie-cut corner's bay: the whole inside of the case as one
    square box between the side boards and the backs, with the inside
    corner of the two faces kept on it. Its doors stand on the two faces
    (see _place_pie_cut_door) and the boards in it are notched to the L
    (see _notch_pie_cut_bay)."""
    bay = parts.get('BAY')
    if bay is None or root.get('CORNER_TYPE') != 'PIECUT':
        return
    ld = float(prompt(root, 'Left Depth', dim_y))
    rd = float(prompt(root, 'Right Depth', dim_y))
    ins = corner_back_inset() if p.tongue > 0.0 else 0.0
    x0, y0 = ins + p.lbk, -dim_y + p.lt
    bay.rotation_euler = (0.0, 0.0, 0.0)
    set_cage(bay, (x0, y0, z0), dim_x=max(dim_x - p.rt - x0, 0.0),
             dim_y=max(-(ins + p.rbk) - y0, 0.0), dim_z=max(z1 - z0, 0.0))
    bay[PIE_CUT_NOTCH_KEY] = (ld - x0, -rd - y0)


def pie_cut_notch(obj):
    """``(x, y)`` of the inside corner of a pie-cut corner's faces, when
    ``obj`` is that corner's bay or anything in it, else None."""
    while obj is not None:
        if obj.get('IS_FRAMELESS_BAY_CAGE'):
            notch = obj.get(PIE_CUT_NOTCH_KEY)
            return (float(notch[0]), float(notch[1])) if notch else None
        obj = obj.parent
    return None


def _set_pie_cut_notch(obj, x, y, depth):
    """Cut the front right corner, ``x`` by ``y``, out of a cage or a
    flat board lying in a pie-cut corner's bay."""
    mod = obj.modifiers.get(PIE_CUT_NOTCH_MOD)
    if mod is None:
        cpm = CabinetPartModifier(obj)
        cpm.add_node('CPM_CORNERNOTCH', PIE_CUT_NOTCH_MOD)
        cpm.set_input('Flip X', True)
        cpm.set_input('Flip Y', False)
        mod = cpm.mod
        # The cut comes before a shelf is arrayed up the case, so every
        # copy has it.
        array = obj.modifiers.find(SHELF_ARRAY_MOD)
        if array >= 0:
            obj.modifiers.move(obj.modifiers.find(mod.name), array)
    set_modifier(obj, PIE_CUT_NOTCH_MOD,
                 (('X', max(x, 0.0)), ('Y', max(y, 0.0)),
                  ('Route Depth', depth + 0.01)),
                 visible=x > 0.0 and y > 0.0)


def _notch_pie_cut_bay(bay):
    """Shape what is in a pie-cut corner's bay to the L: the cages, so
    they read and pick as the corner does, and the boards lying flat in
    it. Adjustable shelves stand back from the doors by their setback."""
    notch = pie_cut_notch(bay)
    if notch is None:
        return
    nx, ny = notch

    def walk(cage_obj, ox, oy):
        dim_x, dim_y, dim_z = cage_dims(cage_obj)
        _set_pie_cut_notch(cage_obj, ox + dim_x - nx, ny - oy, dim_z)
        for child in cage_obj.children:
            if child.get('IS_CABINET_FRONT') or child.get('IS_APPLIANCE_TEXT'):
                continue
            x, y = ox + child.location.x, oy + child.location.y
            if 'IS_GEONODE_CAGE' in child:
                walk(child, x, y)
                continue
            if child.get(PART_ROLE_KEY) not in ('SHELF', 'SPLITTER',
                                                'SECTION_SHELF'):
                continue
            if any(abs(a) > 1e-6 for a in child.rotation_euler):
                continue
            part = GeoNodeCutpart(child)
            back = 0.0
            if child.get(PART_ROLE_KEY) == 'SHELF':
                back = float(prompt(cage_obj, 'Shelf Setback', inch(0.25)))
                if cage_obj.parent.get('Inset Front'):
                    back += float(prompt(cage_obj.parent, 'Front Thickness', 0.0))
            _set_pie_cut_notch(
                child, x + part.get_input('Length') - (nx - back),
                ny + back - y, part.get_input('Thickness'))
    walk(bay, 0.0, 0.0)


# The susan set picked for a pie-cut or diagonal corner (an interior
# option id of the face frame corners, 'NONE' for none).
CORNER_INTERIOR_KEY = 'Corner Interior'


class _CornerSusanProps:
    """The corner settings the face frame susan layout reads, from a
    frameless corner: no face frame, no clipped back, the backs taken
    up as scribes so the trays clear them."""

    def __init__(self, root, p, dim_x, dim_y, dim_z):
        self.interior_option = str(root.get(CORNER_INTERIOR_KEY, 'NONE'))
        self.material_thickness = p.mt
        self.face_frame_thickness = 0.0
        self.width, self.depth, self.height = dim_x, dim_y, dim_z
        self.left_depth = float(prompt(root, 'Left Depth', dim_y))
        self.right_depth = float(prompt(root, 'Right Depth', dim_y))
        self.clip_back_auto = False
        self.clip_back_amount = 0.0
        self.bottom_rail_width = 0.0 if p.rb else p.bt
        self.toe_kick_height = p.tkh
        self.top_scribe = p.tt - p.mt


def _solve_corner_susan(root, p, dim_x, dim_y, dim_z):
    """The susan set for the corner's interior option, rebuilt on every
    solve (the face frame corners' models and fit)."""
    corner = {'PIECUT': 'PIE_CUT', 'DIAGONAL': 'DIAGONAL'}.get(
        root.get('CORNER_TYPE'))
    if corner is None:
        return
    from ..face_frame import corner_accessory_models as cam
    props = _CornerSusanProps(root, p, dim_x, dim_y, dim_z)
    if props.interior_option == 'NONE' and not any(
            c.get(cam.CORNER_KEY) for c in root.children):
        return
    ins = corner_back_inset() if p.tongue > 0.0 else 0.0
    cam.reconcile_corner_susan(
        root, props, corner, root.get('CABINET_TYPE') or 'BASE',
        p.tkh > 0.0, max(ins + p.lbk - p.mt, 0.0),
        max(ins + p.rbk - p.mt, 0.0))


# The least a blind corner keeps for its doors, whatever the blind asks.
BLIND_MIN_DOOR_OPENING = inch(9.0)
# Written on a blind corner's bay: how far the blind runs beside the door
# opening, and how thick the panel closing it is.
BLIND_SPAN_KEY = 'Blind Span'
BLIND_PANEL_THICKNESS_KEY = 'Blind Panel Thickness'
# How the blind is finished beside the doors: the inset panel alone, or
# an applied filler over it in the plane of the doors.
BLIND_FRONT_KEY = 'Blind Front'
BLIND_FRONTS = ('Inset Panel', 'Applied Filler, Full Height',
                'Applied Filler, Door Height')
# How much of the blind shows past the neighbouring run.
BLIND_REVEAL_KEY = 'Blind Reveal'
BLIND_FILLER_GAP = inch(0.0625)


def blind_reach(insert_obj):
    """(span, on_left, panel_thickness) for an insert standing directly
    in a blind corner's bay, else None. An insert under a splitter fills
    its own opening only: the blind belongs to the bay as a whole."""
    bay = insert_obj.parent if insert_obj is not None else None
    if bay is None or BLIND_SPAN_KEY not in bay:
        return None
    span = float(bay[BLIND_SPAN_KEY])
    if span <= 0.0:
        return None
    root = cabinet_root(bay)
    on_left = root is None or root.get('Blind Side') != 'Right'
    return span, on_left, float(bay.get(BLIND_PANEL_THICKNESS_KEY, 0.0))


def _solve_blind_corner(root, parts, p, dim_x, dim_y, dim_z):
    """A blind corner's captured panel, and the bay narrowed to the door
    opening beside it. Blind Width runs from the corner-side end of the
    cabinet to the edge of the doors; the panel carries on one material
    thickness past that, standing in for the side the doors overlay."""
    panel = parts.get('BLIND_PANEL')
    bay = parts.get('BAY')
    if panel is None or bay is None:
        return
    mt = p.mt
    inner = dim_x - p.lt - p.rt
    blind = float(prompt(root, 'Blind Width', dim_x / 2.0))
    span = max(min(blind, inner - BLIND_MIN_DOOR_OPENING), 0.0)
    bay_x, bay_y, bay_z = bay.location
    bay_h = GeoNodeCage(bay).get_input('Dim Z')
    if root.get('Blind Side') == 'Right':
        panel_x = dim_x - p.rt - span
    else:
        panel_x = p.lt
        bay_x = p.lt + span
    set_part(panel, (panel_x, -dim_y + mt, bay_z), length=bay_h, width=span,
             thickness=mt)
    set_cage(bay, (bay_x, bay_y, bay_z), dim_x=inner - span)
    # The bay is the door opening, but the inside of the box is open
    # right across: the interior reads these to reach behind the panel.
    bay[BLIND_SPAN_KEY] = span
    bay[BLIND_PANEL_THICKNESS_KEY] = mt


def _fronts_z(root):
    """(low, high) the cabinet's fronts cover, or None with no fronts."""
    from mathutils import Matrix, Vector
    zs = []
    for obj in root.children_recursive:
        if not obj.get('IS_CABINET_FRONT') or obj.hide_viewport:
            continue
        part = GeoNodeCutpart(obj)
        try:
            length, width = part.get_input('Length'), part.get_input('Width')
            if part.get_input('Mirror X'):
                length = -length
            if part.get_input('Mirror Y'):
                width = -width
        except Exception:
            continue
        # Local transforms: matrix_world is stale mid-solve.
        m = Matrix.Identity(4)
        node = obj
        while node is not None and node is not root:
            m = node.matrix_parent_inverse @ node.matrix_basis @ m
            node = node.parent
        zs.extend((m @ Vector(p)).z for p in
                  ((0, 0, 0), (length, 0, 0), (0, width, 0), (length, width, 0)))
    return (min(zs), max(zs)) if zs else None


def _door_plane_filler_across(root, dim_y, dim_z):
    """Whether the filler on the run across from a blind corner stands in
    the plane of that run's doors."""
    from mathutils import Vector
    from .types_products import (scribe_filler_flush_with_doors,
                                 stands_in_door_plane)
    dim_x = cage_dims(root)[0]
    near = inch(8.0)

    def world(obj):
        # A wall is held by its constraint to the wall before it, so only
        # what stands on it is read from its live transforms.
        if obj.parent is None:
            return obj.matrix_basis
        return (obj.parent.matrix_world @ obj.matrix_parent_inverse
                @ obj.matrix_basis)

    to_root = world(root).inverted()
    for obj in bpy.context.scene.objects:
        if obj.get('PART_TYPE') != 'CORNER_FILLER':
            continue
        x, y, z = cage_dims(obj)
        m = to_root @ world(obj)
        # Turned across the blind cabinet, just in front of it.
        if abs(m.col[0].x) > 0.5:
            continue
        c = m @ Vector((x / 2.0, -y / 2.0, z / 2.0))
        if (-near < c.x < dim_x + near and -dim_y - near < c.y < -dim_y
                and -inch(1.0) < c.z - dim_z / 2.0 < inch(1.0)):
            return stands_in_door_plane(obj)
    return scribe_filler_flush_with_doors()


def _solve_blind_filler(root, bay):
    """A blind corner's applied filler: a strip over the blind, beside
    the doors and in their plane, as wide as the blind shows past the
    neighbouring run. Solved after the fronts, whose height it can take."""
    part = carcass_parts(root).get('BLIND_FILLER')
    if part is None:
        return
    panel = carcass_parts(root).get('BLIND_PANEL')
    if panel is None or BLIND_SPAN_KEY not in bay:
        return
    from .types_products import FRONT_THICKNESS
    mt = float(bay.get(BLIND_PANEL_THICKNESS_KEY, inch(0.75)))
    dim_y = cage_dims(GeoNodeCage(root).obj)[1]
    dim_z = cage_dims(GeoNodeCage(root).obj)[2]
    bay_x, _, bay_z = bay.location
    width = float(root.get(BLIND_REVEAL_KEY, inch(3.0))) - BLIND_FILLER_GAP
    # The neighbour's own filler stands in the door plane too: this one
    # dies into the back of it.
    if _door_plane_filler_across(root, dim_y, dim_z):
        width -= FRONT_THICKNESS
    width = max(min(width, float(bay[BLIND_SPAN_KEY])), 0.0)
    low, high = max(bay_z - mt, 0.0), dim_z
    if int(root.get(BLIND_FRONT_KEY, 0)) == 2:
        low, high = _fronts_z(root) or (low, high)
    if root.get('Blind Side') == 'Right':
        # The doors overlay all but a gap of the board they close on.
        x = bay_x + cage_dims(bay)[0] + mt + BLIND_FILLER_GAP
    else:
        x = bay_x - mt - BLIND_FILLER_GAP - width
    set_part(part, (x, -abs(dim_y), low), length=high - low, width=width,
             thickness=FRONT_THICKNESS)


_SOLVERS = {
    'BASE': _solve_base,
    'TALL': _solve_tall,
    'UPPER': _solve_upper,
    'LAP_DRAWER': _solve_lap_drawer,
    'CORNER_BASE': _solve_corner_base,
    'CORNER_UPPER': _solve_corner_upper,
}


# ---------------------------------------------------------------------------
# Cage over a separate base assembly
# ---------------------------------------------------------------------------
#
# A base or tall cabinet on the Ladder Style toe kick stands on a separate
# base assembly, but its cage still ran to the floor and enclosed it, so
# in Solid shading (where the selection cages draw in front) a click on the
# base assembly picked the cabinet. A trailing modifier lifts the bottom of
# the cage's mesh to the toe kick height. Only the drawn and clicked box
# changes: the cage's Dim inputs keep the cabinet's nominal size.

KICK_CLEAR_MOD = 'Kick Clear'
KICK_CLEAR_GROUP = 'HB Cage Kick Clear'
LADDER_TOE_KICK = 1     # 'Ladder Style' in the Toe Kick Type prompt


# A wall scribe filler uses the same lift, and a second clamp that draws
# its cage back to its face when the face stands behind the door plane.
FRONT_CLEAR_MOD = 'Front Clear'
FRONT_CLEAR_GROUP = 'HB Cage Front Clear'


def _clamp_group(name, socket, axis):
    """A group that holds one axis of every point at or above its
    ``socket`` input."""
    group = bpy.data.node_groups.get(name)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    group.interface.new_socket('Geometry', in_out='INPUT',
                               socket_type='NodeSocketGeometry')
    limit = group.interface.new_socket(socket, in_out='INPUT',
                                       socket_type='NodeSocketFloat')
    limit.default_value = 0.0
    group.interface.new_socket('Geometry', in_out='OUTPUT',
                               socket_type='NodeSocketGeometry')
    nodes, links = group.nodes, group.links
    g_in = nodes.new('NodeGroupInput')
    g_out = nodes.new('NodeGroupOutput')
    pos = nodes.new('GeometryNodeInputPosition')
    sep = nodes.new('ShaderNodeSeparateXYZ')
    lift = nodes.new('ShaderNodeMath')
    lift.operation = 'MAXIMUM'
    comb = nodes.new('ShaderNodeCombineXYZ')
    set_pos = nodes.new('GeometryNodeSetPosition')
    links.new(pos.outputs[0], sep.inputs[0])
    links.new(sep.outputs[axis], lift.inputs[0])
    links.new(g_in.outputs[socket], lift.inputs[1])
    for other in 'XYZ':
        if other != axis:
            links.new(sep.outputs[other], comb.inputs[other])
    links.new(lift.outputs[0], comb.inputs[axis])
    links.new(g_in.outputs['Geometry'], set_pos.inputs['Geometry'])
    links.new(comb.outputs[0], set_pos.inputs['Position'])
    links.new(set_pos.outputs[0], g_out.inputs['Geometry'])
    return group


def _kick_clear_group():
    return _clamp_group(KICK_CLEAR_GROUP, 'Floor', 'Z')


def _clamp_socket(group, socket):
    for item in group.interface.items_tree:
        if getattr(item, 'in_out', None) == 'INPUT' and item.name == socket:
            return item.identifier
    return None


def set_cage_clamp(root, mod_name, group_name, socket, axis, value, on):
    """Hold the ``axis`` side of a cage's drawn mesh at ``value`` with a
    trailing modifier, or let the full box back when ``on`` is False.
    The modifier is only added the first time it is wanted."""
    mod = root.modifiers.get(mod_name)
    if mod is None:
        if not on:
            return
        mod = root.modifiers.new(mod_name, 'NODES')
    if mod.node_group is None:
        mod.node_group = _clamp_group(group_name, socket, axis)
    key = _clamp_socket(mod.node_group, socket)
    if on and key is not None:
        current = hb_utils.try_get_gn_input(mod, key, 0.0)
        if abs(float(current or 0.0) - value) > 1e-7:
            hb_utils.set_gn_input(mod, key, value)
            root.update_tag()
    if mod.show_viewport != on:
        mod.show_viewport = on


def sync_cage_kick_clear(root, kind=None, on_base=None):
    """Lift the bottom of the cage of a Ladder Style base or tall cabinet
    that stands on a base assembly to its toe kick height; any other
    cabinet keeps the full box.

    ``on_base`` True / False says whether a base assembly now stands
    under the cabinet (Add / Remove Base Assemblies); None (a recalc)
    keeps what was last set and only follows the toe kick."""
    kind = kind or root.get(CARCASS_KEY) or root.get('CABINET_TYPE')
    mod = root.modifiers.get(KICK_CLEAR_MOD)
    if on_base is None:
        on_base = mod is not None and mod.show_viewport
    floor = 0.0
    if (on_base and kind in ('BASE', 'TALL') and 'CORNER_TYPE' not in root
            and int(root.get('Toe Kick Type', -1)) == LADDER_TOE_KICK):
        floor = max(float(prompt(root, 'Toe Kick Height', 0.0)), 0.0)
    set_cage_clamp(root, KICK_CLEAR_MOD, KICK_CLEAR_GROUP, 'Floor', 'Z',
                   floor, floor > 0.0)


def recalculate_cabinet(obj):
    """Size and place the carcass of the cabinet at or above ``obj``.

    Accepts the cabinet cage or anything under it, so property callbacks
    and menu commands can hand it whatever the user had selected.
    """
    root = cabinet_root(obj)
    if not is_solved_cabinet(root):
        return
    parts = carcass_parts(root)
    if not parts:
        return
    for role, part_obj in parts.items():
        clear_drivers(part_obj)
        # A cabinet matched on its part names carries no tags yet; stamp
        # them now so the next solve finds its parts by tag.
        part_obj[PART_ROLE_KEY] = role
        if role in CARCASS_MENU_ROLES and not part_obj.get('MENU_ID'):
            part_obj['MENU_ID'] = CARCASS_PART_MENU
    kind = carcass_kind(root)
    if CARCASS_KEY not in root:
        root[CARCASS_KEY] = kind

    cage = GeoNodeCage(root)
    prompts = _Prompts(root)
    dims = (cage.get_input('Dim X'), cage.get_input('Dim Y'),
            cage.get_input('Dim Z'))
    prompts.board_thicknesses(root, parts, kind, dims[1])
    # The fronts next to a side overlay that side's own board.
    if abs(prompts.lt - prompts.mt) > 1e-9 or abs(prompts.rt - prompts.mt) > 1e-9:
        root[SIDE_BOARDS_KEY] = (prompts.lt, prompts.rt)
    elif SIDE_BOARDS_KEY in root:
        del root[SIDE_BOARDS_KEY]
    # Applied ends stand inside the cabinet's width: the box is solved
    # at what is left between them, from its own left face, and then
    # moved over by the left panel. Whatever the last solve moved goes
    # back first, so a part this solve does not place stays put.
    left_in, right_in = applied_end_insets(root, parts, kind, dims[0], dims[1])
    moved = float(root.get(CARCASS_SHIFT_KEY, 0.0) or 0.0)
    if moved:
        for part_obj in parts.values():
            part_obj.location.x -= moved
    dims = box_dims(root, kind, dims, (left_in, right_in))
    if kind in CORNER_KINDS:
        # Built out from the inside corner, so nothing moves over.
        left_in = 0.0
    _SOLVERS[kind](root, parts, prompts, *dims)
    if kind == 'UPPER':
        _solve_finished_bottom(root, parts, prompts, *dims)
    if kind in STRAIGHT_KINDS:
        _solve_angled_front(root, parts, prompts, *dims)
    if ANGLED_BACK_KEY in root and kind in STRAIGHT_KINDS:
        _solve_angled_back(root, parts, prompts, *dims)
    _solve_blind_corner(root, parts, prompts, *dims)
    _solve_applied_ends(root, parts, prompts, *dims)
    if left_in:
        # Read again: the solve can add parts (a finished bottom).
        for part_obj in carcass_parts(root).values():
            part_obj.location.x += left_in
    if left_in or moved:
        root[CARCASS_SHIFT_KEY] = left_in
    try:
        sync_cage_kick_clear(root, kind)
    except Exception:
        traceback.print_exc()

    bay = parts.get('BAY')
    if bay is not None:
        solve_cage_tree(bay)
        _notch_pie_cut_bay(bay)
        _solve_blind_filler(root, bay)
        _raise_back_over_appliance(root, parts, bay)
        _sync_cooktop_annotation(root, bay)
    try:
        from . import pipe_chase
        pipe_chase.apply(root)
    except Exception:
        traceback.print_exc()
    try:
        from . import part_names
        part_names.stamp_product_name(root)
    except Exception:
        traceback.print_exc()


COOKTOP_ANNOTATION_ROLE = 'APPLIANCE_ANNOTATION'


def _sync_cooktop_annotation(root, bay):
    """A cooktop base shows the COOKTOP square and word over its bay in
    plan and elevation, the same annotation a face frame cooktop bay
    carries; any other cabinet has none."""
    from ...hb_types import GeoNodeRectangle
    current = [c for c in bay.children
               if c.get(PART_ROLE_KEY) == COOKTOP_ANNOTATION_ROLE]
    if not root.get('IS_COOKTOP_CABINET'):
        for obj in current:
            bpy.data.objects.remove(obj, do_unlink=True)
        return
    for obj in current[1:]:
        bpy.data.objects.remove(obj, do_unlink=True)
    dim_x, dim_y, dim_z = cage_dims(bay)
    margin = min(inch(2.0), dim_x * 0.25)
    if current:
        rect = GeoNodeRectangle(current[0])
    else:
        rect = GeoNodeRectangle()
        rect.create("Cooktop Annotation")
        rect.obj.parent = bay
        rect.obj[PART_ROLE_KEY] = COOKTOP_ANNOTATION_ROLE
        rect.obj['IS_2D_ANNOTATION'] = True
        rect.obj['APPLIANCE_ANNOTATION'] = True
        rect.obj['IS_COOKTOP_ANNOTATION'] = True
        rect.set_input('Line Thickness', inch(0.05))
        rect.set_input('Text', 'COOKTOP')
        rect.set_input('Text Size', inch(2.0))
        rect.set_input('Text Y Offset', inch(-4.0))
    rect.obj.location = (margin, dim_y / 4.0, dim_z + inch(0.5))
    rect.set_input('Dim X', dim_x - margin * 2.0)
    rect.set_input('Dim Y', dim_y / 2.0)


def _local_z(obj, ancestor):
    """Z of ``obj``'s origin in ``ancestor``'s space, from the local
    transforms (matrix_world is stale mid-solve)."""
    from mathutils import Matrix
    m = Matrix.Identity(4)
    node = obj
    while node is not None and node is not ancestor:
        m = node.matrix_parent_inverse @ node.matrix_basis @ m
        node = node.parent
    return m.translation.z


def _raise_back_over_appliance(root, parts, bay):
    """A refrigerator housed in the bottom opening of the bay leaves the
    back open behind it: the back starts at the top of that opening, under
    the divider over the fridge, like the face frame refrigerator cabinet's
    raised back."""
    back = parts.get('BACK')
    if back is None or not back.get('CABINET_PART'):
        return
    bay_bottom = _local_z(bay, root)
    top = None
    for obj in bay.children_recursive:
        if obj.get('APPLIANCE_OPENING') != 'REFRIGERATOR':
            continue
        z0 = _local_z(obj, root)
        if abs(z0 - bay_bottom) > 1e-4:
            continue
        top = max(top or 0.0, z0 + cage_dims(obj)[2])
    if top is None:
        return
    part = GeoNodeCutpart(back)
    z0 = back.location.z
    z1 = z0 + part.get_input('Length')
    if top <= z0 + 1e-6 or top >= z1 - 1e-6:
        return
    back.location.z = top
    part.set_input('Length', z1 - top)


# ---------------------------------------------------------------------------
# Below the bay: cage links and splitters
# ---------------------------------------------------------------------------
#
# Every cage under the bay takes its size from the cage above it: an insert
# fills its opening, an interior fills its insert, a splitter fills the bay
# or opening it divides. Splitters then hand each of their openings a share
# of that size from the calculator prompts the user edits. Parts inside an
# insert (fronts, pulls, drawer boxes, shelves) are still driven from the
# insert's dimensions, which are written here.

DIM_INPUTS = ('Dim X', 'Dim Y', 'Dim Z')

SPLITTER_VERTICAL_TAG = 'IS_FRAMELESS_SPLITTER_VERTICAL_CAGE'
SPLITTER_HORIZONTAL_TAG = 'IS_FRAMELESS_SPLITTER_HORIZONTAL_CAGE'

# A child carrying one of these is sized from its parent cage.
CAGE_LINK_TAGS = (
    SPLITTER_VERTICAL_TAG,
    SPLITTER_HORIZONTAL_TAG,
    'IS_FRAMELESS_OPENING_CAGE',
    'IS_FRAMELESS_INTERIOR_CAGE',
)

# Index of an opening or splitter board within its splitter, top to bottom
# or left to right, counted from 1.
SPLIT_INDEX_KEY = 'hb_split_index'

_SPLIT_LEGACY_NAME = re.compile(
    r'^(Opening|Section|Vertical Splitter|Horizontal Splitter|Interior Divider) (\d+)$')
_SPLIT_OPENING_NAMES = ('Opening', 'Section')

INTERIOR_SPLITTER_VERTICAL_TAG = 'IS_FRAMELESS_INTERIOR_SPLITTER_VERTICAL'
INTERIOR_SPLITTER_HORIZONTAL_TAG = 'IS_FRAMELESS_INTERIOR_SPLITTER_HORIZONTAL'

# Array modifier carrying a shelf interior's repeated shelf.
SHELF_ARRAY_MOD = 'Qty'


def is_cage_link(obj):
    return any(obj.get(tag) for tag in CAGE_LINK_TAGS)


def cage_dims(cage_obj):
    cage = GeoNodeCage(cage_obj)
    return (cage.get_input('Dim X'), cage.get_input('Dim Y'),
            cage.get_input('Dim Z'))


def clear_input_drivers(obj, names=DIM_INPUTS, location=False):
    """Drop the drivers on the named geometry-node inputs (and the object's
    location) while leaving any other driver on the object alone."""
    anim = obj.animation_data
    if anim is None:
        return
    paths = set()
    mod_name = obj.home_builder.mod_name if hasattr(obj, 'home_builder') else ''
    mod = obj.modifiers.get(mod_name) if mod_name else None
    if mod is not None and mod.node_group is not None:
        for name in names:
            item = mod.node_group.interface.items_tree.get(name)
            if item is not None:
                paths.add(hb_utils.gn_input_data_path(mod, item.identifier))
    for fcurve in list(anim.drivers):
        if fcurve.data_path in paths or (location and fcurve.data_path == 'location'):
            try:
                anim.drivers.remove(fcurve)
            except (RuntimeError, ReferenceError):
                pass
    if not anim.drivers and anim.action is None and not anim.nla_tracks:
        obj.animation_data_clear()


def tag_split_part(obj, role, index):
    obj[PART_ROLE_KEY] = role
    obj[SPLIT_INDEX_KEY] = index


def split_parts(splitter_obj):
    """``{(role, index): object}`` for a splitter's openings and boards."""
    parts = {}
    for child in splitter_obj.children:
        role = child.get(PART_ROLE_KEY)
        index = child.get(SPLIT_INDEX_KEY)
        if role not in ('OPENING', 'SPLITTER') or index is None:
            match = _SPLIT_LEGACY_NAME.match(child.name.split('.')[0])
            if match is None:
                continue
            role = 'OPENING' if match.group(1) in _SPLIT_OPENING_NAMES else 'SPLITTER'
            index = int(match.group(2))
        key = (role, int(index))
        if key not in parts:
            parts[key] = child
    return parts


def splitter_calculator(splitter_obj):
    calcs = splitter_obj.home_builder.calculators
    calc = calcs.get('Opening Calculator')
    if calc is None and len(calcs):
        calc = calcs[0]
    return calc


def solve_calculator(calc, total):
    """Share ``total`` among the calculator's prompts: fixed prompts keep
    their value, equal prompts split what is left. Returns the sizes in
    prompt order."""
    if calc.distance_obj is not None:
        clear_drivers(calc.distance_obj)
        calc.distance_obj.home_builder.calculator_distance = total
    fixed = sum(p.distance_value for p in calc.prompts if p.include and not p.equal)
    equal = [p for p in calc.prompts if p.equal]
    included = sum(1 for p in equal if p.include)
    if included:
        share = (total - fixed) / included
        for p in equal:
            p.distance_value = share if p.include else 0.0
    return [p.distance_value for p in calc.prompts]


# A vertical splitter can hold an opening by the height of the front that
# closes it instead of by the opening's own height.
SIZE_BY_FRONTS_KEY = 'Size By Fronts'


def front_height_keys(index):
    """(typed front height, opening height it last solved to) id-property
    names for one opening of a vertical splitter."""
    return 'Front Height %d' % index, 'Front Height %d Opening' % index


def opening_front_insert(opening_obj):
    """The insert whose fronts close ``opening_obj``, or None. An opening
    split side by side answers with its first front insert: the fronts
    across it share their top and bottom edges."""
    queue = list(opening_obj.children)
    while queue:
        child = queue.pop(0)
        if not is_cage_link(child):
            continue
        if 'Inset Front' in child and any(
                c.get('IS_CABINET_FRONT') for c in child.children):
            return child
        queue.extend(child.children)
    return None


def opening_front_overlay(opening_obj):
    """How much taller than its opening an opening's front stands (less
    than nothing for an inset front); None where no front closes it."""
    insert = opening_front_insert(opening_obj) if opening_obj else None
    if insert is None:
        return None
    top, bottom, _left, _right = front_overlays(insert)
    return top + bottom


def _solve_front_heights(splitter_obj, parts, calc, total):
    """Share ``total`` among a vertical splitter's openings when some are
    held by front height: each of those gets its front height less the
    front's overlays, openings held by their own height keep it, and the
    rest share what is left so that their fronts come out equal. Returns
    the sizes in prompt order, or None when the splitter sizes by
    openings alone."""
    held = {}
    overlays = {}
    for i, p in enumerate(calc.prompts, 1):
        overlays[i] = opening_front_overlay(parts.get(('OPENING', i)))
        key, solved_key = front_height_keys(i)
        if key not in splitter_obj:
            continue
        solved = splitter_obj.get(solved_key)
        # An opening height typed since (or the opening put back on an
        # equal share) takes the opening over again, as does losing the
        # front.
        if overlays[i] is None or (solved is not None and (
                p.equal or abs(p.distance_value - float(solved)) > 1e-6)):
            del splitter_obj[key]
            if solved is not None:
                del splitter_obj[solved_key]
            continue
        held[i] = float(splitter_obj[key])
    if not held and not splitter_obj.get(SIZE_BY_FRONTS_KEY):
        return None

    if calc.distance_obj is not None:
        clear_drivers(calc.distance_obj)
        calc.distance_obj.home_builder.calculator_distance = total
    fixed = 0.0
    shared = []
    for i, p in enumerate(calc.prompts, 1):
        if i in held:
            p.equal = False
            p.distance_value = max(held[i] - overlays[i], 0.0)
            splitter_obj[front_height_keys(i)[1]] = p.distance_value
        if not p.equal:
            if p.include:
                fixed += p.distance_value
        elif p.include:
            shared.append(i)
        else:
            p.distance_value = 0.0
    if shared:
        front = (total - fixed
                 + sum(overlays[i] or 0.0 for i in shared)) / len(shared)
        for i in shared:
            calc.prompts[i - 1].distance_value = front - (overlays[i] or 0.0)
    return [p.distance_value for p in calc.prompts]


def _sink_split_board(splitter_obj, opening_above):
    """True for a front split board in a sink base that sits under the
    bowl: the bowl and trap need that space, so it is not built. The bowl
    sits behind a false front, or an opening whose front was taken off;
    only a working drawer or doors above the board keep it."""
    if splitter_obj.get(INTERIOR_SPLITTER_VERTICAL_TAG):
        return False
    root = cabinet_root(splitter_obj)
    if root is None or not (root.get('IS_SINK_CABINET')
                            or root.get('IS_COOKTOP_CABINET')):
        return False
    if opening_above is None:
        return False
    if any(o.get('False Front', False)
           for o in opening_above.children_recursive):
        return True
    return not any(o.get('IS_CABINET_FRONT') or o.get('IS_DRAWER_FRONT')
                   or o.get('IS_DOOR_FRONT') or o.get('IS_PULLOUT_FRONT')
                   for o in opening_above.children_recursive)


def _local_z_in(obj, ancestor, z):
    """Height ``z`` in ``obj``'s frame, measured in ``ancestor``'s frame.
    Built from the location / parent links the solve just wrote, so it
    does not wait for Blender to update matrix_world."""
    from mathutils import Vector
    point = Vector((0.0, 0.0, z))
    while obj is not None and obj is not ancestor:
        point = obj.matrix_parent_inverse @ obj.matrix_basis @ point
        obj = obj.parent
    return point.z if obj is ancestor else None


def _fit_sink_sub_front(splitter_obj, opening_above, board_z):
    """Under a sink's false front the sub front stands where the split
    board would be: from the top of the cabinet down to that board's
    bottom face. The doors below then half overlay the sub front just as
    they would the board (top reveal + false front + reveal + half
    overlay: 6 9/16 with a 6 false front). Only for a false front; a sink
    with full-height doors keeps its Sink Apron Width. True when the sub
    front was sized here."""
    if not any(o.get('False Front', False)
               for o in opening_above.children_recursive):
        return False
    root = cabinet_root(splitter_obj)
    if root is None or int(prompt(root, 'Base Top Construction', TOP_FULL)) != TOP_SINK:
        return False
    sub_front = carcass_parts(root).get('SINK_APRON')
    if sub_front is None:
        return False
    z = _local_z_in(splitter_obj, root, board_z)
    if z is None:
        return False
    height = GeoNodeCage(root).get_input('Dim Z') - z
    if height <= 0.0:
        return False
    GeoNodeCutpart(sub_front).set_input('Width', height)
    return True


def _holds_drawer(opening):
    """The opening holds a working drawer (not a false front)."""
    return opening is not None and any(
        o.get('IS_DRAWER_FRONT') and not o.get('False Front', False)
        for o in opening.children_recursive)


def _drawer_stretcher_board(splitter_obj, opening_above):
    """A front split board with a drawer over it, whatever is below
    (another drawer, or doors)."""
    if splitter_obj.get(INTERIOR_SPLITTER_VERTICAL_TAG):
        return False
    return _holds_drawer(opening_above)


def _stretcher_width(obj):
    root = cabinet_root(obj)
    if root is None:
        return inch(4)
    return float(prompt(root, 'Stretcher Width', inch(4)))


def _solve_splitter(splitter_obj, vertical):
    parts = split_parts(splitter_obj)
    calc = splitter_calculator(splitter_obj)
    if calc is None or not parts:
        return
    for (role, index), part_obj in parts.items():
        clear_drivers(part_obj)
        tag_split_part(part_obj, role, index)

    dim_x, dim_y, dim_z = cage_dims(splitter_obj)
    mt = float(prompt(splitter_obj, 'Material Thickness', inch(0.75)))
    count = len(calc.prompts)
    span = dim_z if vertical else dim_x
    # Each board is the thickness of the material it is cut from.
    boards_t = [board_material_thickness(parts.get(('SPLITTER', i)),
                                         splitter_obj, mt)
                for i in range(1, count + 1)]
    taken = sum(boards_t[:count - 1])
    sizes = None
    if vertical:
        sizes = _solve_front_heights(splitter_obj, parts, calc,
                                     span - taken)
    if sizes is None:
        sizes = solve_calculator(calc, span - taken)

    if vertical:
        # Openings run top to bottom; the last one sits on the floor of
        # the splitter whatever the sizes above it add up to.
        top = dim_z
        sub_front_fitted = False
        for i in range(1, count + 1):
            size = sizes[i - 1]
            bt = boards_t[i - 1]
            opening = parts.get(('OPENING', i))
            if opening is not None:
                z = 0.0 if i == count else top - size
                set_cage(opening, (0.0, 0.0, z), dim_x=dim_x, dim_y=dim_y,
                         dim_z=size)
            board = parts.get(('SPLITTER', i))
            if board is not None:
                # Under a sink's false front the bowl takes the space:
                # the split stays (the fronts keep their reveal) but no
                # fixed shelf is built there.
                # Under a drawer the board is a front stretcher, not a
                # full shelf: the drawer box needs nothing to sit on,
                # over another drawer or over doors.
                width = dim_y
                if _drawer_stretcher_board(splitter_obj, opening):
                    width = min(_stretcher_width(splitter_obj), dim_y)
                sink_split = _sink_split_board(splitter_obj, opening)
                set_part(board, (0.0, 0.0, top - size - bt), length=dim_x,
                         width=width, thickness=bt, visible=not sink_split)
                # A stacked split's board is a fixed shelf (or a
                # stretcher under a drawer): it wears the fixed colour.
                from . import finish_cues
                finish_cues.mark_fixed(board)
                if sink_split and not sub_front_fitted:
                    sub_front_fitted = _fit_sink_sub_front(
                        splitter_obj, opening, top - size - bt)
            top -= size + bt
    else:
        x = 0.0
        for i in range(1, count + 1):
            size = sizes[i - 1]
            bt = boards_t[i - 1]
            opening = parts.get(('OPENING', i))
            if opening is not None:
                set_cage(opening, (x, 0.0, 0.0), dim_x=size, dim_y=dim_y,
                         dim_z=dim_z)
            board = parts.get(('SPLITTER', i))
            if board is not None:
                # A board turned -90 about Y builds its thickness toward
                # -X unless mirrored; mirrored, it fills the gap between
                # this section and the next instead of eating into this
                # one. Dividers made before it was set are put right here.
                GeoNodeCutpart(board).set_input('Mirror Z', True)
                set_part(board, (x + size, 0.0, 0.0), length=dim_z,
                         width=dim_y, thickness=bt)
            x += size + bt
    # A board added after the cabinet was styled is painted as it is
    # made; the ones already painted are left alone.
    root = cabinet_root(splitter_obj)
    for (role, _i), board in parts.items():
        if role == 'SPLITTER' and board is not None:
            paint_new_parts(root, board)


def link_dims(parent_obj, child_obj, dims):
    """Where a linked child sits in its parent and how big it is. An
    interior behind an inset front starts behind the front, one in a
    blind corner reaches across behind the blind panel, and one behind
    an apron stops under it."""
    dim_x, dim_y, dim_z = dims
    if not child_obj.get('IS_FRAMELESS_INTERIOR_CAGE'):
        return (0.0, 0.0, 0.0), (dim_x, dim_y, dim_z)
    x = 0.0
    blind = blind_reach(parent_obj)
    if blind is not None:
        span, on_left, _panel_t = blind
        dim_x += span
        if on_left:
            x = -span
    offset = 0.0
    if parent_obj.get('Inset Front') and pie_cut_notch(parent_obj) is None:
        offset = float(prompt(parent_obj, 'Front Thickness', 0.0))
    if parent_obj.get('Add Apron'):
        # The interior stops under an apron behind the doors.
        from . import opening_apron
        dim_z -= opening_apron.panel_height(parent_obj, dim_z)
    return (x, offset, 0.0), (dim_x, dim_y - offset, dim_z)


# Stamped on an appliance model that an Appliance insert asked for, so it
# goes when the insert does (the opening changed to doors, say).
INSERT_APPLIANCE_KEY = 'HB_FROM_APPLIANCE_INSERT'


def _sync_opening_appliance(opening_obj):
    """An opening that houses an appliance model -- a refrigerator
    cabinet's bottom opening, or one holding an oven or microwave
    Appliance insert -- keeps that model sized to itself."""
    from ..common import appliance_geo
    kind = opening_obj.get('APPLIANCE_OPENING')
    from_insert = False
    if not kind:
        kind = next((c.get('APPLIANCE_KIND') for c in opening_obj.children
                     if c.get('APPLIANCE_KIND')), None)
        from_insert = bool(kind)
    if not kind:
        model = appliance_geo.opening_appliance(opening_obj)
        if model is not None and model.get(INSERT_APPLIANCE_KEY):
            for child in list(model.children_recursive):
                bpy.data.objects.remove(child, do_unlink=True)
            bpy.data.objects.remove(model, do_unlink=True)
        return
    proud = opening_obj.get('APPLIANCE_PROUD')
    seed = opening_obj.get('APPLIANCE_SEED')
    model = appliance_geo.sync_opening_appliance(
        opening_obj, kind,
        proud=float(proud) if proud is not None else None,
        seed=seed.to_dict() if hasattr(seed, 'to_dict') else seed)
    if from_insert and model is not None:
        model[INSERT_APPLIANCE_KEY] = True


def solve_cage_tree(cage_obj):
    """Size every cage under ``cage_obj`` from the cage above it."""
    dims = cage_dims(cage_obj)
    for child in list(cage_obj.children):
        if not is_cage_link(child):
            continue
        loc, child_dims = link_dims(cage_obj, child, dims)
        clear_input_drivers(child, DIM_INPUTS, location=True)
        set_cage(child, loc, *child_dims)
        if child.get(SPLITTER_VERTICAL_TAG) or child.get(SPLITTER_HORIZONTAL_TAG):
            _solve_splitter(child, bool(child.get(SPLITTER_VERTICAL_TAG)))
            for (role, _index), opening in split_parts(child).items():
                if role == 'OPENING':
                    solve_cage_tree(opening)
                    _sync_opening_appliance(opening)
        elif child.get('IS_FRAMELESS_INTERIOR_CAGE'):
            solve_interior_parts(child)
            solve_cage_tree(child)
        else:
            solve_insert_parts(child)
            solve_cage_tree(child)
    # Catalog accessories kept on this cage, built once its fronts and
    # interior are in place. Imported here for the same reason as
    # interior_items below.
    from . import opening_accessories
    opening_accessories.solve(cage_obj)


# ---------------------------------------------------------------------------
# Interiors: shelves and interior splitters
# ---------------------------------------------------------------------------

# On a shelf interior: True while the shelf count follows the opening's
# height and depth, False once someone has typed a count of their own.
SHELF_QTY_AUTO_KEY = 'SHELF_QTY_AUTO'


def table_shelf_quantity(dim_y, dim_z):
    """The catalog shelf count for an opening this deep and this tall."""
    from ..face_frame import solver_face_frame
    return solver_face_frame.auto_shelf_qty(dim_z, dim_y)


def _earlier_default_shelf_quantity(dim_y, dim_z):
    """The count new shelf interiors were seeded with before the catalog
    table (never fewer than one shelf)."""
    h = dim_z / inch(1.0)
    steps = (20, 32, 44) if dim_y / inch(1.0) <= 18 else (28, 40, 52)
    return 1 + sum(1 for step in steps if h > step)


def shelf_quantity(interior_obj, dim_y, dim_z):
    """The interior's shelf count. While it follows the opening, the
    count is re-read from the catalog table, so resizing the opening
    changes it; a count someone typed holds. An interior from before the
    setting existed follows the opening when its count is still the one
    it was seeded with."""
    qty = int(prompt(interior_obj, 'Shelf Quantity', 1))
    auto = interior_obj.get(SHELF_QTY_AUTO_KEY)
    table = table_shelf_quantity(dim_y, dim_z)
    if auto is None:
        auto = qty in (table, _earlier_default_shelf_quantity(dim_y, dim_z))
        interior_obj[SHELF_QTY_AUTO_KEY] = bool(auto)
    if auto and qty != table:
        interior_obj['Shelf Quantity'] = table
        qty = table
    return qty


def is_absent_shelf(obj):
    """True for the shelf part of an interior with no shelves. The part
    stays in the cabinet, hidden, for the day the count goes up."""
    if obj.get(PART_ROLE_KEY) != 'SHELF' or obj.modifiers.get(SHELF_ARRAY_MOD) is None:
        return False
    parent = obj.parent
    return (parent is not None and 'Shelf Quantity' in parent
            and int(prompt(parent, 'Shelf Quantity', 1)) <= 0)


def _solve_shelves(interior_obj):
    """One shelf part arrayed up the interior at equal spacing."""
    shelf = None
    for child in interior_obj.children:
        if child.get('IS_FRAMELESS_INTERIOR_PART') and child.modifiers.get(SHELF_ARRAY_MOD) is not None:
            shelf = child
            break
    if shelf is None:
        return
    clear_drivers(shelf)
    shelf[PART_ROLE_KEY] = 'SHELF'
    dim_x, dim_y, dim_z = cage_dims(interior_obj)
    mt = board_material_thickness(
        shelf, interior_obj,
        float(prompt(interior_obj, 'Material Thickness', inch(0.75))))
    depth = dim_y
    if pie_cut_notch(interior_obj) is not None:
        # Counted at the depth of a wing, not of the whole corner.
        root = cabinet_root(interior_obj)
        depth = min(float(prompt(root, 'Left Depth', dim_y)),
                    float(prompt(root, 'Right Depth', dim_y)))
    qty = shelf_quantity(interior_obj, depth, dim_z)
    clip_gap = float(prompt(interior_obj, 'Shelf Clip Gap', inch(0.0625)))
    setback = float(prompt(interior_obj, 'Shelf Setback', inch(0.25)))
    blind = blind_reach(interior_obj.parent)
    if blind is not None:
        # One shelf runs behind the doors and the blind panel alike, so
        # it stands back far enough to clear the panel.
        setback += blind[2]
    pocket_l, pocket_r = pocket_sides(interior_obj.parent)
    if pocket_l or pocket_r:
        # Retracting doors: the shelves stop short of the pockets and
        # stand back from the front.
        setback = max(setback, POCKET_FRONT)
    pocket_l = POCKET_WIDTH if pocket_l else 0.0
    pocket_r = POCKET_WIDTH if pocket_r else 0.0
    if pie_cut_notch(interior_obj) is not None:
        # The shelf runs the whole L: the near edge of its box is the
        # left wing's side board, and the doors are cleared by the notch.
        setback = clip_gap
    spacing = (dim_z - mt * qty) / (qty + 1)
    # A quantity of zero means no shelves, which the array's own minimum
    # of one could not express.
    set_part(shelf, (clip_gap + pocket_l, setback, spacing),
             length=dim_x - clip_gap * 2.0 - pocket_l - pocket_r,
             width=dim_y - setback, thickness=mt, visible=qty > 0)
    set_array(shelf, SHELF_ARRAY_MOD, qty, spacing + mt)
    corner = diagonal_corner_root(interior_obj)
    if corner is not None:
        _corner_shelf(corner, interior_obj, shelf, spacing)


def _solve_section_parts(section_obj):
    """A section's own shelf sits mid-height and spans the section."""
    dim_x, dim_y, dim_z = cage_dims(section_obj)
    for child in section_obj.children:
        if not child.get('IS_FRAMELESS_INTERIOR_PART'):
            continue
        clear_drivers(child)
        child[PART_ROLE_KEY] = 'SECTION_SHELF'
        part = GeoNodeCutpart(child)
        child.location.z = dim_z / 2.0
        part.set_input('Length', max(dim_x, 0.0))
        part.set_input('Width', max(dim_y - 0.025, 0.0))


def solve_interior_parts(interior_obj):
    """Place the parts of one interior cage."""
    if interior_obj.get(INTERIOR_SPLITTER_VERTICAL_TAG) or interior_obj.get(INTERIOR_SPLITTER_HORIZONTAL_TAG):
        _solve_splitter(interior_obj, bool(interior_obj.get(INTERIOR_SPLITTER_VERTICAL_TAG)))
        for (role, _index), section in split_parts(interior_obj).items():
            if role == 'OPENING':
                _solve_section_parts(section)
                # A section may hold an interior of its own.
                solve_cage_tree(section)
    elif interior_obj.get('IS_FRAMELESS_ITEMS_INTERIOR'):
        # Imported here: interior_items reads the face frame item rules,
        # and the face frame library imports this module while loading.
        from . import interior_items
        interior_items.solve(interior_obj)
    elif interior_obj.get('IS_FRAMELESS_SHOE_SHELVES'):
        from . import closet_parts
        closet_parts.solve_shoe_shelves(interior_obj)
    elif 'Shelf Quantity' in interior_obj:
        _solve_shelves(interior_obj)
    # Any interior can carry a row of coat hooks on its back wall.
    from . import closet_parts
    closet_parts.solve_hooks(interior_obj)


# ---------------------------------------------------------------------------
# Inserts: fronts, pulls, drawer boxes
# ---------------------------------------------------------------------------
#
# An insert (doors, drawer, pullout, false front, flip-up door, appliance)
# is an opening cage carrying the front prompts. Its fronts overlay the
# cage by the reveal rules, each front carries its pull, and a drawer or
# pullout front carries its drawer box.

OVERLAY_EMPTY_NAME = 'Overlay Prompt Obj'

# Door Swing prompt: index into ["Left", "Right", "Double"].
SWING_LEFT, SWING_RIGHT, SWING_DOUBLE = 0, 1, 2

# Pull Location prompt: index into ["Base", "Tall", "Upper"].
PULL_BASE, PULL_TALL, PULL_UPPER = 0, 1, 2

_DOOR_ROLE_BY_NAME = {'Left Door': 'LEFT_DOOR', 'Right Door': 'RIGHT_DOOR'}


# A typed overlay on one side of one opening: present only while the
# side is overridden, and it wins over the half / full overlay there.
TYPED_OVERLAY_KEYS = ('Typed Overlay Top', 'Typed Overlay Bottom',
                      'Typed Overlay Left', 'Typed Overlay Right')


# An upper whose bottom sits below this rests on the countertop (a hutch
# or appliance garage); nothing hangs under it for its doors to cover.
LIGHT_RAIL_MIN_MOUNT = inch(42.0)
LIGHT_RAIL_STAMP = 'HB_LIGHT_RAIL_DOORS'


def _room_light_rail(scene):
    """The room's light rail height while its doors are set to cover it,
    else 0."""
    hb = getattr(scene, 'home_builder', None)
    if hb is None or not getattr(hb, 'molding_light_rail_doors_cover', False):
        return 0.0
    return max(float(getattr(hb, 'molding_light_rail_height', 0.0) or 0.0),
               0.0)


def _bottom_row_cabinet(insert_obj, root):
    """The outermost cabinet holding ``insert_obj`` (a stacked upper
    nests one cabinet in another) when the opening is in its bottom row,
    else None."""
    # Height of the opening over the bottom of the outermost cabinet;
    # a panel applied under a cabinet lifts its box by the panel.
    z = 0.0
    lift = 0.0
    obj = insert_obj
    outer = root
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            outer = obj
            lift += under_box_height(obj)
            if not (obj.parent is not None
                    and cabinet_root(obj.parent) is not None):
                break
        z += obj.location.z
        obj = obj.parent
    bottom = float(prompt(insert_obj, 'Bottom Thickness', inch(0.75)))
    if z > bottom + lift + inch(0.0625):
        return None                 # an opening further up the cabinet
    return outer


def light_rail_door_drop(insert_obj):
    """How far a front reaches below its cabinet to cover the room's
    light rail: the rail height on the bottom row of a hung upper
    cabinet, 0 everywhere else."""
    root = cabinet_root(insert_obj)
    if root is None or root.get('CABINET_TYPE') != 'UPPER':
        return 0.0
    scenes = root.users_scene
    drop = _room_light_rail(scenes[0]) if scenes else 0.0
    if drop <= 0.0:
        return 0.0
    outer = _bottom_row_cabinet(insert_obj, root)
    if outer is None or outer.location.z < LIGHT_RAIL_MIN_MOUNT:
        return 0.0
    return drop


def finished_bottom_door_drop(insert_obj):
    """How far a front reaches below its opening's bottom board to cover
    the front edge of a panel applied under its cabinet: the panel's
    thickness on the bottom row, 0 where there is no panel or the
    cabinet's fronts are set to stop above it."""
    root = cabinet_root(insert_obj)
    fb = finished_bottom_thickness(root)
    lv = light_valance_thickness(root)
    drop = 0.0
    if lv > 0.0 and bool(root.get(LV_DOORS_COVER_KEY, True)):
        # Down over the valance means over the panel above it too.
        drop = fb + lv
    elif fb > 0.0 and bool(root.get(FB_DOORS_COVER_KEY, True)):
        drop = fb
    if drop <= 0.0:
        return 0.0
    if _bottom_row_cabinet(insert_obj, root) is None:
        return 0.0
    return drop


def apply_room_light_rail(scene):
    """Re-solve the room's upper cabinets when its light rail door cover
    has changed since they were last solved for it. Returns how many."""
    drop = _room_light_rail(scene)
    if abs(float(scene.get(LIGHT_RAIL_STAMP, 0.0)) - drop) < 1e-7:
        return 0
    scene[LIGHT_RAIL_STAMP] = drop
    uppers = [obj for obj in scene.objects
              if obj.get('IS_FRAMELESS_CABINET_CAGE')
              and obj.get('CABINET_TYPE') == 'UPPER']
    if uppers:
        solve_roots(uppers)
    return len(uppers)


def front_overlays(insert_obj):
    """(top, bottom, left, right) overlay of a front on its opening.

    Inset fronts sit inside the opening by the inset reveal; a half
    overlay splits the neighbouring board with the front next door; a
    full overlay covers the board less the reveal. A side with a typed
    overlay takes that value instead (not on an inset front). The bottom
    of a hung upper's lowest fronts also takes a panel applied under the
    cabinet, and the room's light rail, where its doors are set to cover
    them.
    """
    inset = bool(insert_obj.get('Inset Front', False))
    inset_reveal = float(prompt(insert_obj, 'Inset Reveal', inch(0.125)))
    gap = float(prompt(insert_obj, 'Vertical Gap', inch(0.125)))
    left_board, right_board = side_board_thickness(insert_obj)
    boards = {'Left Thickness': left_board, 'Right Thickness': right_board}

    def overlay(half_key, thickness_key, reveal_key, reveal_default):
        if inset:
            return -inset_reveal
        typed = insert_obj.get(half_key.replace('Half', 'Typed'))
        if typed is not None:
            return float(typed)
        thickness = boards.get(thickness_key)
        if thickness is None:
            thickness = float(prompt(insert_obj, thickness_key, inch(0.75)))
        if insert_obj.get(half_key, False):
            return (thickness - gap) / 2.0
        return thickness - float(prompt(insert_obj, reveal_key, reveal_default))

    bottom = overlay('Half Overlay Bottom', 'Bottom Thickness',
                     'Bottom Reveal', 0.0)
    if not inset and insert_obj.get('Typed Overlay Bottom') is None:
        bottom += (finished_bottom_door_drop(insert_obj)
                   + light_rail_door_drop(insert_obj))
    return (overlay('Half Overlay Top', 'Top Thickness', 'Top Reveal', inch(0.0625)),
            bottom,
            overlay('Half Overlay Left', 'Left Thickness', 'Left Reveal', inch(0.0625)),
            overlay('Half Overlay Right', 'Right Thickness', 'Right Reveal', inch(0.0625)))


def _front_role(child):
    role = child.get(PART_ROLE_KEY)
    if role in ('LEFT_DOOR', 'RIGHT_DOOR', 'FRONT'):
        return role
    if child.get('IS_DOOR_FRONT') and not child.get('IS_FLIP_UP_DOOR'):
        return _DOOR_ROLE_BY_NAME.get(child.name.split('.')[0], 'FRONT')
    return 'FRONT'


def _pull_x(front_obj, length, pull_len):
    """Height of the pull up the front for door-style pull locations."""
    location = int(prompt(front_obj, 'Pull Location', PULL_BASE))
    if location == PULL_BASE:
        # Measured from the top of the door to the top of the pull.
        return length - float(prompt(front_obj, 'Base Pull Vertical Location', 0.0)) - pull_len / 2.0
    if location == PULL_TALL:
        return float(prompt(front_obj, 'Tall Pull Vertical Location', 0.0)) + pull_len / 2.0
    return float(prompt(front_obj, 'Upper Pull Vertical Location', 0.0)) + pull_len / 2.0


def _solve_pull(front_obj, pull_obj, length, width, thickness, hidden):
    clear_drivers(pull_obj)
    pull_obj[PART_ROLE_KEY] = 'PULL'
    pull_len = float(prompt(front_obj, 'Pull Length', 0.0))
    if front_obj.get('IS_FLIP_UP_DOOR'):
        x = float(prompt(front_obj, 'Pull Vertical Location', 0.0))
        y = -width / 2.0
    elif front_obj.get('IS_DRAWER_FRONT'):
        if front_obj.get('Center Pull', False):
            x = length / 2.0
        else:
            x = length - float(prompt(front_obj, 'Handle Horizontal Location', 0.0)) - pull_len / 2.0
        y = -width / 2.0
    elif front_obj.get('IS_PULLOUT_FRONT'):
        x = _pull_x(front_obj, length, pull_len)
        y = -width / 2.0
    else:
        x = _pull_x(front_obj, length, pull_len)
        offset = float(prompt(front_obj, 'Handle Horizontal Location', 0.0))
        try:
            mirrored = bool(GeoNodeCutpart(front_obj).get_input('Mirror Y'))
        except Exception:
            mirrored = False
        y = -width + offset if mirrored else width - offset
    pull_obj.location = (x, y, thickness)
    pull_obj.hide_viewport = hidden
    pull_obj.hide_render = hidden


DRAWER_BOX_PARAMETRIC = 'PARAMETRIC'


def _drawer_box_system():
    """The room's Drawer Box pick (Options > Drawer Boxes)."""
    props = getattr(bpy.context.scene, 'hb_frameless', None)
    return getattr(props, 'drawer_box_system', DRAWER_BOX_PARAMETRIC)


def drawer_box_system(opening_obj):
    """The system one drawer's box is built to: its own Construction pick
    when it has one, else the room's. A pick that names no bought system
    is a wood box; a room that sizes boxes to the drawer already draws
    those, and a room without boxes stays without."""
    room = _drawer_box_system()
    if room == 'NONE':
        return room
    from ... import accessory_registry
    from . import interior_items
    code = getattr(interior_items.item_props(opening_obj),
                   'drawer_box_construction', '')
    if not code:
        return room
    entry = accessory_registry.lookup('drawer_box_construction', code)
    if entry is None:
        return room
    return entry.get('box_system') or (
        room if room == DRAWER_BOX_PARAMETRIC else 'WOOD')


# What a parametric box is built from (GeoNodeDrawerBox.create), put
# back when a box leaves a bought system so it does not keep that
# system's boards and finish.
_PARAMETRIC_BOX_INPUTS = (
    ("Material Thickness", inch(0.625)),
    ("Bottom Thickness", inch(0.25)),
    ("Drawer Bottom Z Location", inch(0.5)),
    ("Material", None),
    ("Side Material", None),
    ("Use Side Material", False),
    ("Side Outset", 0.0),
    ("Side Thickness", 0.0),
    ("Side Height Reduce", 0.0),
)


def _style_drawer_box(box_obj, system):
    """Boards and finish for the box: the closet library's for a bought
    system or wood box, the parametric box's own otherwise."""
    from ...hb_types import GeoNodeObject
    gb = GeoNodeObject(box_obj)
    if system is not None:
        from ..closets import drawer_boxes_closets as boxes
        boxes.style_box(gb, system)
        if system == 'WOOD':
            # A cabinet's dovetail box shows its maple; the closet
            # library draws its own in White.
            from ..face_frame import accessory_materials
            maple = accessory_materials.get('MAPLE')
            if maple is not None:
                gb.set_input('Material', maple)
        return
    for socket, value in _PARAMETRIC_BOX_INPUTS:
        try:
            gb.set_input(socket, value)
        except Exception:
            pass


# A height / depth picked for one drawer's box (meters, on the drawer
# front). Absent or 0 = the size the system picks for the opening.
BOX_HEIGHT_KEY = 'hb_box_height'
BOX_DEPTH_KEY = 'hb_box_depth'


def _picked_box_size(front_obj, system, box_h, box_d, tag, clear_h, depth):
    """The box size with this drawer's own height / depth picks applied:
    (box_h, box_d, tag, warning). A pick that is not one of the system's
    standard sizes is ignored; one that is bigger than the opening or the
    cabinet is built as picked and says so in the warning."""
    from ..closets import drawer_boxes_closets as boxes
    heights, depths = boxes.standard_sizes(system)
    pick_h = float(front_obj.get(BOX_HEIGHT_KEY, 0.0) or 0.0)
    pick_d = float(front_obj.get(BOX_DEPTH_KEY, 0.0) or 0.0)
    near = inch(0.01)
    pick_h = next((v for v in heights if abs(v - pick_h) < near), None)
    pick_d = next((v for v in depths if abs(v - pick_d) < near), None)
    if pick_h is None and pick_d is None:
        return box_h, box_d, tag, ''
    box_h = pick_h if pick_h is not None else box_h
    box_d = pick_d if pick_d is not None else box_d
    if system != 'WOOD':
        tag = "%s %s" % (boxes.size_label(system, box_h, True),
                         boxes.size_label(system, box_d, False))
    warning = ''
    if pick_h is not None and box_h > clear_h + inch(0.001):
        warning = "Drawer Box Too Tall for the Opening"
    elif pick_d is not None and box_d > depth + inch(0.001):
        warning = "Drawer Box Too Deep for the Cabinet"
    return box_h, box_d, tag, warning


def _solve_drawer_box(front_obj, box_obj, insert_obj, length, width,
                      overlays, hidden):
    clear_drivers(box_obj)
    box_obj[PART_ROLE_KEY] = 'DRAWER_BOX'
    top, bottom, left, right = overlays
    side = float(prompt(front_obj, 'Drawer Box Side Clearance', inch(0.5)))
    top_clr = float(prompt(front_obj, 'Drawer Box Top Clearance', inch(0.75)))
    rear = float(prompt(front_obj, 'Drawer Box Rear Clearance', inch(1.0)))
    bottom_clr = float(prompt(front_obj, 'Drawer Box Bottom Clearance', inch(0.5)))
    depth = cage_dims(insert_obj)[1]
    dims = (max(width - left - right - side * 2.0, 0.0),
            max(depth - rear, 0.0),
            max(length - top - bottom - top_clr - bottom_clr, 0.0))
    location = (bottom + bottom_clr, -left - side, 0.0)
    system = drawer_box_system(insert_obj)
    for key in ('hb_drawer_box_type', 'hb_drawer_box_size',
                'hb_box_warning', 'hb_open_height'):
        if key in box_obj:
            del box_obj[key]
    styled = None
    if system == 'NONE':
        hidden = True
    elif system != DRAWER_BOX_PARAMETRIC:
        # A bought system (or standard wood boxes) is built exactly the
        # way the closet library builds one: the system's standard size
        # for the clear opening the front covers, the closet's wood box
        # deducts where a wood box falls short of a standard, the
        # system's side gap and floor stand-off (giving way when the
        # opening is tighter than it), its board thicknesses and finish,
        # and the warning that says when a size cannot be bought.
        from ..closets import drawer_boxes_closets as boxes
        from ..closets import const_closets
        clear_h = max(length - top - bottom, 0.0)
        clear_w = max(width - left - right, 0.0)
        wood_h = max(clear_h - const_closets.DRAWER_BOX_HEIGHT_DEDUCT,
                     inch(2.0))
        wood_d = max(depth - const_closets.DRAWER_BOX_DEPTH_DEDUCT,
                     inch(2.0))
        sized = boxes.size_box(system, clear_h, depth, wood_h, wood_d)
        if sized is not None:
            box_h, box_d, tag = sized
            box_h, box_d, tag, picked_warning = _picked_box_size(
                front_obj, system, box_h, box_d, tag, clear_h, depth)
            gap = boxes.side_gap(system)
            room = max(clear_h, inch(1.0))
            lift = min(boxes.floor_gap(system), max(0.0, room - box_h))
            dims = (max(clear_w - gap * 2.0, inch(2.0)), box_d, box_h)
            location = (bottom + lift, -left - gap, 0.0)
            box_obj['hb_drawer_box_type'] = system
            box_obj['hb_drawer_box_size'] = tag
            box_obj['hb_open_height'] = clear_h
            warning = (picked_warning
                       or boxes.box_warning(system, clear_h, depth, wood_d))
            if warning:
                box_obj['hb_box_warning'] = warning
            styled = boxes
    set_cage(box_obj, location, *dims)
    _style_drawer_box(box_obj, system if styled is not None else None)
    box_obj.hide_viewport = hidden
    box_obj.hide_render = hidden
    # The box construction pick and the inserts inside the box.
    from . import interior_items
    interior_items.solve_drawer_inserts(insert_obj, box_obj, dims, hidden)
    return _solve_drawer_slides(box_obj, system, dims, -left - location[1],
                                location[0] - bottom)


def _solve_drawer_slides(box_obj, system, dims, gap, drop):
    """Slides for one box, while the project shows them: the half that
    rides it is placed, the half that stays with the cabinet is returned
    in the front's space. A Metabox runs on its own steel sides."""
    from ..common import drawer_slides
    if (not drawer_slides.shown() or box_obj.hide_viewport
            or system == 'METABOX'):
        drawer_slides.clear(box_obj)
        return []
    from ...hb_types import GeoNodeObject
    bought = system not in (DRAWER_BOX_PARAMETRIC, 'WOOD')
    riding, fixed = drawer_slides.parts(
        dims, gap, drop, box_obj.get('DRAWER_SLIDES_NAME') or '',
        GeoNodeObject(box_obj).get_input('Material Thickness'),
        # A bought box is as deep as the slide it comes with.
        dims[1] if bought else None)
    drawer_slides.place(box_obj, riding, box_obj)
    return drawer_slides.moved(fixed, box_obj.matrix_basis)


# Retracting (pocket) doors: they open, then slide back into pockets
# along the hinge sides. The pockets take interior width off each hinged
# side and hold what is inside back from the front.
DOOR_MECHANISM_KEY = 'Door Mechanism'
MECH_STANDARD, MECH_RETRACTING = 0, 1
POCKET_WIDTH = inch(3.25)
POCKET_FRONT = inch(3.0)
POCKET_CLEARANCE = inch(0.25)


def pocket_sides(insert_obj):
    """(left, right): which sides of a door insert carry a pocket."""
    if (insert_obj is None
            or int(prompt(insert_obj, DOOR_MECHANISM_KEY, MECH_STANDARD)) != MECH_RETRACTING
            or 'Door Swing' not in insert_obj
            or pie_cut_notch(insert_obj) is not None):
        return False, False
    swing = int(prompt(insert_obj, 'Door Swing', SWING_DOUBLE))
    return swing in (SWING_LEFT, SWING_DOUBLE), swing in (SWING_RIGHT, SWING_DOUBLE)


def _solve_pocket_panels(insert_obj, dim_x, dim_y, dim_z):
    """The panel that closes each pocket off from the cabinet's inside,
    made when the doors retract and taken away when they don't."""
    left, right = pocket_sides(insert_obj)
    mt = float(prompt(insert_obj, 'Left Thickness', inch(0.75)))
    existing = {c.get(PART_ROLE_KEY): c for c in insert_obj.children
                if c.get(PART_ROLE_KEY) in ('POCKET_PANEL_LEFT', 'POCKET_PANEL_RIGHT')}
    for role, wanted, x, mirror in (
            ('POCKET_PANEL_LEFT', left, POCKET_WIDTH - mt, True),
            ('POCKET_PANEL_RIGHT', right, dim_x - POCKET_WIDTH + mt, False)):
        part = existing.get(role)
        if not wanted:
            if part is not None:
                bpy.data.objects.remove(part, do_unlink=True)
            continue
        if part is None:
            from . import types_frameless
            import math as _math
            cp = types_frameless.CabinetPart()
            cp.create('Pocket Panel')
            part = cp.obj
            part.parent = insert_obj
            part[PART_ROLE_KEY] = role
            part['Finish Top'] = False
            part['Finish Bottom'] = False
            part.rotation_euler = (0.0, _math.radians(-90.0), 0.0)
            cp.set_input('Mirror Z', mirror)
            root = cabinet_root(insert_obj)
            if root is not None:
                _paint_interior(root, part)
        set_part(part, (x, 0.0, 0.0), length=dim_z, width=dim_y, thickness=mt)


def _paint_interior(root, part_obj):
    from ... import hb_project
    styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
    if not len(styles):
        return
    index = root.get('CABINET_STYLE_INDEX', 0)
    style = styles[index] if 0 <= index < len(styles) else styles[0]
    if root.get('Finished Interior', False):
        face, _ = style.get_finish_material()
    else:
        face, _ = style.get_interior_material()
    edge, _front_edge = style.get_edge_materials()
    part = GeoNodeCutpart(part_obj)
    for name, mat in (('Top Surface', face), ('Bottom Surface', face)):
        try:
            part.set_input(name, mat)
        except Exception:
            pass
    from . import edgebanding_frameless
    if edgebanding_frameless.is_loose_shelf(part_obj):
        edge = style.get_shelf_edge_material(
            bool(root.get('Finished Interior', False)))
    edgebanding_frameless.apply_edges(part_obj, edge)


def paint_new_parts(root, top):
    """Paint the cutparts under ``top`` that were made after the cabinet
    was styled (a fixed shelf or division added later, and the shelves
    of its new sections) the way the style painted the rest: interior
    faces and the cabinet banding on the edges their rule bands. A part
    with no material is left out of the cut list, so a part is never
    left bare (the closet library paints its new shelves the same way).
    Parts that already carry a material are left as they are."""
    if root is None or top is None:
        return
    for obj in [top] + list(top.children_recursive):
        if 'CABINET_PART' not in obj or obj.get('IS_CABINET_FRONT'):
            continue
        try:
            if GeoNodeCutpart(obj).get_input('Top Surface') is not None:
                continue
        except Exception:
            continue
        _paint_interior(root, obj)


# How far an insert's fronts are open, 0 closed to 1 fully open. Written
# by the open mode and the Open / Close command; an insert that never had
# it set is left exactly as the solver always placed it.
OPEN_KEY = 'Open Amount'
DOOR_MAX_SWING = math.radians(90.0)
# A sink false front made a tilt-out (Tilt Out on its opening): it tips
# forward on its bottom edge, the tray hanging behind it.
TILT_OUT_KEY = 'Tilt Out'
TILT_OUT_FRONT_TAG = 'IS_TILT_OUT_FRONT'
TILT_OUT_MAX = math.radians(20.0)
# Clearance a drawer keeps at full extension.
DRAWER_OPEN_CLEARANCE = inch(1.0)
# Rotation every door front is built with (length up, thickness forward).
_FRONT_ROTATION = (math.radians(90.0), math.radians(-90.0), 0.0)


def open_amount(insert_obj):
    return min(max(float(prompt(insert_obj, OPEN_KEY, 0.0)), 0.0), 1.0)


def _open_front(front_obj, role, amount, thickness, length, travel,
                retract=None):
    """Move one closed front to its open position. Drawers and pullouts
    slide forward; doors swing 90 degrees on a hinge line at the front
    face of the hinge edge, which keeps every point of the door on its
    own side of that line; a flip-up door swings up on its top edge."""
    x, y, z = front_obj.location
    if front_obj.get(TILT_OUT_FRONT_TAG):
        # Tips forward on the front face of its bottom edge.
        rot = Matrix.Rotation(amount * TILT_OUT_MAX, 3, 'X')
        pivot = Vector((x, y - thickness, z))
        front_obj.rotation_euler = (rot @ Euler(_FRONT_ROTATION).to_matrix()).to_euler('XYZ')
        front_obj.location = pivot + rot @ Vector((0.0, thickness, 0.0))
        return
    if front_obj.get('IS_DRAWER_FRONT') or front_obj.get('IS_PULLOUT_FRONT'):
        front_obj.location.y = y - amount * travel
        return
    if role == 'LEFT_DOOR':
        axis, angle = 'Z', -amount * DOOR_MAX_SWING
        pivot, offset = Vector((x, y - thickness, z)), Vector((0.0, thickness, 0.0))
    elif role == 'RIGHT_DOOR':
        axis, angle = 'Z', amount * DOOR_MAX_SWING
        pivot, offset = Vector((x, y - thickness, z)), Vector((0.0, thickness, 0.0))
    elif front_obj.get('IS_FLIP_UP_DOOR'):
        axis, angle = 'X', -amount * DOOR_MAX_SWING
        pivot = Vector((x, y - thickness, z + length))
        offset = Vector((0.0, thickness, -length))
    else:
        return
    slide = Vector((0.0, 0.0, 0.0))
    if retract is not None and axis == 'Z':
        # A retracting door swings open in the first half of its travel
        # and slides back into its pocket in the second.
        swing_part = min(amount * 2.0, 1.0)
        slide_part = max(amount * 2.0 - 1.0, 0.0)
        angle = (-1.0 if role == 'LEFT_DOOR' else 1.0) * swing_part * DOOR_MAX_SWING
        shift_x, depth = retract
        slide = Vector((shift_x * slide_part, depth * slide_part, 0.0))
    rot = Matrix.Rotation(angle, 3, axis)
    front_obj.rotation_euler = (rot @ Euler(_FRONT_ROTATION).to_matrix()).to_euler('XYZ')
    front_obj.location = pivot + rot @ offset + slide


def _hang_doors(insert_obj, overlays, closed_doors, swing):
    """Concealed hinges on the doors of one insert, while the project
    shows them. Pocket doors, and doors on an angled front, are left
    without."""
    from ..common import door_hinges
    if not door_hinges.shown():
        return
    pockets = pocket_sides(insert_obj)
    angled = (angled_front_placement(insert_obj) is not None
              or pie_cut_notch(insert_obj) is not None)
    arms, hung = [], None
    for door, role, closed, length, width in closed_doors:
        left = role == 'LEFT_DOOR'
        shown = swing in (SWING_DOUBLE, SWING_LEFT if left else SWING_RIGHT)
        if not shown or angled or pockets[0 if left else 1]:
            door_hinges.clear(door)
            continue
        arms += door_hinges.fit(door, 'ORIGIN', left, length, width,
                                overlays[2 if left else 3], closed)
        hung = door
    door_hinges.place_arms(insert_obj, arms, hung)


def _corner_doors_fold(obj, swing):
    """Whether a pie-cut corner's two doors are hinged to each other: they
    open as one, and are not fixed to the susans of a revolving set."""
    root = cabinet_root(obj)
    interior = str(root.get(CORNER_INTERIOR_KEY, '') or '') if root else ''
    return swing != SWING_DOUBLE and not interior.endswith('_REVOLVING')


def _place_pie_cut_door(insert_obj, front_obj, role, notch, dims, overlays,
                        length, thickness, swing):
    """A door of a pie-cut corner's bay, on its own face: the left door
    on the left wing, the right door on the right wing, meeting at the
    inside corner. Hinged left or right the two are one L-shaped door on
    the hinge of that wing's outer end; as a pair each is hinged at its
    own outer end. The L-shaped door folds on hinges at the corner, so
    both of its doors stop a door thickness short of it. In a pair, or
    fixed to revolving susans, the left door closes the corner. Returns
    the door's width."""
    nx, ny = notch
    dim_x = dims[0]
    _top, bottom, left, right = overlays
    inset = bool(insert_obj.get('Inset Front', False))
    gap = float(prompt(insert_obj, 'Door to Cabinet Gap', inch(0.125)))
    between = float(prompt(insert_obj, 'Vertical Gap', inch(0.125)))
    if inset:
        # Front faces flush with the case.
        plane, y = nx - thickness, ny + thickness
        right_x = nx + between
        left_y = ny - between
    else:
        plane, y = nx + gap, ny - gap
        right_x = plane + thickness + gap
        left_y = y - thickness - gap
    if not _corner_doors_fold(insert_obj, swing):
        left_y = y
    front = GeoNodeCutpart(front_obj)
    if role == 'LEFT_DOOR':
        front.set_input('Mirror Y', False)
        rotation = (0.0, math.radians(-90.0), math.radians(180.0))
        location, width = (plane, left_y, -bottom), left_y + left
    else:
        front.set_input('Mirror Y', True)
        rotation = _FRONT_ROTATION
        location, width = (right_x, y, -bottom), dim_x + right - right_x
    front_obj.rotation_euler = rotation
    set_part(front_obj, location, length=length, width=width,
             thickness=thickness)
    amount = open_amount(insert_obj)
    if amount > 0.0:
        on_left = (role == 'LEFT_DOOR' if swing == SWING_DOUBLE
                   else swing == SWING_LEFT)
        if on_left:
            pivot = Vector((plane + thickness, -left, 0.0))
        else:
            pivot = Vector((dim_x + right, y - thickness, 0.0))
        rot = Matrix.Rotation((-1.0 if on_left else 1.0) * amount
                              * DOOR_MAX_SWING, 3, 'Z')
        front_obj.rotation_euler = (
            rot @ Euler(rotation).to_matrix()).to_euler('XYZ')
        front_obj.location = pivot + rot @ (Vector(location) - pivot)
    return max(width, 0.0)


def solve_insert_parts(insert_obj):
    """Place the fronts, pulls and drawer boxes of one insert."""
    has_fronts = 'Inset Front' in insert_obj
    dim_x, dim_y, dim_z = cage_dims(insert_obj)
    overlays = front_overlays(insert_obj) if has_fronts else (0.0, 0.0, 0.0, 0.0)
    top, bottom, left, right = overlays
    thickness = float(prompt(insert_obj, 'Front Thickness', inch(0.75)))
    gap = float(prompt(insert_obj, 'Vertical Gap', inch(0.125)))
    swing = int(prompt(insert_obj, 'Door Swing', SWING_DOUBLE))
    if insert_obj.get('Inset Front', False):
        y = thickness
    else:
        y = -float(prompt(insert_obj, 'Door to Cabinet Gap', inch(0.125)))
    angled = angled_front_placement(insert_obj) if has_fronts else None
    notch = pie_cut_notch(insert_obj) if has_fronts else None
    closed_doors = []
    slides, slides_like = [], insert_obj

    for child in list(insert_obj.children):
        if child.get('IS_APPLIANCE_TEXT'):
            clear_drivers(child)
            child[PART_ROLE_KEY] = 'APPLIANCE_TEXT'
            child.location.x = dim_x / 2.0
            child.location.z = dim_z / 2.0
            continue
        if child.name.split('.')[0] == OVERLAY_EMPTY_NAME or child.get(PART_ROLE_KEY) == 'OVERLAY_PROMPTS':
            clear_drivers(child)
            child[PART_ROLE_KEY] = 'OVERLAY_PROMPTS'
            child['Overlay Top'] = top
            child['Overlay Bottom'] = bottom
            child['Overlay Left'] = left
            child['Overlay Right'] = right
            continue
        if not child.get('IS_CABINET_FRONT') or not has_fronts:
            continue
        if child.get('IS_LIFT_UPPER_FRONT'):
            # A bi-fold's upper panel is placed with the front below it.
            continue

        role = _front_role(child)
        clear_drivers(child)
        child[PART_ROLE_KEY] = role
        if child.get('False Front', False) and child.get('IS_DRAWER_FRONT'):
            child[TILT_OUT_FRONT_TAG] = bool(insert_obj.get(TILT_OUT_KEY, False))
            # Closed square again: a tilt opened earlier leaves its angle.
            child.rotation_euler = _FRONT_ROTATION
        length = dim_z + top + bottom
        pie_cut = notch is not None and role in ('LEFT_DOOR', 'RIGHT_DOOR')
        # Two doors opening as one carry one pull, on the door away from
        # the hinge.
        no_pull = pie_cut and swing == (
            SWING_LEFT if role == 'LEFT_DOOR' else SWING_RIGHT)
        if pie_cut:
            width = _place_pie_cut_door(
                insert_obj, child, role, notch, (dim_x, dim_y, dim_z),
                overlays, length, thickness, swing)
        elif role == 'LEFT_DOOR':
            width = (dim_x + left + right - gap) / 2.0 if swing == SWING_DOUBLE else dim_x + left + right
            set_part(child, (-left, y, -bottom), length=length, width=width,
                     thickness=thickness, visible=swing != SWING_RIGHT)
        elif role == 'RIGHT_DOOR':
            width = (dim_x + left + right - gap) / 2.0 if swing == SWING_DOUBLE else dim_x + left + right
            set_part(child, (dim_x + right, y, -bottom), length=length,
                     width=width, thickness=thickness, visible=swing != SWING_LEFT)
        else:
            width = dim_x + left + right
            # A lone front keeps whatever visibility it was given.
            set_part(child, (-left, y, -bottom), length=length, width=width,
                     thickness=thickness, visible=not child.hide_viewport)
        # A door that looks like a stack of drawers: the leaf carries
        # the look fronts (they swing with it) and is not itself shown.
        look = 0
        if role in ('LEFT_DOOR', 'RIGHT_DOOR'):
            from . import drawer_look
            if not child.hide_viewport:
                look = drawer_look.wanted(insert_obj, length)
            if look:
                child.hide_viewport = child.hide_render = True
        if role in ('LEFT_DOOR', 'RIGHT_DOOR'):
            closed_doors.append((child, role, child.matrix_basis.copy(),
                                 length, width))
        for key, value in (('Top Overlay', top), ('Bottom Overlay', bottom),
                           ('Left Overlay', left), ('Right Overlay', right)):
            if key in child:
                child[key] = value
        # A tab takes its height out of the front's handle edge, so it
        # stands inside the front's outline.
        from . import edge_pulls
        tab_edge, tab_cut = edge_pulls.tab_allowance(
            child, child.hide_viewport or no_pull
            or bool(child.get('False Front', False)))
        if tab_cut:
            cut = GeoNodeCutpart(child)
            if tab_edge == 'LATCH':
                width = max(width - tab_cut, 0.0)
                cut.set_input('Width', width)
            else:
                length = max(length - tab_cut, 0.0)
                cut.set_input('Length', length)
                if tab_edge == 'BOTTOM':
                    child.location.z += tab_cut
        closed_basis = child.matrix_basis.copy()
        if child.get('IS_FLIP_UP_DOOR'):
            # The lift splits, opens and fits hardware to the front; the
            # pull goes on the part it leaves at the bottom.
            from . import lift_hardware
            length = lift_hardware.solve(insert_obj, child, length, width,
                                         thickness, child.hide_viewport)
        elif OPEN_KEY in insert_obj and not pie_cut:
            retract = None
            pockets = pocket_sides(insert_obj)
            if role == 'LEFT_DOOR' and pockets[0]:
                retract = (left + POCKET_CLEARANCE,
                           min(width + thickness, dim_y - POCKET_CLEARANCE))
            elif role == 'RIGHT_DOOR' and pockets[1]:
                retract = (-(right + POCKET_CLEARANCE),
                           min(width + thickness, dim_y - POCKET_CLEARANCE))
            _open_front(child, role, open_amount(insert_obj), thickness,
                        length, max(dim_y - DRAWER_OPEN_CLEARANCE, 0.0),
                        retract)
        square_basis = child.matrix_basis.copy()
        square_width = width
        if angled is not None:
            stretch = angle_front(child, angled)
            width *= stretch
            GeoNodeCutpart(child).set_input('Width', width)
            for upper in insert_obj.children:
                if child.get('IS_FLIP_UP_DOOR') and upper.get('IS_LIFT_UPPER_FRONT'):
                    angle_front(upper, angled)
                    GeoNodeCutpart(upper).set_input('Width', width)

        # A tilt-out opens like a drawer: it carries a pull, per the
        # front's handle settings.
        false_front = (bool(child.get('False Front', False))
                       and not child.get(TILT_OUT_FRONT_TAG))
        from . import edge_pulls
        front_hidden = (false_front if (child.get('IS_DRAWER_FRONT') or child.get('IS_PULLOUT_FRONT'))
                        else child.hide_viewport or no_pull)
        # An edge handle (tab, continuous pull, finger notch) stands in
        # for the pull model.
        by_pull = edge_pulls.handle_type(child) == 'PULL'
        for part in list(child.children):
            if part.get('IS_CABINET_PULL'):
                _solve_pull(child, part, length, width, thickness,
                            front_hidden or not by_pull)
                if pie_cut and swing == SWING_DOUBLE:
                    # Each hinged at its outer end, so the pulls stand at
                    # the inside corner, the left one clear of the right
                    # door's thickness.
                    offset = float(prompt(child, 'Handle Horizontal Location', 0.0))
                    part.location.y = (offset + thickness if role == 'LEFT_DOOR'
                                       else -offset)
            elif part.get('IS_DRAWER_BOX'):
                fixed = _solve_drawer_box(child, part, insert_obj, length,
                                          square_width, overlays, false_front)
                if fixed:
                    slides += [(mesh, closed_basis @ m) for mesh, m in fixed]
                    slides_like = part
                if angled is not None:
                    # The box stays square to the back (cut to the front
                    # with the carcass), however the front turned.
                    part.matrix_basis = (child.matrix_basis.inverted()
                                         @ square_basis @ part.matrix_basis)
        edge_pulls.solve_front(child, length, width, thickness, front_hidden)
        edge_pulls.solve_lock(child, length, width, thickness, front_hidden)
        if role in ('LEFT_DOOR', 'RIGHT_DOOR'):
            drawer_look.solve(insert_obj, child, look, length, width,
                              thickness)
    if has_fronts:
        _hang_doors(insert_obj, overlays, closed_doors, swing)
        from ..common import drawer_slides
        drawer_slides.place(insert_obj, slides, slides_like)
    if 'Door Swing' in insert_obj:
        _solve_pocket_panels(insert_obj, dim_x, dim_y, dim_z)
    if 'Door Swing' in insert_obj and notch is None:
        from . import opening_apron
        opening_apron.solve(insert_obj, dim_x, dim_z, top)


def attach_cage(child_obj, parent_obj):
    """Parent a cage (insert, splitter, interior) under another cage and
    size everything under the parent."""
    child_obj.parent = parent_obj
    solve_cage_tree(parent_obj)


# ---------------------------------------------------------------------------
# Entry points for callers that settle a hierarchy
# ---------------------------------------------------------------------------

def solve_roots(objects):
    """Solve every cabinet and product that owns one of ``objects``.

    Called before drivers are settled so the parts still driven below a
    solved cage read values that have already landed.
    """
    from . import types_products
    cabinets = {}
    products = {}
    for obj in objects:
        root = cabinet_root(obj)
        if root is not None and root.name not in cabinets:
            cabinets[root.name] = root
        root = types_products.product_root(obj)
        if root is not None and root.name not in products:
            products[root.name] = root
    for root in cabinets.values():
        try:
            recalculate_cabinet(root)
        except Exception:
            traceback.print_exc()
    # An angled corner filler follows its corner cabinets.
    if cabinets:
        from .operators import ops_cabinet
        for root in cabinets.values():
            try:
                ops_cabinet.refresh_angled_fillers_near(root)
            except Exception:
                traceback.print_exc()
    for root in products.values():
        try:
            types_products.recalculate_product(root)
        except Exception:
            traceback.print_exc()


def upgrade_cabinets(scene=None):
    """Re-solve every cabinet in the file.

    Run on load so a cabinet saved by an older build sheds its carcass
    drivers and comes back at the size it was saved at, rather than
    waiting for something to touch it.
    """
    scenes = [scene] if scene is not None else list(bpy.data.scenes)
    seen = set()
    for scn in scenes:
        for obj in scn.objects:
            if not is_solved_cabinet(obj) or obj.name in seen:
                continue
            seen.add(obj.name)
            try:
                recalculate_cabinet(obj)
            except Exception:
                # One bad cabinet must not stop a file from opening.
                traceback.print_exc()
