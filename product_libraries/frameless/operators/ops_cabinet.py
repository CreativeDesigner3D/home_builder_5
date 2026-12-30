import bpy
import math
from .. import types_frameless
from .. import solver_frameless
from .. import props_hb_frameless
from .. import selected_card
from . import ops_placement
from ...common import unit_number
import os
from types import SimpleNamespace
from mathutils import Vector
from .... import hb_utils, hb_types, hb_project, units

# The angled front / angled back options are hidden from the prompts
# dialog until they can be manufactured. A cabinet that already has one
# turned on still shows it, so it can be edited or switched off.
SHOW_ANGLED_OPTIONS = False

class hb_frameless_OT_cabinet_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.cabinet_prompts"
    bl_label = "Cabinet Prompts"
    bl_description = "Edit cabinet properties"
    bl_options = {'UNDO'}

    unit_number: bpy.props.StringProperty(
        name="Number",
        description="The number this is known by on the drawings. Clear it "
                    "to have one given")  # type: ignore
    cabinet_width: bpy.props.FloatProperty(name="Width", unit='LENGTH', precision=5) # type: ignore
    cabinet_height: bpy.props.FloatProperty(name="Height", unit='LENGTH', precision=5) # type: ignore
    cabinet_depth: bpy.props.FloatProperty(name="Depth", unit='LENGTH', precision=5) # type: ignore
    height_off_floor: bpy.props.FloatProperty(
        name="Height Off Floor",
        description="How high the bottom of the cabinet is hung",
        unit='LENGTH', precision=5)  # type: ignore
    top_off_floor: bpy.props.FloatProperty(
        name="Top Off Floor",
        description="How high the top of the cabinet is hung; the "
                    "cabinet moves up or down to it",
        unit='LENGTH', precision=5)  # type: ignore
    appliance_opening_width: bpy.props.FloatProperty(
        name="Appliance Opening Width",
        description="Clear width between the sides for the appliance; "
                    "the cabinet width follows",
        unit='LENGTH', precision=5, min=0.0)  # type: ignore
    appliance_opening_height: bpy.props.FloatProperty(
        name="Appliance Opening Height",
        description="Clear height for the appliance; the opening over "
                    "it takes what is left",
        unit='LENGTH', precision=5, min=0.0)  # type: ignore
    blind_opening_width: bpy.props.FloatProperty(
        name="Door Opening Width",
        description="Width of the door opening beside the blind panel; "
                    "the panel takes up the difference",
        unit='LENGTH', precision=5, min=0.0)  # type: ignore
    blind_front: bpy.props.EnumProperty(
        name="Blind",
        description="The inset panel alone, or with an applied filler "
                    "beside the doors, flush with them",
        items=[(str(i), label, "") for i, label
               in enumerate(solver_frameless.BLIND_FRONTS)])  # type: ignore
    corner_interior: bpy.props.EnumProperty(
        name="Interior",
        description="What stands inside the corner",
        items=[(key, label, "") for key, label
               in selected_card._CORNER_INTERIOR_ITEMS])  # type: ignore
    corner_shelf_qty: bpy.props.IntProperty(
        name="Adjustable Shelves",
        description="How many adjustable shelves fill the corner",
        min=0, max=20)  # type: ignore
    toe_kick_height: bpy.props.FloatProperty(name="Toe Kick Height", unit='LENGTH', precision=5) # type: ignore
    toe_kick_setback: bpy.props.FloatProperty(name="Toe Kick Setback", unit='LENGTH', precision=5) # type: ignore
    toe_kick_type: bpy.props.EnumProperty(
        name="Toe Kick Type",
        description="How the cabinet meets the floor",
        items=[('0', "Notch Ends to Floor", "Sides notched to the floor with a toe kick board"),
               ('1', "Ladder Style", "Plain sides standing on a ladder base"),
               ('2', "Floating", "No toe kick"),
               ('3', "Leg Levelers", "Plain sides on leg levelers")],
        default='0') # type: ignore
    kick_panel: bpy.props.BoolProperty(
        name="Kick Panel",
        description="A finished panel on the toe kick's face",
        default=False) # type: ignore
    kick_panel_thickness: bpy.props.FloatProperty(
        name="Panel Thickness", unit='LENGTH', precision=4, min=0.0,
        default=0.009525) # type: ignore
    kick_end_inset: bpy.props.FloatProperty(
        name="Hold In From Ends", unit='LENGTH', precision=4, min=0.0,
        description="Hold the toe kick in from each end of the cabinet; "
                    "finished returns run back to the wall and the sides "
                    "stop at the kick") # type: ignore
    flush_toe_kick: bpy.props.BoolProperty(name="Flush Toe Kick", description="Bring the toe kick forward flush with the doors, across the full width; the sides run to the floor", default=False) # type: ignore
    remove_bottom: bpy.props.BoolProperty(name="Remove Bottom", default=False) # type: ignore
    angled_front: bpy.props.BoolProperty(
        name="Angled Front",
        description="Run the front from a left depth to a right depth; "
                    "the angle follows from the two",
        default=False) # type: ignore
    front_left_depth: bpy.props.FloatProperty(
        name="Left Depth", unit='LENGTH', precision=4, min=0.0) # type: ignore
    front_right_depth: bpy.props.FloatProperty(
        name="Right Depth", unit='LENGTH', precision=4, min=0.0) # type: ignore
    angled_back: bpy.props.EnumProperty(
        name="Angled Back",
        description="Cut one back corner off across an angled wall",
        items=[('0', "None", ""), ('1', "Left", ""), ('2', "Right", "")],
        default='0') # type: ignore
    angled_back_width: bpy.props.FloatProperty(
        name="Along Back", unit='LENGTH', precision=4, min=0.0,
        default=0.3048,
        description="How far along the back the angle starts from the side") # type: ignore
    angled_back_depth: bpy.props.FloatProperty(
        name="Down Side", unit='LENGTH', precision=4, min=0.0,
        default=0.3048,
        description="How far down the side the angle ends from the back") # type: ignore
    finished_interior: bpy.props.BoolProperty(name="Finished Interior", default=False) # type: ignore
    shelf_pin_notches: bpy.props.BoolProperty(
        name="Shelf Pin Notches", default=True,
        description="Notch the underside of the adjustable shelves over their pins where a shelf could slide off them: no door in front of it, or a shelf held back from the front") # type: ignore
    finished_bottom: bpy.props.EnumProperty(
        name="Finished Bottom",
        description="A panel of finished stock applied under the upper",
        items=[('0', "None", ""), ('1', "1/4\" Panel", ""), ('2', "3/4\" Panel", "")],
        default='0') # type: ignore
    fb_doors_cover: bpy.props.BoolProperty(
        name="Doors Cover Panel", default=True,
        description="The bottom doors and drawer fronts come down over the front edge of the panel") # type: ignore
    light_valance: bpy.props.BoolProperty(
        name="Light Valance", default=False,
        description="A 3/4 in strip of finished stock under the front of the upper; the box is 3/4 in shorter") # type: ignore
    lv_depth: bpy.props.FloatProperty(
        name="Depth", unit='LENGTH', precision=4, min=0.00635, default=0.0635,
        description="How far back the light valance runs from the front") # type: ignore
    lv_doors_cover: bpy.props.BoolProperty(
        name="Doors Cover Valance", default=True,
        description="The bottom doors and drawer fronts come down over the front edge of the light valance") # type: ignore
    fb_led_route: bpy.props.BoolProperty(
        name="LED Route", default=False,
        description="Route a groove for an LED strip in the panel's underside") # type: ignore
    fb_led_width: bpy.props.FloatProperty(
        name="Width", unit='LENGTH', precision=4, min=0.0, default=0.022225) # type: ignore
    fb_led_depth: bpy.props.FloatProperty(
        name="Depth", unit='LENGTH', precision=4, min=0.0, default=0.009525) # type: ignore
    fb_led_inset: bpy.props.FloatProperty(
        name="From Front", unit='LENGTH', precision=4, min=0.0, default=0.0381) # type: ignore

    cabinet = None

    def _can_angle_back(self):
        return not self.cabinet.obj.get('IS_CORNER_CABINET')

    def _is_upper(self):
        obj = self.cabinet.obj
        return (not obj.get('IS_CORNER_CABINET')
                and solver_frameless.carcass_kind(obj) == 'UPPER')

    def _takes_valance(self):
        return solver_frameless.carcass_kind(self.cabinet.obj) in (
            'UPPER', 'CORNER_UPPER')

    def _appliance_opening_size(self):
        return types_frameless.appliance_opening_size(self.cabinet.obj)

    def _is_hung(self):
        """Uppers are hung at a height of their own; everything else
        stands on the floor or its toe kick."""
        return self.cabinet.obj.get('CABINET_TYPE') == 'UPPER'

    def _can_angle_front(self):
        obj = self.cabinet.obj
        return (not obj.get('IS_CORNER_CABINET')
                and solver_frameless.carcass_kind(obj) in solver_frameless.STRAIGHT_KINDS)

    def _show_angle_front(self):
        return self._can_angle_front() and (SHOW_ANGLED_OPTIONS or self.angled_front)

    def _show_angle_back(self):
        return self._can_angle_back() and (SHOW_ANGLED_OPTIONS
                                           or self.angled_back != '0')

    def _has(self, test):
        """One of the inspector's own tests, so the dialog and the
        inspector show a field in the same cases."""
        return test(SimpleNamespace(id_data=self.cabinet.obj))

    @staticmethod
    def _prompt_row(col, obj, label, key):
        row = col.row(align=True)
        row.label(text=label)
        row.prop(obj, '["%s"]' % key, text="")

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            return cabinet_bp is not None
        return False

    def invoke(self, context, event):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        self.cabinet = hb_types.GeoNodeCage(cabinet_bp)
        # Cannot edit dimensions on a cabinet whose geo node modifier has
        # been applied - it's now a static mesh.
        if not self.cabinet.has_modifier():
            self.report({'WARNING'}, "Cabinet has been flattened (modifier applied) and can no longer be edited parametrically.")
            return {'CANCELLED'}
        self.unit_number = unit_number.read(cabinet_bp)
        self.cabinet_width = self.cabinet.get_input('Dim X')
        self.cabinet_height = self.cabinet.get_input('Dim Z')
        self.cabinet_depth = self.cabinet.get_input('Dim Y')
        self.height_off_floor = cabinet_bp.matrix_world.translation.z
        self.top_off_floor = self.height_off_floor + self.cabinet_height
        size = self._appliance_opening_size()
        if size is not None:
            self.appliance_opening_width, self.appliance_opening_height = size
        blind = types_frameless.blind_opening_width(cabinet_bp)
        if blind is not None:
            self.blind_opening_width = blind
            self.blind_front = str(types_frameless.blind_front(cabinet_bp))

        if self._has(selected_card._susan_corner):
            self.corner_interior = selected_card._corner_interior().get(
                cabinet_bp)
        if cabinet_bp.get('CORNER_TYPE') == 'PIECUT':
            self.corner_shelf_qty = solver_frameless.corner_shelf_count(
                cabinet_bp)

        # Get toe kick properties if they exist (BASE and TALL cabinets)
        if 'Toe Kick Height' in cabinet_bp:
            self.toe_kick_height = cabinet_bp['Toe Kick Height']
        if 'Toe Kick Setback' in cabinet_bp:
            self.toe_kick_setback = cabinet_bp['Toe Kick Setback']
        self.flush_toe_kick = bool(cabinet_bp.get('Flush Toe Kick', False))
        self.toe_kick_type = str(int(cabinet_bp.get('Toe Kick Type', 0)))
        self.kick_panel = bool(cabinet_bp.get('Toe Kick Panel', False))
        self.kick_panel_thickness = float(cabinet_bp.get('Toe Kick Panel Thickness', units.inch(0.375)))
        self.kick_end_inset = float(cabinet_bp.get('Toe Kick End Inset', 0.0))
        if 'Remove Bottom' in cabinet_bp:
            self.remove_bottom = cabinet_bp['Remove Bottom']
        self.finished_interior = cabinet_bp.get('Finished Interior', False)
        self.shelf_pin_notches = bool(cabinet_bp.get(
            solver_frameless.SHELF_PIN_NOTCH_KEY, True))
        self.angled_front = solver_frameless.FRONT_LEFT_DEPTH_KEY in cabinet_bp
        self.front_left_depth = float(cabinet_bp.get(
            solver_frameless.FRONT_LEFT_DEPTH_KEY, self.cabinet_depth))
        self.front_right_depth = float(cabinet_bp.get(
            solver_frameless.FRONT_RIGHT_DEPTH_KEY, self.cabinet_depth))
        self.finished_bottom = str(int(cabinet_bp.get(solver_frameless.FINISHED_BOTTOM_KEY, 0)))
        self.fb_doors_cover = bool(cabinet_bp.get(solver_frameless.FB_DOORS_COVER_KEY, True))
        self.fb_led_route = bool(cabinet_bp.get(solver_frameless.FB_LED_KEY, False))
        self.light_valance = bool(cabinet_bp.get(solver_frameless.LV_KEY, False))
        self.lv_depth = float(cabinet_bp.get(solver_frameless.LV_DEPTH_KEY, solver_frameless.LV_DEPTH_DEFAULT))
        self.lv_doors_cover = bool(cabinet_bp.get(solver_frameless.LV_DOORS_COVER_KEY, True))
        self.fb_led_width = float(cabinet_bp.get(solver_frameless.FB_LED_WIDTH_KEY, units.inch(0.875)))
        self.fb_led_depth = float(cabinet_bp.get(solver_frameless.FB_LED_DEPTH_KEY, units.inch(0.375)))
        self.fb_led_inset = float(cabinet_bp.get(solver_frameless.FB_LED_INSET_KEY, units.inch(1.5)))
        self.angled_back = str(int(cabinet_bp.get('Angled Back', 0)))
        self.angled_back_width = float(cabinet_bp.get('Angled Back Width', units.inch(12.0)))
        self.angled_back_depth = float(cabinet_bp.get('Angled Back Depth', units.inch(12.0)))

        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def check(self, context):
        obj = self.cabinet.obj
        if unit_number.editable(obj):
            unit_number.set_number(obj, self.unit_number)
            self.unit_number = unit_number.read(obj)
        if self._can_angle_front():
            if self.angled_front:
                # The cabinet is as deep as its deeper end.
                self.cabinet_depth = max(self.front_left_depth,
                                         self.front_right_depth)
                obj[solver_frameless.FRONT_LEFT_DEPTH_KEY] = self.front_left_depth
                obj[solver_frameless.FRONT_RIGHT_DEPTH_KEY] = self.front_right_depth
            else:
                obj.pop(solver_frameless.FRONT_LEFT_DEPTH_KEY, None)
                obj.pop(solver_frameless.FRONT_RIGHT_DEPTH_KEY, None)
                self.front_left_depth = self.front_right_depth = self.cabinet_depth
        if self._is_hung():
            # One field is typed at a time. A new top moves the cabinet;
            # a new height keeps the top or the bottom, by the room's
            # setting. The other fields then follow.
            old_height = self.cabinet.get_input('Dim Z')
            old_top = obj.matrix_world.translation.z + old_height
            if abs(self.top_off_floor - old_top) > 1e-6:
                self.height_off_floor = self.top_off_floor - self.cabinet_height
            elif (abs(self.cabinet_height - old_height) > 1e-6
                    and types_frameless.upper_height_keeps_top(obj)):
                self.height_off_floor -= self.cabinet_height - old_height
            self.top_off_floor = self.height_off_floor + self.cabinet_height
        size = self._appliance_opening_size()
        if size is not None:
            # A typed opening width moves the cabinet width; a typed
            # cabinet width is read back onto the opening below.
            if (abs(self.appliance_opening_width - size[0]) > 1e-6
                    and abs(self.cabinet_width
                            - self.cabinet.get_input('Dim X')) < 1e-6):
                self.cabinet_width += self.appliance_opening_width - size[0]
            if abs(self.appliance_opening_height - size[1]) > 1e-6:
                types_frameless.set_appliance_opening_height(
                    obj, self.appliance_opening_height)
        blind = types_frameless.blind_opening_width(obj)
        if (blind is not None
                and abs(self.blind_opening_width - blind) > 1e-6):
            types_frameless.set_blind_opening_width(
                obj, self.blind_opening_width)
        if blind is not None:
            types_frameless.set_blind_front(obj, int(self.blind_front))
        self.cabinet.set_input('Dim X', self.cabinet_width)
        self.cabinet.set_input('Dim Z', self.cabinet_height)
        self.cabinet.set_input('Dim Y', self.cabinet_depth)
        if self._is_hung():
            # Moved up or down by the difference, so it keeps its place
            # on a wall whatever the wall's own height off the floor.
            dz = self.height_off_floor - obj.matrix_world.translation.z
            if abs(dz) > 1e-6:
                obj.location.z += dz
                context.view_layer.update()

        if (self._has(selected_card._susan_corner)
                and self.corner_interior
                != selected_card._corner_interior().get(obj)):
            obj[solver_frameless.CORNER_INTERIOR_KEY] = self.corner_interior
        if (obj.get('CORNER_TYPE') == 'PIECUT'
                and self.corner_shelf_qty
                != solver_frameless.corner_shelf_count(obj)):
            solver_frameless.set_corner_shelf_count(obj, self.corner_shelf_qty)

        # Set toe kick properties if they exist
        if 'Toe Kick Height' in self.cabinet.obj:
            self.cabinet.obj['Toe Kick Height'] = self.toe_kick_height
        if 'Toe Kick Setback' in self.cabinet.obj:
            self.cabinet.obj['Toe Kick Setback'] = self.toe_kick_setback
        if ('Toe Kick Height' in self.cabinet.obj
                and int(self.toe_kick_type) != int(
                    self.cabinet.obj.get('Toe Kick Type', 0))):
            types_frameless.set_toe_kick_type(self.cabinet.obj,
                                              int(self.toe_kick_type))
        if 'Toe Kick Height' in self.cabinet.obj:
            # Cabinets built before the option have no prompt yet; the
            # first change adds it.
            if (self.flush_toe_kick
                    or 'Flush Toe Kick' in self.cabinet.obj):
                self.cabinet.obj['Flush Toe Kick'] = self.flush_toe_kick
            for key, value, off in (
                    ('Toe Kick Panel', self.kick_panel, False),
                    ('Toe Kick Panel Thickness', self.kick_panel_thickness, None),
                    ('Toe Kick End Inset', self.kick_end_inset, 0.0)):
                if key in self.cabinet.obj or (off is not None and value != off):
                    self.cabinet.obj[key] = value
        if 'Remove Bottom' in self.cabinet.obj:
            self.cabinet.obj['Remove Bottom'] = self.remove_bottom
        if self._is_upper() and (self.finished_bottom != '0'
                                 or solver_frameless.FINISHED_BOTTOM_KEY in obj):
            was = int(obj.get(solver_frameless.FINISHED_BOTTOM_KEY, 0) or 0)
            obj[solver_frameless.FINISHED_BOTTOM_KEY] = int(self.finished_bottom)
            if int(self.finished_bottom) and int(self.finished_bottom) != was:
                # Covered by the panel, the bottom itself goes unfinished.
                from . import ops_finished_ends
                ops_finished_ends.cover_bottom(obj)
            if (not self.fb_doors_cover
                    or solver_frameless.FB_DOORS_COVER_KEY in obj):
                obj[solver_frameless.FB_DOORS_COVER_KEY] = self.fb_doors_cover
            obj[solver_frameless.FB_LED_KEY] = self.fb_led_route
            obj[solver_frameless.FB_LED_WIDTH_KEY] = self.fb_led_width
            obj[solver_frameless.FB_LED_DEPTH_KEY] = self.fb_led_depth
            obj[solver_frameless.FB_LED_INSET_KEY] = self.fb_led_inset
        if self._takes_valance() and (self.light_valance
                                      or solver_frameless.LV_KEY in obj):
            obj[solver_frameless.LV_KEY] = self.light_valance
            obj[solver_frameless.LV_DEPTH_KEY] = self.lv_depth
            if (not self.lv_doors_cover
                    or solver_frameless.LV_DOORS_COVER_KEY in obj):
                obj[solver_frameless.LV_DOORS_COVER_KEY] = self.lv_doors_cover
        if self._can_angle_back() and (self.angled_back != '0'
                                       or 'Angled Back' in self.cabinet.obj):
            self.cabinet.obj['Angled Back'] = int(self.angled_back)
            self.cabinet.obj['Angled Back Width'] = self.angled_back_width
            self.cabinet.obj['Angled Back Depth'] = self.angled_back_depth
        if (not self.shelf_pin_notches
                or solver_frameless.SHELF_PIN_NOTCH_KEY in obj):
            obj[solver_frameless.SHELF_PIN_NOTCH_KEY] = self.shelf_pin_notches
        # Handle Finished Interior toggle
        old_finished = self.cabinet.obj.get('Finished Interior', False)
        if self.finished_interior != old_finished:
            self.cabinet.obj['Finished Interior'] = self.finished_interior
            # Re-apply style to update materials
            style_index = self.cabinet.obj.get('CABINET_STYLE_INDEX', 0)
            main_scene = hb_project.get_main_scene()
            props = main_scene.hb_frameless
            if len(props.cabinet_styles) > 0:
                if style_index < len(props.cabinet_styles):
                    style = props.cabinet_styles[style_index]
                else:
                    style = props.cabinet_styles[0]
                style.assign_style_to_cabinet(self.cabinet.obj)

        hb_utils.run_calc_fix(context, self.cabinet.obj)
        size = self._appliance_opening_size()
        if size is not None:
            self.appliance_opening_width, self.appliance_opening_height = size
        blind = types_frameless.blind_opening_width(self.cabinet.obj)
        if blind is not None:
            self.blind_opening_width = blind
        return True

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        if unit_number.editable(self.cabinet.obj):
            layout.prop(self, 'unit_number')
        box = layout.box()
        col = box.column(align=True)
        
        row = col.row(align=True)
        row.label(text="Width:")
        row.prop(self, 'cabinet_width', text="")
        
        row = col.row(align=True)
        row.label(text="Height:")
        row.prop(self, 'cabinet_height', text="")
        
        row = col.row(align=True)
        # An angled front sets the depth from its two ends.
        row.active = not (self.angled_front and self._can_angle_front())
        row.label(text="Depth:")
        row.prop(self, 'cabinet_depth', text="")

        if self._is_hung():
            row = col.row(align=True)
            row.label(text="Height Off Floor:")
            row.prop(self, 'height_off_floor', text="")
            row = col.row(align=True)
            row.label(text="Top Off Floor:")
            row.prop(self, 'top_off_floor', text="")
            props = hb_project.get_settings_scene(context).hb_frameless
            row = col.row(align=True)
            row.label(text="Height Keeps:")
            row.prop(props, 'upper_height_anchor', expand=True)

        if self._appliance_opening_size() is not None:
            box = layout.box()
            box.label(text="Appliance Opening")
            col = box.column(align=True)
            row = col.row(align=True)
            row.label(text="Width:")
            row.prop(self, 'appliance_opening_width', text="")
            row = col.row(align=True)
            row.label(text="Height:")
            row.prop(self, 'appliance_opening_height', text="")

        if types_frameless.blind_opening_width(self.cabinet.obj) is not None:
            box = layout.box()
            box.label(text="Blind Corner")
            row = box.row(align=True)
            row.label(text="Door Opening Width:")
            row.prop(self, 'blind_opening_width', text="")
            row = box.row(align=True)
            row.label(text="Blind:")
            row.prop(self, 'blind_front', text="")

        if self._show_angle_front():
            box = layout.box()
            col = box.column(align=True)
            col.prop(self, 'angled_front')
            if self.angled_front:
                row = col.row(align=True)
                row.label(text="Left Depth:")
                row.prop(self, 'front_left_depth', text="")
                row = col.row(align=True)
                row.label(text="Right Depth:")
                row.prop(self, 'front_right_depth', text="")

        if self._takes_valance():
            box = layout.box()
            col = box.column(align=True)
        if self._is_upper():
            row = col.row(align=True)
            row.label(text="Finished Bottom:")
            row.prop(self, 'finished_bottom', text="")
            if self.finished_bottom != '0':
                col.prop(self, 'fb_doors_cover')
                col.prop(self, 'fb_led_route')
                if self.fb_led_route:
                    for prop, label in (('fb_led_width', "Width:"),
                                        ('fb_led_depth', "Depth:"),
                                        ('fb_led_inset', "From Front:")):
                        row = col.row(align=True)
                        row.label(text=label)
                        row.prop(self, prop, text="")
            col.separator()
        if self._takes_valance():
            col.prop(self, 'light_valance')
            if self.light_valance:
                row = col.row(align=True)
                row.label(text="Valance Depth:")
                row.prop(self, 'lv_depth', text="")
                col.prop(self, 'lv_doors_cover')

        if self._show_angle_back():
            box = layout.box()
            col = box.column(align=True)
            row = col.row(align=True)
            row.label(text="Angled Back:")
            row.prop(self, 'angled_back', expand=True)
            if self.angled_back != '0':
                row = col.row(align=True)
                row.label(text="Along Back:")
                row.prop(self, 'angled_back_width', text="")
                row = col.row(align=True)
                row.label(text="Down Side:")
                row.prop(self, 'angled_back_depth', text="")
        
        obj = self.cabinet.obj
        if 'Left Depth' in obj:
            box = layout.box()
            box.label(text="Corner")
            col = box.column(align=True)
            self._prompt_row(col, obj, "Left Depth:", 'Left Depth')
            self._prompt_row(col, obj, "Right Depth:", 'Right Depth')
            if self._has(selected_card._susan_corner):
                row = col.row(align=True)
                row.label(text="Interior:")
                row.prop(self, 'corner_interior', text="")
            if self._has(selected_card._shelved_pie_cut):
                row = col.row(align=True)
                row.label(text="Adjustable Shelves:")
                row.prop(self, 'corner_shelf_qty', text="")

        # Show toe kick options for BASE and TALL cabinets
        if 'Toe Kick Height' in self.cabinet.obj:
            box = layout.box()
            box.label(text="Toe Kick")
            col = box.column(align=True)
            
            row = col.row(align=True)
            row.label(text="Height:")
            row.prop(self, 'toe_kick_height', text="")
            
            row = col.row(align=True)
            row.active = not self.flush_toe_kick
            row.label(text="Setback:")
            row.prop(self, 'toe_kick_setback', text="")
            
            row = col.row(align=True)
            row.label(text="Type:")
            row.prop(self, 'toe_kick_type', text="")

            row = col.row()
            # Only a toe kick board or a ladder base has a face to bring
            # forward.
            row.active = self.toe_kick_type in ('0', '1')
            row.prop(self, 'flush_toe_kick')
            # A panel on the kick and a held-in kick are toe kick board
            # options.
            board = self.toe_kick_type == '0'
            row = col.row(align=True)
            row.active = board
            row.prop(self, 'kick_panel')
            sub = row.row(align=True)
            sub.active = board and self.kick_panel
            sub.prop(self, 'kick_panel_thickness', text="")
            row = col.row(align=True)
            row.active = board and not self.flush_toe_kick
            row.label(text="Hold In From Ends:")
            row.prop(self, 'kick_end_inset', text="")
            if self._has(selected_card._leg_levelers):
                self._prompt_row(col, obj, "Leg Leveler Inset:",
                                 'Leg Leveler Inset')
            row = col.row()
            row.prop(self, 'remove_bottom')
        
        # Base Top Construction for BASE cabinets
        if self.cabinet.obj.get('CABINET_TYPE') == 'BASE':
            box = layout.box()
            box.label(text="Base Top Construction")
            row = box.row()
            self.cabinet.draw_prop(row, 'Base Top Construction', text="")
            if self._has(selected_card._stretchers):
                self._prompt_row(box, obj, "Stretcher Width:",
                                 'Stretcher Width')
            if self._has(selected_card._sink_top):
                self._prompt_row(box, obj, "Sub Front Height:",
                                 'Sink Apron Width')

        if 'Material Thickness' in obj:
            box = layout.box()
            self._prompt_row(box, obj, "Carcass Thickness:",
                             'Material Thickness')
        
        # Finished Interior option
        box = layout.box()
        box.label(text="Interior")
        row = box.row()
        row.prop(self, 'finished_interior')
        if self._has(selected_card._straight_shelves):
            box.prop(self, 'shelf_pin_notches')


class hb_frameless_OT_drop_cabinet_to_countertop(bpy.types.Operator):
    bl_idname = "hb_frameless.drop_cabinet_to_countertop"
    bl_label = "Drop to Countertop"
    bl_description = "Drop the bottom of an upper cabinet to the countertop surface"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp and cabinet_bp.get('CABINET_TYPE') == 'UPPER':
                return True
        return False

    def execute(self, context):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        cabinet = hb_types.GeoNodeCage(cabinet_bp)

        if not cabinet.has_modifier():
            self.report({'WARNING'}, "Cabinet has been flattened (modifier applied) and can no longer be edited parametrically.")
            return {'CANCELLED'}

        # Per-room sizes: read them off the room this cabinet is in.
        props = hb_project.get_settings_scene(context).hb_frameless

        countertop_top = props.base_cabinet_height + props.countertop_thickness
        current_height = cabinet.get_input('Dim Z')
        current_top = cabinet_bp.location.z + current_height
        
        new_height = current_top - countertop_top
        cabinet.set_input('Dim Z', new_height)
        cabinet_bp.location.z = countertop_top
        hb_utils.run_calc_fix(context, cabinet.obj)
        
        return {'FINISHED'}


class hb_frameless_OT_add_applied_end(bpy.types.Operator):
    bl_idname = "hb_frameless.add_applied_end"
    bl_label = "Add Applied Finished End"
    bl_description = "Add an applied finished end panel to the cabinet"
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side",
        items=[
            ('LEFT', "Left", "Add to left side"),
            ('RIGHT', "Right", "Add to right side"),
            ('BACK', "Back", "Add to back"),
            ('BOTH', "Both", "Add to both left and right sides"),
        ],
        default='LEFT'
    ) # type: ignore
    thickness: bpy.props.FloatProperty(
        name="Thickness",
        description="Panel thickness; 0 uses the carcass thickness",
        default=0.0, min=0.0, unit='LENGTH') # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            return cabinet_bp is not None
        return False

    def has_applied_end(self, cabinet_obj, side):
        """Check if cabinet already has an applied end on the specified side."""
        for child in cabinet_obj.children:
            if child.get('IS_APPLIED_END_' + side):
                return True
        return False

    def remove_applied_end(self, cabinet_obj, side):
        """Remove existing applied end from specified side."""
        for child in list(cabinet_obj.children):
            if child.get('IS_APPLIED_END_' + side):
                hb_utils.delete_obj_and_children(child)

    def create_applied_end(self, context, cabinet_obj, side):
        """Create an applied end panel on the specified side.
        
        Panel covers full cabinet height (including toe kick area) and
        extends past the front to be flush with doors/drawers.
        """
        props = bpy.context.scene.hb_frameless
        cabinet = hb_types.GeoNodeCage(cabinet_obj)
        
        
        # Extension to be flush with door front:
        # door_to_cabinet_gap (0.125") + front_thickness (0.75") = 0.875"
        door_to_cab_gap = units.inch(0.125)
        front_thickness = units.inch(0.75)
        front_extension = door_to_cab_gap + front_thickness
        
        # Create the applied end panel
        panel = types_frameless.CabinetPart()
        panel.create(f'Applied Finished End {side.title()}')
        panel.obj['IS_APPLIED_END_' + side] = True
        panel.obj[solver_frameless.PART_ROLE_KEY] = 'APPLIED_END_' + side
        panel.obj['MENU_ID'] = 'HOME_BUILDER_MT_cabinet_commands'
        panel.obj['Finish Top'] = True
        panel.obj['Finish Bottom'] = True        
        panel.obj.parent = cabinet_obj
        
        # Position at floor level (Z=0) for full height coverage
        panel.obj.location.z = 0
        
        if side == 'LEFT':
            # Rotate panel to vertical orientation (side panel)
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.obj.location.x = 0
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", False)
            
        elif side == 'RIGHT':
            # Rotate panel to vertical orientation (side panel)
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", True)
            
        elif side == 'BACK':
            # Back panel - at back of cabinet
            panel.obj.rotation_euler.x = math.radians(90)
            panel.obj.location.y = 0
            panel.set_input("Mirror Y", False)
            panel.set_input("Mirror Z", True)
        
        # Set thickness: typed, or the exterior material's (the panel is
        # cut from it)
        mt = cabinet_obj.get('Material Thickness',
                             props.default_carcass_part_thickness)
        panel.set_input("Thickness", self.thickness
                        or cabinet_obj.get(solver_frameless.EXTERIOR_THICKNESS_KEY, mt))
        # The panel is sized and placed by the solver.
        solver_frameless.recalculate_cabinet(cabinet_obj)
        
        # Assign cabinet style material to the applied end
        style_index = cabinet_obj.get('CABINET_STYLE_INDEX', 0)
        main_scene = hb_project.get_main_scene()
        main_props = main_scene.hb_frameless
        if main_props.cabinet_styles and style_index < len(main_props.cabinet_styles):
            style = main_props.cabinet_styles[style_index]
            material, material_rotated = style.get_finish_material()
            if material:
                panel.set_input("Top Surface", material)
                panel.set_input("Bottom Surface", material)
                panel.set_input("Edge W1", material_rotated)
                panel.set_input("Edge W2", material_rotated)
                panel.set_input("Edge L1", material_rotated)
                panel.set_input("Edge L2", material_rotated)
                
                # Also set Material input on any cabinet part modifiers
                for mod in panel.obj.modifiers:
                    if mod.type == 'NODES' and mod.node_group:
                        if 'Material' in mod.node_group.interface.items_tree:
                            node_input = mod.node_group.interface.items_tree['Material']
                            hb_utils.set_gn_input(mod, node_input.identifier, material)
        
        return panel.obj

    def execute(self, context):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        if not cabinet_bp:
            self.report({'ERROR'}, "Could not find cabinet")
            return {'CANCELLED'}
        
        sides_to_add = []
        if self.side == 'LEFT':
            sides_to_add = ['LEFT']
        elif self.side == 'RIGHT':
            sides_to_add = ['RIGHT']
        elif self.side == 'BACK':
            sides_to_add = ['BACK']
        else:  # BOTH
            sides_to_add = ['LEFT', 'RIGHT']
        
        for side in sides_to_add:
            # Remove existing applied end if present
            if self.has_applied_end(cabinet_bp, side):
                self.remove_applied_end(cabinet_bp, side)
            
            # Create new applied end
            self.create_applied_end(context, cabinet_bp, side)
        
        # Run calc fix
        hb_utils.run_calc_fix(context, cabinet_bp)
        
        return {'FINISHED'}


def _applied_end(obj, side=''):
    """The slab applied end ``obj`` is, or the cabinet's slab end on
    ``side``."""
    if obj is None:
        return None
    for tag_side in ('LEFT', 'RIGHT', 'BACK'):
        if obj.get('IS_APPLIED_END_' + tag_side) and not obj.get('IS_APPLIED_PANEL_5PIECE'):
            return obj
    cabinet = hb_utils.get_cabinet_bp(obj)
    if cabinet is None or not side:
        return None
    return next((c for c in cabinet.children
                 if c.get('IS_APPLIED_END_' + side)
                 and not c.get('IS_APPLIED_PANEL_5PIECE')), None)


class hb_frameless_OT_applied_end_prompts(bpy.types.Operator):
    """Size a slab end panel: thickness, how far it runs past the front and
    the back of the cabinet, and its height"""
    bl_idname = "hb_frameless.applied_end_prompts"
    bl_label = "End Panel Options"
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side", items=[('', "Picked", ""), ('LEFT', "Left", ""),
                            ('RIGHT', "Right", ""), ('BACK', "Back", "")],
        default='') # type: ignore
    thickness: bpy.props.FloatProperty(name="Thickness", unit='LENGTH', min=0.0, precision=4) # type: ignore
    front_extension: bpy.props.FloatProperty(
        name="Past Front", unit='LENGTH', precision=4,
        description="How far the panel runs past the carcass front; 7/8 in is flush with the doors") # type: ignore
    back_extension: bpy.props.FloatProperty(
        name="Past Back", unit='LENGTH', min=0.0, precision=4,
        description="How far the panel runs past the back of the cabinet") # type: ignore
    height: bpy.props.FloatProperty(
        name="Height", unit='LENGTH', min=0.0, precision=4,
        description="Panel height; 0 is the cabinet's height") # type: ignore

    to_floor: bpy.props.BoolProperty(
        name="Panel to Floor", default=True,
        description="The panel runs down to the floor; off, it stops at the toe kick") # type: ignore

    panel_name: bpy.props.StringProperty(options={'HIDDEN'}) # type: ignore

    @classmethod
    def poll(cls, context):
        return context.object is not None and hb_utils.get_cabinet_bp(context.object) is not None

    def invoke(self, context, event):
        panel = _applied_end(context.object, self.side)
        if panel is None:
            self.report({'WARNING'}, "No slab end panel on that side")
            return {'CANCELLED'}
        self.panel_name = panel.name
        self.to_floor = bool(panel.get(solver_frameless.PANEL_TO_FLOOR_KEY, True))
        self.thickness = hb_types.GeoNodeCutpart(panel).get_input('Thickness')
        self.front_extension = float(panel.get(
            solver_frameless.END_FRONT_EXTENSION_KEY,
            solver_frameless.default_end_extension(panel.parent)))
        self.back_extension = float(panel.get(solver_frameless.END_BACK_EXTENSION_KEY, 0.0))
        self.height = float(panel.get(solver_frameless.END_HEIGHT_KEY, 0.0))
        return context.window_manager.invoke_props_dialog(self, width=300)

    def check(self, context):
        panel = bpy.data.objects.get(self.panel_name)
        if panel is None:
            return False
        if self.thickness > 0.0:
            hb_types.GeoNodeCutpart(panel).set_input('Thickness', self.thickness)
        panel[solver_frameless.END_FRONT_EXTENSION_KEY] = self.front_extension
        panel[solver_frameless.END_BACK_EXTENSION_KEY] = self.back_extension
        panel[solver_frameless.END_HEIGHT_KEY] = self.height
        panel[solver_frameless.PANEL_TO_FLOOR_KEY] = bool(self.to_floor)
        solver_frameless.recalculate_cabinet(panel)
        return True

    def execute(self, context):
        self.check(context)
        return {'FINISHED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, 'thickness')
        col.prop(self, 'to_floor')
        panel = bpy.data.objects.get(self.panel_name)
        if panel is not None and panel.get('IS_APPLIED_END_BACK'):
            # A back spans the cabinet; it only chooses where it stops.
            return
        col.prop(self, 'front_extension')
        col.prop(self, 'back_extension')
        col.prop(self, 'height', text="Height (0 = Cabinet)")


class hb_frameless_OT_remove_applied_end(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_applied_end"
    bl_label = "Remove Applied Finished End"
    bl_description = "Remove an applied finished end panel from the cabinet"
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side",
        items=[
            ('LEFT', "Left", "Remove from left side"),
            ('RIGHT', "Right", "Remove from right side"),
            ('BACK', "Back", "Remove from back"),
            ('BOTH', "Both", "Remove from both left and right sides"),
        ],
        default='LEFT'
    ) # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp:
                # Check if cabinet has any applied ends
                for child in cabinet_bp.children:
                    if child.get('IS_APPLIED_END_LEFT') or child.get('IS_APPLIED_END_RIGHT') or child.get('IS_APPLIED_END_BACK'):
                        return True
        return False

    def execute(self, context):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        if not cabinet_bp:
            self.report({'ERROR'}, "Could not find cabinet")
            return {'CANCELLED'}
        
        sides_to_remove = []
        if self.side == 'LEFT':
            sides_to_remove = ['LEFT']
        elif self.side == 'RIGHT':
            sides_to_remove = ['RIGHT']
        elif self.side == 'BACK':
            sides_to_remove = ['BACK']
        else:  # BOTH
            sides_to_remove = ['LEFT', 'RIGHT']
        
        for side in sides_to_remove:
            for child in list(cabinet_bp.children):
                if child.get('IS_APPLIED_END_' + side):
                    hb_utils.delete_obj_and_children(child)
        
        return {'FINISHED'}

class hb_frameless_OT_delete_cabinet(bpy.types.Operator):
    bl_idname = "hb_frameless.delete_cabinet"
    bl_label = "Delete Cabinet"
    bl_description = "Delete the selected cabinet and all its parts"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            return cabinet_bp is not None
        return False

    def execute(self, context):
        cabinet_bps = set()
        for obj in context.selected_objects:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp:
                cabinet_bps.add(cabinet_bp)
        for cabinet_bp in cabinet_bps:
            hb_utils.delete_obj_and_children(cabinet_bp)
        # The ends this cabinet covered show again.
        from .. import exposure
        exposure.request(context.scene)
        # And a panel it shared with its neighbours is theirs again.
        solver_frameless.refresh_finished_bottoms(context.scene)
        return {'FINISHED'}


class hb_frameless_OT_create_cabinet_group(bpy.types.Operator):
    bl_idname = "hb_frameless.create_cabinet_group"
    bl_label = "Create Cabinet Group"
    bl_description = "This will create a cabinet group for all of the selected cabinets"

    CABINET_LIKE_MARKERS = ['IS_FRAMELESS_CABINET_CAGE', 'IS_FRAMELESS_PRODUCT_CAGE', 'IS_APPLIANCE']

    def execute(self, context):
        # Get Selected Cabinets, Products, and Appliances
        selected_cabinets = []
        for obj in context.selected_objects:
            if any(marker in obj for marker in self.CABINET_LIKE_MARKERS):
                cabinet_cage = types_frameless.Cabinet(obj)
                selected_cabinets.append(cabinet_cage)
        
        if not selected_cabinets:
            self.report({'WARNING'}, "No cabinets, products, or appliances selected")
            return {'CANCELLED'}
        
        # Find overall size and base point for new group
        base_point_location, base_point_rotation, overall_width, overall_depth, overall_height = \
            self.calculate_group_bounds(selected_cabinets)

        # Create Cabinet Group
        cabinet_group = types_frameless.Cabinet()
        cabinet_group.create("New Cabinet Group")
        cabinet_group.obj['IS_CAGE_GROUP'] = True
        cabinet_group.obj.parent = None
        cabinet_group.obj.location = base_point_location
        cabinet_group.obj.rotation_euler = base_point_rotation
        cabinet_group.set_input('Dim X', overall_width)
        cabinet_group.set_input('Dim Y', overall_depth)
        cabinet_group.set_input('Dim Z', overall_height)
        cabinet_group.set_input('Mirror Y', True)
        
        bpy.ops.object.select_all(action='DESELECT')

        # Reparent all selected cabinets to the new group
        # We need to preserve their world position while changing parent
        for selected_cabinet in selected_cabinets:
            # Store world matrix before reparenting
            world_matrix = selected_cabinet.obj.matrix_world.copy()
            
            # Set new parent
            selected_cabinet.obj.parent = cabinet_group.obj
            
            # Restore world position by calculating new local matrix
            selected_cabinet.obj.matrix_world = world_matrix
        
        cabinet_group.obj.select_set(True)
        context.view_layer.objects.active = cabinet_group.obj

        bpy.ops.hb_frameless.select_cabinet_group(toggle_on=True,cabinet_group_name=cabinet_group.obj.name)

        return {'FINISHED'}
    
    def calculate_group_bounds(self, selected_cabinets):
        """
        Calculate the overall bounds of selected cabinets in world space.
        Works for kitchen islands with cabinets at any rotation (0°, 90°, 180°, 270°).
        
        Cabinet coordinate system:
        - Origin at back-left-bottom
        - Dim X extends in +X (local)
        - Dim Y is MIRRORED, extends in -Y (local) toward front
        - Dim Z extends in +Z (local)
        
        Returns (location, rotation, width, depth, height)
        Location is at back-left-bottom of the world-space bounding box.
        """

        if not selected_cabinets:
            return (Vector((0, 0, 0)), (0, 0, 0), 0, 0, 0)
        
        # Initialize world-space bounds
        min_x = float('inf')
        max_x = float('-inf')
        min_y = float('inf')
        max_y = float('-inf')
        min_z = float('inf')
        max_z = float('-inf')
        
        for cabinet in selected_cabinets:
            # Skip cabinets whose modifier has been applied - they're static
            # meshes and we can't read their parametric dimensions.
            if not cabinet.has_modifier():
                continue
            # Get cabinet dimensions
            cab_width = cabinet.get_input('Dim X')
            cab_depth = cabinet.get_input('Dim Y')
            cab_height = cabinet.get_input('Dim Z')
            
            # Define the 8 corners in cabinet's LOCAL space
            # Y is mirrored, so depth extends in -Y direction
            local_corners = [
                Vector((0, 0, 0)),                    # back-left-bottom (origin)
                Vector((cab_width, 0, 0)),            # back-right-bottom
                Vector((0, -cab_depth, 0)),           # front-left-bottom
                Vector((cab_width, -cab_depth, 0)),   # front-right-bottom
                Vector((0, 0, cab_height)),           # back-left-top
                Vector((cab_width, 0, cab_height)),   # back-right-top
                Vector((0, -cab_depth, cab_height)),  # front-left-top
                Vector((cab_width, -cab_depth, cab_height)),  # front-right-top
            ]
            
            # Transform each corner to world space using cabinet's full matrix
            world_matrix = cabinet.obj.matrix_world
            for local_corner in local_corners:
                world_corner = world_matrix @ local_corner
                min_x = min(min_x, world_corner.x)
                max_x = max(max_x, world_corner.x)
                min_y = min(min_y, world_corner.y)
                max_y = max(max_y, world_corner.y)
                min_z = min(min_z, world_corner.z)
                max_z = max(max_z, world_corner.z)
        
        # Calculate overall dimensions
        overall_width = max_x - min_x
        overall_depth = max_y - min_y
        overall_height = max_z - min_z
        
        # Group cage location: back-left-bottom of world AABB
        # Since group cage also has mirrored Y, origin is at back (max_y), not front (min_y)
        base_point_location = Vector((min_x, max_y, min_z))
        
        # Group rotation is (0, 0, 0) since we're using world-space AABB
        base_point_rotation = (0, 0, 0)
        
        return (base_point_location, base_point_rotation, overall_width, overall_depth, overall_height)


class hb_frameless_OT_select_cabinet_group(bpy.types.Operator):
    """Select Cabinet Group"""
    bl_idname = "hb_frameless.select_cabinet_group"
    bl_label = 'Select Cabinet Group'
    bl_description = "This will select the cabinet group"

    toggle_on: bpy.props.BoolProperty(name="Toggle On",default=False)# type: ignore

    cabinet_group_name: bpy.props.StringProperty(name="Cabinet Group Name",default="")# type: ignore

    def execute(self, context):
        bpy.ops.object.select_all(action='DESELECT')
        cabinet_group = bpy.data.objects[self.cabinet_group_name]
        ops_placement.toggle_cabinet_color(cabinet_group,True,type_name="IS_FRAMELESS_CABINET_CAGE",dont_show_parent=False)
        cabinet_group.select_set(True)
        context.view_layer.objects.active = cabinet_group
        for obj in cabinet_group.children_recursive:
            if 'IS_FRAMELESS_CABINET_CAGE' in obj:
                obj.hide_viewport = True
        return {'FINISHED'}



class hb_frameless_OT_adjust_multiple_cabinet_widths(bpy.types.Operator):
    """Adjust widths, offsets, and quantity of selected cabinets"""
    bl_idname = "hb_frameless.adjust_multiple_cabinet_widths"
    bl_label = "Adjust Cabinet Sizes"
    bl_description = "Adjust widths, positions, and quantity of selected cabinets"
    bl_options = {'REGISTER', 'UNDO'}

    total_number_of_cabinets = 0
    number_of_equal_cabinets = 0
    total_width = 0.0
    original_total_width = 0.0
    equal_cabinet_width = 0.0
    non_equal_cabinet_widths = 0.0
    start_x = 0.0

    # Gap boundaries
    gap_left_boundary = 0.0
    gap_right_boundary = 0.0
    gap_width = 0.0
    has_wall = False
    is_back_side = False
    wall_obj = None

    # For rotated cabinets (like islands)
    cabinet_direction = None
    start_position = None

    # Track quantity changes
    _prev_quantity = 0
    _added_cabinets = []

    left_offset: bpy.props.FloatProperty(
        name="Left Offset",
        description="X Location or offset from left gap boundary",
        subtype='DISTANCE',
        unit='LENGTH',
        default=0.0,
        precision=5,
    )  # type: ignore

    right_offset: bpy.props.FloatProperty(
        name="Right Offset",
        description="Offset from right gap boundary",
        subtype='DISTANCE',
        unit='LENGTH',
        default=0.0,
        precision=5,
    )  # type: ignore

    fill_gap: bpy.props.BoolProperty(
        name="Fill Gap",
        description="Redistribute cabinet widths to fill available space after offsets",
        default=False,
    )  # type: ignore

    quantity: bpy.props.IntProperty(
        name="Quantity",
        description="Number of cabinets",
        default=2,
        min=1,
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        for obj in context.selected_objects:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp:
                return True
        return False

    def get_cab_x_range(self, cab_obj):
        """Get (x_start, x_end) for a cabinet accounting for back-side rotation."""
        cage = hb_types.GeoNodeCage(cab_obj)
        if cage.has_modifier():
            dim_x = cage.get_input('Dim X')
        else:
            # Applied cabinet - fall back to the baked mesh's X dimension.
            dim_x = cab_obj.dimensions.x if cab_obj.dimensions.x > 0 else 0
        is_back = (abs(cab_obj.rotation_euler.z - math.pi) < 0.1 or
                   abs(cab_obj.rotation_euler.z + math.pi) < 0.1)
        if is_back:
            return (cab_obj.location.x - dim_x, cab_obj.location.x)
        else:
            return (cab_obj.location.x, cab_obj.location.x + dim_x)

    def calculate_gap_boundaries(self, context, wall_obj, cabinet_objs):
        """Find the available gap boundaries around the selected cabinets."""
        wall_node = hb_types.GeoNodeWall(wall_obj)
        wall_length = wall_node.get_input('Length')

        our_ranges = [self.get_cab_x_range(c) for c in cabinet_objs]
        our_min = min(r[0] for r in our_ranges)
        our_max = max(r[1] for r in our_ranges)

        cabinet_set = set(cabinet_objs)
        gap_left = 0.0
        gap_right = wall_length

        for obj in wall_obj.children:
            if not obj.get('IS_FRAMELESS_CABINET_CAGE'):
                continue
            if obj in cabinet_set:
                continue
            obj_is_back = (abs(obj.rotation_euler.z - math.pi) < 0.1 or
                           abs(obj.rotation_euler.z + math.pi) < 0.1)
            if obj_is_back != self.is_back_side:
                continue
            x_start, x_end = self.get_cab_x_range(obj)
            if x_end <= our_min + 0.001:
                gap_left = max(gap_left, x_end)
            if x_start >= our_max - 0.001:
                gap_right = min(gap_right, x_start)

        return gap_left, gap_right

    def duplicate_cabinet(self, context, source_obj):
        """Duplicate a cabinet cage and all its children with full hierarchy."""
        # Store original state
        old_selected = [o.name for o in context.selected_objects]
        old_active = context.view_layer.objects.active.name if context.view_layer.objects.active else None

        # Collect all objects in the hierarchy
        all_objs = [source_obj] + list(source_obj.children_recursive)

        # Temporarily unhide all objects so they can be selected for duplication
        hidden_objs = {}
        for obj in all_objs:
            if obj.hide_viewport:
                hidden_objs[obj.name] = True
                obj.hide_viewport = False

        # Select only source hierarchy
        bpy.ops.object.select_all(action='DESELECT')
        for obj in all_objs:
            obj.select_set(True)
        context.view_layer.objects.active = source_obj

        # Duplicate with full copy (not linked)
        bpy.ops.object.duplicate(linked=False)

        # The duplicated objects are now selected
        new_objs = list(context.selected_objects)

        # Find the new cabinet root (the one that was active)
        new_cabinet = context.view_layer.objects.active

        # Restore hidden state on original objects
        for obj_name in hidden_objs:
            if obj_name in bpy.data.objects:
                bpy.data.objects[obj_name].hide_viewport = True

        # Apply same hidden state to duplicated objects
        for new_obj in new_objs:
            # Match hidden state: find the original this was copied from
            # Blender names duplicates as "Name.001", "Name.002", etc.
            base_name = new_obj.name.rsplit('.', 1)[0]
            if base_name in hidden_objs:
                new_obj.hide_viewport = True

        # Restore selection
        bpy.ops.object.select_all(action='DESELECT')
        for name in old_selected:
            if name in bpy.data.objects:
                bpy.data.objects[name].select_set(True)
        if old_active and old_active in bpy.data.objects:
            context.view_layer.objects.active = bpy.data.objects[old_active]

        return new_cabinet

    def remove_cabinet_from_scene(self, cab_obj):
        """Remove a cabinet and all its children from the scene."""
        children = list(cab_obj.children_recursive)
        for child in reversed(children):
            bpy.data.objects.remove(child, do_unlink=True)
        bpy.data.objects.remove(cab_obj, do_unlink=True)

    def handle_quantity_change(self, context):
        """Add or remove cabinets to match the quantity property."""
        props = context.scene.hb_frameless

        # Add cabinets
        while len(props.calculator_cabinets) < self.quantity:
            last = props.calculator_cabinets[-1]
            if not last.cabinet_obj:
                break
            new_obj = self.duplicate_cabinet(context, last.cabinet_obj)
            if not new_obj:
                break
            # Parent to same parent as source
            new_obj.parent = last.cabinet_obj.parent
            self._added_cabinets.append(new_obj.name)
            cab = props.calculator_cabinets.add()
            cab.cabinet_obj = new_obj
            cab.is_equal = True
            cab.cabinet_width = last.cabinet_width
            if not self.fill_gap:
                self.total_width += last.cabinet_width

        # Remove cabinets (don't go below 1)
        while len(props.calculator_cabinets) > self.quantity and len(props.calculator_cabinets) > 1:
            last_idx = len(props.calculator_cabinets) - 1
            last = props.calculator_cabinets[last_idx]
            if last.cabinet_obj:
                if not self.fill_gap:
                    self.total_width -= last.cabinet_width
                # Only remove from scene if it was added during this session
                if last.cabinet_obj.name in self._added_cabinets:
                    self._added_cabinets.remove(last.cabinet_obj.name)
                    self.remove_cabinet_from_scene(last.cabinet_obj)
                else:
                    self.remove_cabinet_from_scene(last.cabinet_obj)
            props.calculator_cabinets.remove(last_idx)

        self.total_number_of_cabinets = len(props.calculator_cabinets)

    def check(self, context):
        props = context.scene.hb_frameless

        # Handle quantity changes
        if len(props.calculator_cabinets) != self.quantity:
            self.handle_quantity_change(context)

        # Recalculate total width for fill mode
        if self.fill_gap and self.has_wall:
            self.total_width = max(0.01, self.gap_width - self.left_offset - self.right_offset)

        # Calculate Non Equal Cabinet Widths and Number of Equal Cabinets
        self.number_of_equal_cabinets = 0
        self.non_equal_cabinet_widths = 0.0
        for cabinet in props.calculator_cabinets:
            if cabinet.is_equal:
                self.number_of_equal_cabinets += 1
            else:
                self.non_equal_cabinet_widths += cabinet.cabinet_width

        # Calculate Width for All Equal Cabinets
        if self.number_of_equal_cabinets > 0:
            self.equal_cabinet_width = (self.total_width - self.non_equal_cabinet_widths) / self.number_of_equal_cabinets

        # Calculate effective start position
        if self.has_wall:
            if self.fill_gap:
                # Fill mode: offsets are relative to gap boundaries
                if self.is_back_side:
                    effective_start_x = self.gap_right_boundary - self.right_offset
                else:
                    effective_start_x = self.gap_left_boundary + self.left_offset
            else:
                # Non-fill mode: left_offset is absolute X location
                if self.is_back_side:
                    effective_start_x = self.left_offset + self.total_width
                else:
                    effective_start_x = self.left_offset
        else:
            effective_start_x = self.start_x

        # Position cabinets
        current_offset = 0.0
        for cabinet in props.calculator_cabinets:
            if cabinet.cabinet_obj:
                cabinet_cage = hb_types.GeoNodeCage(cabinet.cabinet_obj)
                cab_width = self.equal_cabinet_width if cabinet.is_equal else cabinet.cabinet_width

                if self.has_wall and self.is_back_side:
                    # Back side: direction is -X, start from right
                    cabinet_cage.obj.location.x = effective_start_x - current_offset
                elif self.has_wall:
                    # Front side: direction is +X, start from left
                    cabinet_cage.obj.location.x = effective_start_x + current_offset
                elif self.start_position and self.cabinet_direction:
                    # Island/rotated: use direction vector
                    new_pos = self.start_position + self.cabinet_direction * current_offset
                    cabinet_cage.obj.location.x = new_pos.x
                    cabinet_cage.obj.location.y = new_pos.y
                else:
                    cabinet_cage.obj.location.x = effective_start_x + current_offset

                if cabinet.is_equal:
                    cabinet.cabinet_width = self.equal_cabinet_width
                    cabinet_cage.set_input("Dim X", self.equal_cabinet_width)
                else:
                    cabinet_cage.set_input("Dim X", cabinet.cabinet_width)

                current_offset += cab_width
                hb_utils.run_calc_fix(context, cabinet_cage.obj)
        return True

    def invoke(self, context, event):
        props = context.scene.hb_frameless

        # Reset
        props.calculator_cabinets.clear()
        self._added_cabinets = []
        self.right_offset = 0.0
        self.fill_gap = False

        # Collect Cabinet Objects
        objs = []
        for obj in context.selected_objects:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            if cabinet_bp and cabinet_bp not in objs:
                objs.append(cabinet_bp)

        if len(objs) < 1:
            self.report({'WARNING'}, "Select at least 1 cabinet to adjust sizes")
            return {'CANCELLED'}

        # Determine if on a wall and which side
        first_parent = objs[0].parent
        self.has_wall = first_parent and first_parent.get('IS_WALL_BP')
        self.wall_obj = first_parent if self.has_wall else None
        self.is_back_side = (abs(objs[0].rotation_euler.z - math.pi) < 0.1 or
                             abs(objs[0].rotation_euler.z + math.pi) < 0.1)

        # Get cabinet direction from first cabinet's rotation
        first_rot = objs[0].rotation_euler.z
        self.cabinet_direction = Vector((math.cos(first_rot), math.sin(first_rot), 0))

        # Sort cabinets by position projected onto the cabinet direction
        def get_position_along_direction(obj):
            pos = Vector((obj.location.x, obj.location.y, 0))
            return pos.dot(self.cabinet_direction)

        objs.sort(key=get_position_along_direction, reverse=False)

        # Store start position
        self.start_position = Vector((objs[0].location.x, objs[0].location.y, objs[0].location.z))
        self.start_x = objs[0].location.x

        # Populate Collection and Set Properties
        self.total_width = 0.0
        for index, obj in enumerate(objs):
            cabinet = hb_types.GeoNodeCage(obj)
            # Skip applied cabinets - they can't be resized parametrically
            # through the calculator.
            if not cabinet.has_modifier():
                continue
            cab = props.calculator_cabinets.add()
            cab.cabinet_obj = cabinet.obj
            cab.is_equal = True
            cab.cabinet_width = cabinet.get_input('Dim X')
            self.total_width += cabinet.get_input('Dim X')

        self.original_total_width = self.total_width
        self.total_number_of_cabinets = len(props.calculator_cabinets)
        self.quantity = self.total_number_of_cabinets

        # Calculate gap boundaries if on a wall
        if self.has_wall:
            self.gap_left_boundary, self.gap_right_boundary = self.calculate_gap_boundaries(
                context, self.wall_obj, objs)
            self.gap_width = self.gap_right_boundary - self.gap_left_boundary

            # Set initial X location from first cabinet's actual position
            if self.is_back_side:
                # Back side: rightmost location.x minus total width
                x_ranges = [self.get_cab_x_range(o) for o in objs]
                self.left_offset = min(r[0] for r in x_ranges)
            else:
                self.left_offset = objs[0].location.x
        else:
            self.left_offset = 0.0

        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=450)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        props = context.scene.hb_frameless
        unit_settings = context.scene.unit_settings

        layout = self.layout

        # Quantity row
        box = layout.box()
        row = box.row()
        row.label(text="Cabinets:")
        row.prop(self, 'quantity', text="")

        # Total width
        row = box.row()
        row.label(text="Total Width:")
        row.label(text=units.unit_to_string(unit_settings, self.total_width))

        # Gap info and offsets (only for wall cabinets)
        if self.has_wall:
            row = box.row()
            row.label(text="Available Gap:")
            row.label(text=units.unit_to_string(unit_settings, self.gap_width))

            row = box.row()
            row.prop(self, 'fill_gap', text="Fill Available Space")

            if self.fill_gap:
                row = box.row()
                row.prop(self, 'left_offset', text="Left Offset")
                row.prop(self, 'right_offset', text="Right Offset")
            else:
                row = box.row()
                row.prop(self, 'left_offset', text="X Location")

        # Cabinet list
        box = layout.box()
        for index, cabinet in enumerate(props.calculator_cabinets):
            row = box.row()
            row.label(text='Cabinet ' + str(index + 1))
            row.prop(cabinet, 'is_equal', text="")
            if cabinet.is_equal:
                row.label(text="Width: " + units.unit_to_string(unit_settings, cabinet.cabinet_width))
            else:
                row.prop(cabinet, 'cabinet_width', text="Width:")


class hb_frameless_OT_equalize_cabinet_widths(bpy.types.Operator):
    """Give the selected cabinets one width, in the room they take now"""
    bl_idname = "hb_frameless.equalize_cabinet_widths"
    bl_label = "Equal Widths"
    bl_description = (
        "Set the selected cabinets to the same width. Together they keep "
        "the width they have now, so the run's ends stay where they are; "
        "cabinets standing between them slide along")
    bl_options = {'REGISTER', 'UNDO'}

    # How far off the run's line a cabinet that was not picked may sit
    # and still be carried along with it.
    LINE_TOLERANCE = units.inch(1.0)

    @staticmethod
    def _cabinets(context):
        found = []
        for obj in context.selected_objects:
            root = hb_utils.get_cabinet_bp(obj)
            if (root is None or root in found
                    or not root.get('IS_FRAMELESS_CABINET_CAGE')
                    or 'CORNER_TYPE' in root
                    or not hb_types.GeoNodeCage(root).has_modifier()):
                continue
            found.append(root)
        return found

    @staticmethod
    def _row_key(obj):
        """Cabinets that can share a run: one parent, one facing, and
        uppers apart from what stands on the floor."""
        turn = round(math.degrees(obj.rotation_euler.z)) % 360
        return (obj.parent, turn,
                solver_frameless.carcass_kind(obj) == 'UPPER')

    @classmethod
    def poll(cls, context):
        return len(cls._cabinets(context)) > 1

    def execute(self, context):
        rows = {}
        for obj in self._cabinets(context):
            rows.setdefault(self._row_key(obj), []).append(obj)

        changed = 0
        widths = []
        for key, picked in rows.items():
            if len(picked) < 2:
                continue
            turn = picked[0].rotation_euler.z
            along = Vector((math.cos(turn), math.sin(turn), 0.0))
            across = Vector((-along.y, along.x, 0.0))

            def place(obj):
                return Vector((obj.location.x, obj.location.y, 0.0)).dot(along)

            picked.sort(key=place)
            first, last = place(picked[0]), place(picked[-1])
            line = Vector((picked[0].location.x, picked[0].location.y,
                           0.0)).dot(across)
            width = sum(hb_types.GeoNodeCage(o).get_input('Dim X')
                        for o in picked) / len(picked)

            # Everything on the run between the first and last pick, in
            # order: each one moves by what the picks before it gained.
            carried = []
            for obj in (key[0].children if key[0] is not None
                        else context.scene.objects):
                if (obj in picked or obj.parent is not key[0]
                        or not obj.get('IS_FRAMELESS_CABINET_CAGE')
                        or self._row_key(obj) != key
                        or not first < place(obj) < last):
                    continue
                off_line = Vector((obj.location.x, obj.location.y,
                                   0.0)).dot(across) - line
                if abs(off_line) <= self.LINE_TOLERANCE:
                    carried.append(obj)

            shift = 0.0
            for obj in sorted(picked + carried, key=place):
                if shift:
                    obj.location.x += along.x * shift
                    obj.location.y += along.y * shift
                if obj in carried:
                    continue
                cage = hb_types.GeoNodeCage(obj)
                shift += width - cage.get_input('Dim X')
                cage.set_input('Dim X', width)
                hb_utils.run_calc_fix(context, obj)
                changed += 1
            widths.append(width)

        if not changed:
            self.report({'WARNING'},
                        "Select two or more cabinets in one run")
            return {'CANCELLED'}
        self.report({'INFO'}, "%d cabinets set to %s" % (
            changed, ", ".join(
                units.unit_to_string(context.scene.unit_settings, w)
                for w in widths)))
        return {'FINISHED'}


class hb_frameless_OT_finish_interior(bpy.types.Operator):
    bl_idname = "hb_frameless.finish_interior"
    bl_label = "Finish Interior"
    bl_description = "Change all interior surfaces of the cabinet to use the finish material"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            return cabinet_bp is not None
        return False

    def execute(self, context):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        if not cabinet_bp:
            self.report({'WARNING'}, "No cabinet found")
            return {'CANCELLED'}

        # Toggle the Finished Interior flag
        is_currently_finished = cabinet_bp.get('Finished Interior', False)
        cabinet_bp['Finished Interior'] = not is_currently_finished

        # Get the cabinet style
        style_index = cabinet_bp.get('CABINET_STYLE_INDEX', 0)
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        if len(props.cabinet_styles) == 0:
            self.report({'WARNING'}, "No cabinet styles defined")
            return {'CANCELLED'}

        if style_index < len(props.cabinet_styles):
            style = props.cabinet_styles[style_index]
        else:
            style = props.cabinet_styles[0]

        finish_mat, finish_mat_rotated = style.get_finish_material()
        interior_mat, interior_mat_rotated = style.get_interior_material()

        if cabinet_bp['Finished Interior']:
            # Apply finish material to all surfaces
            for child in cabinet_bp.children_recursive:
                if ('CABINET_PART' in child
                        and not child.get(solver_frameless.OWN_BOARD_KEY)):
                    part = hb_types.GeoNodeObject(child)
                    part.set_input("Top Surface", finish_mat)
                    part.set_input("Bottom Surface", finish_mat)
                    part.set_input("Edge W1", finish_mat_rotated)
                    part.set_input("Edge W2", finish_mat_rotated)
                    part.set_input("Edge L1", finish_mat_rotated)
                    part.set_input("Edge L2", finish_mat_rotated)

                    # Also update Material input on any cabinet part modifiers
                    for mod in child.modifiers:
                        if mod.type == 'NODES' and mod.node_group:
                            if 'Material' in mod.node_group.interface.items_tree:
                                node_input = mod.node_group.interface.items_tree['Material']
                                hb_utils.set_gn_input(mod, node_input.identifier, finish_mat)

            self.report({'INFO'}, "Cabinet interior finished")
        else:
            # Revert: use assign_style_to_cabinet logic (respects Finish Top/Bottom per part)
            style.assign_style_to_cabinet(cabinet_bp)
            self.report({'INFO'}, "Cabinet interior reverted to standard materials")

        return {'FINISHED'}


_CORNER_CLASSES = {
    ('BASE', 'DIAGONAL'): 'DiagonalCornerBaseCabinet',
    ('BASE', 'PIECUT'): 'PieCutCornerBaseCabinet',
    ('TALL', 'DIAGONAL'): 'DiagonalCornerTallCabinet',
    ('TALL', 'PIECUT'): 'PieCutCornerTallCabinet',
    ('UPPER', 'DIAGONAL'): 'DiagonalCornerUpperCabinet',
    ('UPPER', 'PIECUT'): 'PieCutCornerUpperCabinet',
}
# Keys a rebuilt corner keeps from the one it replaces even when the new
# class does not write them: the unit's identity and its style.
_CORNER_KEEP_KEYS = ('SPACES_UUID', 'SPACES_UNIT_SEQ', 'SPACES_UNIT_NUMBER',
                     'SPACES_UNIT_TYPED', 'CABINET_STYLE_INDEX', 'CABINET_STYLE_NAME')
# Keys that say what the cabinet is: the new class's own stand.
_CORNER_OWN_KEYS = ('CORNER_TYPE', 'CARCASS', 'CABINET_TYPE', 'MENU_ID',
                    'IS_GEONODE_CAGE', 'IS_FRAMELESS_CABINET_CAGE',
                    'IS_CORNER_CABINET', 'Door Swing')


def _corner_roots(context):
    roots = []
    for obj in context.selected_objects or [context.active_object]:
        root = solver_frameless.cabinet_root(obj) if obj else None
        if (root is not None and root not in roots
                and (root.get('CABINET_TYPE'), root.get('CORNER_TYPE'))
                in _CORNER_CLASSES):
            roots.append(root)
    return roots


def _corner_door_style(root):
    """The door style a corner's fronts carry, or None."""
    return next((int(o.get('DOOR_STYLE_INDEX'))
                 for o in root.children_recursive
                 if (o.get('IS_DOOR_FRONT') or o.get('IS_DRAWER_FRONT'))
                 and o.get('DOOR_STYLE_INDEX') is not None), None)


def _restyle_corner(root, door_style):
    """Put a corner's own cabinet style back on its rebuilt parts, and
    ``door_style`` on its fronts."""
    main_props = hb_project.get_main_scene().hb_frameless
    style_index = int(root.get('CABINET_STYLE_INDEX', 0))
    if main_props.cabinet_styles:
        if style_index >= len(main_props.cabinet_styles):
            style_index = 0
        main_props.cabinet_styles[style_index].assign_style_to_cabinet(root)
    if door_style is not None and door_style < len(main_props.door_styles):
        style = main_props.door_styles[door_style]
        for obj in root.children_recursive:
            if obj.get('IS_DOOR_FRONT') or obj.get('IS_DRAWER_FRONT'):
                obj['DOOR_STYLE_INDEX'] = door_style
                style.assign_style_to_front(obj)
    solver_frameless.recalculate_cabinet(root)


def _corner_contents(root):
    """``(configuration, shelf count)`` of a corner, to set up the corner
    that replaces it: a Change Configuration preset, and the shelves
    behind its doors or None where they follow the opening."""
    from .. import bay_config
    bay = next((c for c in root.children if c.get('IS_FRAMELESS_BAY_CAGE')), None)
    if bay is None:
        swing = int(root.get('Door Swing', 0))
        shelves = (solver_frameless.corner_shelf_count(root)
                   if solver_frameless.CORNER_SHELF_QTY_KEY in root else None)
        return ('RIGHT_DOOR' if swing == 1 else 'LEFT_DOOR'), shelves
    interiors = solver_frameless.corner_shelf_interiors(root)
    shelves = None
    if interiors and not interiors[0].get(solver_frameless.SHELF_QTY_AUTO_KEY):
        shelves = int(interiors[0].get('Shelf Quantity', 0))
    return bay_config.detect(bay), shelves


def _set_corner_contents(root, contents):
    from .. import bay_config
    config, shelves = contents
    bay = next((c for c in root.children if c.get('IS_FRAMELESS_BAY_CAGE')), None)
    if bay is None:
        return
    # A front the other style cannot hold (drawers in a pie cut) stays
    # as the doors a new corner comes with.
    offered = [k for k, _label in bay_config.PRESETS[bay_config.cabinet_kind(bay)]]
    if config in offered and config != bay_config.detect(bay):
        with bpy.context.temp_override(active_object=bay, object=bay,
                                       selected_objects=[bay]):
            bpy.ops.hb_frameless.change_bay_opening(opening_type=config)
    if shelves is not None:
        solver_frameless.set_corner_shelf_count(root, shelves)


def change_corner_style(context, root, corner_type):
    """Rebuild a frameless corner cabinet as the other corner style
    (DIAGONAL or PIECUT) in its place: same wall, position, size and
    settings, unit identity and styles kept. Returns the new root, or
    None when nothing changed."""
    cabinet_type = root.get('CABINET_TYPE')
    if root.get('CORNER_TYPE') == corner_type:
        return None
    cls_name = _CORNER_CLASSES.get((cabinet_type, corner_type))
    if cls_name is None:
        return None
    old = hb_types.GeoNodeCage(root)
    dims = [old.get_input(n) for n in ('Dim X', 'Dim Y', 'Dim Z')]
    door_style = _corner_door_style(root)
    contents = _corner_contents(root)
    keep = {k: root[k] for k in root.keys()
            if k not in _CORNER_OWN_KEYS
            and isinstance(root[k], (int, float, str, bool))}
    name = root.name
    parent = root.parent
    parent_inverse = root.matrix_parent_inverse.copy()
    basis = root.matrix_basis.copy()
    collections = list(root.users_collection)

    cabinet = getattr(types_frameless, cls_name)()
    cabinet.create(name)
    new = cabinet.obj
    for coll in collections:
        if new.name not in coll.objects:
            coll.objects.link(new)
    for coll in list(new.users_collection):
        if coll not in collections:
            coll.objects.unlink(new)
    new.parent = parent
    new.matrix_parent_inverse = parent_inverse
    new.matrix_basis = basis
    for key, value in keep.items():
        if key in new or key in _CORNER_KEEP_KEYS:
            new[key] = value
    for i, n in enumerate(('Dim X', 'Dim Y', 'Dim Z')):
        if dims[i]:
            cabinet.set_input(n, dims[i])
    # Parts of the new carcass link where the new root did; bring them
    # into the old cabinet's collections too.
    for obj in new.children_recursive:
        for coll in collections:
            if obj.name not in coll.objects:
                coll.objects.link(obj)

    hb_utils.delete_obj_and_children(root)
    new.name = name

    solver_frameless.recalculate_cabinet(new)
    _set_corner_contents(new, contents)
    _restyle_corner(new, door_style)
    hb_utils.note_parent_change()
    return new


class hb_frameless_OT_change_corner_style(bpy.types.Operator):
    bl_idname = "hb_frameless.change_corner_style"
    bl_label = "Change Corner Style"
    bl_description = ("Rebuild this corner cabinet as a diagonal or a pie-cut "
                      "(L-shaped) corner, keeping its place, size and styles")
    bl_options = {'UNDO'}

    corner_type: bpy.props.EnumProperty(
        name="Corner Style",
        items=[('DIAGONAL', "Diagonal", "One angled front across the corner"),
               ('PIECUT', "Pie Cut", "L-shaped, two fronts at 90 degrees")],
        default='PIECUT')  # type: ignore

    @classmethod
    def poll(cls, context):
        return bool(_corner_roots(context))

    def execute(self, context):
        made = []
        for root in _corner_roots(context):
            new = change_corner_style(context, root, self.corner_type)
            if new is not None:
                made.append(new)
        if not made:
            self.report({'INFO'}, "Already that corner style")
            return {'CANCELLED'}
        # The old roots are gone: clear the selection from the view layer.
        for obj in context.view_layer.objects:
            if obj.select_get():
                obj.select_set(False)
        for new in made:
            new.select_set(True)
        context.view_layer.objects.active = made[-1]
        self.report({'INFO'}, f"Changed {len(made)} corner cabinet(s)")
        return {'FINISHED'}


class hb_frameless_OT_add_corner_opening(bpy.types.Operator):
    """Swap a corner's fixed doors for a bay with doors in it, so Change Bay / Opening and the other bay commands work on it"""
    bl_idname = "hb_frameless.add_corner_opening"
    bl_label = "Make Corner Opening Editable"
    bl_description = ("Give this corner cabinet a bay, so its doors can be "
                      "changed to other openings (doors, shelves, open)")
    bl_options = {'UNDO'}

    @staticmethod
    def _targets(context):
        roots = []
        for obj in context.selected_objects or [context.active_object]:
            root = solver_frameless.cabinet_root(obj) if obj else None
            if (root is not None and root not in roots
                    and root.get('CORNER_TYPE') in ('DIAGONAL', 'PIECUT')
                    and not any(c.get('IS_FRAMELESS_BAY_CAGE')
                                for c in root.children)):
                roots.append(root)
        return roots

    @classmethod
    def poll(cls, context):
        return bool(cls._targets(context))

    def execute(self, context):
        done = 0
        for root in self._targets(context):
            door_style = _corner_door_style(root)
            if types_frameless.add_corner_opening(root) is not None:
                _restyle_corner(root, door_style)
                done += 1
        hb_utils.note_parent_change()
        self.report({'INFO'}, f"{done} corner cabinet(s) now have an editable opening")
        return {'FINISHED'}


BASE_APPLIANCE_KEYS = {'SINK': 'IS_SINK_CABINET', 'COOKTOP': 'IS_COOKTOP_CABINET'}


def set_corner_appliance(root, kind):
    """A diagonal corner base as a corner sink (or cooktop) base -- a
    false front over doors on the angled face, the top left off for the
    bowl, the sink hung in the corner -- or back to a plain corner with
    doors. The corner keeps its own top construction."""
    if root.get('CORNER_TYPE') != 'DIAGONAL':
        return False
    if not any(c.get('IS_FRAMELESS_BAY_CAGE') for c in root.children):
        types_frameless.add_corner_opening(root)
    bay = next((c for c in root.children if c.get('IS_FRAMELESS_BAY_CAGE')), None)
    if bay is None:
        return False
    swing = None
    for obj in bay.children_recursive:
        if 'Door Swing' in obj:
            swing = int(obj['Door Swing'])
            break
    for child in list(bay.children):
        for obj in list(child.children_recursive) + [child]:
            bpy.data.objects.remove(obj, do_unlink=True)
    for key in BASE_APPLIANCE_KEYS.values():
        if key in root:
            del root[key]
    construction = root.get('Base Top Construction')
    cabinet = types_frameless.CornerCabinet(root)
    if kind in BASE_APPLIANCE_KEYS:
        types_frameless.BaseCabinet.add_sink_front(
            cabinet, shelves=(kind == 'COOKTOP'),
            flag=BASE_APPLIANCE_KEYS[kind])
        # add_sink_front sets a straight base's sink top; a corner's
        # top is left off by the corner solve instead.
        if construction is None:
            if 'Base Top Construction' in root:
                del root['Base Top Construction']
        else:
            root['Base Top Construction'] = construction
    else:
        doors = types_frameless.Doors()
        doors.door_pull_location = 'Base'
        cabinet.add_cage_to_bay(doors)
        if swing is not None:
            doors.obj['Door Swing'] = min(max(swing, 0), 1)
    solver_frameless.recalculate_cabinet(root)
    return True


def _is_diagonal_corner_base(root):
    return (root.get('CORNER_TYPE') == 'DIAGONAL'
            and root.get('CABINET_TYPE') == 'BASE')


def set_base_appliance(root, kind):
    """Make a frameless base a sink base, a cooktop base, or a standard
    base again. A sink or cooktop gets a false front where the top
    drawer would be and doors below (a cooktop keeps a shelf), on the
    sink top construction: a sub front, no front stretcher in the way.
    A standard base goes back to the room's top construction with a
    drawer over doors."""
    if _is_diagonal_corner_base(root):
        return set_corner_appliance(root, kind)
    bay = next((c for c in root.children if c.get('IS_FRAMELESS_BAY_CAGE')), None)
    if bay is None:
        return False
    for child in list(bay.children):
        for obj in list(child.children_recursive) + [child]:
            bpy.data.objects.remove(obj, do_unlink=True)
    for key in BASE_APPLIANCE_KEYS.values():
        if key in root:
            del root[key]
    cabinet = types_frameless.BaseCabinet.__new__(types_frameless.BaseCabinet)
    types_frameless.Cabinet.__init__(cabinet, root)
    if kind in BASE_APPLIANCE_KEYS:
        cabinet.add_sink_front(shelves=(kind == 'COOKTOP'),
                               flag=BASE_APPLIANCE_KEYS[kind])
    else:
        scene_props = bpy.context.scene.hb_frameless
        root['Base Top Construction'] = {'Full Top': 0, 'Stretchers': 1}.get(
            scene_props.base_top_construction, 1)
        wide = types_frameless.GeoNodeCage(root).get_input('Dim X') > units.inch(24.0) + 1e-6
        with bpy.context.temp_override(active_object=bay, object=bay,
                                       selected_objects=[bay]):
            bpy.ops.hb_frameless.change_bay_opening(
                opening_type='1_DRAWER_2_DOOR' if wide else 'DOOR_DRAWER')
    solver_frameless.recalculate_cabinet(root)
    return True


def base_appliance(root):
    """'SINK', 'COOKTOP' or 'STANDARD' for a frameless base."""
    for kind, key in BASE_APPLIANCE_KEYS.items():
        if root.get(key):
            return kind
    return 'STANDARD'


class hb_frameless_OT_set_base_appliance(bpy.types.Operator):
    """Make the selected frameless base cabinets sink bases, cooktop
    bases, or standard bases"""
    bl_idname = "hb_frameless.set_base_appliance"
    bl_label = "Set Base Cabinet Use"
    bl_description = ("Make the selected base cabinets a sink base, a "
                      "cooktop base, or a standard base again")
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        name="Use",
        items=[('SINK', "Sink Base", "False front over doors, open for the bowl"),
               ('COOKTOP', "Cooktop Base", "False front over doors with a shelf"),
               ('STANDARD', "Standard Base", "A drawer over doors")],
        default='COOKTOP')  # type: ignore

    @staticmethod
    def _roots(context):
        roots = []
        for obj in context.selected_objects or [context.active_object]:
            root = solver_frameless.cabinet_root(obj) if obj else None
            if (root is not None and root not in roots
                    and ((solver_frameless.carcass_kind(root) == 'BASE'
                          and root.get('CABINET_TYPE', 'BASE') == 'BASE')
                         or _is_diagonal_corner_base(root))):
                roots.append(root)
        return roots

    @classmethod
    def poll(cls, context):
        return bool(cls._roots(context))

    def execute(self, context):
        done = sum(1 for root in self._roots(context)
                   if set_base_appliance(root, self.kind))
        self.report({'INFO'}, f"{done} cabinet(s) set to {self.kind.title()} Base")
        return {'FINISHED'}



def _chase_root(context):
    obj = context.active_object
    root = solver_frameless.cabinet_root(obj) if obj else None
    if root is None or not solver_frameless.is_solved_cabinet(root):
        return None
    if solver_frameless.carcass_kind(root) not in solver_frameless.STRAIGHT_KINDS:
        return None
    return root


class hb_frameless_OT_add_pipe_chase(bpy.types.Operator):
    """Notch the cabinet's back corner (or back middle) for a pipe chase
    and close the opening with cover panels"""
    bl_idname = "hb_frameless.add_pipe_chase"
    bl_label = "Pipe Chase"
    bl_description = ("Notch the cabinet's back corner (or back middle) for "
                      "a pipe chase and cover the opening with panels")
    bl_options = {'REGISTER', 'UNDO'}

    location: bpy.props.EnumProperty(
        name="Location", items=lambda self, context: _chase_locations())  # type: ignore
    chase_width: bpy.props.FloatProperty(
        name="Width", description="Size of the notch along the cabinet back",
        default=units.inch(6.0), unit='LENGTH', precision=4, min=0.0)  # type: ignore
    chase_depth: bpy.props.FloatProperty(
        name="Depth", description="Size of the notch into the cabinet, "
        "measured from the back",
        default=units.inch(4.0), unit='LENGTH', precision=4, min=0.0)  # type: ignore
    chase_offset: bpy.props.FloatProperty(
        name="Offset", description="Back Middle only: distance from the "
        "chosen cabinet edge to the near edge of the notch",
        default=0.0, unit='LENGTH', precision=4, min=0.0)  # type: ignore
    chase_offset_from: bpy.props.EnumProperty(
        name="Offset From",
        items=[('LEFT', "Left", "Measure from the cabinet's left edge"),
               ('RIGHT', "Right", "Measure from the cabinet's right edge")],
        default='LEFT')  # type: ignore
    chase_height: bpy.props.FloatProperty(
        name="Height", description="Vertical size of the notch; 0 runs "
        "the chase the full cabinet height",
        default=0.0, unit='LENGTH', precision=4, min=0.0)  # type: ignore
    chase_z_offset: bpy.props.FloatProperty(
        name="Bottom Offset", description="Distance from the cabinet bottom "
        "to the bottom of a partial-height notch",
        default=0.0, unit='LENGTH', precision=4, min=0.0)  # type: ignore
    notch_side: bpy.props.BoolProperty(
        name="Notch Side Panel", description="Corner chases only: also "
        "notch the side panel (pipe runs past the cabinet side)",
        default=False)  # type: ignore

    _FIELDS = (('location', 'location'), ('chase_width', 'width'),
               ('chase_depth', 'depth'), ('chase_offset', 'offset'),
               ('chase_offset_from', 'offset_from'),
               ('chase_height', 'height'), ('chase_z_offset', 'z_offset'),
               ('notch_side', 'notch_side'))

    @classmethod
    def poll(cls, context):
        return _chase_root(context) is not None

    def invoke(self, context, event):
        from .. import pipe_chase
        root = _chase_root(context)
        current = pipe_chase.spec(root)
        if current is not None:
            for prop, key in self._FIELDS:
                setattr(self, prop, current[key])
        else:
            width = hb_types.GeoNodeCage(root).get_input('Dim X')
            self.chase_offset = max(0.0, (width - self.chase_width) / 2.0)
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'location')
        layout.prop(self, 'chase_width')
        layout.prop(self, 'chase_depth')
        row = layout.row()
        row.prop(self, 'chase_height')
        if self.chase_height > 0.0:
            row.prop(self, 'chase_z_offset')
        if self.location == 'BACK_MIDDLE':
            row = layout.row()
            row.prop(self, 'chase_offset')
            row.prop(self, 'chase_offset_from', text="From")
        else:
            layout.prop(self, 'notch_side')

    def execute(self, context):
        from .. import pipe_chase
        root = _chase_root(context)
        if root is None:
            return {'CANCELLED'}
        pipe_chase.set_spec(root, {key: getattr(self, prop)
                                   for prop, key in self._FIELDS})
        solver_frameless.recalculate_cabinet(root)
        return {'FINISHED'}


def _chase_locations():
    from .. import pipe_chase
    return pipe_chase.LOCATIONS


class hb_frameless_OT_remove_pipe_chase(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_pipe_chase"
    bl_label = "Remove Pipe Chase"
    bl_description = "Remove the pipe chase notch and cover panels"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from .. import pipe_chase
        root = _chase_root(context)
        return root is not None and pipe_chase.spec(root) is not None

    def execute(self, context):
        from .. import pipe_chase
        root = _chase_root(context)
        pipe_chase.clear_spec(root)
        pipe_chase.cleanup(root)
        solver_frameless.recalculate_cabinet(root)
        return {'FINISHED'}



# ---- Angled corner fillers ---------------------------------------------------

def _flat_dir(obj):
    v = obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    v.z = 0.0
    return v.normalized() if v.length > 1e-8 else None


def _wall_runs(wall_obj, cabinet_type):
    """[(x0, x1, obj)] of the frameless cabinets of one type on the
    front of a wall."""
    out = []
    for child in wall_obj.children:
        if not child.get('IS_FRAMELESS_CABINET_CAGE'):
            continue
        if child.get('CABINET_TYPE') != cabinet_type:
            continue
        if abs(child.rotation_euler.z) > 1e-3 or child.location.y < -1e-3:
            continue
        w = hb_types.GeoNodeCage(child).get_input('Dim X')
        out.append((child.location.x, child.location.x + w, child))
    return out


def _corner_between(left_wall, right_wall, kind):
    """The angled inside corner where ``left_wall`` ends at ``right_wall``
    (looking into the corner), with the corner cabinet of ``kind`` on
    each, or None when the corner is square or a run is empty."""
    ua, ub = _flat_dir(left_wall), _flat_dir(right_wall)
    if ua is None or ub is None:
        return None
    # Turning toward the room (the cabinets' -Y side) is clockwise.
    turn = math.atan2(-(ua.x * ub.y - ua.y * ub.x), ua.dot(ub))
    if not math.radians(5.0) < turn < math.radians(85.0):
        return None
    left_len = hb_types.GeoNodeWall(left_wall).get_input('Length')
    lefts = _wall_runs(left_wall, kind)
    rights = _wall_runs(right_wall, kind)
    if not lefts or not rights:
        return None
    a = max(lefts, key=lambda t: t[1])
    b = min(rights, key=lambda t: t[0])
    return {'left_wall': left_wall, 'right_wall': right_wall,
            'left_cab': a[2], 'right_cab': b[2],
            'left_gap': left_len - a[1], 'right_gap': b[0],
            'left_x': a[1], 'turn': turn, 'kind': kind}


def angled_corner_for(cab_obj):
    """The angled inside corner beside ``cab_obj``, or None: a dict with
    the left and right walls (looking into the corner), the corner
    cabinet on each, their gaps to the corner and the turn angle."""
    wall_obj = cab_obj.parent if cab_obj is not None else None
    if wall_obj is None or 'IS_WALL_BP' not in wall_obj:
        return None
    kind = cab_obj.get('CABINET_TYPE')
    wall = hb_types.GeoNodeWall(wall_obj)
    best = None
    for side in ('left', 'right'):
        adj = wall.get_connected_wall(direction=side, include_loop_seam=True)
        if not adj:
            continue
        left_wall, right_wall = ((adj.obj, wall_obj) if side == 'left'
                                 else (wall_obj, adj.obj))
        found = _corner_between(left_wall, right_wall, kind)
        if found is None:
            continue
        a, b = found['left_cab'], found['right_cab']
        if cab_obj not in (a, b):
            continue
        gap = found['left_gap'] if cab_obj is a else found['right_gap']
        if best is None or gap < best[0]:
            best = (gap, found)
    return best[1] if best else None


def _existing_angled_filler(corner):
    for child in corner['left_wall'].children:
        if (child.get('IS_ANGLED_CORNER_FILLER')
                and child.get('CABINET_TYPE') == corner['kind']):
            return child
    return None


def corner_of_angled_filler(filler):
    """The corner an angled corner filler closes, read from the walls and
    cabinets as they stand now, or None."""
    left_wall = filler.parent
    if left_wall is None or 'IS_WALL_BP' not in left_wall:
        return None
    adj = hb_types.GeoNodeWall(left_wall).get_connected_wall(
        direction='right', include_loop_seam=True)
    if not adj:
        return None
    return _corner_between(left_wall, adj.obj, filler.get('CABINET_TYPE'))


def _corner_meet(corner):
    """(meet_a, meet_b, left_depth, right_depth): where the two door
    planes cross, measured from the corner back along the left wall and
    out along the right wall, and the corner cabinets' depths."""
    from .. import types_products
    ld = hb_types.GeoNodeCage(corner['left_cab']).get_input('Dim Y')
    rd = hb_types.GeoNodeCage(corner['right_cab']).get_input('Dim Y')
    frame = types_products.angled_corner_frame(
        corner['turn'], corner['left_gap'],
        ld + types_products.FRONT_THICKNESS,
        rd + types_products.FRONT_THICKNESS)
    if frame is None:
        return None
    cnr, u_b, _n_b, meet, _m = frame
    meet_a = cnr[0] - meet[0]
    meet_b = ((meet[0] - cnr[0]) * u_b[0] + (meet[1] - cnr[1]) * u_b[1])
    return meet_a, meet_b, ld, rd


def angled_filler_widths(filler):
    """(left, right) face widths of an angled corner filler: from its
    corner cabinet to where the two faces meet."""
    left_gap = float(filler.get('Left Gap', 0.0))
    right_gap = float(filler.get('Right Gap', 0.0))
    corner = corner_of_angled_filler(filler)
    meet = _corner_meet(corner) if corner is not None else None
    if meet is None:
        return 0.0, 0.0
    return max(left_gap - meet[0], 0.0), max(right_gap - meet[1], 0.0)


def fit_angled_corner(context, corner, left_width=None, right_width=None):
    """Resize the two corner cabinets so the filler faces are these widths
    (None keeps a side as it is). Each cabinet's far end stays put.
    Returns an error message, or None when it fitted."""
    meet = _corner_meet(corner)
    if meet is None:
        return "The corner could not be measured"
    meet_a, meet_b = meet[0], meet[1]
    a, b = corner['left_cab'], corner['right_cab']
    ga, gb = hb_types.GeoNodeCage(a), hb_types.GeoNodeCage(b)
    min_w = units.inch(3.0)
    if left_width is not None:
        left_len = hb_types.GeoNodeWall(corner['left_wall']).get_input('Length')
        new_w = (left_len - (meet_a + left_width)) - a.location.x
        if new_w < min_w:
            return "The left corner cabinet is too narrow for that width"
    if right_width is not None:
        right_gap = meet_b + right_width
        far = b.location.x + gb.get_input('Dim X')
        if far - right_gap < min_w:
            return "The right corner cabinet is too narrow for that width"
    if left_width is not None:
        ga.set_input('Dim X', new_w)
        hb_utils.run_calc_fix(context, a)
    if right_width is not None:
        b.location.x = right_gap
        gb.set_input('Dim X', far - right_gap)
        hb_utils.run_calc_fix(context, b)
    return None


def refresh_angled_filler(filler):
    """Re-seat an angled corner filler on its corner cabinets as they
    stand now, so it follows a corner cabinet that was resized or moved.
    Returns True when it changed."""
    from .. import types_products
    corner = corner_of_angled_filler(filler)
    if corner is None:
        return False
    meet = _corner_meet(corner)
    if meet is None:
        return False
    ld, rd = meet[2], meet[3]
    left_gap = max(corner['left_gap'], meet[0])
    right_gap = max(corner['right_gap'], meet[1])
    left_len = hb_types.GeoNodeWall(corner['left_wall']).get_input('Length')
    a = corner['left_cab']
    want = {'Left Gap': left_gap, 'Right Gap': right_gap,
            'Left Depth': ld, 'Right Depth': rd}
    loc = (left_len - left_gap, 0.0, a.location.z)
    height = hb_types.GeoNodeCage(a).get_input('Dim Z')
    cage = hb_types.GeoNodeCage(filler)
    changed = any(abs(float(filler.get(k, 0.0)) - v) > 1e-6
                  for k, v in want.items())
    changed = changed or (filler.location - Vector(loc)).length > 1e-6
    changed = changed or abs(cage.get_input('Dim Z') - height) > 1e-6
    if not changed:
        return False
    for k, v in want.items():
        filler[k] = v
    filler.location = loc
    cage.set_input('Dim Z', height)
    types_products.recalculate_product(filler)
    return True


def refresh_angled_fillers_near(cab_obj):
    """Re-seat the angled corner fillers at either end of the wall
    ``cab_obj`` stands on. Cheap when there are none."""
    wall_obj = cab_obj.parent if cab_obj is not None else None
    if wall_obj is None or 'IS_WALL_BP' not in wall_obj:
        return
    walls = [wall_obj]
    adj = hb_types.GeoNodeWall(wall_obj).get_connected_wall(
        direction='left', include_loop_seam=True)
    if adj:
        walls.append(adj.obj)
    for wall in walls:
        for child in list(wall.children):
            if child.get('IS_ANGLED_CORNER_FILLER'):
                refresh_angled_filler(child)


class hb_frameless_OT_add_angled_corner_filler(bpy.types.Operator):
    """Close an angled wall corner with fillers in both runs' door planes,
    mitred where they meet"""
    bl_idname = "hb_frameless.add_angled_corner_filler"
    bl_label = "Angled Corner Filler"
    bl_description = ("Close the angled wall corner beside this cabinet with "
                      "a filler in each run's door plane, mitred where they "
                      "meet, with kicks and returns")
    bl_options = {'REGISTER', 'UNDO'}

    fit_cabinets: bpy.props.BoolProperty(
        name="Set Filler Width",
        description="Resize the two corner cabinets so each filler face is "
                    "the width below (the far end of each cabinet stays put)",
        default=False)  # type: ignore
    filler_width: bpy.props.FloatProperty(
        name="Filler Width", unit='LENGTH', precision=4, min=0.0,
        default=units.inch(1.5))  # type: ignore

    @classmethod
    def poll(cls, context):
        root = solver_frameless.cabinet_root(context.active_object) \
            if context.active_object else None
        return root is not None and angled_corner_for(root) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'fit_cabinets')
        if self.fit_cabinets:
            layout.prop(self, 'filler_width')
        else:
            layout.label(text="Fills the gap the cabinets leave.")

    def execute(self, context):
        from .. import types_products
        root = solver_frameless.cabinet_root(context.active_object)
        corner = angled_corner_for(root)
        if corner is None:
            self.report({'WARNING'}, "No angled wall corner beside this cabinet")
            return {'CANCELLED'}
        a, b = corner['left_cab'], corner['right_cab']
        ga, gb = hb_types.GeoNodeCage(a), hb_types.GeoNodeCage(b)
        ld, rd = ga.get_input('Dim Y'), gb.get_input('Dim Y')
        lf = ld + types_products.FRONT_THICKNESS
        rf = rd + types_products.FRONT_THICKNESS
        frame = types_products.angled_corner_frame(
            corner['turn'], corner['left_gap'], lf, rf)
        if frame is None:
            return {'CANCELLED'}
        cnr, u_b, _n_b, meet, _m = frame
        # Where the door planes cross, measured from the corner along
        # each wall (negative: in front of the corner, behind the wall line).
        meet_a = cnr[0] - meet[0]          # back along the left wall
        meet_b = ((meet[0] - cnr[0]) * u_b[0] + (meet[1] - cnr[1]) * u_b[1])
        left_gap, right_gap = corner['left_gap'], corner['right_gap']
        if self.fit_cabinets:
            error = fit_angled_corner(context, corner, self.filler_width,
                                      self.filler_width)
            if error:
                self.report({'WARNING'}, error)
                return {'CANCELLED'}
            left_gap = meet_a + self.filler_width
            right_gap = meet_b + self.filler_width
        if left_gap - meet_a < -1e-4 or right_gap - meet_b < -1e-4:
            self.report({'WARNING'}, "The cabinets already reach past where "
                        "their fronts meet; there is nothing to fill")
            return {'CANCELLED'}
        props = context.scene.hb_frameless
        on_floor = corner['kind'] in ('BASE', 'TALL')
        old = _existing_angled_filler(corner)
        if old is not None:
            for child in list(old.children_recursive):
                bpy.data.objects.remove(child, do_unlink=True)
            bpy.data.objects.remove(old, do_unlink=True)
        filler = types_products.AngledCornerFiller(corner['kind'])
        filler.height = ga.get_input('Dim Z')
        filler.create(
            ops_placement.wall_filler_name(corner['kind']).replace(
                "Wall Filler", "Angled Corner Filler"),
            turn=corner['turn'], left_gap=left_gap, right_gap=right_gap,
            left_depth=ld, right_depth=rd,
            toe_kick_height=props.default_toe_kick_height if on_floor else 0.0,
            toe_kick_setback=props.default_toe_kick_setback if on_floor else 0.0)
        obj = filler.obj
        left_len = hb_types.GeoNodeWall(corner['left_wall']).get_input('Length')
        obj.parent = corner['left_wall']
        obj.location = (left_len - left_gap, 0.0, a.location.z)
        obj.rotation_euler = (0.0, 0.0, 0.0)
        hb_types.GeoNodeCage(obj).set_input('Dim Z', ga.get_input('Dim Z'))
        types_products.recalculate_product(obj)
        try:
            bpy.ops.hb_frameless.assign_cabinet_style(cabinet_name=obj.name)
        except Exception:
            pass
        self.report({'INFO'}, "Angled corner filler: %.3f in / %.3f in" % (
            (left_gap - meet_a) / units.inch(1.0),
            (right_gap - meet_b) / units.inch(1.0)))
        return {'FINISHED'}


classes = (
    hb_frameless_OT_set_base_appliance,
    hb_frameless_OT_add_angled_corner_filler,
    hb_frameless_OT_add_pipe_chase,
    hb_frameless_OT_remove_pipe_chase,
    hb_frameless_OT_change_corner_style,
    hb_frameless_OT_add_corner_opening,
    hb_frameless_OT_adjust_multiple_cabinet_widths,
    hb_frameless_OT_equalize_cabinet_widths,
    hb_frameless_OT_cabinet_prompts,
    hb_frameless_OT_drop_cabinet_to_countertop,
    hb_frameless_OT_add_applied_end,
    hb_frameless_OT_applied_end_prompts,
    hb_frameless_OT_remove_applied_end,
    hb_frameless_OT_delete_cabinet,
    hb_frameless_OT_create_cabinet_group,
    hb_frameless_OT_select_cabinet_group,
    hb_frameless_OT_finish_interior,
)

register, unregister = bpy.utils.register_classes_factory(classes)
