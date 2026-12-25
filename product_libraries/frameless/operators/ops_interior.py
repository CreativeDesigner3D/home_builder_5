import bpy
import math
from .. import types_frameless
from .. import solver_frameless
from .. import props_hb_frameless
from .. import interior_items
from .... import hb_utils, hb_types, units
from ....units import inch


def get_default_shelf_quantity(opening_height, opening_depth):
    """The catalog number of shelves for an opening this tall and deep
    (both in meters)."""
    return solver_frameless.table_shelf_quantity(opening_depth, opening_height)


def show_in_selection_mode(context, cabinet_bp):
    """Give a cabinet whose interior was just rebuilt the look of the
    current selection mode. Parts and cages that are built new come in
    plain - the cage showing, the parts not lifted in front the way
    Interiors mode shows them - until the mode is applied to them.
    Applying it selects whatever the mode offers, so the selection is
    put back the way it was found."""
    if cabinet_bp is None:
        return
    from .ops_placement import apply_frameless_selection_mode
    view_layer = context.view_layer
    was_selected = set()
    for obj in [cabinet_bp, *cabinet_bp.children_recursive]:
        try:
            if obj.select_get(view_layer=view_layer):
                was_selected.add(obj.name)
        except RuntimeError:
            pass
    try:
        apply_frameless_selection_mode(context, cabinet_bp)
    except Exception as e:
        print(f"frameless interior: selection mode not applied: {e}")
        return
    for obj in [cabinet_bp, *cabinet_bp.children_recursive]:
        try:
            obj.select_set(obj.name in was_selected, view_layer=view_layer)
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------
# Drawers: box construction and accessories
# ---------------------------------------------------------------------------
# The construction and slide lists, the accessory search and the list
# widgets come from the face frame library; the picks are stored on the
# frameless drawer opening in the same property group.

def _ff_ops():
    from ...face_frame.operators import ops_cabinet
    return ops_cabinet


def _construction_enum(self, context):
    return _ff_ops()._drawer_box_construction_enum(self, context)


def _slides_enum(self, context):
    return _ff_ops()._drawer_slides_enum(self, context)


def _pick_owner(name):
    """The drawer opening or items interior a pick is stored on."""
    obj = bpy.data.objects.get(name) if name else None
    if obj is None:
        return None
    if interior_items.is_items_interior(obj):
        return obj
    return interior_items.drawer_opening_for(obj)


def _update_dialog_construction(self, context):
    owner = _pick_owner(self.opening_name)
    if owner is not None:
        _ff_ops()._set_opening_construction(owner, self.construction)


def _update_dialog_slides(self, context):
    owner = _pick_owner(self.opening_name)
    if owner is not None:
        _ff_ops()._set_opening_slides(owner, self.slides)


def _seed_picks(op, owner):
    """Show the owner's current picks in the dialog's dropdowns. A code
    the host no longer offers stays on Project Default."""
    default = _ff_ops().DRAWER_BOX_CONSTRUCTION_DEFAULT
    props = owner.face_frame_opening
    for attr, code in (('construction', props.drawer_box_construction),
                       ('slides', props.drawer_slides)):
        try:
            setattr(op, attr, code or default)
        except TypeError:
            pass


def draw_box_picks(layout, op):
    """Construction and slide dropdowns, each only when the host offers
    options."""
    ff = _ff_ops()
    shown = False
    if ff.drawer_box_construction_options():
        layout.prop(op, 'construction')
        shown = True
    if ff.drawer_slides_options():
        layout.prop(op, 'slides')
        shown = True
    return shown


def draw_u_notch(layout, props, text):
    """U-notch toggle and its size, for a drawer opening or one roll-out
    box (the fields have the same names on both)."""
    row = layout.row(align=True)
    row.prop(props, 'sink_duo', text=text)
    if props.sink_duo:
        row.prop(props, 'sink_duo_notch_width', text="Width")
        row.prop(props, 'sink_duo_notch_depth', text="Depth (0 = Auto)")


class hb_frameless_AccessorySearchRow(bpy.types.PropertyGroup):
    """One result row in the drawer accessory search."""
    code: bpy.props.StringProperty() # type: ignore
    label: bpy.props.StringProperty() # type: ignore
    name: bpy.props.StringProperty() # type: ignore
    section: bpy.props.StringProperty() # type: ignore
    group: bpy.props.StringProperty() # type: ignore
    render_kind: bpy.props.StringProperty() # type: ignore


def _populate_search(self, context):
    _ff_ops()._populate_drawer_accessory_search(self, context)


class hb_frameless_OT_drawer_add_accessory(bpy.types.Operator):
    bl_idname = "hb_frameless.drawer_add_accessory"
    bl_label = "Add"
    bl_description = "Add this accessory to the drawer"
    bl_options = {'UNDO', 'INTERNAL'}

    opening_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore
    code: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore

    def execute(self, context):
        opening = interior_items.drawer_opening_for(
            bpy.data.objects.get(self.opening_name))
        if opening is None or not self.code:
            return {'CANCELLED'}
        if interior_items.add_drawer_accessory(opening, self.code) is None:
            self.report({'WARNING'}, "Unknown accessory")
            return {'CANCELLED'}
        hb_utils.run_calc_fix(context, opening)
        return {'FINISHED'}


class hb_frameless_OT_drawer_remove_accessory(bpy.types.Operator):
    bl_idname = "hb_frameless.drawer_remove_accessory"
    bl_label = "Remove"
    bl_description = "Remove the selected accessory from the drawer"
    bl_options = {'UNDO', 'INTERNAL'}

    opening_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore

    def execute(self, context):
        opening = interior_items.drawer_opening_for(
            bpy.data.objects.get(self.opening_name))
        if opening is None:
            return {'CANCELLED'}
        props = interior_items.item_props(opening)
        idx = props.interior_items_index
        if not 0 <= idx < len(props.interior_items):
            return {'CANCELLED'}
        props.interior_items.remove(idx)
        props.interior_items_index = min(idx, max(len(props.interior_items) - 1, 0))
        hb_utils.run_calc_fix(context, opening)
        return {'FINISHED'}


def _pullout_category_enum(self, context):
    return _ff_ops()._pullout_category_enum(self, context)


def _pullout_product_enum(self, context):
    return _ff_ops()._pullout_product_enum(self, context)


def pullout_size_limits(entry):
    """((min, max) width, (min, max) height) of the opening a pullout
    product takes, in inches; None where its entry does not say. The
    minimums are the entry's own; a maximum comes from a unit that is
    made to fit a range of openings."""
    def number(value):
        try:
            return float(value) if value else None
        except (TypeError, ValueError):
            return None
    min_w = number(entry.get('min_opening_w'))
    min_h = number(entry.get('min_opening_h'))
    max_w = max_h = None
    params = entry.get('model_params')
    if isinstance(params, dict):
        try:
            clearance, _low, high = (float(v) for v in params.get('fit_width'))
            max_w = high + clearance
        except (TypeError, ValueError):
            pass
        try:
            _low, max_h = (float(v) for v in params.get('height_range'))
        except (TypeError, ValueError):
            pass
    return (min_w, max_w), (min_h, max_h)


def pullout_too_small(opening, entry):
    """Why the pullout product ``entry`` can't go in ``opening`` (it is
    below the product's minimum opening width or height), or ''. An
    opening larger than a ranged unit's maximum is only flagged."""
    if not entry:
        return ''
    dim_x, _dim_y, dim_z = solver_frameless.cage_dims(opening)
    size = (dim_x / units.inch(1.0), dim_z / units.inch(1.0))
    for label, value, (low, _high) in zip(
            ("wide", "high"), size, pullout_size_limits(entry)):
        if low is not None and value + 1e-6 < low:
            return '%s needs a %g" %s opening; this one is %g"' % (
                entry.get('name', entry.get('code', '')), low, label,
                round(value, 3))
    return ''


def _draw_pullout_fit(layout, opening, entry):
    """The opening's size beside what the picked product takes, with a
    warning on the side that is out of range."""
    dim_x, _dim_y, dim_z = solver_frameless.cage_dims(opening)
    size = (dim_x / units.inch(1.0), dim_z / units.inch(1.0))
    box = layout.box()
    box.label(text='Opening: %g" wide x %g" high'
              % (round(size[0], 3), round(size[1], 3)))
    if not entry:
        return
    for label, value, (low, high) in zip(
            ("Width", "Height"), size, pullout_size_limits(entry)):
        if low is None and high is None:
            continue
        if low is not None and high is not None:
            needs = '%g" to %g"' % (low, high)
        elif low is not None:
            needs = '%g" minimum' % low
        else:
            needs = '%g" maximum' % high
        row = box.row()
        short = low is not None and value + 1e-6 < low
        over = high is not None and value - 1e-6 > high
        if short or over:
            row.alert = True
            row.label(text="%s: needs %s - the opening is too %s"
                      % (label, needs, "small" if short else "large"),
                      icon='ERROR')
        else:
            row.label(text="%s: needs %s" % (label, needs), icon='CHECKMARK')


class hb_frameless_OT_pullout_model(bpy.types.Operator):
    """Name the pullout product in this drawer or pullout: hampers and
    trash roll-outs show their model, the rest are listed"""
    bl_idname = "hb_frameless.pullout_model"
    bl_label = "Pullout Model"
    bl_description = "Choose the pullout product in this drawer or pullout"
    bl_options = {'UNDO'}

    category: bpy.props.EnumProperty(name="Category", items=_pullout_category_enum) # type: ignore
    product: bpy.props.EnumProperty(name="Model", items=_pullout_product_enum) # type: ignore
    clear: bpy.props.BoolProperty(name="No Model", default=False,
                                  description="Take the model off this opening") # type: ignore
    opening_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'}) # type: ignore

    @classmethod
    def poll(cls, context):
        return interior_items.drawer_opening_for(context.object) is not None

    def invoke(self, context, event):
        # A caller that has just built the pullout names it; otherwise it
        # is the one under the selection.
        opening = interior_items.drawer_opening_for(
            bpy.data.objects.get(self.opening_name) if self.opening_name
            else context.object)
        if opening is None:
            return {'CANCELLED'}
        self.opening_name = opening.name
        from .... import accessory_registry
        code = opening.face_frame_opening.pullout_accessory_code
        entry = accessory_registry.lookup(_ff_ops()._PULLOUT_HOST, code) if code else None
        if entry:
            try:
                self.category = entry.get('category')
                self.product = code
            except TypeError:
                pass
        self.clear = False
        return context.window_manager.invoke_props_dialog(self, width=420)

    def execute(self, context):
        opening = bpy.data.objects.get(self.opening_name)
        if opening is None:
            return {'CANCELLED'}
        props = opening.face_frame_opening
        code = '' if self.clear or self.product == 'NONE' else self.product
        if code:
            # Refused, not just flagged, as in the face frame picker.
            from .... import accessory_registry
            why = pullout_too_small(opening, accessory_registry.lookup(
                _ff_ops()._PULLOUT_HOST, code))
            if why:
                self.report({'ERROR'},
                            why + ". Widen the opening or pick another model")
                return {'CANCELLED'}
        props.pullout_accessory_code = code
        hb_utils.run_calc_fix(context, opening)
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column()
        col.prop(self, 'category')
        col.prop(self, 'product')
        col.prop(self, 'clear')
        opening = bpy.data.objects.get(self.opening_name)
        from .... import accessory_registry
        entry = accessory_registry.lookup(_ff_ops()._PULLOUT_HOST, self.product) or {}
        if opening is not None:
            _draw_pullout_fit(layout, opening, None if self.clear else entry)
            if entry and not self.clear:
                from ...common import pullout_options
                pullout_options.draw(layout, opening, self.product)


class hb_frameless_OT_drawer_interior(bpy.types.Operator):
    """Lay out the inside of a drawer: box construction, slides and the
    accessories in the box."""
    bl_idname = "hb_frameless.drawer_interior"
    bl_label = "Drawer Interior"
    bl_description = "Pick this drawer's box construction and add the accessories that go inside it"
    bl_options = {'UNDO'}

    opening_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore
    filter_text: bpy.props.StringProperty(
        name="Search",
        description="Filter the accessory list by name, group or code",
        options={'TEXTEDIT_UPDATE'}, update=_populate_search) # type: ignore
    matches: bpy.props.CollectionProperty(type=hb_frameless_AccessorySearchRow) # type: ignore
    match_index: bpy.props.IntProperty(default=0) # type: ignore
    construction: bpy.props.EnumProperty(
        name="Box Construction", items=_construction_enum,
        description="Construction this drawer's box is built to",
        update=_update_dialog_construction) # type: ignore
    slides: bpy.props.EnumProperty(
        name="Slides", items=_slides_enum,
        description="Slide hardware this drawer runs on",
        update=_update_dialog_slides) # type: ignore

    @classmethod
    def poll(cls, context):
        return interior_items.drawer_opening_for(context.object) is not None

    def invoke(self, context, event):
        opening = interior_items.drawer_opening_for(context.object)
        if opening is None:
            return {'CANCELLED'}
        self.opening_name = opening.name
        # Open the drawer so the user can see what they're laying out.
        from . import op_open_mode
        if solver_frameless.open_amount(opening) < 0.5:
            op_open_mode.set_open_amount(opening, 1.0)
        _seed_picks(self, opening)
        self.filter_text = ""
        self.match_index = 0
        _populate_search(self, context)
        return context.window_manager.invoke_props_dialog(self, width=520)

    def check(self, context):
        _populate_search(self, context)
        return True

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        opening = bpy.data.objects.get(self.opening_name)
        if opening is None:
            layout.label(text="No drawer selected", icon='INFO')
            return
        props = interior_items.item_props(opening)
        draw_box_picks(layout, self)
        draw_u_notch(layout, props, "U-Shaped Box")
        layout.separator()

        pick = layout.box()
        pick.label(text="Add an accessory", icon='ADD')
        pick.prop(self, 'filter_text', text="", icon='VIEWZOOM')
        if len(self.matches) == 0:
            pick.label(text="Nothing matches that search", icon='INFO')
        else:
            row = pick.row()
            row.template_list("HB_UL_face_frame_drawer_catalog", "",
                              self, "matches", self, "match_index", rows=6)
            side = row.column(align=True)
            add = side.operator("hb_frameless.drawer_add_accessory", text="",
                                icon='ADD')
            add.opening_name = self.opening_name
            idx = max(0, min(self.match_index, len(self.matches) - 1))
            add.code = self.matches[idx].code
            note = pick.row()
            note.enabled = False
            note.label(text="Marked accessories are drawn in the drawer; "
                            "the rest are listed only", icon='MESH_GRID')

        layout.separator()
        layout.label(text="In this drawer")
        row = layout.row()
        row.template_list("HB_UL_face_frame_drawer_items", "",
                          props, "interior_items", props,
                          "interior_items_index", rows=4)
        side = row.column(align=True)
        rem = side.operator("hb_frameless.drawer_remove_accessory", text="",
                            icon='REMOVE')
        rem.opening_name = self.opening_name

        idx = props.interior_items_index
        if not 0 <= idx < len(props.interior_items):
            layout.label(text="Add an accessory to get started", icon='INFO')
            return
        item = props.interior_items[idx]
        if item.kind != 'ACCESSORY':
            return
        from ...face_frame import ui_face_frame
        box = layout.box()
        box.label(text=item.accessory_label or item.accessory_code)
        box.prop(item, 'accessory_qty', text="Quantity")
        ui_face_frame.draw_drawer_insert_settings(box, item)


def update_shelf_quantities(context, cabinet_obj):
    """Find all shelf interiors in a cabinet and set their quantity based on opening height.
    
    Should be called after run_calc_fix so drivers have resolved.
    
    Args:
        context: Blender context
        cabinet_obj: The cabinet base point object
    """
    for obj in cabinet_obj.children_recursive:
        if 'IS_FRAMELESS_INTERIOR_CAGE' in obj and 'Shelf Quantity' in obj:
            interior = hb_types.GeoNodeCage(obj)
            try:
                opening_height = interior.get_input('Dim Z')
                opening_depth = interior.get_input('Dim Y')
                qty = get_default_shelf_quantity(opening_height, opening_depth)
                obj['Shelf Quantity'] = qty
                obj[solver_frameless.SHELF_QTY_AUTO_KEY] = True
            except (ValueError, KeyError):
                pass


class hb_frameless_OT_interior_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.interior_prompts"
    bl_label = "Interior Prompts"
    bl_description = "Edit interior properties"
    bl_options = {'UNDO'}

    shelf_quantity: bpy.props.IntProperty(name="Shelf Quantity", min=0, max=10, default=1) # type: ignore
    shelf_quantity_auto: bpy.props.BoolProperty(
        name="Auto",
        description="Count the shelves from the opening's height and depth, so resizing the opening changes the count. Typing a count turns this off",
        default=False) # type: ignore
    shelf_setback: bpy.props.FloatProperty(name="Shelf Setback", unit='LENGTH', precision=5) # type: ignore
    shelf_clip_gap: bpy.props.FloatProperty(name="Shelf Clip Gap", unit='LENGTH', precision=5) # type: ignore
    hook_count: bpy.props.IntProperty(name="Coat Hooks", min=0, max=12, default=0) # type: ignore
    hook_height: bpy.props.FloatProperty(
        name="Hook Height", unit='LENGTH', precision=4, min=0.0,
        description="Height of the hooks off the bottom of the interior; 0 is 10 in below the top") # type: ignore
    hook_style: bpy.props.EnumProperty(
        name="Hook", items=[('Hook Coat.blend', "Coat Hook", ""),
                            ('Hook Double.blend', "Double Hook", ""),
                            ('Hook Waterfall.blend', "Waterfall Hook", "")]) # type: ignore
    shoe_qty: bpy.props.IntProperty(name="Shoe Shelves", min=0, max=20,
                                    description="0 spaces them about 9 in apart") # type: ignore
    shoe_angle: bpy.props.IntProperty(name="Angle", min=0, max=45, default=15) # type: ignore
    shoe_stop: bpy.props.FloatProperty(name="Shoe Stop", unit='LENGTH', precision=4, min=0.0) # type: ignore
    # Roll-out box construction and slides on an items interior.
    opening_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore
    construction: bpy.props.EnumProperty(
        name="Box Construction", items=_construction_enum,
        description="Construction the roll-out boxes are built to",
        update=_update_dialog_construction) # type: ignore
    slides: bpy.props.EnumProperty(
        name="Slides", items=_slides_enum,
        description="Slide hardware the roll-outs run on",
        update=_update_dialog_slides) # type: ignore

    interior = None

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            interior_bp = hb_utils.get_interior_bp(obj)
            return interior_bp is not None
        return False

    def invoke(self, context, event):
        obj = context.object
        if obj is not None and obj.get('IS_FRAMELESS_INTERIOR_SECTION'):
            # A section picked on its own edits the interior inside it.
            inner = next((c for c in obj.children
                          if c.get('IS_FRAMELESS_INTERIOR_CAGE')), None)
            interior_bp = inner or hb_utils.get_interior_bp(obj)
        else:
            interior_bp = hb_utils.get_interior_bp(obj)
        self.interior = hb_types.GeoNodeCage(interior_bp)
        
        if 'Shelf Quantity' in interior_bp:
            self.shelf_quantity = interior_bp['Shelf Quantity']
            self.shelf_quantity_auto = bool(
                interior_bp.get(solver_frameless.SHELF_QTY_AUTO_KEY, False))
        if 'Shelf Setback' in interior_bp:
            self.shelf_setback = interior_bp['Shelf Setback']
        if 'Shelf Clip Gap' in interior_bp:
            self.shelf_clip_gap = interior_bp['Shelf Clip Gap']
        
        self.hook_count = int(interior_bp.get('Coat Hooks', 0))
        self.hook_height = float(interior_bp.get('Coat Hook Height', 0.0))
        try:
            self.hook_style = interior_bp.get('Coat Hook Style', 'Hook Coat.blend')
        except TypeError:
            pass
        if interior_bp.get('IS_FRAMELESS_SHOE_SHELVES'):
            self.shoe_qty = int(interior_bp.get('Shoe Shelf Quantity', 0))
            self.shoe_angle = int(interior_bp.get('Shoe Shelf Angle', 15))
            self.shoe_stop = float(interior_bp.get('Shoe Stop Height', units.inch(1.5)))
        if interior_items.is_items_interior(interior_bp):
            self.opening_name = interior_bp.name
            _seed_picks(self, interior_bp)
        wm = context.window_manager
        width = 340 if interior_items.is_items_interior(interior_bp) else 300
        return wm.invoke_props_dialog(self, width=width)

    def check(self, context):
        obj = self.interior.obj
        if self.hook_count or 'Coat Hooks' in obj:
            obj['Coat Hooks'] = self.hook_count
            obj['Coat Hook Height'] = self.hook_height
            obj['Coat Hook Style'] = self.hook_style
        if obj.get('IS_FRAMELESS_SHOE_SHELVES'):
            obj['Shoe Shelf Quantity'] = self.shoe_qty
            obj['Shoe Shelf Angle'] = self.shoe_angle
            obj['Shoe Stop Height'] = self.shoe_stop
        if 'Shelf Quantity' in self.interior.obj:
            key = solver_frameless.SHELF_QTY_AUTO_KEY
            was_auto = bool(obj.get(key, False))
            if (self.shelf_quantity != int(obj['Shelf Quantity'])
                    and self.shelf_quantity_auto == was_auto):
                # A typed count holds when the opening is resized.
                self.shelf_quantity_auto = False
            obj[key] = self.shelf_quantity_auto
            obj['Shelf Quantity'] = self.shelf_quantity
        if 'Shelf Setback' in self.interior.obj:
            self.interior.obj['Shelf Setback'] = self.shelf_setback
        if 'Shelf Clip Gap' in self.interior.obj:
            self.interior.obj['Shelf Clip Gap'] = self.shelf_clip_gap
        hb_utils.run_calc_fix(context, self.interior.obj)
        if 'Shelf Quantity' in obj and self.shelf_quantity_auto:
            # Show the count the opening gives.
            self.shelf_quantity = int(obj['Shelf Quantity'])
        return True

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        if _splitter_kind(self.interior.obj) is None:
            _draw_split_controls(layout, self.interior.obj)
        if self.interior.obj.get('IS_FRAMELESS_SHOE_SHELVES'):
            box = layout.box()
            col = box.column(align=True)
            col.prop(self, 'shoe_qty', text="Shelves (0 = Auto)")
            col.prop(self, 'shoe_angle', text="Angle (degrees)")
            col.prop(self, 'shoe_stop')
            self.draw_hooks(layout)
            draw_opening_accessories(layout, self.interior.obj)
            return
        if interior_items.is_items_interior(self.interior.obj):
            items = interior_items.item_props(self.interior.obj).interior_items
            if any(it.kind == 'ROLLOUT' for it in items):
                if draw_box_picks(layout, self):
                    layout.separator()
            draw_interior_items(layout, self.interior.obj)
            self.draw_hooks(layout)
            draw_opening_accessories(layout, self.interior.obj)
            return
        box = layout.box()
        col = box.column(align=True)

        if 'Shelf Quantity' in self.interior.obj:
            row = col.row(align=True)
            row.label(text="Shelf Quantity:")
            row.prop(self, 'shelf_quantity', text="")
            row.prop(self, 'shelf_quantity_auto', toggle=True)
        
        if 'Shelf Setback' in self.interior.obj:
            row = col.row(align=True)
            row.label(text="Shelf Setback:")
            row.prop(self, 'shelf_setback', text="")
        
        if 'Shelf Clip Gap' in self.interior.obj:
            row = col.row(align=True)
            row.label(text="Shelf Clip Gap:")
            row.prop(self, 'shelf_clip_gap', text="")
        self.draw_hooks(layout)
        draw_opening_accessories(layout, self.interior.obj)


def _draw_hooks(self, layout):
    box = layout.box()
    row = box.row(align=True)
    row.prop(self, 'hook_count')
    if self.hook_count:
        row.prop(self, 'hook_style', text="")
        box.prop(self, 'hook_height', text="Height (0 = Near Top)")


hb_frameless_OT_interior_prompts.draw_hooks = _draw_hooks


class hb_frameless_OT_change_interior_type(bpy.types.Operator):
    bl_idname = "hb_frameless.change_interior_type"
    bl_label = "Change Interior Type"
    bl_description = "Change the interior configuration"
    bl_options = {'UNDO'}

    interior_type: bpy.props.EnumProperty(
        name="Interior Type",
        items=[
            ('SHELVES', "Shelves", "Standard adjustable shelves"),
            ('ROLLOUTS', "Roll-outs", "Drawer boxes on slides behind the front"),
            ('PULLOUT_SHELVES', "Roll-out Shelves", "Flat shelves on slides behind the front"),
            ('HALF_DEPTH_SHELVES', "Half Depth Shelves", "Shelves half the depth of the opening"),
            ('QUARTER_DEPTH_SHELVES', "Quarter Depth Shelves", "Shelves a quarter of the depth of the opening"),
            ('GLASS_SHELVES', "Glass Shelves", "Adjustable glass shelves"),
            ('CLOSET_ROD', "Closet Rod", "Hang rod across the opening"),
            ('TRAY_DIVIDERS', "Tray Dividers", "Vertical dividers for trays and cookie sheets"),
            ('EMPTY', "Empty", "No interior parts"),
            ('WINE_CUBBY', "Wine Storage Cubby", "Plywood cubbies sized to the opening"),
            ('WINE_CELLAR', "Wine Cellar Rack", "Hardwood grid of 4 in bottle openings"),
            ('WINE_LATTICE', "Lattice Wine Rack", "45 degree lattice"),
            ('WINE_X', "X-Style Wine Rack", "Two panels crossing corner to corner"),
            ('WINE_DIAGONAL', "Diagonal Wine Dividers", "Parallel 45 degree dividers"),
            ('WINE_HALF_CIRCLE', "Half Circle Wine Rack", "Scalloped rails"),
            ('STEMWARE_RACK', "Stemware Rack", "Slotted slats at the top of the opening"),
            ('PLATE_RACK', "Plate Rack", "Dowels on 2 in centers"),
            ('SHOE_SHELVES', "Shoe Shelves", "Shelves tilted up at the back with a shoe stop"),
        ],
        default='SHELVES'
    ) # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            return (_target_interior(obj) is not None
                    or interior_host(obj) is not None)
        return False

    def delete_interior_children(self, interior_obj):
        """Delete all children of the interior."""
        children = list(interior_obj.children)
        for child in children:
            self.delete_interior_children(child)
            bpy.data.objects.remove(child, do_unlink=True)

    def get_parent_opening(self, interior_obj):
        """Get the parent opening of the interior (or the division section
        it sits in)."""
        parent = interior_obj.parent
        if parent is not None and parent.get('IS_FRAMELESS_INTERIOR_SECTION'):
            return parent
        while parent:
            if 'IS_FRAMELESS_OPENING_CAGE' in parent or 'IS_FRAMELESS_BAY_CAGE' in parent:
                return parent
            parent = parent.parent
        return None

    def add_interior_to_opening(self, opening_obj, interior):
        """Add an interior to an opening with proper drivers."""
        interior.create('Interior')
        interior.obj.parent = opening_obj
        
        if 'IS_FRAMELESS_OPENING_CAGE' in opening_obj:
            opening = types_frameless.CabinetOpening(opening_obj)
        else:
            opening = types_frameless.CabinetBay(opening_obj)
        
        solver_frameless.attach_cage(interior.obj, opening.obj)

    def execute(self, context):
        interior_bp = _target_interior(context.object)
        if interior_bp:
            # Get parent opening before deleting
            parent_opening = self.get_parent_opening(interior_bp)
        else:
            # An opening with no interior yet gets one.
            parent_opening = interior_host(context.object)
        if not parent_opening:
            self.report({'ERROR'}, "Could not find parent opening")
            return {'CANCELLED'}
        from .. import bay_config
        if (self.interior_type not in bay_config.PIE_CUT_INTERIORS
                and bay_config.in_pie_cut(parent_opening)):
            self.report({'WARNING'},
                        "Only shelves fit inside a pie-cut corner")
            return {'CANCELLED'}

        # Delete the old interior
        if interior_bp:
            self.delete_interior_children(interior_bp)
            bpy.data.objects.remove(interior_bp, do_unlink=True)

        # Create new interior based on type
        if self.interior_type == 'SHELVES':
            interior = types_frameless.CabinetShelves()
            self.add_interior_to_opening(parent_opening, interior)
        elif self.interior_type == 'SHOE_SHELVES':
            interior = types_frameless.CabinetShoeShelves()
            self.add_interior_to_opening(parent_opening, interior)
        elif self.interior_type in _ITEM_INTERIOR_KINDS:
            interior = types_frameless.CabinetInteriorItems()
            interior.seed_kind = _ITEM_INTERIOR_KINDS[self.interior_type]
            self.add_interior_to_opening(parent_opening, interior)
        elif self.interior_type == 'EMPTY':
            pass  # No interior needed
        
        # Run calc fix and update shelf quantities
        cabinet_bp = hb_utils.get_cabinet_bp(parent_opening)
        if cabinet_bp:
            hb_utils.run_calc_fix(context, cabinet_bp)
            update_shelf_quantities(context, cabinet_bp)
            hb_utils.run_calc_fix(context, cabinet_bp)
            show_in_selection_mode(context, cabinet_bp)
        
        return {'FINISHED'}


class hb_frameless_OT_interior_part_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.interior_part_prompts"
    bl_label = "Interior Part Prompts"
    bl_description = "Edit interior part properties"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj and 'IS_FRAMELESS_INTERIOR_PART' in obj

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def tag_part(self, context):
        """5.2 modifier-input writes don't tag; rebuild the part."""
        if context.object:
            context.object.update_tag()

    def check(self, context):
        self.tag_part(context)
        return True

    def execute(self, context):
        self.tag_part(context)
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        obj = context.object
        
        box = layout.box()
        box.label(text=f"Part: {obj.name}")
        
        # Show relevant properties from the object
        if obj.modifiers:
            for mod in obj.modifiers:
                if mod.type == 'NODES' and mod.node_group:
                    for input in mod.node_group.interface.items_tree:
                        if input.item_type == 'SOCKET' and input.in_out == 'INPUT':
                            ui_ref = hb_utils.gn_input_ui_ref(mod, input.identifier)
                            if ui_ref is not None:
                                box.prop(ui_ref[0], ui_ref[1], text=input.name)


class hb_frameless_OT_delete_interior_part(bpy.types.Operator):
    bl_idname = "hb_frameless.delete_interior_part"
    bl_label = "Delete Interior Part"
    bl_description = "Delete this interior part"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        # Item parts are rebuilt from their interior's item list; they
        # are removed there, not one part at a time.
        return (obj and 'IS_FRAMELESS_INTERIOR_PART' in obj
                and not obj.get(interior_items.PART_TAG)
                and not obj.get(interior_items.DRAWER_INSERT_TAG))

    def execute(self, context):
        obj = context.object
        hb_utils.delete_obj_and_children(obj)
        return {'FINISHED'}


# Face-frame style interior splits: Add Division puts a vertical divider
# in (sections side by side), Add Fixed Shelf a horizontal one (sections
# stacked). The frameless splitters are named for how their SECTIONS run,
# so a division is the Horizontal splitter and a fixed shelf the Vertical.
SPLIT_KINDS = {
    'DIVISION': ('IS_FRAMELESS_INTERIOR_SPLITTER_HORIZONTAL', "Division"),
    'FIXED_SHELF': ('IS_FRAMELESS_INTERIOR_SPLITTER_VERTICAL', "Fixed Shelf"),
}


def _splitter_kind(splitter_obj):
    for kind, (tag, _label) in SPLIT_KINDS.items():
        if splitter_obj is not None and splitter_obj.get(tag):
            return kind
    return None


def _section_type_of(interior_obj):
    """The section type that rebuilds what ``interior_obj`` holds."""
    if interior_obj is None:
        return 'EMPTY'
    if interior_obj.get('IS_FRAMELESS_SHOE_SHELVES'):
        return 'SHOE_SHELVES'
    if interior_items.is_items_interior(interior_obj):
        items = interior_items.item_props(interior_obj).interior_items
        kind = items[0].kind if len(items) else ''
        for section_type, item_kind in interior_items.INTERIOR_TYPE_KINDS.items():
            if item_kind == kind:
                return section_type
        return 'EMPTY'
    return 'SHELVES'


def _delete_tree(obj):
    for child in list(obj.children):
        _delete_tree(child)
    bpy.data.objects.remove(obj, do_unlink=True)


def split_interior(context, interior_obj, kind):
    """Put a divider into an interior: its host (opening, bay or a
    section of an earlier split) takes a two-section splitter, both
    sections holding what the interior held. Returns the splitter."""
    host = interior_obj.parent
    if host is None:
        return None
    section_type = _section_type_of(interior_obj)
    _delete_tree(interior_obj)
    return split_host(context, host, kind, section_type)


def split_host(context, host, kind, section_type='EMPTY'):
    """Give ``host`` (an opening, bay or section with no interior) a
    two-section splitter, both sections holding ``section_type``.
    Returns the splitter."""
    if kind == 'DIVISION':
        splitter = types_frameless.InteriorSplitterHorizontal()
    else:
        splitter = types_frameless.InteriorSplitterVertical()
    splitter.splitter_qty = 1
    splitter.section_sizes = [0, 0]
    splitter.section_types = [section_type, section_type]
    splitter.create()
    solver_frameless.attach_cage(splitter.obj, host)
    cabinet = hb_utils.get_cabinet_bp(host)
    if cabinet is not None:
        hb_utils.run_calc_fix(context, cabinet)
        update_shelf_quantities(context, cabinet)
        hb_utils.run_calc_fix(context, cabinet)
    # The fixed shelf or division and the shelves of its new sections
    # are painted like the rest of the styled cabinet.
    solver_frameless.paint_new_parts(
        solver_frameless.cabinet_root(splitter.obj), splitter.obj)
    show_in_selection_mode(context, cabinet)
    return splitter.obj


def remove_interior_split(context, section_obj):
    """Take a split out again: its host goes back to one interior,
    holding what this section held."""
    splitter = section_obj.parent
    if _splitter_kind(splitter) is None:
        return None
    host = splitter.parent
    inner = next((c for c in section_obj.children
                  if c.get('IS_FRAMELESS_INTERIOR_CAGE')), None)
    section_type = _section_type_of(inner) if inner is not None else 'EMPTY'
    _delete_tree(splitter)
    interior = types_frameless.add_section_interior(host, section_type)
    if interior is not None:
        solver_frameless.attach_cage(interior, host)
    cabinet = hb_utils.get_cabinet_bp(host)
    if cabinet is not None:
        hb_utils.run_calc_fix(context, cabinet)
        show_in_selection_mode(context, cabinet)
    return interior


def section_place(section_obj):
    """``(index, count, side, calculator prompt)`` of a split's section,
    or None. Side reads Left/Right... for a division, Bottom/Top... for a
    fixed shelf."""
    splitter = section_obj.parent if section_obj is not None else None
    kind = _splitter_kind(splitter)
    if kind is None:
        return None
    sections = sorted((c for c in splitter.children
                       if c.get('IS_FRAMELESS_INTERIOR_SECTION')),
                      key=lambda c: c.get('hb_split_index', 0))
    if section_obj not in sections:
        return None
    index = sections.index(section_obj)
    count = len(sections)
    if count == 2:
        side = (("Left", "Right") if kind == 'DIVISION' else ("Top", "Bottom"))[index]
    else:
        side = "Section %d of %d" % (index + 1, count)
    prompt = None
    calcs = splitter.home_builder.calculators
    if len(calcs) and index < len(calcs[0].prompts):
        prompt = calcs[0].prompts[index]
    return index, count, side, prompt


class hb_frameless_OT_add_interior_split(bpy.types.Operator):
    """Split an interior in two with a vertical division or a fixed shelf,
    each side keeping what the interior held"""
    bl_idname = "hb_frameless.add_interior_split"
    bl_label = "Add Interior Split"
    bl_description = "Split this interior in two"
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        name="Split",
        items=[('DIVISION', "Division", "A vertical divider: sections side by side"),
               ('FIXED_SHELF', "Fixed Shelf", "A fixed shelf: sections stacked")],
        default='DIVISION') # type: ignore
    interior_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'}) # type: ignore

    def execute(self, context):
        interior = bpy.data.objects.get(self.interior_name) if self.interior_name else None
        if interior is None:
            interior = hb_utils.get_interior_bp(context.object)
        if interior is None or _splitter_kind(interior) is not None:
            self.report({'WARNING'}, "Pick an interior to split")
            return {'CANCELLED'}
        split_interior(context, interior, self.kind)
        return {'FINISHED'}


class hb_frameless_OT_remove_interior_split(bpy.types.Operator):
    """Take this section's division or fixed shelf out, back to one
    interior"""
    bl_idname = "hb_frameless.remove_interior_split"
    bl_label = "Remove Interior Split"
    bl_description = "Take this split out, back to one interior"
    bl_options = {'UNDO'}

    section_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'}) # type: ignore

    def execute(self, context):
        section = bpy.data.objects.get(self.section_name)
        if section is None or _splitter_kind(section.parent) is None:
            self.report({'WARNING'}, "Pick a section of a split")
            return {'CANCELLED'}
        remove_interior_split(context, section)
        return {'FINISHED'}


def _draw_split_controls(layout, interior_obj):
    """The face-frame split controls for one interior: its place in the
    split around it (size, equal, remove), then Add Division / Add Fixed
    Shelf to split it further."""
    section = interior_obj.parent
    place = section_place(section) if section is not None else None
    box = layout.box()
    col = box.column(align=True)
    if place is not None:
        index, count, side, prompt = place
        kind = _splitter_kind(section.parent)
        col.label(text=side, icon='MESH_PLANE')
        if prompt is not None:
            row = col.row(align=True)
            field = row.row(align=True)
            field.active = not prompt.equal
            field.prop(prompt, 'distance_value', text="Section Size")
            row.prop(prompt, 'equal', text="", icon='LINKED' if prompt.equal else 'UNLINKED')
        op = col.operator("hb_frameless.remove_interior_split",
                          text="Remove " + SPLIT_KINDS[kind][1], icon='X')
        op.section_name = section.name
        col.separator()
    row = col.row(align=True)
    for kind, text, icon in (('DIVISION', "Add Division", 'MOD_ARRAY'),
                             ('FIXED_SHELF', "Add Fixed Shelf", 'SNAP_FACE')):
        op = row.operator("hb_frameless.add_interior_split", text=text, icon=icon)
        op.kind = kind
        op.interior_name = interior_obj.name


# What a division section can hold.
_SECTION_TYPE_ITEMS = [
    ('SHELVES', "Shelves", "Adjustable shelves"),
    ('EMPTY', "Empty", "Nothing in the section"),
    ('ROLLOUTS', "Roll-outs", "Drawer boxes on slides"),
    ('PULLOUT_SHELVES', "Roll-out Shelves", "Flat shelves on slides"),
    ('TRAY_DIVIDERS', "Tray Dividers", "Vertical dividers for trays"),
    ('HALF_DEPTH_SHELVES', "Half Depth Shelves", "Shelves half the section depth"),
    ('GLASS_SHELVES', "Glass Shelves", "Adjustable glass shelves"),
    ('CLOSET_ROD', "Closet Rod", "Hang rod across the section"),
    ('WINE_CUBBY', "Wine Storage Cubby", "Plywood wine cubbies"),
    ('WINE_LATTICE', "Lattice Wine Rack", "45 degree lattice"),
    ('WINE_X', "X-Style Wine Rack", "Two panels crossing corner to corner"),
    ('STEMWARE_RACK', "Stemware Rack", "Slotted slats at the top"),
    ('PLATE_RACK', "Plate Rack", "Dowels on 2 in centers"),
    ('SHOE_SHELVES', "Shoe Shelves", "Shelves tilted up at the back with a shoe stop"),
]


def _restore_after_cancel(op, context):
    """A custom split dialog replaces the interior as it opens so the
    sizes can be previewed; closed without OK, it puts back a plain
    shelves interior rather than leaving empty sections."""
    splitter = op.get_splitter_obj()
    host = op.get_parent_obj()
    if splitter is not None:
        _delete_tree(splitter)
    if host is not None:
        interior = types_frameless.add_section_interior(host, 'SHELVES')
        if interior is not None:
            solver_frameless.attach_cage(interior, host)
        cabinet = hb_utils.get_cabinet_bp(host)
        if cabinet is not None:
            hb_utils.run_calc_fix(context, cabinet)


class hb_frameless_OT_custom_interior_vertical(bpy.types.Operator):
    bl_idname = "hb_frameless.custom_interior_vertical"
    bl_label = "Custom Fixed Shelves"
    bl_description = "Stack the interior into sections with fixed shelves, sizes adjustable"
    bl_options = {'UNDO'}

    section_count: bpy.props.IntProperty(
        name="Number of Sections",
        min=2, max=10,
        default=2
    ) # type: ignore
    
    previous_section_count: bpy.props.IntProperty(default=0) # type: ignore
    splitter_obj_name: bpy.props.StringProperty(name="Splitter Object") # type: ignore
    parent_obj_name: bpy.props.StringProperty(name="Parent Object") # type: ignore

    # Section types
    section_1_type: bpy.props.EnumProperty(name="Section 1", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_2_type: bpy.props.EnumProperty(name="Section 2", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_3_type: bpy.props.EnumProperty(name="Section 3", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_4_type: bpy.props.EnumProperty(name="Section 4", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_5_type: bpy.props.EnumProperty(name="Section 5", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_6_type: bpy.props.EnumProperty(name="Section 6", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_7_type: bpy.props.EnumProperty(name="Section 7", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_8_type: bpy.props.EnumProperty(name="Section 8", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_9_type: bpy.props.EnumProperty(name="Section 9", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_10_type: bpy.props.EnumProperty(name="Section 10", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            interior_bp = hb_utils.get_interior_bp(obj)
            return interior_bp is not None
        return False

    def delete_children(self, obj):
        """Delete all children of the object."""
        children = list(obj.children)
        for child in children:
            self.delete_children(child)
            bpy.data.objects.remove(child, do_unlink=True)

    def get_splitter_obj(self):
        """Get the splitter object by name."""
        if self.splitter_obj_name and self.splitter_obj_name in bpy.data.objects:
            return bpy.data.objects[self.splitter_obj_name]
        return None

    def get_parent_obj(self):
        """Get the parent object by name."""
        if self.parent_obj_name and self.parent_obj_name in bpy.data.objects:
            return bpy.data.objects[self.parent_obj_name]
        return None

    def get_parent_opening(self, interior_obj):
        """Get the parent opening of the interior."""
        parent = interior_obj.parent
        while parent:
            if 'IS_FRAMELESS_OPENING_CAGE' in parent or 'IS_FRAMELESS_BAY_CAGE' in parent:
                return parent
            parent = parent.parent
        return None

    def create_splitter(self, context, parent_obj):
        """Create or recreate the splitter with current settings."""
        # Delete existing children of parent interior
        self.delete_children(parent_obj)
        
        # Remove the old interior object
        parent_opening = self.get_parent_opening(parent_obj)
        if parent_obj and parent_obj.name in bpy.data.objects:
            bpy.data.objects.remove(parent_obj, do_unlink=True)
        
        if not parent_opening:
            return None
        
        # Create empty splitter (no section types yet - just for sizing)
        splitter = types_frameless.InteriorSplitterVertical()
        splitter.splitter_qty = self.section_count - 1
        splitter.section_sizes = [0] * self.section_count
        splitter.section_types = ['EMPTY'] * self.section_count  # Empty for preview
        splitter.create()
        
        # Parent to opening and set up dimension drivers
        splitter.obj.parent = parent_opening
        
        if 'IS_FRAMELESS_OPENING_CAGE' in parent_opening:
            opening = types_frameless.CabinetOpening(parent_opening)
        else:
            opening = types_frameless.CabinetBay(parent_opening)
            
        solver_frameless.attach_cage(splitter.obj, opening.obj)
        
        self.splitter_obj_name = splitter.obj.name
        self.parent_obj_name = parent_opening.name
        self.previous_section_count = self.section_count
        
        # Run calc fix
        cabinet_bp = hb_utils.get_cabinet_bp(parent_opening)
        if cabinet_bp:
            hb_utils.run_calc_fix(context, cabinet_bp)
        
        return splitter.obj

    def invoke(self, context, event):
        # Find interior
        interior_bp = hb_utils.get_interior_bp(context.object)
        if not interior_bp:
            self.report({'ERROR'}, "Could not find interior")
            return {'CANCELLED'}
        
        # Create initial splitter (replaces old interior)
        self.create_splitter(context, interior_bp)
        
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=400)

    def cancel(self, context):
        _restore_after_cancel(self, context)

    def check(self, context):
        parent_obj = self.get_parent_obj()
        if not parent_obj:
            return False
        
        # If section count changed, recreate the splitter
        if self.section_count != self.previous_section_count:
            # Get current splitter and delete it
            splitter_obj = self.get_splitter_obj()
            if splitter_obj:
                self.delete_children(splitter_obj)
                bpy.data.objects.remove(splitter_obj, do_unlink=True)
            
            # Create new splitter directly in the opening
            splitter = types_frameless.InteriorSplitterVertical()
            splitter.splitter_qty = self.section_count - 1
            splitter.section_sizes = [0] * self.section_count
            splitter.section_types = ['EMPTY'] * self.section_count
            splitter.create()
            
            splitter.obj.parent = parent_obj
            
            if 'IS_FRAMELESS_OPENING_CAGE' in parent_obj:
                opening = types_frameless.CabinetOpening(parent_obj)
            else:
                opening = types_frameless.CabinetBay(parent_obj)
                
            solver_frameless.attach_cage(splitter.obj, opening.obj)
            
            self.splitter_obj_name = splitter.obj.name
            self.previous_section_count = self.section_count
            
            cabinet_bp = hb_utils.get_cabinet_bp(parent_obj)
            if cabinet_bp:
                hb_utils.run_calc_fix(context, cabinet_bp)
            return True
        
        # Otherwise just recalculate
        splitter_obj = self.get_splitter_obj()
        if splitter_obj:
            for calculator in splitter_obj.home_builder.calculators:
                calculator.calculate()
            
            cabinet_bp = hb_utils.get_cabinet_bp(splitter_obj)
            if cabinet_bp:
                hb_utils.run_calc_fix(context, cabinet_bp)
        
        return True

    def execute(self, context):
        parent_obj = self.get_parent_obj()
        splitter_obj = self.get_splitter_obj()
        
        if not parent_obj or not splitter_obj:
            self.report({'ERROR'}, "Could not find objects")
            return {'CANCELLED'}
        
        # Get the current calculator values before recreating
        section_sizes = []
        for calculator in splitter_obj.home_builder.calculators:
            for prompt in calculator.prompts:
                if prompt.equal:
                    section_sizes.append(0)
                else:
                    section_sizes.append(prompt.distance_value)
        
        # Delete existing splitter and create final one with section types
        self.delete_children(splitter_obj)
        bpy.data.objects.remove(splitter_obj, do_unlink=True)
        
        type_props = [
            self.section_1_type, self.section_2_type, self.section_3_type,
            self.section_4_type, self.section_5_type, self.section_6_type,
            self.section_7_type, self.section_8_type, self.section_9_type,
            self.section_10_type
        ]
        
        section_types = []
        for i in range(self.section_count):
            section_types.append(type_props[i])
        
        # Create final splitter with section types
        splitter = types_frameless.InteriorSplitterVertical()
        splitter.splitter_qty = self.section_count - 1
        splitter.section_sizes = section_sizes
        splitter.section_types = section_types
        splitter.create()
        
        # Parent and set up drivers
        splitter.obj.parent = parent_obj
        
        if 'IS_FRAMELESS_OPENING_CAGE' in parent_obj:
            opening = types_frameless.CabinetOpening(parent_obj)
        else:
            opening = types_frameless.CabinetBay(parent_obj)
            
        solver_frameless.attach_cage(splitter.obj, opening.obj)
        
        # Run calc fix and update shelf quantities
        cabinet_bp = hb_utils.get_cabinet_bp(parent_obj)
        if cabinet_bp:
            hb_utils.run_calc_fix(context, cabinet_bp)
            update_shelf_quantities(context, cabinet_bp)
            hb_utils.run_calc_fix(context, cabinet_bp)
        
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        
        box = layout.box()
        box.prop(self, 'section_count')
        
        splitter_obj = self.get_splitter_obj()
        
        # Section heights from calculator
        box = layout.box()
        box.label(text="Section Heights:", icon='SNAP_GRID')
        
        if splitter_obj:
            for calculator in splitter_obj.home_builder.calculators:
                col = box.column(align=True)
                for prompt in calculator.prompts:
                    row = col.row(align=True)
                    row.active = not prompt.equal
                    row.prop(prompt, 'distance_value', text=prompt.name)
                    row.prop(prompt, 'equal', text="", icon='LINKED' if prompt.equal else 'UNLINKED')
        
        # Section types
        box = layout.box()
        box.label(text="Section Types:", icon='MESH_PLANE')
        
        type_props = [
            'section_1_type', 'section_2_type', 'section_3_type',
            'section_4_type', 'section_5_type', 'section_6_type',
            'section_7_type', 'section_8_type', 'section_9_type',
            'section_10_type'
        ]
        
        col = box.column(align=True)
        for i in range(self.section_count):
            row = col.row(align=True)
            row.label(text=f"Section {i+1}:")
            row.prop(self, type_props[i], text="")


class hb_frameless_OT_custom_interior_horizontal(bpy.types.Operator):
    bl_idname = "hb_frameless.custom_interior_horizontal"
    bl_label = "Custom Divisions"
    bl_description = "Divide the interior into side-by-side sections, sizes adjustable"
    bl_options = {'UNDO'}

    section_count: bpy.props.IntProperty(
        name="Number of Sections",
        min=2, max=10,
        default=2
    ) # type: ignore
    
    previous_section_count: bpy.props.IntProperty(default=0) # type: ignore
    splitter_obj_name: bpy.props.StringProperty(name="Splitter Object") # type: ignore
    parent_obj_name: bpy.props.StringProperty(name="Parent Object") # type: ignore

    # Section types
    section_1_type: bpy.props.EnumProperty(name="Section 1", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_2_type: bpy.props.EnumProperty(name="Section 2", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_3_type: bpy.props.EnumProperty(name="Section 3", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_4_type: bpy.props.EnumProperty(name="Section 4", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_5_type: bpy.props.EnumProperty(name="Section 5", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_6_type: bpy.props.EnumProperty(name="Section 6", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_7_type: bpy.props.EnumProperty(name="Section 7", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_8_type: bpy.props.EnumProperty(name="Section 8", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_9_type: bpy.props.EnumProperty(name="Section 9", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore
    section_10_type: bpy.props.EnumProperty(name="Section 10", items=_SECTION_TYPE_ITEMS, default='SHELVES') # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            interior_bp = hb_utils.get_interior_bp(obj)
            return interior_bp is not None
        return False

    def delete_children(self, obj):
        """Delete all children of the object."""
        children = list(obj.children)
        for child in children:
            self.delete_children(child)
            bpy.data.objects.remove(child, do_unlink=True)

    def get_splitter_obj(self):
        """Get the splitter object by name."""
        if self.splitter_obj_name and self.splitter_obj_name in bpy.data.objects:
            return bpy.data.objects[self.splitter_obj_name]
        return None

    def get_parent_obj(self):
        """Get the parent object by name."""
        if self.parent_obj_name and self.parent_obj_name in bpy.data.objects:
            return bpy.data.objects[self.parent_obj_name]
        return None

    def get_parent_opening(self, interior_obj):
        """Get the parent opening of the interior."""
        parent = interior_obj.parent
        while parent:
            if 'IS_FRAMELESS_OPENING_CAGE' in parent or 'IS_FRAMELESS_BAY_CAGE' in parent:
                return parent
            parent = parent.parent
        return None

    def create_splitter(self, context, parent_obj):
        """Create or recreate the splitter with current settings."""
        # Delete existing children of parent interior
        self.delete_children(parent_obj)
        
        # Remove the old interior object
        parent_opening = self.get_parent_opening(parent_obj)
        if parent_obj and parent_obj.name in bpy.data.objects:
            bpy.data.objects.remove(parent_obj, do_unlink=True)
        
        if not parent_opening:
            return None
        
        # Create empty splitter
        splitter = types_frameless.InteriorSplitterHorizontal()
        splitter.splitter_qty = self.section_count - 1
        splitter.section_sizes = [0] * self.section_count
        splitter.section_types = ['EMPTY'] * self.section_count
        splitter.create()
        
        # Parent to opening and set up dimension drivers
        splitter.obj.parent = parent_opening
        
        if 'IS_FRAMELESS_OPENING_CAGE' in parent_opening:
            opening = types_frameless.CabinetOpening(parent_opening)
        else:
            opening = types_frameless.CabinetBay(parent_opening)
            
        solver_frameless.attach_cage(splitter.obj, opening.obj)
        
        self.splitter_obj_name = splitter.obj.name
        self.parent_obj_name = parent_opening.name
        self.previous_section_count = self.section_count
        
        # Run calc fix
        cabinet_bp = hb_utils.get_cabinet_bp(parent_opening)
        if cabinet_bp:
            hb_utils.run_calc_fix(context, cabinet_bp)
        
        return splitter.obj

    def invoke(self, context, event):
        # Find interior
        interior_bp = hb_utils.get_interior_bp(context.object)
        if not interior_bp:
            self.report({'ERROR'}, "Could not find interior")
            return {'CANCELLED'}
        
        # Create initial splitter (replaces old interior)
        self.create_splitter(context, interior_bp)
        
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=400)

    def cancel(self, context):
        _restore_after_cancel(self, context)

    def check(self, context):
        parent_obj = self.get_parent_obj()
        if not parent_obj:
            return False
        
        # If section count changed, recreate the splitter
        if self.section_count != self.previous_section_count:
            splitter_obj = self.get_splitter_obj()
            if splitter_obj:
                self.delete_children(splitter_obj)
                bpy.data.objects.remove(splitter_obj, do_unlink=True)
            
            splitter = types_frameless.InteriorSplitterHorizontal()
            splitter.splitter_qty = self.section_count - 1
            splitter.section_sizes = [0] * self.section_count
            splitter.section_types = ['EMPTY'] * self.section_count
            splitter.create()
            
            splitter.obj.parent = parent_obj
            
            if 'IS_FRAMELESS_OPENING_CAGE' in parent_obj:
                opening = types_frameless.CabinetOpening(parent_obj)
            else:
                opening = types_frameless.CabinetBay(parent_obj)
                
            solver_frameless.attach_cage(splitter.obj, opening.obj)
            
            self.splitter_obj_name = splitter.obj.name
            self.previous_section_count = self.section_count
            
            cabinet_bp = hb_utils.get_cabinet_bp(parent_obj)
            if cabinet_bp:
                hb_utils.run_calc_fix(context, cabinet_bp)
            return True
        
        # Otherwise just recalculate
        splitter_obj = self.get_splitter_obj()
        if splitter_obj:
            for calculator in splitter_obj.home_builder.calculators:
                calculator.calculate()
            
            cabinet_bp = hb_utils.get_cabinet_bp(splitter_obj)
            if cabinet_bp:
                hb_utils.run_calc_fix(context, cabinet_bp)
        
        return True

    def execute(self, context):
        parent_obj = self.get_parent_obj()
        splitter_obj = self.get_splitter_obj()
        
        if not parent_obj or not splitter_obj:
            self.report({'ERROR'}, "Could not find objects")
            return {'CANCELLED'}
        
        # Get the current calculator values before recreating
        section_sizes = []
        for calculator in splitter_obj.home_builder.calculators:
            for prompt in calculator.prompts:
                if prompt.equal:
                    section_sizes.append(0)
                else:
                    section_sizes.append(prompt.distance_value)
        
        # Delete existing splitter and create final one with section types
        self.delete_children(splitter_obj)
        bpy.data.objects.remove(splitter_obj, do_unlink=True)
        
        type_props = [
            self.section_1_type, self.section_2_type, self.section_3_type,
            self.section_4_type, self.section_5_type, self.section_6_type,
            self.section_7_type, self.section_8_type, self.section_9_type,
            self.section_10_type
        ]
        
        section_types = []
        for i in range(self.section_count):
            section_types.append(type_props[i])
        
        # Create final splitter with section types
        splitter = types_frameless.InteriorSplitterHorizontal()
        splitter.splitter_qty = self.section_count - 1
        splitter.section_sizes = section_sizes
        splitter.section_types = section_types
        splitter.create()
        
        # Parent and set up drivers
        splitter.obj.parent = parent_obj
        
        if 'IS_FRAMELESS_OPENING_CAGE' in parent_obj:
            opening = types_frameless.CabinetOpening(parent_obj)
        else:
            opening = types_frameless.CabinetBay(parent_obj)
            
        solver_frameless.attach_cage(splitter.obj, opening.obj)
        
        # Run calc fix and update shelf quantities
        cabinet_bp = hb_utils.get_cabinet_bp(parent_obj)
        if cabinet_bp:
            hb_utils.run_calc_fix(context, cabinet_bp)
            update_shelf_quantities(context, cabinet_bp)
            hb_utils.run_calc_fix(context, cabinet_bp)
        
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        
        box = layout.box()
        box.prop(self, 'section_count')
        
        splitter_obj = self.get_splitter_obj()
        
        # Section widths from calculator
        box = layout.box()
        box.label(text="Section Widths:", icon='SNAP_GRID')
        
        if splitter_obj:
            for calculator in splitter_obj.home_builder.calculators:
                col = box.column(align=True)
                for prompt in calculator.prompts:
                    row = col.row(align=True)
                    row.active = not prompt.equal
                    row.prop(prompt, 'distance_value', text=prompt.name)
                    row.prop(prompt, 'equal', text="", icon='LINKED' if prompt.equal else 'UNLINKED')
        
        # Section types
        box = layout.box()
        box.label(text="Section Types:", icon='MESH_PLANE')
        
        type_props = [
            'section_1_type', 'section_2_type', 'section_3_type',
            'section_4_type', 'section_5_type', 'section_6_type',
            'section_7_type', 'section_8_type', 'section_9_type',
            'section_10_type'
        ]
        
        col = box.column(align=True)
        for i in range(self.section_count):
            row = col.row(align=True)
            row.label(text=f"Section {i+1}:")
            row.prop(self, type_props[i], text="")


class hb_frameless_OT_calculate_shelf_quantity(bpy.types.Operator):
    """Calculate default shelf quantity based on opening height"""
    bl_idname = "hb_frameless.calculate_shelf_quantity"
    bl_label = "Calculate Shelf Quantity"
    bl_description = "Set shelf quantities based on opening heights"
    bl_options = {'UNDO'}

    cabinet_name: bpy.props.StringProperty(name="Cabinet Name", default="") # type: ignore

    def execute(self, context):
        if self.cabinet_name and self.cabinet_name in bpy.data.objects:
            cabinet_obj = bpy.data.objects[self.cabinet_name]
        elif context.object:
            cabinet_obj = hb_utils.get_cabinet_bp(context.object)
        else:
            return {'CANCELLED'}

        if cabinet_obj:
            update_shelf_quantities(context, cabinet_obj)
            hb_utils.run_calc_fix(context, cabinet_obj)

        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Interior items (roll-outs, roll-out shelves, tray dividers, shelves)
# ---------------------------------------------------------------------------

# Change Interior choices that build an items interior, and the item
# each one starts with.
_ITEM_INTERIOR_KINDS = interior_items.INTERIOR_TYPE_KINDS

_ITEM_KIND_ITEMS = [
    ('ROLLOUT', "Roll-outs", "Stack of drawer boxes on slides"),
    ('PULLOUT_SHELF', "Roll-out Shelves", "Stack of flat shelves on slides"),
    ('TRAY_DIVIDERS', "Tray Dividers", "Vertical dividers, optionally with a locked shelf above"),
    ('ADJUSTABLE_SHELF', "Adjustable Shelves", "Evenly spaced shelves on shelf pins"),
    ('HALF_DEPTH_SHELF', "Half Depth Shelves", "Shelves half the depth of the opening"),
    ('QUARTER_DEPTH_SHELF', "Quarter Depth Shelves", "Shelves a quarter of the depth of the opening"),
    ('GLASS_SHELF', "Glass Shelves", "Adjustable glass shelves"),
    ('CLOSET_ROD', "Closet Rod", "Hang rod across the opening, set down from the top"),
    ('WINE_CUBBY', "Wine Storage Cubby", "Plywood cubbies sized to the opening"),
    ('WINE_CELLAR', "Wine Cellar Rack", "Hardwood grid of 4 in bottle openings"),
    ('WINE_LATTICE', "Lattice Wine Rack", "45 degree lattice"),
    ('WINE_X', "X-Style Wine Rack", "Two panels crossing corner to corner"),
    ('WINE_DIAGONAL', "Diagonal Wine Dividers", "Parallel 45 degree dividers"),
    ('WINE_HALF_CIRCLE', "Half Circle Wine Rack", "Scalloped rails"),
    ('STEMWARE_RACK', "Stemware Rack", "Slotted slats at the top of the opening"),
    ('PLATE_RACK', "Plate Rack", "Dowels on 2 in centers"),
]
_ITEM_KIND_LABELS = {key: label for key, label, _desc in _ITEM_KIND_ITEMS}


def interior_host(obj):
    """The door or open opening at or above ``obj`` that can take an
    interior but has none, or None. Drawers, pullouts and split openings
    don't take one."""
    while obj is not None:
        if obj.get('IS_FRAMELESS_INTERIOR_SECTION'):
            # A division section takes an interior of its own.
            if any(c.get('IS_FRAMELESS_INTERIOR_CAGE') for c in obj.children):
                return None
            return obj
        if obj.get('IS_FRAMELESS_OPENING_CAGE') or obj.get('IS_FRAMELESS_BAY_CAGE'):
            break
        obj = obj.parent
    if obj is None:
        return None
    for child in obj.children:
        if (child.get('IS_FRAMELESS_INTERIOR_CAGE')
                or solver_frameless.is_cage_link(child)
                or child.get('IS_DRAWER_FRONT')
                or child.get('IS_PULLOUT_FRONT')):
            return None
    if 'Door Swing' in obj:
        return obj
    if not any(c.get('IS_CABINET_FRONT') for c in obj.children):
        return obj
    return None


def _target_interior(obj):
    """The interior at or above ``obj``, or the one directly inside the
    opening ``obj`` when the opening itself was picked."""
    if obj is not None and obj.get('IS_FRAMELESS_INTERIOR_SECTION'):
        # The section's own interior, not the division around it.
        return next((c for c in obj.children
                     if c.get('IS_FRAMELESS_INTERIOR_CAGE')), None)
    interior = hb_utils.get_interior_bp(obj)
    if interior is None and obj is not None:
        interior = next((c for c in obj.children
                         if c.get('IS_FRAMELESS_INTERIOR_CAGE')), None)
    return interior


def _items_interior(name):
    obj = bpy.data.objects.get(name) if name else None
    return obj if interior_items.is_items_interior(obj) else None


def draw_interior_items(layout, interior_obj):
    """Item list with per-kind settings, laid out as the face frame
    library lays out the same items."""
    props = interior_items.item_props(interior_obj)
    name = interior_obj.name
    system = interior_items.rollout_system(interior_obj)
    row = layout.row()
    row.label(text="Interior Items")
    row.operator_menu_enum("hb_frameless.add_interior_item", "kind",
                           text="Add", icon='ADD').interior_name = name
    if not props.interior_items:
        layout.label(text="(none)")
        return
    box = layout.box()
    for i, item in enumerate(props.interior_items):
        if item.kind == 'ACCESSORY':
            continue
        sub = box.column(align=True)
        header = sub.row(align=True)
        header.label(text=_ITEM_KIND_LABELS.get(item.kind, item.kind))
        rm = header.operator("hb_frameless.remove_interior_item", text="",
                             icon='X')
        rm.interior_name = name
        rm.index = i
        if item.kind in interior_items.AUTO_COUNT_SHELF_KINDS:
            qty_row = sub.row(align=True)
            field = qty_row.row(align=True)
            field.enabled = item.unlock_shelf_qty
            field.prop(item, 'shelf_qty', text="Qty")
            lock_icon = 'UNLOCKED' if item.unlock_shelf_qty else 'LOCKED'
            qty_row.prop(item, 'unlock_shelf_qty', text="", icon=lock_icon)
            # Partial-depth shelves set their own setback from the depth.
            if item.kind in ('ADJUSTABLE_SHELF', 'GLASS_SHELF'):
                sub.prop(item, 'shelf_setback', text="Setback")
            sub.prop(item, 'bottom_offset', text="From Bottom")
        elif item.kind == 'PULLOUT_SHELF':
            sub.prop(item, 'qty', text="Qty")
            sub.prop(item, 'pullout_thickness', text="Thickness")
            sub.prop(item, 'distance_between', text="Gap Between")
            sub.prop(item, 'bottom_gap', text="Bottom Gap")
            sub.prop(item, 'item_setback', text="Front Setback")
            sub.prop(item, 'hide_rollout_spacers', text="Hide Spacer Ladders")
            lh = sub.row()
            lh.enabled = not item.hide_rollout_spacers
            lh.prop(item, 'rollout_spacer_height', text="Ladder Height (0 = Full)")
        elif item.kind == 'ROLLOUT':
            for j, rollout_box in enumerate(item.rollout_boxes):
                brow = sub.row(align=True)
                brow.label(text=f"Box {j + 1}")
                if system:
                    # Only the heights the system is made in.
                    for label, value in interior_items.rollout_heights(system):
                        size = brow.operator(
                            "hb_frameless.set_rollout_box_height", text=label,
                            depress=abs(value - rollout_box.height) < 1e-4)
                        size.interior_name = name
                        size.item_index = i
                        size.box_index = j
                        size.height = value
                else:
                    brow.prop(rollout_box, 'height_preset', text="")
                    if rollout_box.height_preset == 'CUSTOM':
                        brow.prop(rollout_box, 'height', text="")
                rm_box = brow.operator("hb_frameless.remove_rollout_box",
                                       text="", icon='X')
                rm_box.interior_name = name
                rm_box.item_index = i
                rm_box.box_index = j
                draw_u_notch(sub, rollout_box, "U-Shaped")
            add_box = sub.operator("hb_frameless.add_rollout_box",
                                   text="Add Box", icon='ADD')
            add_box.interior_name = name
            add_box.item_index = i
            sub.prop(item, 'distance_between', text="Gap Between")
            sub.prop(item, 'bottom_gap', text="Bottom Gap")
            sub.prop(item, 'item_setback', text="Front Setback")
            sub.prop(item, 'rollout_depth', text="Depth (0 = Auto)")
            sub.prop(item, 'hide_rollout_spacers', text="Hide Spacer Ladders")
            fx = sub.row()
            fx.enabled = not item.hide_rollout_spacers
            fx.prop(item, 'rollout_bottom_fixed', text="Bottom Box Fixed at Floor")
            lh = sub.row()
            lh.enabled = not item.hide_rollout_spacers
            lh.prop(item, 'rollout_spacer_height', text="Ladder Height (0 = Full)")
            if not system:
                sub.prop(item, 'finger_scoop', text="Finger Scoop")
        elif item.kind == 'TRAY_DIVIDERS':
            sub.prop(item, 'tray_qty', text="Qty")
            sub.prop(item, 'tray_remove_shelf', text="Remove Locked Shelf")
            shelf_row = sub.row()
            shelf_row.enabled = not item.tray_remove_shelf
            shelf_row.prop(item, 'tray_opening_height', text="Opening Height")
            sub.prop(item, 'tray_divider_thickness', text="Divider Thickness")
            sub.prop(item, 'tray_setback', text="Setback")
            sub.prop(item, 'bottom_offset', text="From Bottom")
        elif item.kind == 'CLOSET_ROD':
            sub.prop(item, 'rod_distance_from_top', text="Distance From Top")
        elif item.kind in interior_items.BAR_STORAGE_KINDS:
            sub.label(text="Sized to the opening", icon='INFO')
        else:
            sub.label(text="Not built in frameless cabinets", icon='INFO')
        if i < len(props.interior_items) - 1:
            box.separator()


class hb_frameless_OT_add_interior_item(bpy.types.Operator):
    bl_idname = "hb_frameless.add_interior_item"
    bl_label = "Add Interior Item"
    bl_description = "Add an interior item to this interior"
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(name="Kind", items=_ITEM_KIND_ITEMS,
                                 default='ROLLOUT') # type: ignore
    interior_name: bpy.props.StringProperty(name="Interior Name") # type: ignore

    def execute(self, context):
        interior_obj = _items_interior(self.interior_name)
        if interior_obj is None:
            self.report({'WARNING'}, "Could not find the interior")
            return {'CANCELLED'}
        interior_items.add_item(interior_obj, self.kind)
        hb_utils.run_calc_fix(context, interior_obj)
        show_in_selection_mode(context, hb_utils.get_cabinet_bp(interior_obj))
        return {'FINISHED'}


class hb_frameless_OT_remove_interior_item(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_interior_item"
    bl_label = "Remove Interior Item"
    bl_description = "Remove this interior item"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty(name="Index", default=-1) # type: ignore
    interior_name: bpy.props.StringProperty(name="Interior Name") # type: ignore

    def execute(self, context):
        interior_obj = _items_interior(self.interior_name)
        if interior_obj is None:
            return {'CANCELLED'}
        props = interior_items.item_props(interior_obj)
        if not 0 <= self.index < len(props.interior_items):
            return {'CANCELLED'}
        props.interior_items.remove(self.index)
        props.interior_items_index = min(props.interior_items_index,
                                         max(len(props.interior_items) - 1, 0))
        hb_utils.run_calc_fix(context, interior_obj)
        return {'FINISHED'}


class hb_frameless_OT_add_rollout_box(bpy.types.Operator):
    bl_idname = "hb_frameless.add_rollout_box"
    bl_label = "Add Roll-out Box"
    bl_description = "Add a box to this roll-out stack"
    bl_options = {'UNDO'}

    item_index: bpy.props.IntProperty(name="Item Index", default=-1) # type: ignore
    interior_name: bpy.props.StringProperty(name="Interior Name") # type: ignore

    def execute(self, context):
        interior_obj = _items_interior(self.interior_name)
        if interior_obj is None:
            return {'CANCELLED'}
        props = interior_items.item_props(interior_obj)
        if not 0 <= self.item_index < len(props.interior_items):
            return {'CANCELLED'}
        item = props.interior_items[self.item_index]
        from ...face_frame import types_face_frame
        _x, _y, cavity_h = solver_frameless.cage_dims(interior_obj)
        box_h = (item.rollout_boxes[-1].height if len(item.rollout_boxes)
                 else item.rollout_height)
        if cavity_h > 0.0 and not types_face_frame.rollout_box_fits(
                item, cavity_h, box_h):
            self.report({'WARNING'},
                        "No room for another box in this opening. Remove "
                        "a box or reduce the gap between first")
            return {'CANCELLED'}
        item.rollout_boxes.add()
        hb_utils.run_calc_fix(context, interior_obj)
        return {'FINISHED'}


class hb_frameless_OT_set_rollout_box_height(bpy.types.Operator):
    bl_idname = "hb_frameless.set_rollout_box_height"
    bl_label = "Roll-out Box Height"
    bl_description = "Build this roll-out box at this height"
    bl_options = {'UNDO'}

    item_index: bpy.props.IntProperty(name="Item Index", default=-1) # type: ignore
    box_index: bpy.props.IntProperty(name="Box Index", default=-1) # type: ignore
    height: bpy.props.FloatProperty(name="Height", unit='LENGTH', precision=5) # type: ignore
    interior_name: bpy.props.StringProperty(name="Interior Name") # type: ignore

    def execute(self, context):
        interior_obj = _items_interior(self.interior_name)
        if interior_obj is None:
            return {'CANCELLED'}
        props = interior_items.item_props(interior_obj)
        if not 0 <= self.item_index < len(props.interior_items):
            return {'CANCELLED'}
        boxes = props.interior_items[self.item_index].rollout_boxes
        if not 0 <= self.box_index < len(boxes):
            return {'CANCELLED'}
        boxes[self.box_index].height = self.height
        hb_utils.run_calc_fix(context, interior_obj)
        return {'FINISHED'}


class hb_frameless_OT_remove_rollout_box(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_rollout_box"
    bl_label = "Remove Roll-out Box"
    bl_description = "Remove this box from the roll-out stack"
    bl_options = {'UNDO'}

    item_index: bpy.props.IntProperty(name="Item Index", default=-1) # type: ignore
    box_index: bpy.props.IntProperty(name="Box Index", default=-1) # type: ignore
    interior_name: bpy.props.StringProperty(name="Interior Name") # type: ignore

    def execute(self, context):
        interior_obj = _items_interior(self.interior_name)
        if interior_obj is None:
            return {'CANCELLED'}
        props = interior_items.item_props(interior_obj)
        if not 0 <= self.item_index < len(props.interior_items):
            return {'CANCELLED'}
        boxes = props.interior_items[self.item_index].rollout_boxes
        if not 0 <= self.box_index < len(boxes):
            return {'CANCELLED'}
        boxes.remove(self.box_index)
        hb_utils.run_calc_fix(context, interior_obj)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Catalog accessories in a door or open opening
# ---------------------------------------------------------------------------

# Enum item lists must stay alive at module scope (Blender keeps only the
# char* of each string).
_opening_section_items = []
_opening_product_items = []


def _accessory_host_obj(op, context):
    name = getattr(op, 'host_name', '') or ''
    obj = bpy.data.objects.get(name) if name else None
    if obj is not None:
        return interior_items.accessory_host(obj)
    return interior_items.accessory_host(context.object)


def _section_of(it):
    return it.get('section') or it.get('category') or ''


def _opening_section_enum(self, context):
    _opening_section_items.clear()
    _opening_section_items.append(
        ('ALL', "All Sections", "Everything that goes in this opening"))
    seen = []
    for it in interior_items.catalog_for(_accessory_host_obj(self, context)):
        sec = _section_of(it)
        if sec and sec not in seen:
            seen.append(sec)
    for sec in seen:
        _opening_section_items.append((sec, sec, ""))
    return _opening_section_items


def _opening_product_enum(self, context):
    _opening_product_items.clear()
    section = getattr(self, 'section', 'ALL')
    for it in interior_items.catalog_for(_accessory_host_obj(self, context)):
        if section not in ('ALL', '') and _section_of(it) != section:
            continue
        code = it['code']
        name = it.get('name', code)
        mw = it.get('min_opening_w')
        label = name if mw is None else "%s  (min %g\")" % (name, mw)
        _opening_product_items.append((code, label, code))
    if not _opening_product_items:
        _opening_product_items.append(
            ('NONE', "(none)", "No accessories for this opening"))
    return _opening_product_items


def opening_accessories_available(obj):
    """True when ``obj`` sits in a door or open opening the catalog has
    accessories for. Menus use this to leave the entry out otherwise."""
    host = interior_items.accessory_host(obj)
    return host is not None and bool(interior_items.catalog_for(host))


class hb_frameless_OT_add_opening_accessory(bpy.types.Operator):
    """Add an accessory from the catalog to this door or open opening"""
    bl_idname = "hb_frameless.add_opening_accessory"
    bl_label = "Add Accessory"
    bl_description = ("Add an accessory from the catalog to this opening "
                      "and show its minimum opening width")
    bl_options = {'UNDO'}

    host_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'}) # type: ignore
    section: bpy.props.EnumProperty(name="Section", items=_opening_section_enum) # type: ignore
    product: bpy.props.EnumProperty(name="Accessory", items=_opening_product_enum) # type: ignore

    @classmethod
    def poll(cls, context):
        return True

    def invoke(self, context, event):
        host = _accessory_host_obj(self, context)
        if host is None:
            self.report({'WARNING'}, "Select a door or open opening first")
            return {'CANCELLED'}
        if not interior_items.catalog_for(host):
            self.report({'WARNING'}, "No accessories are available for this opening")
            return {'CANCELLED'}
        self.host_name = host.name
        return context.window_manager.invoke_props_dialog(self, width=400)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'section')
        layout.prop(self, 'product')
        host = _accessory_host_obj(self, context)
        entry = next((it for it in interior_items.catalog_for(host)
                      if it.get('code') == self.product), None)
        box = layout.box()
        if entry is None:
            box.label(text="No accessory selected")
            return
        box.label(text="Accessory: %s" % entry.get('name', self.product))
        mw = entry.get('min_opening_w')
        ow = solver_frameless.cage_dims(host)[0] / inch(1)
        box.label(text="Opening: %g\" wide" % round(ow, 3))
        if mw is None:
            box.label(text="Minimum opening width: not specified")
            return
        row = box.row()
        if ow + 1e-6 < mw:
            row.alert = True
            row.label(text="Needs a %g\" opening - this one is too small" % mw,
                      icon='ERROR')
        else:
            row.label(text="Minimum opening width: %g\"" % mw, icon='CHECKMARK')

    def execute(self, context):
        host = _accessory_host_obj(self, context)
        if host is None:
            self.report({'WARNING'}, "Select a door or open opening first")
            return {'CANCELLED'}
        if self.product in ('NONE', ''):
            self.report({'WARNING'}, "No accessory selected")
            return {'CANCELLED'}
        ok, message = place_catalog_accessory(context, host, self.product,
                                              check_size=True)
        self.report({'INFO'} if ok else {'WARNING'}, message)
        return {'FINISHED'} if ok else {'CANCELLED'}


# Interior item kinds that are shelving, cleared when a unit fills the
# opening (as the face frame library sets such an opening's interior to
# open).
_SHELF_ITEM_KINDS = ('ADJUSTABLE_SHELF', 'HALF_DEPTH_SHELF',
                     'QUARTER_DEPTH_SHELF', 'VANITY_SHELVES', 'GLASS_SHELF')


def _fills_opening(code):
    """True when the catalog product builds a unit inside the opening (a
    door-mounted rack hangs on the door and leaves the shelves)."""
    from ...face_frame import (accessory_models, corner_accessory_models,
                               misc_accessory_models)
    if corner_accessory_models.model_for(code) is not None:
        return True
    spec = accessory_models.model_for(code)
    if spec is None:
        return False
    on_door = (misc_accessory_models.FRONT_MODELS
               | (misc_accessory_models.DOOR_RACK_MODELS - {'swinger_pantry'}))
    return spec[0] not in on_door


def _clear_shelves(host):
    """Take the shelving out of ``host``'s interior: a plain shelf
    interior goes, an items interior loses its shelf items."""
    for interior in [c for c in host.children
                     if c.get('IS_FRAMELESS_INTERIOR_CAGE')]:
        if interior_items.is_items_interior(interior):
            items = interior_items.item_props(interior).interior_items
            for i in range(len(items) - 1, -1, -1):
                if items[i].kind in _SHELF_ITEM_KINDS:
                    items.remove(i)
        elif ('Shelf Quantity' in interior
              or interior.get('IS_FRAMELESS_SHOE_SHELVES')):
            for child in list(interior.children_recursive):
                bpy.data.objects.remove(child, do_unlink=True)
            bpy.data.objects.remove(interior, do_unlink=True)


def _find_pullout(container):
    for obj in [container] + list(container.children_recursive):
        if (obj.get('IS_FRAMELESS_OPENING_CAGE')
                and any(c.get('IS_PULLOUT_FRONT') for c in obj.children)):
            return obj
    return None


def _convert_to_pullout(context, host):
    """Change the door or open opening ``host`` to a pullout, the way the
    opening's Change Opening command does. Returns the new pullout
    opening, or None."""
    parent = host.parent
    if host.get('IS_FRAMELESS_BAY_CAGE'):
        container, op = host, 'bay'
    elif parent is not None and parent.get('IS_FRAMELESS_BAY_CAGE'):
        container, op = parent, 'bay'
    elif parent is not None and parent.get('IS_FRAMELESS_OPENING_CAGE'):
        container, op = parent, 'opening'
    else:
        return None
    with context.temp_override(object=container, active_object=container,
                               selected_objects=[container]):
        if op == 'bay':
            result = bpy.ops.hb_frameless.change_bay_opening(
                'EXEC_DEFAULT', opening_type='PULLOUT')
        else:
            result = bpy.ops.hb_frameless.change_opening_type(
                'EXEC_DEFAULT', opening_type='PULLOUT')
    if result != {'FINISHED'}:
        return None
    return _find_pullout(container)


def place_catalog_accessory(context, host, code, check_size=False):
    """Put catalog product ``code`` in the door or open opening (or
    division section) ``host``: (ok, message).

    A pull-out unit (trash roll-out, can storage...) turns a door or open
    opening into a pullout carrying that unit, as in the face frame
    library; in a division section the front belongs to the whole
    opening, so there it is kept as an item. Any other unit that fills
    the opening takes its shelves out. Everything else is an accessory
    item on the opening."""
    entry = next((it for it in interior_items.catalog_for(host)
                  if it.get('code') == code), None)
    if entry is None:
        return False, "That accessory doesn't go in this opening"
    name = entry.get('name', code)
    mw = entry.get('min_opening_w')
    if check_size and mw:
        # The carcass opening has to take the product's minimum width,
        # as the face frame pickers check it against the frame opening.
        ow = solver_frameless.cage_dims(host)[0] / inch(1)
        if ow + 1e-6 < mw:
            return False, ('%s needs a %g" opening; this one is %g". Widen '
                           'the opening or pick another accessory'
                           % (name, mw, round(ow, 3)))
    if (entry.get('host') == interior_items.PULLOUT_ACCESSORY_HOST
            and not host.get('IS_FRAMELESS_INTERIOR_SECTION')):
        pullout = _convert_to_pullout(context, host)
        if pullout is None:
            return False, "Couldn't change this opening to a pullout"
        interior_items.item_props(pullout).pullout_accessory_code = code
        hb_utils.run_calc_fix(context, pullout)
        return True, "Set pullout model: %s" % name
    if interior_items.add_opening_accessory(host, code) is None:
        return False, "That accessory doesn't go in this opening"
    if _fills_opening(code):
        _clear_shelves(host)
    hb_utils.run_calc_fix(context, host)
    return True, "Added %s" % name


class hb_frameless_OT_remove_opening_accessory(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_opening_accessory"
    bl_label = "Remove Accessory"
    bl_description = "Remove this accessory from the opening"
    bl_options = {'UNDO', 'INTERNAL'}

    host_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore
    index: bpy.props.IntProperty(default=-1, options={'HIDDEN'}) # type: ignore

    def execute(self, context):
        host = bpy.data.objects.get(self.host_name)
        if host is None:
            return {'CANCELLED'}
        props = interior_items.item_props(host)
        if not 0 <= self.index < len(props.interior_items):
            return {'CANCELLED'}
        if props.interior_items[self.index].kind != 'ACCESSORY':
            return {'CANCELLED'}
        props.interior_items.remove(self.index)
        props.interior_items_index = min(props.interior_items_index,
                                         max(len(props.interior_items) - 1, 0))
        hb_utils.run_calc_fix(context, host)
        return {'FINISHED'}


def draw_opening_accessories(layout, obj):
    """The accessories kept on the opening ``obj`` sits in, each with a
    remove button, and an Add button. Draws nothing outside a door or
    open opening."""
    host = interior_items.accessory_host(obj)
    if host is None:
        return
    rows = interior_items.opening_accessories(host)
    has_catalog = bool(interior_items.catalog_for(host))
    if not rows and not has_catalog:
        return
    box = layout.box()
    row = box.row()
    row.label(text="Accessories")
    if has_catalog:
        row.operator("hb_frameless.add_opening_accessory", text="Add",
                     icon='ADD').host_name = host.name
    if not rows:
        box.label(text="(none)")
        return
    col = box.column(align=True)
    for i, item in rows:
        r = col.row(align=True)
        r.label(text=item.accessory_label or item.accessory_code)
        rm = r.operator("hb_frameless.remove_opening_accessory", text="", icon='X')
        rm.host_name = host.name
        rm.index = i


classes = (
    hb_frameless_AccessorySearchRow,
    hb_frameless_OT_drawer_add_accessory,
    hb_frameless_OT_drawer_remove_accessory,
    hb_frameless_OT_drawer_interior,
    hb_frameless_OT_pullout_model,
    hb_frameless_OT_calculate_shelf_quantity,
    hb_frameless_OT_interior_prompts,
    hb_frameless_OT_change_interior_type,
    hb_frameless_OT_interior_part_prompts,
    hb_frameless_OT_delete_interior_part,
    hb_frameless_OT_custom_interior_vertical,
    hb_frameless_OT_custom_interior_horizontal,
    hb_frameless_OT_add_interior_split,
    hb_frameless_OT_remove_interior_split,
    hb_frameless_OT_add_interior_item,
    hb_frameless_OT_remove_interior_item,
    hb_frameless_OT_add_rollout_box,
    hb_frameless_OT_set_rollout_box_height,
    hb_frameless_OT_remove_rollout_box,
    hb_frameless_OT_add_opening_accessory,
    hb_frameless_OT_remove_opening_accessory,
)

register, unregister = bpy.utils.register_classes_factory(classes)
