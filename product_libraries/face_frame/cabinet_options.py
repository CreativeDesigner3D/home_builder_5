"""The less common options of the cabinet and bay Properties dialogs, on
the SELECTED tab's pages (selected_card).

What a dialog offers the page offers too, so nothing has to be looked
for on the right-click menu: a corner's sections, stile types, finished
bottoms, and the settings of the products that carry their own.
"""

from . import types_face_frame
from . import panel_beside_base


def _card():
    from . import selected_card
    return selected_card


# ---- Conditions ---------------------------------------------------------------

def _clip_args(cab):
    return (cab, cab.corner_type,
            cab.id_data.get('CABINET_TYPE') or cab.cabinet_type)


def clip_calculates(cab):
    _cab, corner, kind = _clip_args(cab)
    return kind == 'BASE' and corner in ('PIE_CUT', 'DIAGONAL')


def clip_auto(cab):
    from . import corner_accessory_models
    return corner_accessory_models.clip_back_is_auto(*_clip_args(cab))


def clip_text(cab):
    from . import corner_accessory_models
    leg = corner_accessory_models.clip_back_leg(*_clip_args(cab))
    return _card()._dist(leg) if leg > 0.0 else "None"


def _blind_stile(side):
    return lambda cab: getattr(cab, f'{side}_stile_type') == 'BLIND'


def _blind_on(side):
    stile = _blind_stile(side)
    return lambda cab: stile(cab) and getattr(cab, f'blind_{side}')


def _garage_blind(cab):
    return (bool(cab.id_data.get('hb_garage_extension', 0.0))
            and (_blind_on('left')(cab) or _blind_on('right')(cab)))


def _finished_bottom(cab):
    return cab.finished_bottom_type != 'NONE'


def _led_route(cab):
    return _finished_bottom(cab) and cab.finished_bottom_led_route


def _takes_finished_bottom(cab):
    return cab.id_data.get('CABINET_TYPE') == 'UPPER'


def _render_light(cab):
    # A corner's route is built without the render light.
    return _led_route(cab) and cab.corner_type == 'NONE'


def _under_cabinet_summary(cab):
    """What is noted under the cabinet, short enough for a closed fold."""
    parts = []
    if cab.light_rail_note != 'AUTO':
        parts.append({'NONE': "No Light Rail", 'RAIL': "Light Rail",
                      'MOLDING': "Light Rail Molding"}[cab.light_rail_note])
    if cab.include_internal_nailer:
        parts.append("Nailer Inside")
    if cab.include_external_nailer:
        parts.append("Nailer Under")
    return ", ".join(parts)


def _solid_top(cab):
    return any(c.get('hb_part_role') == types_face_frame.PART_ROLE_TOP
               for c in cab.id_data.children)


def _slope_text(cab):
    # The recalc publishes the angle only when it could slope the top.
    angle = cab.id_data.get('SLOPED_TOP_ANGLE')
    if angle is None:
        return "Back must be below the top"
    return "%g deg" % angle


def _refrigerator(cab):
    return cab.id_data.get('CLASS_NAME') in ('RefrigeratorCabinet',
                                             'LaundryCabinet')


def _galley(cab):
    return str(cab.id_data.get('CLASS_NAME', '')).startswith('Galley')


# ---- Fields on the cabinet ----------------------------------------------------

def garage_blind_fields():
    """How an appliance garage closes its level of a blind end."""
    return (
        ('bool', 'garage_bottom_full', "Full-Width Bottom",
         {'when': _garage_blind}),
        ('enum', 'garage_bottom_front', "Bottom Front",
         {'when': lambda c: _garage_blind(c) and c.garage_bottom_full}),
        ('enum', 'garage_blind_section', "Blind Section",
         {'when': lambda c: _garage_blind(c) and not c.garage_bottom_full}),
    )


def stile_type_fields():
    out = ()
    for side in ('left', 'right'):
        name = side.title()
        out += (
            ('enum', f'{side}_stile_type', f"{name} Stile Type"),
            ('bool', f'blind_{side}', f"{name} Blind",
             {'when': _blind_stile(side)}),
            ('distance', f'blind_amount_{side}', f"{name} Blind Amount",
             {'when': _blind_on(side)}),
        )
    return out + garage_blind_fields()


def group_fields(root):
    """Folding groups at the end of the cabinet page, each shown on the
    cabinets it means something on."""
    act = _card()._act
    return (
        ('group', 'ff_cab_finished_bottom', "Finished Bottom", {
            'when': _takes_finished_bottom,
            'summary': lambda c: _card()._label_of(c, 'finished_bottom_type'),
            'fields': (
                ('enum', 'finished_bottom_type', "Condition"),
                ('bool', 'finished_bottom_loose', "Sent Loose",
                 {'when': _finished_bottom}),
                ('bool', 'finished_bottom_led_route', "LED Route",
                 {'when': _finished_bottom}),
                ('distance', 'finished_bottom_route_width', "Route Width",
                 {'when': _led_route}),
                ('distance', 'finished_bottom_route_depth', "Route Depth",
                 {'when': _led_route}),
                ('distance', 'finished_bottom_route_inset', "Route Inset",
                 {'when': _led_route}),
                ('bool', 'finished_bottom_light', "LED Light (Render)",
                 {'when': _render_light}),
                ('actions', (
                    act("Choose Bays...", 'hb_face_frame.set_finished_bottom'),
                    act("Apply to Room",
                        'hb_face_frame.apply_finished_bottom_to_room',
                        {'cabinet_name': root.name})), None),
            )}),
        ('group', 'ff_cab_under', "Nailers & Light Rail", {
            'when': _takes_finished_bottom,
            'summary': _under_cabinet_summary,
            'fields': (
                ('bool', 'include_internal_nailer', "Nailer Inside Cabinet"),
                ('bool', 'include_external_nailer', "Nailer Under Cabinet"),
                ('enum', 'light_rail_note', "Light Rail Note"),
            )}),
        ('group', 'ff_cab_sloped_top', "Sloped Top", {
            'when': _solid_top, 'fields': (
                ('bool', 'sloped_top', "Sloped Top"),
                ('distance', 'sloped_top_back_height', "Height at Back",
                 {'when': lambda c: c.sloped_top}),
                ('value', _slope_text, "Slope",
                 {'when': lambda c: c.sloped_top}),
            )}),
        ('group', 'ff_cab_refrigerator', "Refrigerator / Laundry", {
            'when': _refrigerator, 'fields': (
                ('distance', 'refrigerator_opening_height', "Opening Height"),
                ('bool', 'raise_left_to_refrigerator_height',
                 "Raise Left Side"),
                ('bool', 'raise_right_to_refrigerator_height',
                 "Raise Right Side"),
                ('bool', 'refrigerator_stile_left',
                 "Left Stile In Lieu Of Leg"),
                ('bool', 'refrigerator_stile_right',
                 "Right Stile In Lieu Of Leg"),
                ('distance', 'wedge_ceiling_height', "Wedge Ceiling",
                 {'when': lambda c: c.wedge_enabled}),
                ('distance', 'wedge_fudge', "Wedge Fudge",
                 {'when': lambda c: c.wedge_enabled}),
                ('distance', 'wedge_max_height', "Wedge Max Height",
                 {'when': lambda c: c.wedge_enabled}),
            )}),
        ('group', 'ff_cab_galley', "Galley Workstation", {
            'when': _galley, 'fields': (
                ('enum', 'galley_size', "Size"),
                ('distance', 'galley_front_apron_setback',
                 "Front Apron Setback"),
                ('enum', 'galley_drain_bay', "Drain Bay"),
            )}),
    )


# ---- Groups whose fields sit on other owners -----------------------------------

def _section_fields(section, index, cab):
    """One corner section's fields, as the Properties dialog has them."""
    from . import ui_face_frame
    kind = ui_face_frame._CORNER_SECTION_LABELS.get(
        section.content, section.content.replace('_', ' ').title())
    fields = [
        ('label', None, "%d. %s" % (index + 1, kind)),
        ('locked', 'height', "Height", {'unlock': 'unlock_height'}),
    ]
    if section.content == 'GARAGE':
        fields += [('enum', 'garage_door_type', "Garage Door"),
                   ('bool', 'garage_side_doors', "Hinged Doors on Sides")]
    if section.content == 'OPEN':
        fields.append(('number', 'shelf_qty', "Shelves"))
    elif (section.content == 'DOORS'
          and ui_face_frame._corner_door_shelves_on(cab)):
        fields += [
            ('bool', 'unlock_shelf_qty', "Set Shelf Qty"),
            ('number', 'shelf_qty', "Shelves",
             {'when': lambda s: s.unlock_shelf_qty}),
            ('value', lambda s: str(s.shelf_qty), "Shelves",
             {'when': lambda s: not s.unlock_shelf_qty}),
        ]
    if section.content in ('DOORS', 'FALSE_FRONT', 'GARAGE'):
        sides = ['top', 'bottom']
        # Revolving pie cut doors sit inset: no side overlay to set.
        if not (cab.corner_type == 'PIE_CUT'
                and cab.exterior_option == 'REVOLVING_DOORS'):
            sides += ['left', 'right']
        fields += [('locked', f'{side}_overlay', f"{side.title()} Overlay",
                    {'unlock': f'unlock_{side}_overlay'}) for side in sides]
    return tuple(fields)


def _corner_blocks(context, cab):
    if cab.corner_type == 'NONE':
        return []
    parts = [(_section_fields(s, i, cab), s)
             for i, s in enumerate(cab.corner_sections)]
    summary = "%d section%s" % (len(parts), "" if len(parts) == 1 else "s")
    return _card()._owners_group(
        context, 'ff_cab_sections', "Sections & Overlays", summary, parts)


def _mid_stile_blocks(context, cab):
    return _card()._owners_group(
        context, 'ff_cab_mid_stiles', "Mid Stiles", "",
        [((('locked', 'width', "Mid Stile %d" % (i + 1),
            {'unlock': 'unlock'}),), ms)
         for i, ms in enumerate(cab.mid_stile_widths)])


def _ada_blocks(context, root, cab):
    """An accessible sink's knee clearance."""
    if not root.get(types_face_frame.ADA_SINK_TAG):
        return []
    act = _card()._act

    def raked(c):
        return c.ada_side_shape
    bays = sorted((c for c in root.children
                   if c.get(types_face_frame.TAG_BAY_CAGE)),
                  key=lambda b: b.get('hb_bay_index', 0))
    last = max(len(bays) - 1, 0)
    commands = [act("Add Sink Bay", 'hb_face_frame.insert_bay',
                    {'bay_index': last, 'direction': 'AFTER'})]
    if len(bays) > 1:       # deleting the only bay deletes the cabinet
        commands.append(act("Remove Sink Bay", 'hb_face_frame.delete_bay',
                            {'bay_index': last}))
    parts = [((
        ('bool', 'ada_side_shape', "Raked Sides"),
        ('distance', 'ada_side_wall_run', "Full Height At Wall",
         {'when': raked}),
        ('distance', 'ada_side_front_run', "Band At Front", {'when': raked}),
        ('distance', 'ada_side_front_height', "Band Height", {'when': raked}),
        ('enum', 'ada_front_construction', "Front"),
        ('enum', 'ada_angled_front_construction', "Angled Front",
         {'when': raked}),
        ('actions', tuple(commands), None),
    ), cab)]
    if len(bays) > 1:
        parts += [((('enum', 'ada_front_kind', "Bay %d Top"
                     % (b.get('hb_bay_index', 0) + 1)),), b.face_frame_bay)
                  for b in bays]
    return _card()._owners_group(
        context, 'ff_cab_ada', "Knee Clearance", "", parts)


def _panel_blocks(context, root, cab):
    """An applied or standalone panel's openings."""
    if not (root.get(types_face_frame.TAG_APPLIED_PANEL_SIDE)
            or types_face_frame._is_standalone_panel(root)):
        return []
    from . import ui_face_frame
    across, high = ui_face_frame._panel_opening_grid(root)

    def auto(c):
        return c.panel_split_auto
    parts = [((
        ('bool', 'panel_split_auto', "Lay Out by Columns & Rows"),
        ('number', 'panel_vertical_bays', "Across (0 = Auto)",
         {'when': auto}),
        ('number', 'panel_horizontal_rows', "High (0 = Match)",
         {'when': lambda c: auto(c) and not panel_beside_base.sets_rows(c)}),
        ('distance', 'panel_row_rail_width', "Mid Rail Width",
         {'when': lambda c: auto(c) and c.panel_horizontal_rows > 1}),
        ('locked', 'panel_mid_stile_width', "Mid Stile Width",
         {'unlock': 'panel_mid_stile_override', 'when': auto}),
        ('bool', 'panel_x_frame', "X Frame"),
        ('enum', 'panel_beside_base', "Beside Base Cabinet",
         {'when': panel_beside_base.shown}),
        ('distance', 'panel_beside_base_rail', "Rail at Base (0 = Auto)",
         {'when': panel_beside_base.rail_shown}),
    ), cab)]
    if cab.panel_split_auto:
        rows = cab.panel_row_heights
        n = len(rows)
        if cab.panel_horizontal_rows > 1:
            # Top down like the drawings; stored bottom up, each row
            # with the mid rail above it.
            for k in range(n):
                j = n - 1 - k
                parts.append(((('locked', 'height', "Row %d" % (k + 1),
                                {'unlock': 'override'}),), rows[j]))
                if j >= 1:
                    parts.append(((('locked', 'rail_width',
                                    "Mid Rail %d" % (k + 1),
                                    {'unlock': 'rail_override'}),),
                                  rows[j - 1]))
        if len(cab.panel_col_widths) > 1:
            parts += [((('locked', 'width', "Column %d" % (i + 1),
                         {'unlock': 'override'}),), entry)
                      for i, entry in enumerate(cab.panel_col_widths)]
    return _card()._owners_group(
        context, 'ff_cab_panel', "Panel Layout",
        "%d across x %d high" % (across, high), parts)


def cabinet_blocks(context, root, cab, fields):
    """The cabinet page: `fields`, with the groups that sit on other
    owners in among them."""
    from ...operators import options_panel
    cut = next((i for i, f in enumerate(fields)
                if f[1] == 'ff_cab_construction'), len(fields))
    out = list(options_panel.field_blocks(context, fields[:cut], cab))
    out += _corner_blocks(context, cab)
    out += _panel_blocks(context, root, cab)
    out += _ada_blocks(context, root, cab)
    out += options_panel.field_blocks(context, fields[cut:], cab)
    out += _mid_stile_blocks(context, cab)
    return out


# ---- The bay page --------------------------------------------------------------

def drop_filler_fields():
    """A dropped front's fillers. A bay holding an appliance has them
    under Appliances."""
    def dropped(bp):
        card = _card()
        return (card._cab_type(bp) in ('BASE', 'LAP_DRAWER')
                and bp.front_drop > 0.0 and not card._base_held(bp))

    def fillers(bp):
        return dropped(bp) and bp.front_drop_include_fillers

    def typed(bp):
        return fillers(bp) and not bp.front_drop_set_appliance_width
    return (
        ('bool', 'front_drop_include_fillers', "Drop Fillers",
         {'when': dropped}),
        ('bool', 'front_drop_set_appliance_width', "Set Appliance Width",
         {'when': fillers}),
        ('distance', 'front_drop_appliance_width', "Appliance Width",
         {'when': lambda b: fillers(b) and b.front_drop_set_appliance_width}),
        ('distance', 'front_drop_left_filler', "Left Filler",
         {'when': typed}),
        ('distance', 'front_drop_right_filler', "Right Filler",
         {'when': typed}),
    )


def _bay_finish_fields():
    """A bay's finish, as the Finish Bay dialog has it."""
    def on(bp):
        return bp.finish_bay

    def flush(bp):
        return on(bp) and bp.finish_bay_flush
    return (
        ('bool', 'finish_bay', "Finish Bay"),
        ('enum', 'finish_bay_material', "Finish Color", {'when': on}),
        ('enum', 'finish_bay_texture', "Texture", {'when': on}),
        ('enum', 'finish_bay_texture_scope', "Texture On",
         {'when': lambda b: (on(b)
                             and b.finish_bay_texture not in ('NONE', ''))}),
        ('enum', 'finish_bay_beadboard_pattern', "Beadboard",
         {'when': lambda b: on(b) and b.finish_bay_texture == 'BEADBOARD'}),
        ('bool', 'finish_bay_flush', "Finish Flush", {'when': on}),
        ('distance', 'finish_bay_flush_depth', "Flush Depth",
         {'when': flush}),
        ('bool', 'finish_bay_flush_top', "Flush Top", {'when': flush}),
    )


def bay_blocks(context, bay_obj, cab):
    """The bay page's groups that reach the cabinet's settings too: the
    finish, and a garage beside a blind end."""
    card = _card()
    bp = bay_obj.face_frame_bay
    out = card._owners_group(
        context, 'ff_bay_finish', "Finish",
        card._label_of(bp, 'finish_bay_material') if bp.finish_bay else "Off",
        [(_bay_finish_fields(), bp),
         (card.texture_fields(
             lambda: bp.finish_bay and bp.finish_bay_texture), cab)])
    if bp.appliance_garage:
        out += card._owners_group(context, 'ff_bay_garage',
                                  "Appliance Garage", "",
                                  [(garage_blind_fields(), cab)])
    return out
