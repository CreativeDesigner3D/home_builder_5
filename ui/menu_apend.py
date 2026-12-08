import bpy

from . import menus
from .. import cutters

def draw_object_mode_right_click_menu(self, context):
    layout = self.layout
    layout.operator_context = 'INVOKE_AREA'

    # A house room just clicked (its floor is left unselected) or its
    # marker: the room's own commands come first, instead of the rest.
    from .. import hb_room_pick
    if hb_room_pick.draw_room_items(layout, context):
        layout.separator()
        return

    obj = context.object
    menu_id = ""
    if obj and "MENU_ID" in obj and obj["MENU_ID"] != "":
        menu_id = obj["MENU_ID"]

    # Annotation text carries no MENU_ID -- it is created in several
    # places and predates the per-object menu convention, so match on
    # the object instead. Notes already placed in a saved project pick
    # the commands up this way too.
    if not menu_id and menus.is_annotation_text(obj):
        menu_id = "HOME_BUILDER_MT_text_commands"

    # A reference image is Blender's own object -- it arrives by being
    # dragged into the viewport, so nothing of ours ever gets to stamp a
    # MENU_ID on it. Matched on the object for the same reason, which
    # also picks up images in projects saved before these commands
    # existed.
    if not menu_id and menus.is_reference_image(obj):
        menu_id = "HOME_BUILDER_MT_reference_image_commands"

    # Cutters drawn before they could be reshaped carry no MENU_ID.
    if not menu_id and cutters.is_cutter(obj):
        menu_id = cutters.MENU_ID

    # Floors and ceilings are built without a MENU_ID either.
    if not menu_id and obj and (obj.get('IS_FLOOR_BP') or obj.get('IS_CEILING_BP')):
        menu_id = "HOME_BUILDER_MT_floor_ceiling_commands"

    if menu_id and hasattr(bpy.types, menu_id):
        layout.menu(menu_id)
        layout.separator()

    # A loose mesh can be attached to a cabinet (and taken off again).
    from ..operators import ops_general
    if not menu_id and ops_general.draw_attach_items(layout, context):
        layout.separator()

    # Outlines drawn on a detail can be cut through a front.
    if bpy.ops.hb_face_frame.save_vent_pattern.poll():
        layout.operator_context = 'INVOKE_REGION_WIN'
        layout.operator("hb_face_frame.save_vent_pattern",
                        icon='MESH_GRID')
        layout.separator()

    # A copied cabinet can be pasted from wherever the user right-clicks,
    # in any room.
    from ..operators import cabinet_clipboard
    if cabinet_clipboard.draw_paste_item(layout, context):
        layout.separator()


def register():
    bpy.types.VIEW3D_MT_object_context_menu.prepend(draw_object_mode_right_click_menu)  

def unregister():
    bpy.types.VIEW3D_MT_object_context_menu.remove(draw_object_mode_right_click_menu)   