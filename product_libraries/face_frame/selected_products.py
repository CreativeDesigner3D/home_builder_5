"""Face frame products with forms of their own, on the SELECTED tab.

Legs, floating shelves, end shelves, mantles, valances and columns are
built as face frame cabinets, but none has a cabinet's carcass, so the
cabinet page (selected_card) leaves them alone. Each gets its own page
here: the size first, then its own options under a fold, then the
commands its right-click menu has. The full dialog stays a click away
as that menu's first command.
"""

import bpy

from . import loose_back, types_face_frame
from ... import units


SOURCE_KEY = 'FACE_FRAME_PRODUCTS'

LEG_TAG = 'IS_LEG_PRODUCT'
SHELF_TAG = 'IS_FLOATING_SHELF'
END_SHELVES_TAG = 'IS_END_SHELVES'
MANTLE_TAG = types_face_frame.MANTLE_TAG
VALANCE_TAG = types_face_frame.VALANCE_TAG
COLUMN_BEAM_TAG = 'IS_COLUMN_BEAM_PRODUCT'
LOOSE_BACK_TAG = loose_back.TAG

TAGS = (LEG_TAG, SHELF_TAG, END_SHELVES_TAG, MANTLE_TAG, VALANCE_TAG,
        COLUMN_BEAM_TAG, LOOSE_BACK_TAG)

# Loose parts with settings of their own: a wood top, a misc part, a
# door part. Each is the part itself, not a cabinet root.
WOOD_TOP_TAG = types_face_frame.WOOD_TOP_TAG
MISC_PART_TAG = 'IS_FACE_FRAME_MISC_PART'
DOOR_PART_TAG = 'IS_FACE_FRAME_DOOR_PART'
STEEL_SUPPORT_TAG = 'IS_STEEL_SUPPORT'
PART_TAGS = (STEEL_SUPPORT_TAG, WOOD_TOP_TAG, MISC_PART_TAG, DOOR_PART_TAG)

MISC_PART_SCHEMA = 'FF_MISC_PART'
DOOR_PART_SCHEMA = 'FF_DOOR_PART'


def find(context):
    """(tag, root) for a picked product of these, or None."""
    obj = context.active_object
    if obj is None or not obj.select_get():
        return None
    o = obj
    while o is not None:
        for tag in PART_TAGS:
            if o.get(tag):
                return (tag, o)
        o = o.parent
    root = types_face_frame.find_cabinet_root(obj)
    if root is None:
        return None
    for tag in TAGS:
        if root.get(tag):
            return (tag, root)
    return None


# ---- Summaries and conditions ----------------------------------------------

def _dist(value):
    return units.unit_to_string(bpy.context.scene.unit_settings, value)


def _size_summary(cab):
    return f"{_dist(cab.width)} x {_dist(cab.depth)} x {_dist(cab.height)}"


def _not_column(leg):
    return not leg.is_column


def _curved(leg):
    return leg.curved


def _joined(leg):
    return not leg.sent_loose


def _nailers(leg):
    return leg.include_back_left_nailer or leg.include_back_right_nailer


def _grooved(shelf):
    return shelf.shelf_type in ('MEDIUM_DUTY', 'HEAVY_DUTY')


def _grooving(shelf):
    return _grooved(shelf) and (shelf.include_groove_top
                                or shelf.include_groove_bottom)


def _bottom_separate(shelf):
    return _grooving(shelf) and shelf.groove_bottom_separate


def _bottom_own_size(shelf):
    return _grooving(shelf) and shelf.groove_bottom_own_size


def _kicked(es):
    return es.kind in ('BASE', 'TALL')


def _base(es):
    return es.kind == 'BASE'


def _has_crown(m):
    return m.mantle_style != 'CONTEMPORARY'


def _surround(m):
    return m.include_surround


def _base_moulding(m):
    return m.include_surround and m.include_base_moulding


def _cover(v):
    return v.include_cover


def _cover_scribe(v):
    return v.include_cover and not v.flush_bottom


def _beam(cb):
    return cb.orientation != 'COLUMN'


def _false_ceiling(cb):
    return _beam(cb) and cb.include_false_ceiling


def _enum_label(owner, prop):
    from ...hb_gpu_ui import enum_label
    return enum_label(owner, prop)


# ---- Each product's fields ------------------------------------------------------
# (group label, icon, summary, size fields on face_frame_cabinet,
#  option fields on the product's own group)

def _old_curve_fields(leg):
    """The curve switch, only on a leg that already has it on: a curved
    desk leg is a product of its own now."""
    if not leg.curved:
        return ()
    return (
        ('group', 'ff_leg_curved', "Curved Support Leg", {
            'summary': lambda leg: "On" if leg.curved else "Off", 'fields': (
                ('bool', 'curved', "Curved Support Leg"),
                ('distance', 'curved_foot_depth', "Foot Depth", {'when': _curved}),
                ('distance', 'curved_top_band_height', "Top Band", {'when': _curved}),
                ('distance', 'curved_sweep_height', "Curve Height", {'when': _curved}),
            )}),
    )


def _leg(root):
    from . import support_leg
    kind = support_leg.kind(root)
    if kind == support_leg.CURVED:
        return ("Curved Desk Leg", 'cab_parts',
                (('distance', 'height', "Overall Height"),
                 ('distance', 'depth', "Top Depth")),
                root.leg_product,
                (('enum', 'support_thickness', "Thickness"),
                 ('distance', 'support_foot_depth', "Foot Depth"),
                 ('bool', 'sent_loose', "Sent Loose"),
                 ('distance', 'support_frame_height', "Support Frame Height",
                  {'when': _joined})))
    if kind:
        return ("Square Desk Leg", 'cab_parts',
                (('distance', 'width', "Thickness"),
                 ('distance', 'height', "Height"),
                 ('distance', 'depth', "Depth")),
                root.leg_product,
                (('bool', 'sent_loose', "Sent Loose"),))
    size = (
        ('distance', 'width', "Width"),
        ('distance', 'height', "Height"),
        ('distance', 'depth', "Depth"),
    )
    options = (
        ('enum', 'finish_type', "Finish"),
        ('bool', 'only_stile', "Only Stile"),
        ('bool', 'is_column', "Stile to Floor"),
        ('distance', 'toe_kick_height', "Kick Height", {'when': _not_column}),
        ('distance', 'toe_kick_setback', "Kick Setback", {'when': _not_column}),
        *_old_curve_fields(root.leg_product),
        ('group', 'ff_leg_depths', "Panel Depth Overrides", {'fields': (
            ('distance', 'override_left_panel_depth', "Left (0 = Auto)"),
            ('distance', 'override_right_panel_depth', "Right (0 = Auto)"),
        )}),
        ('group', 'ff_leg_nailers', "Back & Nailers", {'fields': (
            ('bool', 'include_back_left_nailer', "Left Nailer"),
            ('bool', 'include_back_right_nailer', "Right Nailer"),
            ('distance', 'back_width', "Back Width", {'when': _nailers}),
            ('distance', 'back_thickness', "Back Thickness", {'when': _nailers}),
            ('distance', 'nailer_width', "Nailer Height", {'when': _nailers}),
            ('distance', 'nailer_thickness', "Nailer Thickness", {'when': _nailers}),
        )}),
        ('group', 'ff_leg_bands', "Finish-X Bands", {'fields': (
            ('distance', 'flush_x_panel_width', "Left Band Width"),
            ('distance', 'flush_x_panel_width_right', "Right Band Width"),
        )}),
    )
    return "Leg", 'cab_parts', size, root.leg_product, options


def _leg_end_fields():
    """The leg's Left / Right finished ends, as its dialog offers them."""
    from . import types_face_frame
    fields = []
    for side in ('left', 'right'):
        name = side.title()
        cond = f'{side}_finished_end_condition'
        extend = f'{side}_side_finished_extend_back'

        def extends(cab, cond=cond):
            return getattr(cab, cond) not in ('UNFINISHED', 'FLUSH_X')

        def returns(cab, cond=cond, extend=extend):
            return (getattr(cab, cond) in types_face_frame.RETURN_SIDE_CONDITIONS
                    and getattr(cab, extend) > 0.0)

        def returned(cab, returns=returns, side=side):
            return (returns(cab)
                    and getattr(cab, f'{side}_side_return_width') > 0.0)
        fields += [
            ('enum', cond, name + " End"),
            ('distance', extend, name + " Extend Back", {'when': extends}),
            ('distance', f'{side}_side_return_width', name + " Return Width",
             {'when': returns}),
            ('enum', f'{side}_side_return_panel_type', name + " Return",
             {'when': returned}),
            ('enum', f'{side}_side_return_stile_type', name + " Return Stile",
             {'when': returned}),
        ]
    return (('group', 'ff_leg_ends', "Finished Ends",
             {'fields': tuple(fields)}),)


def _leg_gothic_fields():
    """The leg's Gothic options, on its face_frame_cabinet: the leg's
    stile routed (or faced with an applied / loose board) like a
    cabinet's Gothic end stile."""
    def on(cab):
        return cab.gothic_stile_left
    return (
        ('group', 'ff_leg_gothic', "Gothic", {
            'summary': lambda cab: (_enum_label(cab, 'gothic_stile_type')
                                    if cab.gothic_stile_left else "Off"),
            'fields': (
                ('bool', 'gothic_stile_left', "Gothic Stile"),
                ('enum', 'gothic_stile_type', "Gothic Type", {'when': on}),
                ('number', 'gothic_ball_cuts', "Ball Cuts", {'when': on}),
                ('distance', 'gothic_route_stop', "Route Stop", {'when': on}),
                ('distance', 'gothic_center_cut_top', "Center Cut From Top", {'when': on}),
            )}),
    )


def _shelf_height_owner(root):
    from ...operators import prop_proxy
    return prop_proxy.owner(root, 'FF_SHELF_HEIGHT')


def _turned(side):
    from . import shelf_turn
    return lambda owner: shelf_turn.partner(owner.id_data, side) is not None


def _return_length(side):
    from ...operators import prop_proxy
    from . import shelf_turn
    return prop_proxy.computed(
        lambda o: shelf_turn.return_length(o, side),
        lambda o, v: shelf_turn.set_return_length(o, side, v),
        unit='LENGTH', precision=4, hard_min=0.0)


def _shelf_turn():
    from ...operators import prop_proxy
    from . import shelf_turn
    return prop_proxy.computed(
        shelf_turn.turned, shelf_turn.set_turned, type='ENUM',
        items=[('NONE', "None"), ('LEFT', "Left"), ('RIGHT', "Right"),
               ('BOTH', "Both")])


def _own_shelf(owner):
    # A return is turned and straightened from the shelf it belongs to.
    from . import shelf_turn
    return shelf_turn.made_for(owner.id_data)[0] is None


def _floating_shelf(root):
    from . import ui_face_frame
    size = (
        ('distance', 'width', "Width"),
        ('distance', 'depth', "Depth"),
        ('distance', 'height', "Thickness"),
    )
    options = (
        ('enum', 'shelf_type', "Type"),
        ('enum', 'edge_profile', "Edge"),
        ('distance', 'material_thickness', "Top & Bottom"),
        ('bool', 'finish_left', "Finish Left End"),
        ('bool', 'finish_right', "Finish Right End"),
        ('enum', 'corner_left', "Left Corner"),
        ('enum', 'corner_right', "Right Corner"),
        ('group', 'ff_shelf_groove', "Light Groove", {
            'when': _grooved,
            'summary': lambda s: ", ".join(
                n for n, on in (("Top", s.include_groove_top),
                                ("Bottom", s.include_groove_bottom)) if on) or "None",
            'fields': (
                ('bool', 'include_groove_top', "Top Groove"),
                ('bool', 'include_groove_bottom', "Bottom Groove"),
                ('distance', 'groove_distance_from_rear', "Top Distance", {'when': _grooving}),
                ('bool', 'groove_top_from_front', "Top From Front", {'when': _grooving}),
                ('distance', 'groove_width', "Width", {'when': _grooving}),
                ('distance', 'groove_depth', "Depth", {'when': _grooving}),
                ('bool', 'groove_bottom_separate', "Bottom Separate", {'when': _grooving}),
                ('distance', 'groove_bottom_distance', "Bottom Distance", {'when': _bottom_separate}),
                ('bool', 'groove_bottom_from_front', "Bottom From Front", {'when': _bottom_separate}),
                ('bool', 'groove_bottom_own_size', "Bottom Own Size", {'when': _grooving}),
                ('distance', 'groove_bottom_width', "Bottom Width", {'when': _bottom_own_size}),
                ('distance', 'groove_bottom_depth', "Bottom Depth", {'when': _bottom_own_size}),
            )}),
    )
    extra = (_shelf_height_owner(root), (
        ('distance', 'height', ui_face_frame.floating_shelf_height_label(root)),
        ('enum', 'turn', "Turn Corner", {'when': _own_shelf}),
        ('distance', 'return_left', "Left Return Length",
         {'when': _turned('LEFT')}),
        ('distance', 'return_right', "Right Return Length",
         {'when': _turned('RIGHT')}),
    ))
    return "Floating Shelf", 'cab_parts', size, root.floating_shelf, options, extra


def _square_top(es):
    return es.kind in ('WALL', 'TALL')


def _end_shelves(root):
    size = (
        ('distance', 'width', "Width"),
        ('distance', 'depth', "Depth"),
        ('distance', 'height', "Height"),
        ('distance', 'toe_kick_height', "Kick Height", {'when': lambda cab: _kicked(cab.id_data.end_shelves)}),
        ('distance', 'toe_kick_setback', "Kick Setback", {'when': lambda cab: _kicked(cab.id_data.end_shelves)}),
    )
    options = (
        ('enum', 'rounded_side', "Open Side"),
        ('distance', 'corner_radius', "Corner Radius"),
        ('enum', 'edge_profile', "Shelf Edge"),
        ('number', 'shelf_quantity', "Shelves"),
        ('bool', 'peninsula', "Peninsula", {'when': _base}),
        ('bool', 'include_back', "Finished Back",
         {'when': lambda es: not (es.kind == 'BASE' and es.peninsula)}),
        ('distance', 'shelf_setback', "Shelf Setback", {'when': _square_top}),
        ('bool', 'include_top_rail', "Top Rail", {'when': _square_top}),
        ('distance', 'top_rail_height', "Top Rail Height",
         {'when': lambda es: _square_top(es) and es.include_top_rail}),
        ('bool', 'square_kick', "Square Toe Kick",
         {'when': lambda es: _kicked(es) and es.corner_radius > 0.0}),
    )
    return "End Shelves", 'cab_parts', size, root.end_shelves, options


def _mantle(root):
    size = (
        ('distance', 'width', "Width"),
        ('distance', 'depth', "Depth"),
        ('distance', 'height', "Height"),
    )
    options = (
        ('enum', 'mantle_style', "Style"),
        ('enum', 'crown_profile', "Crown", {'when': _has_crown}),
        ('distance', 'top_overhang', "Top Overhang", {'when': _has_crown}),
        ('distance', 'material_thickness', "Material"),
        ('bool', 'finish_left', "Finish Left End"),
        ('bool', 'finish_right', "Finish Right End"),
        ('group', 'ff_mantle_surround', "Legs & Header", {
            'summary': lambda m: "On" if m.include_surround else "Off", 'fields': (
                ('bool', 'include_surround', "Legs & Header"),
                ('enum', 'surround_build', "Build", {'when': _surround}),
                ('distance', 'leg_width', "Leg Width", {'when': _surround}),
                ('distance', 'leg_depth', "Leg Depth", {'when': _surround}),
                ('distance', 'header_height', "Header Height", {'when': _surround}),
                ('distance', 'header_depth', "Header Depth", {'when': _surround}),
                ('bool', 'include_base_moulding', "Base Moulding", {'when': _surround}),
                ('enum', 'base_profile', "Profile", {'when': _base_moulding}),
            )}),
    )
    return "Mantle", 'cab_parts', size, root.mantle_product, options


def _valance(root):
    size = (
        ('distance', 'width', "Width"),
        ('distance', 'depth', "Depth"),
        ('distance', 'height', "Height"),
    )
    options = (
        ('distance', 'height_off_floor', "Off Floor"),
        ('distance', 'frame_thickness', "Frame Thickness"),
        ('bool', 'finish_left', "Finish Left End"),
        ('bool', 'finish_right', "Finish Right End"),
        ('bool', 'include_cover', "Include Cover"),
        ('distance', 'cover_thickness', "Cover Thickness", {'when': _cover}),
        ('bool', 'flush_bottom', "Flush Bottom", {'when': _cover}),
        ('distance', 'top_scribe', "Top Scribe", {'when': _cover_scribe}),
    )
    return "Valance", 'cab_parts', size, root.valance_product, options


def _column_beam(root):
    from . import types_column_beam
    cb = root.column_beam_product
    column = cb.orientation == 'COLUMN'
    if column:
        size = (
            ('distance', 'height', "Length"),
            ('distance', 'width', "Width"),
            ('distance', 'depth', "Depth"),
        )
    else:
        size = (
            ('distance', 'width', "Length"),
            ('distance', 'depth', "Depth"),
            ('distance', 'height', "Height"),
        )
    faces = types_column_beam.faces_for(cb.orientation)
    sides = tuple(('bool', side, label) for side, _framed, label in faces)
    framed = tuple(('bool', fr, label, {'when': lambda o, s=side: getattr(o, s)})
                   for side, fr, label in faces)
    options = (
        ('choices', 'orientation', "", {'cols': 2}),
        ('distance', 'material_thickness', "Material"),
        ('group', 'ff_cb_sides', "Sides Built", {
            'summary': lambda o: str(sum(1 for s, _f, _l in faces if getattr(o, s))),
            'fields': sides}),
        ('group', 'ff_cb_framed', "Framed Sides", {'fields': framed + (
            ('number', 'panel_count', "Panels"),
            ('distance', 'frame_stile_width', "Stile Width"),
            ('distance', 'frame_rail_width', "Rail Width"),
            ('distance', 'frame_member_thickness', "Frame Thickness"),
        )}),
        ('group', 'ff_cb_ceiling', "False Ceiling", {'when': _beam, 'fields': (
            ('bool', 'include_false_ceiling', "False Ceiling"),
            ('distance', 'false_ceiling_recess', "Recess Depth", {'when': _false_ceiling}),
            ('distance', 'false_ceiling_thickness', "Thickness", {'when': _false_ceiling}),
        )}),
        ('group', 'ff_cb_order', "Order Options", {'fields': (
            ('number', 'butt_seam_sides', "Butt Seam Sides"),
            ('number', 'random_staggered_sides', "Staggered Seam Sides"),
            ('bool', 'angled_end_start', "Angled Start"),
            ('bool', 'angled_end_end', "Angled End"),
        )}),
    )
    label = "Column" if column else "Beam"
    return label, 'cab_parts', size, cb, options


def _loose_back(root):
    options = (('enum', 'condition', "Condition"),)
    if loose_back.behind(root) is not None:
        options += (('distance', 'distance_behind', "Behind Cabinets"),)
    size = (('distance', 'width', "Width"),
            ('distance', 'height', "Height"))
    if loose_back.is_built_up(root):
        # The boards and the backer add up to the thickness.
        options += (('distance', 'backer_thickness', "Backer Thickness"),)
    else:
        size += (('distance', 'depth', "Thickness"),)
    return ("Loose Back", 'cab_parts', size,
            root.loose_back, options)


def _loose_back_texture(cond):
    return lambda cab: loose_back.condition(cab.id_data) == cond


def _loose_back_texture_fields():
    """The texture settings of a carved loose back. They are the
    cabinet fields a textured back uses, so they live on the back's
    cabinet properties, not with its condition."""
    bead, ship, vee = (_loose_back_texture(c)
                       for c in ('BEADBOARD', 'SHIPLAP', 'V_GROOVE'))
    return (
        ('enum', 'beadboard_pattern', "Beadboard Pattern", {'when': bead}),
        ('enum', 'beadboard_material', "Beadboard Material", {'when': bead}),
        ('enum', 'shiplap_board_width', "Shiplap Width", {'when': ship}),
        ('enum', 'shiplap_direction', "Shiplap Direction", {'when': ship}),
        ('distance', 'v_groove_spacing', "V-Groove Spacing", {'when': vee}),
    )


_BUILDERS = {
    LEG_TAG: _leg,
    SHELF_TAG: _floating_shelf,
    END_SHELVES_TAG: _end_shelves,
    MANTLE_TAG: _mantle,
    VALANCE_TAG: _valance,
    COLUMN_BEAM_TAG: _column_beam,
    LOOSE_BACK_TAG: _loose_back,
}


# ---- The page ---------------------------------------------------------------

_opened = set()         # products whose groups were opened once this session


def _open_once(context, key):
    from ...operators import options_panel
    if key in _opened:
        return
    _opened.add(key)
    method = 'group:' + key
    if not options_panel.section_expanded(context, method):
        options_panel.toggle_section(context, method)


# ---- Loose parts ------------------------------------------------------------

def _wood_top_anchored(wt):
    return bool(wt.id_data.parent and wt.id_data.parent.get('IS_FACE_FRAME_CABINET_CAGE'))


def _wood_top_sided(wt):
    """A shaped top (its outline edited) has no four sides to pick."""
    return not wt.id_data.get('ct_outline')


def _edged(wt):
    """Still built with the older applied edge band, which picking an
    edge profile replaces."""
    return (wt.nosing_style == 'NONE' and wt.edge_type != 'NONE'
            and wt.top_type != 'SOLID')


def _nosed(wt):
    return wt.nosing_style != 'NONE'


def _nosing_side(wt):
    return _nosed(wt) and _wood_top_sided(wt)


def _bottom_profile(wt):
    from . import wood_top_edge
    return _nosed(wt) and wood_top_edge.takes_bottom_profile(wt.nosing_style)


def _bottom_misfit(wt):
    from . import types_face_frame
    return (_bottom_profile(wt)
            and not types_face_frame.WoodTopPart.bottom_profile_fits(wt))


def _four_cornered(wt):
    """A square top, or one whose outline is still a rectangle: its
    corners can be rounded by name. Other shapes round in Edit Shape."""
    from . import wood_top_shape
    return wood_top_shape.four_cornered(wt.id_data)


def _veneer(wt):
    return wt.top_type == 'VENEER'


WOOD_TOP_FIELDS = (
    ('choices', 'top_type', "", {'cols': 2}),
    ('distance', 'thickness', "Thickness"),
    ('distance', 'width', "Width", {'when': lambda wt: not _wood_top_anchored(wt)}),
    ('distance', 'depth', "Depth", {'when': lambda wt: not _wood_top_anchored(wt)}),
    ('distance', 'overall_width', "Width", {'when': _wood_top_anchored}),
    ('enum', 'width_change', "Change Width At", {'when': _wood_top_anchored}),
    ('distance', 'overall_depth', "Depth", {'when': _wood_top_anchored}),
    ('enum', 'depth_change', "Change Depth At", {'when': _wood_top_anchored}),
    ('group', 'ff_wood_top_overhangs', "Overhangs", {'when': _wood_top_anchored, 'fields': (
        ('distance', 'overhang_front', "Front"),
        ('distance', 'overhang_back', "Back"),
        ('distance', 'overhang_left', "Left"),
        ('distance', 'overhang_right', "Right"),
    )}),
    ('group', 'ff_wood_top_corners', "Corner Radius", {'when': _four_cornered, 'fields': (
        ('distance', 'corner_front_left', "Front Left"),
        ('distance', 'corner_front_right', "Front Right"),
        ('distance', 'corner_back_left', "Back Left"),
        ('distance', 'corner_back_right', "Back Right"),
    )}),
    ('group', 'ff_wood_top_nosing', "Edge Profile", {
        'summary': lambda wt: ("Older applied edge" if _edged(wt)
                               else _enum_label(wt, 'nosing_style')), 'fields': (
            ('enum', 'nosing_style', "Profile"),
            ('label', None, "Pick a profile to replace the older edge",
             {'when': _edged}),
            ('distance', 'nosing_height', "Height", {'when': _nosed}),
            ('enum', 'bottom_style', "Bottom Profile", {'when': _bottom_profile}),
            ('label', None, "Bottom profile does not fit", {'when': _bottom_misfit}),
            ('bool', 'nosing_front', "Front", {'when': _nosing_side}),
            ('bool', 'nosing_back', "Back", {'when': _nosing_side}),
            ('bool', 'nosing_left', "Left", {'when': _nosing_side}),
            ('bool', 'nosing_right', "Right", {'when': _nosing_side}),
        )}),
    ('group', 'ff_wood_top_lid', "Hinged Lid", {'when': _veneer, 'fields': (
        ('bool', 'hinged_lid', "Hinged Lid"),
        ('number', 'lid_stay_qty', "Lid Stays", {'when': lambda wt: wt.hinged_lid}),
        ('enum', 'hinge_finish', "Hinge Finish", {'when': lambda wt: wt.hinged_lid}),
    )}),
    ('enum', 'plan_display', "Plan Drawing"),
)


def _misc_input(name):
    from ...operators import prop_proxy
    from ...hb_types import GeoNodeCutpart

    def get(obj):
        try:
            return float(GeoNodeCutpart(obj).get_input(name))
        except Exception:
            return 0.0

    def set(obj, value):
        from .operators import ops_part_commands
        GeoNodeCutpart(obj).set_input(name, float(value))
        ops_part_commands._misc_part_recarve(obj)
    return prop_proxy.computed(get, set, unit='LENGTH', precision=4, hard_min=0.0)


def _misc_key(key, default, items, rebuild_when=None):
    """A misc part's panel setting: stamped on the part, then the part
    rebuilt -- a beadboard setting only matters, and only rebuilds,
    while the part is beadboard."""
    from ...operators import prop_proxy

    def set(obj, value):
        if key == 'HB_MISC_PANEL_TYPE':
            types_face_frame.stamp_misc_panel_type(obj, str(value))
        else:
            obj[key] = str(value)
        if rebuild_when is None or obj.get('HB_MISC_PANEL_TYPE') == rebuild_when:
            part = types_face_frame.MiscPart()
            part.obj = obj
            part.rebuild()
    return prop_proxy.computed(lambda o: str(o.get(key, default)), set,
                               type='ENUM', items=items)


def _beadboard(owner):
    return owner.id_data.get('HB_MISC_PANEL_TYPE') == 'BEADBOARD'


MISC_PART_FIELDS = (
    ('distance', 'width', "Width"),
    ('distance', 'depth', "Depth"),
    ('distance', 'thickness', "Thickness"),
    ('enum', 'panel_type', "Type"),
    ('enum', 'beadboard_pattern', "Pattern", {'when': _beadboard}),
    ('enum', 'beadboard_material', "Material", {'when': _beadboard}),
    ('enum', 'beadboard_supply', "Supplied As",
     {'when': lambda o: _beadboard(o)
      and o.id_data.get('HB_MISC_BEADBOARD_MATERIAL') == 'MDF'}),
)


def _door_input(name):
    from ...operators import prop_proxy
    from ...hb_types import GeoNodeCutpart

    def get(obj):
        try:
            return float(GeoNodeCutpart(obj).get_input(name))
        except Exception:
            return 0.0

    def set(obj, value):
        from .operators import ops_part_commands
        GeoNodeCutpart(obj).set_input(name, float(value))
        ops_part_commands._rebuild_door_part(obj)
        types_face_frame.position_door_part_pull(obj)
    return prop_proxy.computed(get, set, unit='LENGTH', precision=4, hard_min=0.0)


def _door_box(key, kind, default):
    from ...operators import prop_proxy

    def get(obj):
        value = obj.get(key, default)
        return bool(value) if kind == 'BOOLEAN' else float(value)

    def set(obj, value):
        obj[key] = value
        types_face_frame.position_door_part_box(obj)
    return prop_proxy.computed(get, set, type=kind,
                               unit='LENGTH' if kind == 'FLOAT' else 'NONE',
                               precision=4)


def _door_pull_location():
    from ...operators import prop_proxy

    def set(obj, value):
        obj['DOOR_PART_PULL_LOCATION'] = str(value)
        types_face_frame.position_door_part_pull(obj)
    return prop_proxy.computed(
        lambda o: str(o.get('DOOR_PART_PULL_LOCATION', 'AUTO')), set,
        type='ENUM', items=(
            ('AUTO', "Auto"), ('TOP', "Top"), ('MIDDLE', "Middle"),
            ('BOTTOM', "Bottom"), ('TALL', "Tall Reach")))


def _door_pull_offset():
    from ...operators import prop_proxy

    def set(obj, value):
        obj['DOOR_PART_PULL_OFFSET'] = float(value)
        types_face_frame.position_door_part_pull(obj)
    return prop_proxy.computed(types_face_frame.door_part_pull_offset, set,
                               unit='LENGTH', precision=4, hard_min=0.0)


def _door_pull_shown(owner):
    obj = owner.id_data
    return (obj.get('DOOR_PART_SHOW_PULL', True)
            and obj.get('DOOR_PART_FRONT_KIND', 'DOOR') != 'DRAWER')


def _drawer_front(owner):
    return owner.id_data.get('DOOR_PART_FRONT_KIND') == 'DRAWER'


def _front_kind(owner):
    return str(owner.id_data.get('DOOR_PART_FRONT_KIND', 'DOOR')).title()


DOOR_PART_FIELDS = (
    ('value', _front_kind, "Front"),
    ('distance', 'width', "Width"),
    ('distance', 'height', "Height"),
    ('distance', 'thickness', "Thickness"),
    ('bool', 'drawer_box', "Drawer Box", {'when': _drawer_front}),
    ('distance', 'box_depth', "Box Depth",
     {'when': lambda o: _drawer_front(o) and o.drawer_box}),
    ('enum', 'pull_location', "Pull Location", {'when': _door_pull_shown}),
    ('distance', 'pull_offset', "Pull Offset",
     {'when': lambda o: _door_pull_shown(o)
      and o.id_data.get('DOOR_PART_PULL_LOCATION', 'AUTO') != 'MIDDLE'}),
)


def _register_part_schemas():
    from ...operators import prop_proxy
    prop_proxy.register(MISC_PART_SCHEMA, {
        'width': _misc_input('Length'),
        'depth': _misc_input('Width'),
        'thickness': _misc_input('Thickness'),
        'panel_type': _misc_key('HB_MISC_PANEL_TYPE', 'PANEL', (
            ('PANEL', "Panel"), ('BEADBOARD', "Beadboard"), ('SHIPLAP', "Shiplap"),
            ('V_GROOVE', "V-Groove"), ('SLOTTED_SHELF', "Slotted Shelf"))),
        'beadboard_pattern': _misc_key('HB_MISC_BEADBOARD_PATTERN', 'STANDARD', (
            ('STANDARD', "Standard"), ('WIDE', "Wide")), rebuild_when='BEADBOARD'),
        'beadboard_material': _misc_key('HB_MISC_BEADBOARD_MATERIAL', 'SOLID', (
            ('SOLID', "Solid"), ('MDF', "MDF")), rebuild_when='BEADBOARD'),
        # Supply only (cut to size / whole sheets): nothing to rebuild.
        'beadboard_supply': _misc_key('HB_MISC_BEADBOARD_SUPPLY', 'CUT', (
            ('CUT', "Cut to Size"), ('FULL_SHEET', "Full Sheets")),
            rebuild_when='-'),
    })
    prop_proxy.register(DOOR_PART_SCHEMA, {
        'width': _door_input('Width'),
        'height': _door_input('Length'),
        'thickness': _door_input('Thickness'),
        'drawer_box': _door_box('DOOR_PART_DRAWER_BOX', 'BOOLEAN', False),
        'box_depth': _door_box('DOOR_PART_BOX_DEPTH', 'FLOAT',
                               types_face_frame.DOOR_PART_BOX_DEPTH),
        'pull_location': _door_pull_location(),
        'pull_offset': _door_pull_offset(),
    })


STEEL_SUPPORT_FIELDS = (
    ('choices', 'shape', "", {'cols': 3}),
    ('choices', 'exits', "Exits", {'cols': 2}),
    ('distance', 'x_position', "Center Along Face",
     {'when': lambda sp: '_' not in sp.exits}),
    ('distance', 'run_in', "Into Cabinet"),
    ('distance', 'run_out', "Past Cabinet"),
    ('distance', 'drop', "Drop Leg", {'when': lambda sp: sp.shape == 'L'}),
    ('distance', 'span', "Span", {'when': lambda sp: sp.shape == 'U'}),
    ('distance', 'top_offset', "Down From Top"),
    ('distance', 'bar_width', "Bar Width"),
    ('distance', 'thickness', "Thickness"),
    ('bool', 'cabinet_prep', "Cabinet Prep"),
)


def _part_blocks(context, tag, part):
    from ...operators import options_panel, prop_proxy, generic_page
    if tag == STEEL_SUPPORT_TAG:
        key, label, owner, fields = ('ff_steel_support', "Steel Support",
                                     part.hb_steel_support,
                                     STEEL_SUPPORT_FIELDS)
    elif tag == WOOD_TOP_TAG:
        key, label, owner, fields = ('ff_wood_top', "Wood Top", part.wood_top,
                                     WOOD_TOP_FIELDS)
    elif tag == MISC_PART_TAG:
        key, label, fields = 'ff_misc_part', "Misc Part", MISC_PART_FIELDS
        owner = prop_proxy.owner(part, MISC_PART_SCHEMA)
    else:
        key, label, fields = 'ff_door_part', "Door Part", DOOR_PART_FIELDS
        owner = prop_proxy.owner(part, DOOR_PART_SCHEMA)
    _open_once(context, key)
    from . import selected_card
    out = [('head', (part.name, False, None))]
    if tag != STEEL_SUPPORT_TAG:
        # Steel takes no cabinet style.
        out.extend(selected_card.style_blocks(context, part, 'hb_style_section'))
    out.extend(options_panel.field_blocks(context, (
        ('group', key, label, {'icon': 'cab_parts', 'fields': fields}),
    ), owner))
    menu = generic_page.menu_id(context.active_object) or generic_page.menu_id(part)
    if menu:
        out.append(('gap', None))
        out.extend(generic_page.command_blocks(context, menu))
    return out


def blocks(context, item):
    from ...operators import options_panel, generic_page
    tag, root = item
    if tag in PART_TAGS:
        return _part_blocks(context, tag, root)
    built = _BUILDERS[tag](root)
    label, icon, size, owner, options = built[:5]
    extra = built[5] if len(built) > 5 else None
    cab = root.face_frame_cabinet
    size_key = 'ff_product_size'
    options_key = 'ff_product_' + tag.lower()
    _open_once(context, size_key)
    _open_once(context, options_key)

    out = [('head', (root.name, False, None))]
    if tag == SHELF_TAG:
        others = types_face_frame.floating_shelf_group_members(root)
        if others:
            n = len(others)
            out.append(('label', f"Linked with {n} other shel{'f' if n == 1 else 'ves'}"))
    from . import selected_card
    out.extend(selected_card.style_blocks(context, cab))
    out.extend(options_panel.field_blocks(context, (
        ('group', size_key, "Size", {'icon': 'cab_cabinet',
                                     'summary': _size_summary, 'fields': size}),
    ), cab))
    if extra is not None and options_panel.section_expanded(context, 'group:' + size_key):
        # A setting kept off the product's groups (a shelf's height is
        # the object's own Z): under the size, as if it were one of them.
        out[-1:-1] = [('indent', b) for b in
                      options_panel.field_blocks(context, extra[1], extra[0])]
    if options:
        out.extend(options_panel.field_blocks(context, (
            ('group', options_key, label, {'icon': icon, 'fields': options}),
        ), owner))
    if tag == LOOSE_BACK_TAG:
        out.extend(options_panel.field_blocks(
            context, _loose_back_texture_fields(), cab))
    from . import support_leg
    if tag == LEG_TAG and not support_leg.kind(root):
        out.extend(options_panel.field_blocks(context, _leg_gothic_fields(), cab))
        out.extend(options_panel.field_blocks(context, _leg_end_fields(), cab))
    out.append(('gap', None))
    out.extend(generic_page.command_blocks(context, generic_page.menu_id(root)))
    return out


# ---- Lifecycle --------------------------------------------------------------

def _update_shelf(obj, context):
    context.view_layer.update()


def register():
    from ...operators import selected_tab, prop_proxy
    prop_proxy.register('FF_SHELF_HEIGHT', {
        'height': prop_proxy.computed(
            lambda o: float(o.location.z),
            lambda o, v: setattr(o.location, 'z', float(v)),
            unit='LENGTH', precision=4),
        'turn': _shelf_turn(),
        'return_left': _return_length('LEFT'),
        'return_right': _return_length('RIGHT'),
    }, after=_update_shelf)
    _register_part_schemas()
    # Ahead of the cabinet page: a wood top or a door part may sit on a
    # cabinet, and is what was picked.
    selected_tab.register_source(SOURCE_KEY, find, blocks, first=True)


def unregister():
    try:
        from ...operators import selected_tab, prop_proxy
        selected_tab.unregister_source(SOURCE_KEY)
        for key in ('FF_SHELF_HEIGHT', MISC_PART_SCHEMA, DOOR_PART_SCHEMA):
            prop_proxy.unregister(key)
    except Exception:
        pass
