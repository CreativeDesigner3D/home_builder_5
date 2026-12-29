import bpy
from .... import hb_types, units, hb_project
from .. import corner_shelf
from .. import types_products
from ...common import unit_number


def _turned_leg():
    from ...common import turned_leg
    return turned_leg


def get_product_bp(obj):
    """Walk up parent hierarchy to find the product base point."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_PRODUCT_CAGE' in obj or 'IS_FRAMELESS_MISC_PART' in obj:
        return obj
    if obj.parent:
        return get_product_bp(obj.parent)
    return None


class hb_frameless_OT_product_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.product_prompts"
    bl_label = "Product Prompts"
    bl_description = "Edit product properties"
    bl_options = {'UNDO'}

    unit_number: bpy.props.StringProperty(
        name="Number",
        description="The number this is known by on the drawings. Clear it "
                    "to have one given")  # type: ignore
    width: bpy.props.FloatProperty(name="Width", unit='LENGTH', precision=5)  # type: ignore
    height: bpy.props.FloatProperty(name="Height", unit='LENGTH', precision=5)  # type: ignore
    depth: bpy.props.FloatProperty(name="Depth", unit='LENGTH', precision=5)  # type: ignore
    height_off_floor: bpy.props.FloatProperty(
        name="Height Off Floor",
        description="How high the bottom of the product sits off the floor",
        unit='LENGTH', precision=5)  # type: ignore
    band_height: bpy.props.FloatProperty(
        name="Band Height",
        description="Height of the frame itself, without its legs. The top "
                    "of the frame stays where it is",
        unit='LENGTH', precision=5, min=0.0)  # type: ignore
    top_return: bpy.props.BoolProperty(
        name="Top Return",
        description="A return closing the filler over its top. One comes "
                    "on by itself beside a finished top")  # type: ignore
    trim_scribe: bpy.props.FloatProperty(
        name="Wall Trim Scribe",
        description="How much wider than it shows the filler is cut, into "
                    "the wall",
        unit='LENGTH', precision=4, min=0.0)  # type: ignore
    applied_filler: bpy.props.EnumProperty(
        name="Applied Filler",
        description="A board on the filler's face, level with the doors and "
                    "in their material",
        items=[(str(i), label, "") for i, label
               in enumerate(types_products.APPLIED_FILLERS)])  # type: ignore
    # A misc part's banded edges, its own choice and unbanded until told
    # (as a closet misc part's are).
    band_w1: bpy.props.BoolProperty(name="W1")  # type: ignore
    band_w2: bpy.props.BoolProperty(name="W2")  # type: ignore
    band_l1: bpy.props.BoolProperty(name="L1")  # type: ignore
    band_l2: bpy.props.BoolProperty(name="L2")  # type: ignore
    # A misc part's name, and where it stands under its wall or room.
    part_name: bpy.props.StringProperty(
        name="Part Name",
        description="What this part is called")  # type: ignore
    loc_x: bpy.props.FloatProperty(
        name="Horizontal",
        description="How far along the wall the part stands, or east "
                    "of the origin when it stands off a wall",
        unit='LENGTH', precision=4)  # type: ignore
    loc_y: bpy.props.FloatProperty(
        name="Off Wall",
        description="How far out from the wall the part stands",
        unit='LENGTH', precision=4)  # type: ignore
    rot_x: bpy.props.FloatProperty(
        name="X", unit='ROTATION', precision=4)  # type: ignore
    rot_y: bpy.props.FloatProperty(
        name="Y", unit='ROTATION', precision=4)  # type: ignore
    rot_z: bpy.props.FloatProperty(
        name="Z", unit='ROTATION', precision=4)  # type: ignore

    product = None
    part_type = ""
    _front_setback = 0.0
    # Support frame: the Leg Style seen at the last check(), so a style
    # CHANGE (vs a size edit) can size the legs to the style's blank.
    _leg_style_seen = None
    # Support frame: Base Molding On Legs at the last check(), so the
    # room's molding is rebuilt when it is switched.
    _leg_base_seen = False

    @classmethod
    def poll(cls, context):
        if context.object:
            return get_product_bp(context.object) is not None
        return False

    def invoke(self, context, event):
        product_bp = get_product_bp(context.object)
        self.part_type = product_bp.get('PART_TYPE', '')
        self.unit_number = unit_number.read(product_bp)
        if (self.part_type == 'CORNER_FILLER'
                and types_products.BOTTOM_RETURN_KEY not in product_bp):
            # Fillers built before the option.
            product_bp[types_products.BOTTOM_RETURN_KEY] = False
        if self.part_type == 'CORNER_FILLER':
            self.top_return = bool(
                product_bp.get(types_products.TOP_RETURN_KEY, False))
            self.trim_scribe = float(
                product_bp.get(types_products.TRIM_SCRIBE_KEY, 0.0) or 0.0)
            self.applied_filler = str(
                types_products.applied_filler(product_bp))
        if (self.part_type == 'BASE_ASSEMBLY'
                and types_products.BACK_GAP_KEY in product_bp):
            # Bases built before the finish options.
            types_products.add_base_assembly_options(product_bp)
        if (self.part_type == 'SUPPORT_FRAME'
                and (types_products.LEG_REVEAL_KEY not in product_bp
                     or types_products.STEEL_TUBING_KEY not in product_bp)):
            # Frames built before the option get it from the solver.
            types_products.recalculate_support_frame(product_bp)
        self._leg_style_seen = product_bp.get(_turned_leg().LEG_STYLE_PROP)
        self._leg_base_seen = bool(
            product_bp.get(types_products.LEG_BASE_MOLDING_KEY, False))

        if product_bp.get('IS_FRAMELESS_MISC_PART'):
            self.product = hb_types.GeoNodeCutpart(product_bp)
            self.width = self.product.get_input('Length')
            self._follow_material(product_bp)
            self.height = self.product.get_input('Thickness')
            self.depth = self.product.get_input('Width')
            self.part_name = product_bp.name
            self.loc_x, self.loc_y = product_bp.location[:2]
            self.rot_x, self.rot_y, self.rot_z = product_bp.rotation_euler
            from .. import edgebanding_frameless as eb
            for key in eb.EDGE_SOCKETS:
                setattr(self, 'band_' + key.lower(),
                        bool(product_bp.get(eb.MISC_FLAG + key)))
        else:
            self.product = hb_types.GeoNodeCage(product_bp)
            self.width = self.product.get_input('Dim X')
            self.height = self.product.get_input('Dim Z')
            # As built: a filler flush with the carcass reads the depth
            # to its own face, not to the door plane its cage reaches.
            self._front_setback = types_products.product_front_setback(product_bp)
            self.depth = self.product.get_input('Dim Y') - self._front_setback
        self.height_off_floor = product_bp.matrix_world.translation.z
        if self.part_type == 'SUPPORT_FRAME':
            self._read_support_frame(product_bp)

        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=350)

    def _read_support_frame(self, obj):
        self.height = types_products.support_frame_height(obj)
        self.band_height = types_products.support_frame_band(obj)
        self.height_off_floor = types_products.support_frame_band_bottom(obj)

    def _size_support_frame(self, obj):
        """Height is floor to top and the band has a height of its own;
        only what was changed in the dialog is written."""
        tol = 1e-6
        if abs(self.band_height
               - types_products.support_frame_band(obj)) > tol:
            types_products.set_support_frame_band(obj, self.band_height)
        if abs(self.height
               - types_products.support_frame_height(obj)) > tol:
            types_products.set_support_frame_height(obj, self.height)
        self._read_support_frame(obj)

    @staticmethod
    def _follow_material(obj):
        """A misc part is as thick as the board it is cut from."""
        from .. import edgebanding_frameless as eb
        from .. import props_hb_frameless
        style = eb._style(obj)
        if style is not None:
            props_hb_frameless.push_misc_part_thickness(style, obj)

    def check(self, context):
        if unit_number.editable(self.product.obj):
            unit_number.set_number(self.product.obj, self.unit_number)
            self.unit_number = unit_number.read(self.product.obj)
        if self.product.obj.get('IS_FRAMELESS_MISC_PART'):
            self.product.set_input('Length', self.width)
            self.product.set_input('Width', self.depth)
            from .. import edgebanding_frameless as eb
            obj = self.product.obj
            name = self.part_name.strip()
            if name and name != obj.name:
                obj.name = name
            obj.location.x = self.loc_x
            obj.location.y = self.loc_y
            obj.rotation_euler = (self.rot_x, self.rot_y, self.rot_z)
            for key in eb.EDGE_SOCKETS:
                obj[eb.MISC_FLAG + key] = bool(
                    getattr(self, 'band_' + key.lower()))
            # Show the banded edges in the band, the rest as bare core.
            eb.refresh_banding(obj)
        else:
            self.product.set_input('Dim X', self.width)
            if self.part_type == 'SUPPORT_FRAME':
                self._size_support_frame(self.product.obj)
            else:
                self.product.set_input('Dim Z', self.height)
            if self.part_type == 'CORNER_FILLER':
                for key, value, was in (
                        (types_products.TOP_RETURN_KEY, self.top_return, False),
                        (types_products.TRIM_SCRIBE_KEY, self.trim_scribe, 0.0)):
                    # Fillers built before an option gain it when set.
                    if value != was or key in self.product.obj:
                        self.product.obj[key] = value
            if (self.part_type == 'CORNER_FILLER'
                    and int(self.applied_filler)
                    != types_products.applied_filler(self.product.obj)
                    and not self.product.obj.get('Flush With Doors', True)):
                types_products.set_applied_filler(
                    self.product.obj, int(self.applied_filler))
            # Flush With Doors switched in the dialog moves the face, not
            # the cage: the depth shown follows it.
            setback = types_products.product_front_setback(self.product.obj)
            if abs(setback - self._front_setback) > 1e-9:
                self.depth += self._front_setback - setback
                self._front_setback = setback
            self.product.set_input('Dim Y', self.depth + setback)
        # Moved up or down by the difference, so it keeps its place on a
        # wall whatever the wall's own height off the floor.
        obj = self.product.obj
        dz = self.height_off_floor - obj.matrix_world.translation.z
        if abs(dz) > 1e-6:
            obj.location.z += dz
            context.view_layer.update()
        # Product parts are solved rather than driven, so an edit only
        # reaches them when the solver is run.
        types_products.recalculate_product(self.product.obj)
        if self.part_type == 'FLOATING_SHELF':
            # Turned at a corner, the shelf has run to it.
            self.width = self.product.get_input('Dim X')
        if self.part_type == 'SUPPORT_FRAME':
            self._sync_support_frame_legs(self.product.obj)
            leg_base = bool(self.product.obj.get(
                types_products.LEG_BASE_MOLDING_KEY, False))
            if leg_base != self._leg_base_seen:
                self._leg_base_seen = leg_base
                from ....molding import ops as molding_ops
                context.view_layer.update()
                molding_ops.apply_scene_packages(context.scene)
        return True

    def _sync_support_frame_legs(self, obj):
        """Rebuild the corner legs' turnings from the dialog state. A style
        change first sizes the legs to that style's stock blank, which the
        solver writes onto the parts before the turning is fitted to them;
        every change re-fits the meshes so leg height / size edits reshape
        the turning."""
        tl = _turned_leg()
        if tl.LEG_STYLE_PROP not in obj:
            return
        style = obj.get(tl.LEG_STYLE_PROP)
        if style != self._leg_style_seen:
            self._leg_style_seen = style
            tl.size_frame_legs_from_style(obj)
            types_products.recalculate_support_frame(obj)
        tl.sync_frame_legs(obj)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        obj = self.product.obj
        if unit_number.editable(obj):
            layout.prop(self, 'unit_number')
        if obj.get('IS_FRAMELESS_MISC_PART'):
            self.draw_misc_part(layout)
            return

        # --- Dimensions ---
        box = layout.box()
        box.label(text="Dimensions")
        col = box.column(align=True)

        row = col.row(align=True)
        row.label(text="Width:")
        row.prop(self, 'width', text="")

        row = col.row(align=True)
        row.label(text="Height:")
        row.prop(self, 'height', text="")

        if self.part_type == 'SUPPORT_FRAME':
            row = col.row(align=True)
            row.label(text="Band Height:")
            row.prop(self, 'band_height', text="")

        row = col.row(align=True)
        row.label(text="Depth:")
        row.prop(self, 'depth', text="")

        row = col.row(align=True)
        if self.part_type == 'SUPPORT_FRAME':
            row.label(text="Floor to Bottom of Band:")
            row.label(text=units.unit_to_string(
                context.scene.unit_settings, self.height_off_floor))
        else:
            row.label(text="Height Off Floor:")
            row.prop(self, 'height_off_floor', text="")

        # --- Product-specific properties ---
        if self.part_type == 'FLOATING_SHELF':
            self.draw_floating_shelf(layout, obj)
        elif self.part_type == 'VALANCE':
            self.draw_valance(layout, obj)
        elif self.part_type == 'SUPPORT_FRAME':
            self.draw_support_frame(layout, obj)
        elif self.part_type == 'HALF_WALL':
            self.draw_half_wall(layout, obj)
        elif self.part_type == 'LEG':
            self.draw_leg(layout, obj)
        elif self.part_type == 'UPPER_LEG':
            self.draw_upper_leg(layout, obj)
        elif self.part_type == 'VOIDED_CORNER':
            self.draw_voided_corner(layout, obj)
        elif self.part_type == 'CORNER_FILLER':
            self.draw_corner_filler(layout, obj)
        elif self.part_type == 'L_CROWN':
            self.draw_l_crown(layout, obj)
        elif self.part_type == 'BASE_ASSEMBLY':
            self.draw_base_assembly(layout, obj)

    def draw_misc_part(self, layout):
        """Laid out as the closet library's misc part is."""
        from ...common import misc_part
        box = layout.box()
        box.label(text="Part", icon='MESH_PLANE')
        col = box.column(align=True)
        col.prop(self, 'part_name')
        col.prop(self, 'width', text="Part Length")
        col.prop(self, 'depth', text="Part Width")
        # Thickness comes from the board the part is cut from.
        row = col.row()
        row.enabled = False
        row.prop(self, 'height', text="Part Thickness")
        misc_part.draw_place(layout, self, vertical='height_off_floor')
        misc_part.draw_banding(layout, self)

    def draw_base_assembly(self, layout, obj):
        tp = types_products
        if tp.FINISH_REAR_KEY not in obj:
            return      # a base that keeps the frame it was first cut to
        box = layout.box()
        box.label(text="Finish")
        col = box.column(align=True)
        col.prop(obj, '["%s"]' % tp.FINISH_REAR_KEY, text="Finish Rear")
        by_others = bool(obj.get(tp.BASE_BY_OTHERS_KEY, False))
        # Base by Others takes the place of the loose skin.
        row = col.row(align=True)
        row.enabled = not by_others
        row.prop(obj, '["%s"]' % tp.LOOSE_SKIN_KEY, text="Loose Finished Skin")
        if tp.LINEAR_SKIN_KEY in obj:
            row = col.row(align=True)
            row.enabled = (not by_others
                           and bool(obj.get(tp.LOOSE_SKIN_KEY, False)))
            row.prop(obj, '["%s"]' % tp.LINEAR_SKIN_KEY,
                     text="Toe Skins in Linear Lengths")
        col.prop(obj, '["%s"]' % tp.BASE_BY_OTHERS_KEY, text="Base by Others")
        row = col.row(align=True)
        row.enabled = by_others
        row.label(text="Thickness:")
        row.prop(obj, '["%s"]' % tp.BASE_BY_OTHERS_THICKNESS_KEY, text="")

        if tp.SLEEPER_CLEAT_KEY not in obj:
            return
        box = layout.box()
        box.label(text="Cleats (0 = None)")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Sleeper Cleat Width:")
        row.prop(obj, '["%s"]' % tp.SLEEPER_CLEAT_KEY, text="")
        row = col.row(align=True)
        row.label(text="Floor Cleat Width:")
        row.prop(obj, '["%s"]' % tp.FLOOR_CLEAT_KEY, text="")

        if tp.TOE_SKIN_SCRIBE_KEY not in obj:
            return
        box = layout.box()
        box.label(text="Wall Ends")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Corner Wall Gap:")
        row.prop(obj, '["%s"]' % tp.CORNER_WALL_GAP_KEY, text="")
        row = col.row(align=True)
        row.label(text="Toe Skin Scribe:")
        row.prop(obj, '["%s"]' % tp.TOE_SKIN_SCRIBE_KEY, text="")

    def draw_floating_shelf(self, layout, obj):
        box = layout.box()
        box.label(text="Options")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Finish Left:")
        row.prop(obj, '["Finish Left"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Right:")
        row.prop(obj, '["Finish Right"]', text="")

        if corner_shelf.TURN_KEY in obj:   # shelves built before the option
            box = layout.box()
            box.label(text="Corner")
            col = box.column(align=True)
            keys = (corner_shelf.KEYS if corner_shelf.turn(obj)
                    else corner_shelf.KEYS[:1])
            for key in keys:
                row = col.row(align=True)
                row.label(text=key + ":")
                row.prop(obj, '["%s"]' % key, text="")

        box = layout.box()
        box.label(text="LED Routing")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="LED Route Bottom:")
        row.prop(obj, '["Include LED Route Bottom"]', text="")
        row = col.row(align=True)
        row.label(text="LED Route Top:")
        row.prop(obj, '["Include LED Route Top"]', text="")

        row = col.row(align=True)
        row.label(text="LED Width Top:")
        row.prop(obj, '["LED Width Top"]', text="")
        row = col.row(align=True)
        row.label(text="LED Width Bottom:")
        row.prop(obj, '["LED Width Bottom"]', text="")
        row = col.row(align=True)
        row.label(text="LED Inset Top:")
        row.prop(obj, '["LED Inset Top"]', text="")
        row = col.row(align=True)
        row.label(text="LED Inset Bottom:")
        row.prop(obj, '["LED Inset Bottom"]', text="")
        row = col.row(align=True)
        row.label(text="LED Route Depth:")
        row.prop(obj, '["LED Route Depth"]', text="")

    def draw_valance(self, layout, obj):
        box = layout.box()
        box.label(text="Options")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Top Scribe Amount:")
        row.prop(obj, '["Top Scribe Amount"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Left:")
        row.prop(obj, '["Finish Left"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Right:")
        row.prop(obj, '["Finish Right"]', text="")
        row = col.row(align=True)
        row.label(text="Remove Cover:")
        row.prop(obj, '["Remove Cover"]', text="")
        row = col.row(align=True)
        row.label(text="Flush Bottom:")
        row.prop(obj, '["Flush Bottom"]', text="")

    def draw_support_frame(self, layout, obj):
        box = layout.box()
        box.label(text="Options")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Support Spacing:")
        row.prop(obj, '["Support Spacing"]', text="")
        key = types_products.STEEL_TUBING_KEY
        if key in obj:
            row = col.row(align=True)
            row.label(text="Steel Tubing Pieces:")
            row.prop(obj, '["%s"]' % key, text="")

        box = layout.box()
        box.label(text="Legs")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Leg Width:")
        row.prop(obj, '["Leg Width"]', text="")
        row = col.row(align=True)
        row.label(text="Leg Depth:")
        row.prop(obj, '["Leg Depth"]', text="")
        row = col.row(align=True)
        row.label(text="Leg Height:")
        row.prop(obj, '["Leg Height"]', text="")
        if _turned_leg().LEG_STYLE_PROP in obj:   # frames built before the option
            row = col.row(align=True)
            row.label(text="Leg Style:")
            row.prop(obj, '["%s"]' % _turned_leg().LEG_STYLE_PROP, text="")
        key = types_products.LEG_REVEAL_KEY
        if key in obj:
            # Only a wrapped leg stands proud of the rails.
            row = col.row(align=True)
            row.enabled = any(
                on and leg_type == types_products.LEG_TYPE_WRAPPED
                for on, leg_type in
                types_products._support_frame_legs(obj).values())
            row.label(text="Leg Reveal:")
            row.prop(obj, '["%s"]' % key, text="")
        key = types_products.LEG_BASE_MOLDING_KEY
        if key in obj:   # frames built before the option
            row = col.row(align=True)
            row.label(text="Base Molding On Legs:")
            row.prop(obj, '["%s"]' % key, text="")

        col.separator()

        for corner in ('Front Left', 'Front Right', 'Back Left', 'Back Right'):
            row = col.row(align=True)
            row.label(text=f"{corner} Leg:")
            row.prop(obj, f'["{corner} Leg"]', text="")
            row.prop(obj, f'["{corner} Leg Type"]', text="")

    def draw_corner_filler(self, layout, obj):
        box = layout.box()
        box.label(text="Filler")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Return Depth:")
        row.prop(obj, '["Return Depth"]', text="")
        row = col.row(align=True)
        if 'Flush With Doors' in obj:   # fillers built before the option
            row.prop(obj, '["Flush With Doors"]', text="Flush With Doors")
        row.prop(obj, '["Cabinet On Right"]', text="Cabinet On Right")
        cleat = types_products.FILLER_RETURN_CLEAT_KEY
        if cleat in obj and not obj.get('Flush With Doors', True):
            col.prop(obj, '["%s"]' % cleat, text="Return Cleat")
        if not obj.get('Flush With Doors', True):
            row = col.row(align=True)
            row.label(text="Applied Filler:")
            row.prop(self, 'applied_filler', text="")
        key = types_products.BOTTOM_RETURN_KEY
        if key in obj and float(obj.get('Toe Kick Height', 0.0)) <= 0.0:
            col.prop(obj, '["%s"]' % key, text="Bottom Return")
        col.prop(self, 'top_return')
        row = col.row(align=True)
        row.label(text="Wall Trim Scribe:")
        row.prop(self, 'trim_scribe', text="")
        if float(obj.get('Toe Kick Height', 0.0)) > 0.0:
            box = layout.box()
            box.label(text="Toe Kick")
            col = box.column(align=True)
            for label, key in (("Height:", "Toe Kick Height"),
                               ("Setback:", "Toe Kick Setback")):
                row = col.row(align=True)
                row.label(text=label)
                row.prop(obj, '["%s"]' % key, text="")
            if 'Toe Kick Piece' in obj:
                col.prop(obj, '["Toe Kick Piece"]', text="Toe Kick Piece")

    def draw_l_crown(self, layout, obj):
        box = layout.box()
        box.label(text="Ceiling Closure")
        col = box.column(align=True)
        tp = types_products
        auto = bool(obj.get(tp.RETURN_CLEAT_AUTO_KEY, False))
        row = col.row(align=True)
        row.label(text="Return Cleat Depth:")
        sub = row.row(align=True)
        sub.enabled = not auto
        sub.prop(obj, '["%s"]' % tp.RETURN_CLEAT_KEY, text="")
        if tp.RETURN_CLEAT_AUTO_KEY in obj:
            col.prop(obj, '["%s"]' % tp.RETURN_CLEAT_AUTO_KEY,
                     text="Return Cleat Matches Height")
        col.prop(obj, '["Flush With Doors"]', text="Flush With Doors")
        for side, cond_key, scribe_key in (
                ("Left", tp.LEFT_END_CONDITION_KEY, tp.LEFT_TRIM_SCRIBE_KEY),
                ("Right", tp.RIGHT_END_CONDITION_KEY,
                 tp.RIGHT_TRIM_SCRIBE_KEY)):
            if cond_key not in obj:
                continue        # a closure built before end conditions
            row = col.row(align=True)
            row.label(text=side + " End:")
            row.prop(obj, '["%s"]' % cond_key, text="")
            if (scribe_key in obj and tp.end_condition(obj, cond_key)
                    == tp.END_WALL):
                row.prop(obj, '["%s"]' % scribe_key, text="Scribe")
        if tp.CEILING_TRIM_SCRIBE_KEY in obj:
            row = col.row(align=True)
            row.label(text="Ceiling Trim Scribe:")
            row.prop(obj, '["%s"]' % tp.CEILING_TRIM_SCRIBE_KEY, text="")

    def draw_voided_corner(self, layout, obj):
        box = layout.box()
        box.label(text="Corner")
        col = box.column(align=True)
        for label, key in (("Left Cabinet Depth:", "Left Depth"),
                           ("Right Cabinet Depth:", "Right Depth"),
                           ("Filler Width:", "Filler Width"),
                           ("Return Depth:", "Return Depth")):
            row = col.row(align=True)
            row.label(text=label)
            row.prop(obj, '["%s"]' % key, text="")
        if obj.get('CABINET_TYPE') != 'UPPER':
            box = layout.box()
            box.label(text="Toe Kick")
            col = box.column(align=True)
            for label, key in (("Height:", "Toe Kick Height"),
                               ("Setback:", "Toe Kick Setback")):
                row = col.row(align=True)
                row.label(text=label)
                row.prop(obj, '["%s"]' % key, text="")
            if 'Toe Kick Piece' in obj:
                col.prop(obj, '["Toe Kick Piece"]', text="Toe Kick Piece")
        box = layout.box()
        box.label(text="Close the Void")
        row = box.row(align=True)
        row.prop(obj, '["Top Panel"]', text="Top Panel")
        row.prop(obj, '["Bottom Panel"]', text="Bottom Panel")

    def draw_half_wall(self, layout, obj):
        box = layout.box()
        box.label(text="Construction")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Stud Thickness:")
        row.prop(obj, '["Stud Thickness"]', text="")
        row = col.row(align=True)
        row.label(text="Skin Thickness:")
        row.prop(obj, '["Skin Thickness"]', text="")
        row = col.row(align=True)
        row.label(text="Stud Spacing:")
        row.prop(obj, '["Stud Spacing"]', text="")
        row = col.row(align=True)
        row.label(text="End Stud From Edge:")
        row.prop(obj, '["End Stud From Edge"]', text="")

        box = layout.box()
        box.label(text="End Caps")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Left End Cap:")
        row.prop(obj, '["Left End Cap"]', text="")
        row = col.row(align=True)
        row.label(text="Right End Cap:")
        row.prop(obj, '["Right End Cap"]', text="")
        row = col.row(align=True)
        row.label(text="Finished End Setback:")
        row.prop(obj, '["Finished End Setback"]', text="")
        row = col.row(align=True)
        row.label(text="Left Finished Revel:")
        row.prop(obj, '["Left Finished Revel"]', text="")
        row = col.row(align=True)
        row.label(text="Right Finished Revel:")
        row.prop(obj, '["Right Finished Revel"]', text="")

        box = layout.box()
        box.label(text="Finish")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Finish Front:")
        row.prop(obj, '["Finish Front"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Back:")
        row.prop(obj, '["Finish Back"]', text="")
        from ...face_frame import half_wall_faces as faces
        if faces.has_conditions(obj):
            unused = faces.unused_prompts(obj)
            for key in faces.KEYS:
                if key not in obj:
                    continue
                if key in unused and key in faces.TEXTURE_KEYS:
                    continue
                row = col.row(align=True)
                row.enabled = key not in unused
                row.label(text=key + ":")
                row.prop(obj, '["%s"]' % key, text="")

    def draw_leg(self, layout, obj):
        box = layout.box()
        box.label(text="Toe Kick")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Toe Kick Height:")
        row.prop(obj, '["Toe Kick Height"]', text="")
        row = col.row(align=True)
        row.label(text="Toe Kick Setback:")
        row.prop(obj, '["Toe Kick Setback"]', text="")

        box = layout.box()
        box.label(text="Options")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Override Left Panel Depth:")
        row.prop(obj, '["Override Left Panel Depth"]', text="")
        row = col.row(align=True)
        row.label(text="Override Right Panel Depth:")
        row.prop(obj, '["Override Right Panel Depth"]', text="")
        row = col.row(align=True)
        row.label(text="Only Include Filler:")
        row.prop(obj, '["Only Include Filler"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Type:")
        row.prop(obj, '["Finish Type"]', text="")


    def draw_upper_leg(self, layout, obj):
        box = layout.box()
        box.label(text="Options")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Override Left Panel Depth:")
        row.prop(obj, '["Override Left Panel Depth"]', text="")
        row = col.row(align=True)
        row.label(text="Override Right Panel Depth:")
        row.prop(obj, '["Override Right Panel Depth"]', text="")
        row = col.row(align=True)
        row.label(text="Only Include Filler:")
        row.prop(obj, '["Only Include Filler"]', text="")
        row = col.row(align=True)
        row.label(text="Finish Type:")
        row.prop(obj, '["Finish Type"]', text="")


class hb_frameless_OT_delete_product(bpy.types.Operator):
    bl_idname = "hb_frameless.delete_product"
    bl_label = "Delete Product"
    bl_description = "Delete this product"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        if context.object:
            return get_product_bp(context.object) is not None
        return False

    def execute(self, context):
        product_bp = get_product_bp(context.object)
        if product_bp:
            objs_to_delete = [product_bp] + list(product_bp.children_recursive)
            for obj in objs_to_delete:
                bpy.data.objects.remove(obj, do_unlink=True)
            from .. import exposure
            exposure.request(context.scene)
        return {'FINISHED'}




class hb_frameless_OT_convert_to_door_panel(bpy.types.Operator):
    bl_idname = "hb_frameless.convert_to_door_panel"
    bl_label = "Convert to Door Panel"
    bl_description = "Add a 5-piece door style modifier to this misc part"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        if context.object:
            bp = get_product_bp(context.object)
            if bp and bp.get('IS_FRAMELESS_MISC_PART'):
                return True
        return False

    def execute(self, context):
        bp = get_product_bp(context.object)
        part = hb_types.GeoNodeCutpart(bp)

        # Check if door style modifier already exists
        existing_mod = None
        for mod in bp.modifiers:
            if mod.type == 'NODES' and 'Door Style' in mod.name:
                existing_mod = mod
                break

        if existing_mod:
            door_style_mod = hb_types.CabinetPartModifier()
            door_style_mod.obj = bp
            door_style_mod.mod = existing_mod
        else:
            door_style_mod = part.add_part_modifier('CPM_5PIECEDOOR', 'Door Style')

        # Get door style for dimensions and cabinet style for materials
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        # Door style (stile/rail dimensions)
        door_style = None
        if props.door_styles and props.active_door_style_index < len(props.door_styles):
            door_style = props.door_styles[props.active_door_style_index]

        # Cabinet style (materials)
        style_index = bp.get('CABINET_STYLE_INDEX', 0)
        cab_style = None
        if props.cabinet_styles and style_index < len(props.cabinet_styles):
            cab_style = props.cabinet_styles[style_index]

        if door_style:
            door_style_mod.set_input("Left Stile Width", door_style.stile_width)
            door_style_mod.set_input("Right Stile Width", door_style.stile_width)
            door_style_mod.set_input("Top Rail Width", door_style.rail_width)
            door_style_mod.set_input("Bottom Rail Width", door_style.rail_width)
            door_style_mod.set_input("Panel Thickness", door_style.panel_thickness)
            door_style_mod.set_input("Panel Inset", door_style.panel_inset)

            # Mid rail for tall doors
            part_height = part.get_input('Length') or 0
            auto_mid_rail_height = units.inch(45.5)
            if part_height > auto_mid_rail_height or door_style.add_mid_rail:
                try:
                    door_style_mod.set_input("Add Mid Rail", True)
                    door_style_mod.set_input("Mid Rail Width", door_style.mid_rail_width)
                    if part_height > auto_mid_rail_height:
                        door_style_mod.set_input("Center Mid Rail", True)
                    else:
                        door_style_mod.set_input("Center Mid Rail", door_style.center_mid_rail)
                        if not door_style.center_mid_rail:
                            door_style_mod.set_input("Mid Rail Location", door_style.mid_rail_location)
                except:
                    pass
            else:
                try:
                    door_style_mod.set_input("Add Mid Rail", False)
                except:
                    pass

            # Materials from cabinet style
            if cab_style:
                material, material_rotated = cab_style.get_finish_material()
                if material:
                    try:
                        door_style_mod.set_input("Stile Material", material)
                        door_style_mod.set_input("Rail Material", material_rotated)
                        if door_style.panel_material == 'GLASS':
                            from ..props_hb_frameless import get_or_create_glass_material
                            glass_mat = get_or_create_glass_material()
                            door_style_mod.set_input("Panel Material", glass_mat)
                        else:
                            door_style_mod.set_input("Panel Material", material)
                    except:
                        pass
        else:
            # No door style - use sensible defaults
            door_style_mod.set_input("Left Stile Width", units.inch(2.5))
            door_style_mod.set_input("Right Stile Width", units.inch(2.5))
            door_style_mod.set_input("Top Rail Width", units.inch(2.5))
            door_style_mod.set_input("Bottom Rail Width", units.inch(2.5))
            door_style_mod.set_input("Panel Thickness", units.inch(0.75))
            door_style_mod.set_input("Panel Inset", units.inch(0.25))

        door_style_mod.mod.show_viewport = True

        self.report({'INFO'}, "Converted to door panel")
        return {'FINISHED'}

def get_selected_floating_shelves(context):
    """Return the unique floating-shelf product cages among the selection.

    Walks up from each selected object so child parts resolve to their
    product cage, and de-duplicates so two parts of the same shelf count once.
    """
    shelves = []
    for obj in context.selected_objects:
        bp = get_product_bp(obj)
        if bp and bp.get('PART_TYPE') == 'FLOATING_SHELF' and bp not in shelves:
            shelves.append(bp)
    return shelves


class hb_frameless_OT_turn_shelf_corner(bpy.types.Operator):
    """Carry the selected floating shelves round a corner onto the next
    wall, or make them straight again"""
    bl_idname = "hb_frameless.turn_shelf_corner"
    bl_label = "Turn Corner"
    bl_description = ("Run the shelf to the corner and round it onto the "
                      "next wall, as one shelf")
    bl_options = {'REGISTER', 'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side", items=[('NONE', "Straight", ""), ('LEFT', "Left", ""),
                            ('RIGHT', "Right", "")],
        default='RIGHT') # type: ignore

    @classmethod
    def poll(cls, context):
        return corner_shelf.is_shelf(get_product_bp(context.object))

    def execute(self, context):
        shelves = get_selected_floating_shelves(context)
        root = get_product_bp(context.object)
        if root not in shelves:
            shelves.append(root)
        side = ('NONE', 'LEFT', 'RIGHT').index(self.side)
        turned = 0
        for shelf in shelves:
            corner_shelf.add_prompts(shelf)
            shelf[corner_shelf.TURN_KEY] = side
            types_products.recalculate_product(shelf)
            turned += corner_shelf.turn(shelf) == side
        if turned < len(shelves):
            self.report({'WARNING'},
                        "The walls do not meet at a square corner there")
        return {'FINISHED'}


class FloatingShelfRow(bpy.types.PropertyGroup):
    """One row in the multi-shelf adjust dialog: a shelf's elevation + thickness."""
    obj_name: bpy.props.StringProperty()  # type: ignore
    elevation: bpy.props.FloatProperty(name="Elevation", unit='LENGTH', precision=5)  # type: ignore
    thickness: bpy.props.FloatProperty(name="Thickness", unit='LENGTH', precision=5)  # type: ignore


class hb_frameless_OT_adjust_floating_shelves(bpy.types.Operator):
    bl_idname = "hb_frameless.adjust_floating_shelves"
    bl_label = "Adjust Floating Shelves"
    bl_description = "Set the floor height, spacing, and size of the selected floating shelves"
    bl_options = {'UNDO'}

    bottom_height: bpy.props.FloatProperty(name="Bottom Height", unit='LENGTH', precision=5)  # type: ignore
    spacing: bpy.props.FloatProperty(name="Spacing", unit='LENGTH', precision=5)  # type: ignore
    shelves: bpy.props.CollectionProperty(type=FloatingShelfRow)  # type: ignore

    # Previous summary values, used to detect which field the user edited.
    _prev_bottom = 0.0
    _prev_spacing = 0.0

    @classmethod
    def poll(cls, context):
        return len(get_selected_floating_shelves(context)) > 1

    @staticmethod
    def _parent_z(obj):
        return obj.parent.matrix_world.translation.z if obj.parent else 0.0

    def invoke(self, context, event):
        shelves = get_selected_floating_shelves(context)
        # Sort bottom-to-top by world height so row order matches the model.
        shelves.sort(key=lambda o: o.matrix_world.translation.z)

        self.shelves.clear()
        for bp in shelves:
            cage = hb_types.GeoNodeCage(bp)
            row = self.shelves.add()
            row.obj_name = bp.name
            row.elevation = bp.matrix_world.translation.z
            row.thickness = cage.get_input('Dim Z')

        self.bottom_height = self.shelves[0].elevation
        if len(self.shelves) > 1:
            first = self.shelves[0]
            self.spacing = self.shelves[1].elevation - (first.elevation + first.thickness)
        self._prev_bottom = self.bottom_height
        self._prev_spacing = self.spacing

        return context.window_manager.invoke_props_dialog(self, width=380)

    def check(self, context):
        eps = 1e-6
        bottom_changed = abs(self.bottom_height - self._prev_bottom) > eps
        spacing_changed = abs(self.spacing - self._prev_spacing) > eps

        if bottom_changed or spacing_changed:
            # Redistribute every shelf from the bottom using a uniform clear
            # gap (top face of one shelf to the bottom face of the next).
            z = self.bottom_height
            for row in self.shelves:
                row.elevation = z
                z += row.thickness + self.spacing
        else:
            # A per-shelf elevation/thickness was edited - keep those values
            # and refresh the summary fields from the lowest shelf.
            if len(self.shelves) > 0:
                self.bottom_height = self.shelves[0].elevation
            if len(self.shelves) > 1:
                first = self.shelves[0]
                self.spacing = self.shelves[1].elevation - (first.elevation + first.thickness)

        self.apply_to_scene(context)
        self._prev_bottom = self.bottom_height
        self._prev_spacing = self.spacing
        return True

    def apply_to_scene(self, context):
        for row in self.shelves:
            obj = bpy.data.objects.get(row.obj_name)
            if obj is None:
                continue
            cage = hb_types.GeoNodeCage(obj)
            cage.set_input('Dim Z', row.thickness)
            # location.z is relative to the parent (wall sits on the floor at
            # z=0), so convert the desired world elevation back to local.
            obj.location.z = row.elevation - self._parent_z(obj)
            types_products.recalculate_product(obj)

    def execute(self, context):
        self.apply_to_scene(context)
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout

        box = layout.box()
        box.label(text="Distribution")
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Bottom Height:")
        row.prop(self, 'bottom_height', text="")
        row = col.row(align=True)
        row.label(text="Spacing (clear gap):")
        row.prop(self, 'spacing', text="")

        box = layout.box()
        box.label(text="Shelves (bottom to top)")
        col = box.column(align=True)
        for i, row in enumerate(self.shelves):
            r = col.row(align=True)
            r.label(text=f"{i + 1}:")
            r.prop(row, 'elevation', text="Elev")
            r.prop(row, 'thickness', text="Thick")


classes = (
    hb_frameless_OT_turn_shelf_corner,
    FloatingShelfRow,
    hb_frameless_OT_product_prompts,
    hb_frameless_OT_delete_product,
    hb_frameless_OT_convert_to_door_panel,
    hb_frameless_OT_adjust_floating_shelves,
)

register, unregister = bpy.utils.register_classes_factory(classes)
