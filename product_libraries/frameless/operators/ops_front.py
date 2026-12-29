import bpy
from .. import types_frameless
from .. import solver_frameless
from .. import props_hb_frameless
from .. import edge_pulls
from ...common import front_hardware
from .... import hb_types, hb_utils, hb_project, units


_door_style_items = []


def _door_style_enum(self, context):
    """The room's door styles, by index."""
    _door_style_items.clear()
    styles = hb_project.get_main_scene().hb_frameless.door_styles
    for i, style in enumerate(styles):
        _door_style_items.append((str(i), style.name, ""))
    if not _door_style_items:
        _door_style_items.append(('0', "(none)", ""))
    return _door_style_items


def _front_insert(front):
    """The insert cage a front belongs to (a bi-fold's upper panel too;
    a drawer look front hangs on its door, which hangs on the insert)."""
    if front is not None and front.get('IS_DRAWER_LOOK_FRONT'):
        front = front.parent
    return front.parent if front is not None else None


class hb_frameless_OT_door_front_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.door_front_prompts"
    bl_label = "Front Prompts"
    bl_description = "Edit door/drawer front properties"
    bl_options = {'UNDO'}

    door_style: bpy.props.EnumProperty(
        name="Door Style", items=_door_style_enum,
        description="The door style this front wears") # type: ignore
    door_swing: bpy.props.EnumProperty(
        name="Hinge",
        items=[('0', "Left", "One door hinged on the left"),
               ('1', "Right", "One door hinged on the right"),
               ('2', "Double", "A pair of doors")],
        default='2') # type: ignore
    handle_type: bpy.props.EnumProperty(
        name="Handle",
        items=[('DEFAULT', "Room Default", "Follow the room's door or drawer handle")]
              + edge_pulls.HANDLE_TYPES,
        default='DEFAULT') # type: ignore
    restrictor_clips: bpy.props.BoolProperty(
        name="Restrictor Clips",
        description="Clips on the hinges that stop the door short of full swing",
        default=False) # type: ignore
    touch_latch: bpy.props.BoolProperty(
        name="Touch Latch",
        description="The front opens with a push latch; it has no handle",
        default=False) # type: ignore

    front = None
    door_style_mod = None

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj and 'IS_CABINET_FRONT' in obj

    def get_door_style_modifier(self, obj):
        for mod in obj.modifiers:
            if mod.type == 'NODES' and 'Door Style' in mod.name:
                if mod.node_group and 'CPM_5PIECEDOOR' in mod.node_group.name:
                    return mod
        return None

    def draw_modifier_input(self, layout, mod, input_name, text):
        if input_name in mod.node_group.interface.items_tree:
            node_input = mod.node_group.interface.items_tree[input_name]
            ui_ref = hb_utils.gn_input_ui_ref(mod, node_input.identifier)
            if ui_ref is not None:
                layout.prop(ui_ref[0], ui_ref[1], text=text)

    def invoke(self, context, event):
        self.front = context.object
        self.door_style_mod = self.get_door_style_modifier(self.front)
        try:
            self.door_style = str(int(self.front.get('DOOR_STYLE_INDEX', 0)))
        except TypeError:
            pass
        insert = _front_insert(self.front)
        if insert is not None and 'Door Swing' in insert:
            self.door_swing = str(int(insert['Door Swing']))
        self.handle_type = self.front.get(edge_pulls.HANDLE_KEY, '') or 'DEFAULT'
        hw = edge_pulls.front_door_hw(self.front)
        self.restrictor_clips = hw['RC']
        self.touch_latch = hw['TL']
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def apply_choices(self):
        """Write the style, hinge and handle picks where they live: the
        style and handle on the front, the hinge on its doors insert."""
        front = self.front
        styles = hb_project.get_main_scene().hb_frameless.door_styles
        index = int(self.door_style)
        if 0 <= index < len(styles) and index != int(front.get('DOOR_STYLE_INDEX', -1)):
            front['DOOR_STYLE_INDEX'] = index
            styles[index].assign_style_to_front(front)
            self.door_style_mod = self.get_door_style_modifier(front)
        insert = _front_insert(front)
        if insert is not None and 'Door Swing' in insert:
            insert['Door Swing'] = int(self.door_swing)
        if self.handle_type == 'DEFAULT':
            front.pop(edge_pulls.HANDLE_KEY, None)
        else:
            front[edge_pulls.HANDLE_KEY] = self.handle_type
        hw = edge_pulls.front_door_hw(front)
        if insert is not None and 'Door Swing' in insert \
                and hw['RC'] != self.restrictor_clips:
            edge_pulls.set_front_door_hw(front, 'RC', self.restrictor_clips)
        if hw['TL'] != self.touch_latch:
            edge_pulls.set_front_door_hw(front, 'TL', self.touch_latch)

    def tag_front(self):
        """5.2 modifier-input writes don't tag; rebuild the front. The
        pull is placed by the solver, so re-solve for the pull prompts."""
        if self.front:
            solver_frameless.recalculate_cabinet(self.front)
            self.front.update_tag()

    def check(self, context):
        self.apply_choices()
        self.tag_front()
        return True

    def execute(self, context):
        self.apply_choices()
        self.tag_front()
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        front = self.front
        if not front:
            return

        box = layout.box()
        col = box.column(align=True)
        row = col.row(align=True)
        row.label(text="Door Style:")
        row.prop(self, 'door_style', text="")
        insert = _front_insert(front)
        if insert is not None and 'Door Swing' in insert:
            row = col.row(align=True)
            row.label(text="Hinge:")
            row.prop(self, 'door_swing', text="")
        if not self.touch_latch:
            row = col.row(align=True)
            row.label(text="Handle:")
            row.prop(self, 'handle_type', text="")
        if insert is not None and 'Door Swing' in insert:
            col.prop(self, 'restrictor_clips')
        col.prop(self, 'touch_latch')

        # Pull Location (doors and pullout fronts); a touch latch front has none
        if 'Pull Location' in front and not self.touch_latch:
            box = layout.box()
            box.label(text="Pull Location")
            col = box.column(align=True)
            col.prop(front, '["Pull Location"]', text="Location")
            pull_loc = front.get('Pull Location', 0)
            if pull_loc == 0 and 'Base Pull Vertical Location' in front:
                col.prop(front, '["Base Pull Vertical Location"]', text="Vertical Location")
            elif pull_loc == 1 and 'Tall Pull Vertical Location' in front:
                col.prop(front, '["Tall Pull Vertical Location"]', text="Vertical Location")
            elif pull_loc == 2 and 'Upper Pull Vertical Location' in front:
                col.prop(front, '["Upper Pull Vertical Location"]', text="Vertical Location")
            if 'Handle Horizontal Location' in front:
                col.prop(front, '["Handle Horizontal Location"]', text="Horizontal Location")

        # 5-Piece Door Frame Properties
        mod = self.door_style_mod
        if mod and mod.node_group:
            box = layout.box()
            box.label(text="Frame Sizes")
            col = box.column(align=True)
            self.draw_modifier_input(col, mod, "Left Stile Width", "Left Stile")
            self.draw_modifier_input(col, mod, "Right Stile Width", "Right Stile")
            self.draw_modifier_input(col, mod, "Top Rail Width", "Top Rail")
            self.draw_modifier_input(col, mod, "Bottom Rail Width", "Bottom Rail")

            box = layout.box()
            box.label(text="Mid Rail")
            col = box.column(align=True)
            self.draw_modifier_input(col, mod, "Add Mid Rail", "Add Mid Rail")
            self.draw_modifier_input(col, mod, "Mid Rail Width", "Width")
            self.draw_modifier_input(col, mod, "Center Mid Rail", "Center Mid Rail")
            self.draw_modifier_input(col, mod, "Mid Rail Location", "Location")


class hb_frameless_OT_delete_front(bpy.types.Operator):
    bl_idname = "hb_frameless.delete_front"
    bl_label = "Delete Front"
    bl_description = "Delete this door or drawer front"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj and 'IS_CABINET_FRONT' in obj

    def execute(self, context):
        front = context.object
        root = solver_frameless.cabinet_root(front)
        hb_utils.delete_obj_and_children(front)
        # What sits behind the opening can depend on its front (a sink
        # base builds no shelf under the bowl), so the cabinet re-solves.
        if root is not None:
            solver_frameless.recalculate_cabinet(root)
        return {'FINISHED'}


class hb_frameless_OT_set_front_handle_type(bpy.types.Operator):
    """Set how the selected fronts are opened, or hand them back to the
    room's door / drawer default"""
    bl_idname = "hb_frameless.set_front_handle_type"
    bl_label = "Handle"
    bl_description = "Set how these fronts are opened"
    bl_options = {'UNDO'}

    handle_type: bpy.props.EnumProperty(
        name="Handle",
        items=[('DEFAULT', "Room Default", "Follow the room's door or drawer handle")]
              + edge_pulls.HANDLE_TYPES,
        default='DEFAULT') # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj is not None and obj.get('IS_CABINET_FRONT')

    def execute(self, context):
        fronts = {o for o in context.selected_objects if o.get('IS_CABINET_FRONT')}
        if context.object is not None and context.object.get('IS_CABINET_FRONT'):
            fronts.add(context.object)
        for front in fronts:
            if self.handle_type == 'DEFAULT':
                front.pop(edge_pulls.HANDLE_KEY, None)
            else:
                front[edge_pulls.HANDLE_KEY] = self.handle_type
        solver_frameless.solve_roots(list(fronts))
        return {'FINISHED'}


class hb_frameless_OT_set_front_pull(bpy.types.Operator):
    """Give the selected fronts a pull of their own, or hand them back
    to the room's door / drawer pull"""
    bl_idname = "hb_frameless.set_front_pull"
    bl_label = "Pull for Selected Fronts"
    bl_description = "Set the pull on the selected fronts only"
    bl_options = {'UNDO'}

    def _items(self, context):
        return props_hb_frameless._closet_pulls().front_pull_enum_items(
            self, context)

    pull: bpy.props.EnumProperty(name="Pull", items=_items) # type: ignore

    @staticmethod
    def _fronts(context):
        objs = list(context.selected_objects)
        if context.object is not None:
            objs.append(context.object)
        fronts = set()
        for obj in objs:
            if obj.get('IS_CABINET_PULL') and obj.parent is not None:
                obj = obj.parent
            if obj.get('IS_CABINET_FRONT'):
                fronts.add(obj)
        return fronts

    @classmethod
    def poll(cls, context):
        return bool(cls._fronts(context))

    def invoke(self, context, event):
        own = context.object.get(edge_pulls.PULL_KEY) if context.object else None
        try:
            self.pull = own or 'FOLLOW'
        except TypeError:
            self.pull = 'FOLLOW'
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        n = len(self._fronts(context))
        self.layout.label(text="%d front%s selected" % (n, "" if n == 1 else "s"))
        self.layout.prop(self, 'pull')

    def execute(self, context):
        fronts = self._fronts(context)
        for front in fronts:
            if self.pull == 'FOLLOW':
                front.pop(edge_pulls.PULL_KEY, None)
                kind = 'drawer' if edge_pulls._is_drawer(front) else 'door'
                pull_obj = props_hb_frameless.resolve_pull_object(kind)
            else:
                front[edge_pulls.PULL_KEY] = self.pull
                pull_obj = props_hb_frameless.resolve_pull_file(self.pull)
            for child in front.children:
                if not child.get('IS_CABINET_PULL'):
                    continue
                hb_types.GeoNodeHardware(child).set_input("Object", pull_obj)
                if pull_obj is not None:
                    front['Pull Length'] = pull_obj.dimensions.x
                child.update_tag()
            front.update_tag()
        solver_frameless.solve_roots(list(fronts))
        hb_utils.run_calc_fix(context)
        return {'FINISHED'}


class hb_frameless_OT_set_front_hardware_type(bpy.types.Operator):
    """Say what the hardware on the selected fronts is - pull, knob or
    decorative - and, for decorative hardware, the manufacturer, SKU,
    description and drilling centers. The geometry does not change."""
    bl_idname = "hb_frameless.set_front_hardware_type"
    bl_label = "Hardware Type"
    bl_description = ("Set the hardware type (pull / knob / decorative) "
                      "and decorative hardware details on the selected "
                      "fronts")
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        name="Type", items=front_hardware.KIND_ITEMS,
        default='AUTO') # type: ignore
    manufacturer: bpy.props.StringProperty(name="Manufacturer") # type: ignore
    sku: bpy.props.StringProperty(name="SKU") # type: ignore
    description: bpy.props.StringProperty(name="Description") # type: ignore
    drilling: bpy.props.StringProperty(name="Drilling Centers") # type: ignore

    @staticmethod
    def _fronts(context):
        return {f for f in hb_frameless_OT_set_front_pull._fronts(context)
                if front_hardware.takes_hardware(f)}

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj is not None and obj.get('IS_CABINET_PULL'):
            obj = obj.parent
        return front_hardware.takes_hardware(obj)

    def invoke(self, context, event):
        obj = context.object
        if obj.get('IS_CABINET_PULL') and obj.parent is not None:
            obj = obj.parent
        self.kind = front_hardware.kind(obj)
        (self.manufacturer, self.sku, self.description,
         self.drilling) = front_hardware.spec(obj) or ("", "", "", "")
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, 'kind', text="Type")
        if self.kind == 'DECORATIVE':
            col.separator()
            col.prop(self, 'manufacturer')
            col.prop(self, 'sku')
            col.prop(self, 'description')
            col.prop(self, 'drilling')

    def execute(self, context):
        for front in self._fronts(context):
            front_hardware.set_hardware(
                front, self.kind, (self.manufacturer, self.sku,
                                   self.description, self.drilling))
        return {'FINISHED'}


class hb_frameless_OT_toggle_front_lock(bpy.types.Operator):
    """Add or take off a lock on the selected fronts"""
    bl_idname = "hb_frameless.toggle_front_lock"
    bl_label = "Lock"
    bl_description = "Add or remove a lock on these fronts"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj is not None and obj.get('IS_CABINET_FRONT')

    def execute(self, context):
        fronts = {o for o in context.selected_objects if o.get('IS_CABINET_FRONT')}
        fronts.add(context.object)
        on = not bool(context.object.get(edge_pulls.LOCK_KEY))
        for front in fronts:
            front[edge_pulls.LOCK_KEY] = on
        solver_frameless.solve_roots(list(fronts))
        return {'FINISHED'}


class hb_frameless_OT_set_drawer_box_size(bpy.types.Operator):
    """Pick the box height or depth for these drawers"""
    bl_idname = "hb_frameless.set_drawer_box_size"
    bl_label = "Drawer Box Size"
    bl_description = ("Build these drawers' boxes at this standard height "
                      "or depth instead of the size picked for the opening")
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(items=(('HEIGHT', "Height", ""),
                                        ('DEPTH', "Depth", "")))  # type: ignore
    value: bpy.props.FloatProperty(default=0.0)  # type: ignore
    opening_names: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        key = (solver_frameless.BOX_HEIGHT_KEY if self.kind == 'HEIGHT'
               else solver_frameless.BOX_DEPTH_KEY)
        fronts = drawer_box_fronts(self.opening_names.split("\n"))
        for front in fronts:
            if self.value > 0.0:
                front[key] = self.value
            elif key in front:
                del front[key]
        if not fronts:
            return {'CANCELLED'}
        solver_frameless.solve_roots(fronts)
        return {'FINISHED'}


def drawer_box_fronts(opening_names):
    """The drawer fronts with a box under the named openings."""
    out = []
    for name in opening_names:
        opening = bpy.data.objects.get(name)
        if opening is None:
            continue
        for obj in [opening] + list(opening.children_recursive):
            if (obj.get('IS_DRAWER_FRONT') and obj not in out
                    and any(c.get('IS_DRAWER_BOX') for c in obj.children)):
                out.append(obj)
    return out


classes = (
    hb_frameless_OT_door_front_prompts,
    hb_frameless_OT_delete_front,
    hb_frameless_OT_set_front_handle_type,
    hb_frameless_OT_set_front_pull,
    hb_frameless_OT_set_front_hardware_type,
    hb_frameless_OT_toggle_front_lock,
    hb_frameless_OT_set_drawer_box_size,
)

register, unregister = bpy.utils.register_classes_factory(classes)
