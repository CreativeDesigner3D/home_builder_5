import bpy
from ... import hb_utils, units
from ..common import appliance_geo
from ..common import door_labels as DL
from ..common import part_edges

class HOME_BUILDER_MT_applied_end_commands(bpy.types.Menu):
    bl_label = "Applied Finished End Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        
        if obj and obj.get('IS_APPLIED_PANEL_5PIECE'):
            layout.operator("hb_frameless.applied_panel_prompts", text="Panel Prompts")
            layout.separator()
        
        layout.operator("hb_frameless.update_finished_end", text="Change Finished End Type")
        layout.separator()
        layout.operator("hb_frameless.remove_applied_end", text="Remove Applied Finished End")


def _draw_finish_conditions(layout, side, sides_label=None, panels=True,
                            auto=False):
    from .operators import ops_finished_ends
    if sides_label:
        layout.label(text=sides_label)
    for ident, name, _desc in ops_finished_ends.FINISH_CONDITIONS:
        if not panels and ident in ('SLAB', '5PIECE'):
            continue
        op = layout.operator("hb_frameless.set_finish_condition", text=name)
        op.side = side
        op.condition = ident
    if auto:
        layout.operator("hb_frameless.auto_finish_condition",
                        text="Automatic").side = side


def _draw_bottom_finish(layout, side, label):
    """An upper's underside: the bottom itself unfinished or finished,
    or a panel of finished stock applied under it."""
    from .operators import ops_finished_ends
    _draw_finish_conditions(layout, side, label, panels=False)
    for ident, name, _desc in ops_finished_ends.FINISHED_BOTTOM_PANELS:
        layout.operator("hb_frameless.set_finished_bottom_panel",
                        text=name).panel = ident
    _draw_light_valance(layout)


def _draw_light_valance(layout):
    from .operators import ops_finished_ends
    on = ops_finished_ends.light_valance_on(bpy.context)
    layout.operator("hb_frameless.toggle_light_valance",
                    text="3/4\" Light Valance",
                    icon='CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT')


def _draw_panel_options(layout, cabinet, side):
    """The sizes of the panel applied to ``side``, when there is one: a
    slab's thickness, reach and height, or a five-piece's rails and
    stiles."""
    if cabinet is None:
        return
    panel = next((c for c in cabinet.children
                  if c.get('IS_APPLIED_END_' + side)), None)
    if panel is None:
        return
    if panel.get('IS_APPLIED_PANEL_5PIECE'):
        op = layout.operator("hb_frameless.update_finished_end",
                             text="5-Piece Panel Options...")
        op.side = side
        op.finished_end_type = '5PIECE'
    else:
        layout.operator("hb_frameless.applied_end_prompts",
                        text="Applied Finished End Options...").side = side


class HOME_BUILDER_MT_finish_condition(bpy.types.Menu):
    """A side's finish condition on every selected cabinet."""
    bl_label = "Finish Condition"

    def draw(self, context):
        layout = self.layout
        from .operators import ops_finished_ends
        cabinet = hb_utils.get_cabinet_bp(context.object)
        for side, label in (('LEFT', "Left End:"), ('RIGHT', "Right End:"),
                            ('BACK', "Back:")):
            _draw_finish_conditions(layout, side, label, auto=True)
            _draw_panel_options(layout, cabinet, side)
            layout.separator()
        # A wall cabinet's top follows its height until it is set by hand.
        _draw_finish_conditions(
            layout, 'TOP', "Top:", panels=False,
            auto=bool(ops_finished_ends.finished_bottom_cabinets(context)))
        if ops_finished_ends.finished_bottom_cabinets(context):
            layout.separator()
            _draw_bottom_finish(layout, 'BOTTOM', "Bottom:")
        elif ops_finished_ends.light_valance_cabinets(context):
            layout.separator()
            _draw_light_valance(layout)


def _draw_pipe_chase(layout, context):
    from .operators import ops_cabinet
    root = ops_cabinet._chase_root(context)
    if root is None:
        return
    from . import pipe_chase
    if pipe_chase.spec(root) is None:
        layout.operator("hb_frameless.add_pipe_chase", text="Add Pipe Chase...")
    else:
        layout.operator("hb_frameless.add_pipe_chase", text="Edit Pipe Chase...")
        layout.operator("hb_frameless.remove_pipe_chase", text="Remove Pipe Chase")


def _draw_cutouts(layout, obj):
    """Add / Edit / Remove hole-or-route cutouts on a parametric part;
    the cutout tool is shared with the face frame library."""
    from ..face_frame import menus_face_frame
    menus_face_frame._draw_cutout_items(layout, obj)


class HOME_BUILDER_MT_carcass_part_commands(bpy.types.Menu):
    """A side, back, top or bottom of a cabinet: its finish condition
    (for every carcass part selected), then the cabinet's commands."""
    bl_label = "Carcass Part Commands"

    def draw(self, context):
        from . import exposure, solver_frameless
        from .operators import ops_finished_ends
        layout = self.layout
        obj = context.object
        side = ops_finished_ends.FINISH_ROLE_SIDES.get(
            obj.get(solver_frameless.PART_ROLE_KEY)) if obj else None
        if side == 'BOTTOM' and ops_finished_ends.takes_finished_bottom(obj.parent):
            _draw_bottom_finish(layout, 'PART', "Bottom Finish:")
            layout.separator()
        elif side is not None:
            _draw_finish_conditions(layout, 'PART',
                                    side.replace('_', ' ').title() + " Finish:",
                                    panels=side in ops_finished_ends.PANEL_SIDES,
                                    auto=(side in exposure.SIDES + exposure.BACKS
                                          or (side == 'TOP' and obj.parent is not None
                                              and (ops_finished_ends
                                                   .takes_finished_bottom(obj.parent)
                                                   or (exposure.is_corner(obj.parent)
                                                       and exposure.takes_auto_top(
                                                           obj.parent))))
                                          or (side == 'BOTTOM' and obj.parent is not None
                                              and exposure.takes_auto_bottom(
                                                  obj.parent))))
            if (side == 'BOTTOM'
                    and ops_finished_ends.takes_light_valance(obj.parent)):
                _draw_light_valance(layout)
            layout.separator()
        layout.operator("hb_frameless.cabinet_prompts", text="Cabinet Prompts")
        layout.operator("hb_frameless.finish_interior", text="Finish Interior")
        part_edges.draw_menu(layout, obj)
        _draw_pipe_chase(layout, context)
        _draw_cutouts(layout, obj)


def solver_frameless_root(obj):
    """The frameless base cabinet ``obj`` belongs to, or None."""
    from . import solver_frameless
    root = solver_frameless.cabinet_root(obj)
    if (root is None or solver_frameless.carcass_kind(root) != 'BASE'
            or root.get('CABINET_TYPE', 'BASE') != 'BASE'):
        return None
    return root


class HOME_BUILDER_MT_cabinet_commands(bpy.types.Menu):
    bl_label = "Cabinet Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        if obj is not None and not obj.get('IS_APPLIED_PANEL_5PIECE') and any(
                obj.get('IS_APPLIED_END_' + s) for s in ('LEFT', 'RIGHT', 'BACK')):
            layout.operator("hb_frameless.applied_end_prompts", text="Applied Finished End Options...")
        layout.operator("hb_frameless.cabinet_prompts", text="Cabinet Prompts")
        from . import blind_corner
        if (obj is not None and blind_corner.placed_corner(
                hb_utils.get_cabinet_bp(obj)) is not None):
            op = layout.operator("hb_frameless.set_blind_corner",
                                 text="Blind Corner...")
            op.edit = True
        root = obj
        while root is not None and root.get('CORNER_TYPE') is None:
            root = root.parent
        if (root is not None and root.get('CORNER_TYPE') in ('DIAGONAL', 'PIECUT')
                and not any(c.get('IS_FRAMELESS_BAY_CAGE') for c in root.children)):
            layout.operator("hb_frameless.add_corner_opening",
                            text="Make Corner Opening Editable")
        if root is not None and root.get('CORNER_TYPE') in ('DIAGONAL', 'PIECUT'):
            other = 'PIECUT' if root.get('CORNER_TYPE') == 'DIAGONAL' else 'DIAGONAL'
            op = layout.operator("hb_frameless.change_corner_style",
                                 text=("Change to Pie Cut Corner" if other == 'PIECUT'
                                       else "Change to Diagonal Corner"))
            op.corner_type = other
        if (root is not None and root.get('CORNER_TYPE') == 'DIAGONAL'
                and root.get('CABINET_TYPE') == 'BASE'):
            from .operators import ops_cabinet as _oc
            use = _oc.base_appliance(root)
            for kind, text in (('SINK', "Make Corner Sink Base"),
                               ('STANDARD', "Make Standard Corner")):
                if kind != use:
                    layout.operator("hb_frameless.set_base_appliance",
                                    text=text).kind = kind
        if (root is None and obj is not None):
            from .operators import ops_cabinet as _oc
            base = solver_frameless_root(obj)
            if base is not None:
                use = _oc.base_appliance(base)
                for kind, text in (('SINK', "Make Sink Base"),
                                   ('COOKTOP', "Make Cooktop Base"),
                                   ('STANDARD', "Make Standard Base")):
                    if kind != use:
                        layout.operator("hb_frameless.set_base_appliance",
                                        text=text).kind = kind
        if obj is not None:
            from .operators import ops_cabinet as _oc2
            from . import solver_frameless as _sf
            _root = _sf.cabinet_root(obj)
            if _root is not None and _oc2.angled_corner_for(_root) is not None:
                layout.operator("hb_frameless.add_angled_corner_filler",
                                text="Angled Corner Filler...")
        layout.operator("hb_frameless.adjust_multiple_cabinet_widths", text="Adjust Cabinet Sizes")
        layout.operator("hb_frameless.equalize_cabinet_widths", text="Equal Widths")
        layout.operator("hb_frameless.duplicate_cabinet", text="Duplicate Cabinet",
                        icon='DUPLICATE')
        layout.operator("home_builder.copy_cabinet", text="Copy Cabinet",
                        icon='COPYDOWN')
        layout.separator()
        layout.operator("hb_frameless.drop_cabinet_to_countertop", text="Drop to Countertop")
        layout.separator()
        layout.menu("HOME_BUILDER_MT_finish_condition", text="Finish Condition")
        layout.operator("hb_frameless.finish_interior", text="Finish Interior")
        _draw_pipe_chase(layout, context)
        from ..common import recessed
        recessed.draw_menu_item(layout, context)
        
        # Show "Create Cabinet Group" if multiple cabinets are selected
        selected_cabinets = set()
        for obj in context.selected_objects:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp:
                selected_cabinets.add(cabinet_bp)
        
        if len(selected_cabinets) > 1:
            layout.separator()
            layout.operator("hb_frameless.create_cabinet_group", text="Create Cabinet Group")
        
        layout.separator()
        layout.operator("home_builder.split_off_room", text="Split Off to New Room")
        layout.operator("hb_frameless.delete_cabinet", text="Delete Cabinet")


class HOME_BUILDER_MT_bay_commands(bpy.types.Menu):
    bl_label = "Bay Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.edit_splitter_openings", text="Edit Opening Sizes")
        layout.operator("hb_frameless.edit_front_heights", text="Edit Door/Drawer Sizes")
        layout.separator()
        layout.menu("HOME_BUILDER_MT_bay_change_configuration", text="Change Configuration")
        layout.separator()
        layout.operator("hb_frameless.finish_interior", text="Finish Interior")
        

class HOME_BUILDER_MT_bay_change_configuration(bpy.types.Menu):
    bl_label = "Change Bay Configuration"

    def draw(self, context):
        from ... import hb_utils
        
        layout = self.layout
        
        # Detect cabinet type from selected object
        cabinet_type = 'BASE'  # Default
        obj = context.object
        if obj:
            bay_bp = obj if 'IS_FRAMELESS_BAY_CAGE' in obj else hb_utils.get_bay_bp(obj)
            if bay_bp:
                cabinet_bp = hb_utils.get_cabinet_bp(bay_bp)
                if cabinet_bp:
                    cabinet_type = cabinet_bp.get('CABINET_TYPE', 'BASE')
        
        from . import bay_config
        if obj is not None and bay_config.in_pie_cut(obj):
            for key, label in bay_config.PRESETS[bay_config.PIE_CUT]:
                layout.operator("hb_frameless.change_bay_opening",
                                text=label).opening_type = key
            return
        if cabinet_type == 'BASE':
            self.draw_base_options(layout)
        elif cabinet_type == 'UPPER':
            self.draw_upper_options(layout)
        elif cabinet_type == 'TALL':
            self.draw_tall_options(layout)
        else:
            self.draw_base_options(layout)  # Fallback
        
        layout.separator()
        layout.operator("hb_frameless.custom_vertical_splitter", text="Custom Vertical...",icon='COLLAPSEMENU')
        layout.operator("hb_frameless.custom_horizontal_splitter", text="Custom Horizontal...",icon='PAUSE')
    
    def draw_base_options(self, layout):
        """Draw options for base cabinets."""
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_SWING).opening_type = 'LEFT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_SWING).opening_type = 'RIGHT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE).opening_type = 'DOUBLE_DOORS'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text=DL.DRAWER_1_DOOR).opening_type = 'DOOR_DRAWER'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DRAWER_2_DOORS).opening_type = '1_DRAWER_2_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.TWO_DRAWERS_2_DOORS).opening_type = '2_DRAWER_2_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="4 Drawers").opening_type = '4_DRAWER_STACK'
        layout.operator("hb_frameless.change_bay_opening", text="3 Drawers").opening_type = '3_DRAWER_STACK'
        layout.operator("hb_frameless.change_bay_opening", text="2 Drawers").opening_type = '2_DRAWER_STACK'
        layout.operator("hb_frameless.change_bay_opening", text="1 Drawer").opening_type = 'SINGLE_DRAWER'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="False Front").opening_type = 'FALSE_FRONT'
        layout.operator("hb_frameless.change_bay_opening", text="Pullout").opening_type = 'PULLOUT'
        layout.operator("hb_frameless.change_bay_opening", text="Pullout with Drawer").opening_type = 'PULLOUT_WITH_DRAWER'
        layout.operator("hb_frameless.change_bay_opening", text="Microwave with Drawer").opening_type = 'MICROWAVE_DRAWER'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Open with Shelves").opening_type = 'OPEN_WITH_SHELVES'
        layout.operator("hb_frameless.change_bay_opening", text="Open").opening_type = 'OPEN'
    
    def draw_upper_options(self, layout):
        """Draw options for upper cabinets."""
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_SWING).opening_type = 'LEFT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_SWING).opening_type = 'RIGHT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE).opening_type = 'DOUBLE_DOORS'
        layout.operator("hb_frameless.change_bay_opening", text=DL.LIFT_UP).opening_type = 'FLIP_UP_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_STACKED).opening_type = 'LEFT_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_STACKED).opening_type = 'RIGHT_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE_STACKED).opening_type = 'DOUBLE_STACKED_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOORS_WITH_1_DRAWER).opening_type = 'DOORS_WITH_1_DRAWER'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOORS_WITH_2_DRAWERS).opening_type = 'DOORS_WITH_2_DRAWER'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOORS_WITH_3_DRAWERS).opening_type = 'DOORS_WITH_3_DRAWER'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Doors with Pullout").opening_type = 'DOORS_WITH_PULLOUT'
        layout.operator("hb_frameless.change_bay_opening", text="Pullout").opening_type = 'PULLOUT'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="False Front").opening_type = 'FALSE_FRONT'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Open with Shelves").opening_type = 'OPEN_WITH_SHELVES'
        layout.operator("hb_frameless.change_bay_opening", text="Open").opening_type = 'OPEN'
    
    def draw_tall_options(self, layout):
        """Draw options for tall cabinets."""
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_SWING).opening_type = 'LEFT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_SWING).opening_type = 'RIGHT_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE).opening_type = 'DOUBLE_DOORS'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_STACKED).opening_type = 'LEFT_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_STACKED).opening_type = 'RIGHT_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE_STACKED).opening_type = 'DOUBLE_STACKED_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text=DL.LEFT_3_STACKED).opening_type = 'LEFT_3_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.RIGHT_3_STACKED).opening_type = 'RIGHT_3_STACKED_DOOR'
        layout.operator("hb_frameless.change_bay_opening", text=DL.DOUBLE_3_STACKED).opening_type = 'DOUBLE_3_STACKED_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Built In Appliance").opening_type = 'APPLIANCE'
        layout.operator("hb_frameless.change_bay_opening", text="Built In Double Appliance").opening_type = 'DOUBLE_APPLIANCE'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Doors with Tall Pullout").opening_type = 'DOORS_WITH_TALL_PULLOUT'
        layout.operator("hb_frameless.change_bay_opening", text="Tall Pullout").opening_type = 'TALL_PULLOUT'
        layout.separator()
        layout.operator("hb_frameless.change_bay_opening", text="Open with Shelves").opening_type = 'OPEN_WITH_SHELVES'
        layout.operator("hb_frameless.change_bay_opening", text="Open").opening_type = 'OPEN'


def _draw_open_close(layout, context):
    from .operators import op_open_mode
    if op_open_mode.opening_to_toggle(context.object) is not None:
        layout.operator("hb_frameless.toggle_front_open", text="Open / Close")


def _draw_drawer_interior(layout, context):
    """Drawer Interior and Pullout Model entries for a drawer or pullout:
    its opening, front, box or an insert. Returns whether they were drawn."""
    from . import interior_items
    if interior_items.drawer_opening_for(context.object) is None:
        return False
    layout.operator("hb_frameless.drawer_interior", text="Drawer Interior...")
    layout.operator("hb_frameless.pullout_model", text="Pullout Model...")
    return True


def _draw_opening_accessory(layout, context):
    """Add Accessory for a door or open opening the catalog has
    accessories for: the opening, its door, interior or a part in it."""
    from .operators.ops_interior import opening_accessories_available
    if not opening_accessories_available(context.object):
        return False
    layout.operator("hb_frameless.add_opening_accessory", text="Add Accessory...")
    return True


def _draw_opening_shelves(layout, context):
    """Remove the fixed shelf above or below an opening in a stack of
    openings (one larger opening), or add one (two openings)."""
    from .operators.ops_opening import stacked_opening_place
    place = stacked_opening_place(context.object) if context.object else None
    if place is None:
        return
    _splitter, index, count = place
    if index < count:
        op = layout.operator("hb_frameless.remove_opening_shelf", text="Remove Shelf Below")
        op.side = 'BELOW'
    if index > 1:
        op = layout.operator("hb_frameless.remove_opening_shelf", text="Remove Shelf Above")
        op.side = 'ABOVE'
    layout.operator("hb_frameless.add_opening_shelf", text="Add Shelf")


class HOME_BUILDER_MT_opening_commands(bpy.types.Menu):
    bl_label = "Opening Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.opening_prompts", text="Opening Prompts")
        layout.operator("hb_frameless.edit_splitter_openings", text="Edit Opening Sizes")
        layout.operator("hb_frameless.edit_front_heights", text="Edit Door/Drawer Sizes")
        _draw_opening_shelves(layout, context)
        _draw_drawer_interior(layout, context)
        _draw_opening_accessory(layout, context)
        _draw_open_close(layout, context)
        layout.operator("hb_frameless.finish_interior", text="Finish Interior")
        layout.separator()
        layout.menu("HOME_BUILDER_MT_opening_change", text="Change Opening")
        layout.menu("HOME_BUILDER_MT_interior_change", text="Change Interior")


class HOME_BUILDER_MT_opening_change(bpy.types.Menu):
    bl_label = "Change Opening"

    def draw(self, context):
        from . import bay_config
        layout = self.layout
        layout.operator("hb_frameless.change_opening_type", text=DL.LEFT_SWING).opening_type = 'LEFT_DOOR'
        layout.operator("hb_frameless.change_opening_type", text=DL.RIGHT_SWING).opening_type = 'RIGHT_DOOR'
        layout.operator("hb_frameless.change_opening_type", text=DL.DOUBLE).opening_type = 'DOUBLE_DOORS'
        if bay_config.in_pie_cut(context.object):
            layout.operator("hb_frameless.change_opening_type", text="Open (No Front)").opening_type = 'OPEN'
            layout.operator("hb_frameless.change_opening_type", text="Open with Shelves").opening_type = 'OPEN_WITH_SHELVES'
            return
        layout.operator("hb_frameless.change_opening_type", text=DL.LIFT_UP).opening_type = 'FLIP_UP_DOOR'
        layout.separator()
        layout.operator("hb_frameless.change_opening_type", text="Drawer").opening_type = 'SINGLE_DRAWER'
        layout.operator("hb_frameless.change_opening_type", text="Pullout").opening_type = 'PULLOUT'
        layout.operator("hb_frameless.change_opening_type", text="False Front").opening_type = 'FALSE_FRONT'
        layout.separator()
        layout.operator("hb_frameless.change_opening_type", text="Open (No Front)").opening_type = 'OPEN'
        layout.operator("hb_frameless.change_opening_type", text="Open with Shelves").opening_type = 'OPEN_WITH_SHELVES'
        layout.separator()
        layout.operator("hb_frameless.change_opening_type", text="Appliance").opening_type = 'APPLIANCE'
        layout.separator()
        layout.operator("hb_frameless.custom_vertical_splitter", text="Custom Vertical...",icon='COLLAPSEMENU')
        layout.operator("hb_frameless.custom_horizontal_splitter", text="Custom Horizontal...",icon='PAUSE')


class HOME_BUILDER_MT_door_front_commands(bpy.types.Menu):
    bl_label = "Door/Drawer Front Commands"

    def draw(self, context):
        layout = self.layout
        from .operators import ops_cabinet
        if ops_cabinet.hb_frameless_OT_add_corner_opening.poll(context):
            layout.operator("hb_frameless.add_corner_opening",
                            text="Make Corner Opening Editable")
            layout.separator()
        layout.operator("hb_frameless.door_front_prompts", text="Front Prompts")
        layout.operator_menu_enum("hb_frameless.set_front_handle_type",
                                  "handle_type", text="Handle")
        layout.operator("hb_frameless.set_front_pull",
                        text="Pull for Selected...")
        from ..common import front_hardware
        if front_hardware.takes_hardware(context.object):
            layout.operator("hb_frameless.set_front_hardware_type",
                            text="Hardware Type...")
        layout.operator("hb_frameless.set_selected_front_style",
                        text="Door Style for Selected...")
        from . import edge_pulls
        obj = context.object
        layout.operator("hb_frameless.toggle_front_lock",
                        text="Remove Lock" if obj is not None and obj.get(edge_pulls.LOCK_KEY)
                        else "Add Lock")
        _draw_drawer_interior(layout, context)
        _draw_opening_accessory(layout, context)
        _draw_open_close(layout, context)
        layout.separator()
        layout.operator("hb_frameless.delete_front", text="Delete Front")


class HOME_BUILDER_MT_interior_commands(bpy.types.Menu):
    bl_label = "Interior Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.interior_prompts", text="Interior Options...")
        _draw_opening_accessory(layout, context)
        layout.separator()
        layout.menu("HOME_BUILDER_MT_interior_change", text="Change Interior")


class HOME_BUILDER_MT_interior_change(bpy.types.Menu):
    bl_label = "Change Interior"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.change_interior_type", text="Shelves").interior_type = 'SHELVES'
        from . import bay_config
        if bay_config.in_pie_cut(context.object):
            layout.operator("hb_frameless.change_interior_type", text="Empty (No Interior)").interior_type = 'EMPTY'
            return
        layout.operator("hb_frameless.change_interior_type", text="Roll-outs").interior_type = 'ROLLOUTS'
        layout.operator("hb_frameless.change_interior_type", text="Roll-out Shelves").interior_type = 'PULLOUT_SHELVES'
        layout.operator("hb_frameless.change_interior_type", text="Tray Dividers").interior_type = 'TRAY_DIVIDERS'
        layout.operator("hb_frameless.change_interior_type", text="Half Depth Shelves").interior_type = 'HALF_DEPTH_SHELVES'
        layout.operator("hb_frameless.change_interior_type", text="Quarter Depth Shelves").interior_type = 'QUARTER_DEPTH_SHELVES'
        layout.operator("hb_frameless.change_interior_type", text="Glass Shelves").interior_type = 'GLASS_SHELVES'
        layout.operator("hb_frameless.change_interior_type", text="Closet Rod").interior_type = 'CLOSET_ROD'
        layout.operator("hb_frameless.change_interior_type", text="Shoe Shelves").interior_type = 'SHOE_SHELVES'
        layout.menu("HOME_BUILDER_MT_interior_change_bar_storage", text="Wine & Bar Storage")
        layout.operator("hb_frameless.change_interior_type", text="Empty (No Interior)").interior_type = 'EMPTY'
        layout.separator()
        layout.operator("hb_frameless.add_interior_split", text="Add Division").kind = 'DIVISION'
        layout.operator("hb_frameless.add_interior_split", text="Add Fixed Shelf").kind = 'FIXED_SHELF'
        layout.operator("hb_frameless.custom_interior_horizontal", text="Custom Divisions...")
        layout.operator("hb_frameless.custom_interior_vertical", text="Custom Fixed Shelves...")


class HOME_BUILDER_MT_interior_change_bar_storage(bpy.types.Menu):
    bl_label = "Wine & Bar Storage"

    def draw(self, context):
        from .operators.ops_interior import _ITEM_KIND_LABELS
        from .interior_items import BAR_STORAGE_KINDS
        layout = self.layout
        for kind in BAR_STORAGE_KINDS:
            layout.operator("hb_frameless.change_interior_type",
                            text=_ITEM_KIND_LABELS[kind]).interior_type = kind


class HOME_BUILDER_MT_interior_part_commands(bpy.types.Menu):
    bl_label = "Interior Part Commands"

    def draw(self, context):
        layout = self.layout
        if _draw_drawer_interior(layout, context):
            _draw_open_close(layout, context)
            layout.separator()
        layout.operator("hb_frameless.interior_prompts", text="Interior Options...")
        _draw_opening_accessory(layout, context)
        layout.separator()
        layout.menu("HOME_BUILDER_MT_interior_change", text="Change Interior")
        part_edges.draw_menu(layout, context.object)
        _draw_cutouts(layout, context.object)
        layout.separator()
        layout.operator("hb_frameless.delete_interior_part", text="Delete Part")


class HOME_BUILDER_MT_floating_shelf_commands(bpy.types.Menu):
    bl_label = "Floating Shelf Commands"

    def draw(self, context):
        layout = self.layout
        # Collect distinct floating-shelf products in the selection so the
        # multi-shelf adjust tool only appears when there are 2+ to align.
        shelf_bps = set()
        for o in context.selected_objects:
            cur = o
            while cur:
                if cur.get('PART_TYPE') == 'FLOATING_SHELF':
                    shelf_bps.add(cur.name)
                    break
                cur = cur.parent
        if len(shelf_bps) > 1:
            layout.operator("hb_frameless.adjust_floating_shelves", text="Adjust Spacing & Heights...")
            layout.separator()
        layout.operator("hb_frameless.product_prompts", text="Floating Shelf Prompts")
        from . import corner_shelf
        from .operators import ops_products
        shelf = ops_products.get_product_bp(context.object)
        if corner_shelf.is_shelf(shelf):
            layout.separator()
            now = corner_shelf.turn(shelf)
            for side, text in (('LEFT', "Turn Corner Left"),
                               ('RIGHT', "Turn Corner Right"),
                               ('NONE', "Straight Shelf")):
                if side != corner_shelf.TURNS[now].upper():
                    layout.operator("hb_frameless.turn_shelf_corner",
                                    text=text).side = side
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Floating Shelf")


class HOME_BUILDER_MT_valance_commands(bpy.types.Menu):
    bl_label = "Valance Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.product_prompts", text="Valance Prompts")
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Valance")


class HOME_BUILDER_MT_support_frame_commands(bpy.types.Menu):
    bl_label = "Support Frame Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.product_prompts", text="Support Frame Prompts")
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Support Frame")


class HOME_BUILDER_MT_half_wall_commands(bpy.types.Menu):
    bl_label = "Half Wall Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.product_prompts", text="Half Wall Prompts")
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Half Wall")


class HOME_BUILDER_MT_leg_commands(bpy.types.Menu):
    bl_label = "Leg Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.product_prompts", text="Leg Prompts")
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Leg")


class HOME_BUILDER_MT_part_commands(bpy.types.Menu):
    bl_label = "Part Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("hb_frameless.product_prompts", text="Part Prompts")
        layout.separator()
        obj = context.object
        is_misc = False
        if obj:
            current = obj
            while current:
                if current.get('IS_FRAMELESS_MISC_PART'):
                    is_misc = True
                    break
                current = current.parent
        if is_misc:
            layout.operator("hb_frameless.convert_to_door_panel", text="Convert to Door Panel")
            layout.separator()
        part_edges.draw_menu(layout, obj)
        _draw_cutouts(layout, obj)
        layout.separator()
        layout.operator("hb_frameless.delete_product", text="Delete Part")


class HOME_BUILDER_MT_appliance_commands(bpy.types.Menu):
    bl_label = "Appliance Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        if obj is not None and obj.get('APPLIANCE_TYPE') == 'HOOD':
            # A range hood can be a wood hood or a generic stainless
            # model; each dialog takes the other down when it builds.
            layout.operator("home_builder.wood_hood_prompts",
                            text="Wood Hood Prompts", icon='MOD_BEVEL')
            layout.operator("home_builder.appliance_prompts",
                            text="Appliance Prompts")
        elif obj is not None and appliance_geo.supports(obj):
            # Size and 3D model in one dialog for the types that have a
            # model; the others keep the size-only prompts.
            layout.operator("home_builder.appliance_prompts",
                            text="Appliance Prompts")
        else:
            layout.operator("hb_frameless.appliance_prompts", text="Appliance Prompts")
        if obj is not None and obj.get('APPLIANCE_TYPE') in {'DISHWASHER', 'REFRIGERATOR',
                                                            'UNDER_COUNTER'}:
            layout.operator("hb_face_frame.add_appliance_panels", text="Appliance Panels", icon='MOD_SOLIDIFY')
        if obj is not None and obj.get('APPLIANCE_TYPE') in appliance_geo.FIXTURE_TYPES:
            layout.operator("home_builder.fit_fixture_between_walls", icon='ARROW_LEFTRIGHT')
        layout.operator("hb_frameless.set_appliance_label",
                        text="Set Label...", icon='FONT_DATA')
        layout.separator()
        layout.operator("hb_frameless.delete_appliance", text="Delete Appliance")


classes = (
    HOME_BUILDER_MT_applied_end_commands,
    HOME_BUILDER_MT_finish_condition,
    HOME_BUILDER_MT_carcass_part_commands,
    HOME_BUILDER_MT_cabinet_commands,
    HOME_BUILDER_MT_bay_commands,
    HOME_BUILDER_MT_bay_change_configuration,
    HOME_BUILDER_MT_opening_commands,
    HOME_BUILDER_MT_opening_change,
    HOME_BUILDER_MT_door_front_commands,
    HOME_BUILDER_MT_interior_commands,
    HOME_BUILDER_MT_interior_change,
    HOME_BUILDER_MT_interior_change_bar_storage,
    HOME_BUILDER_MT_interior_part_commands,
    HOME_BUILDER_MT_floating_shelf_commands,
    HOME_BUILDER_MT_valance_commands,
    HOME_BUILDER_MT_support_frame_commands,
    HOME_BUILDER_MT_half_wall_commands,
    HOME_BUILDER_MT_leg_commands,
    HOME_BUILDER_MT_part_commands,
    HOME_BUILDER_MT_appliance_commands,
)

register, unregister = bpy.utils.register_classes_factory(classes)
