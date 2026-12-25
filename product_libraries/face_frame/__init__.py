from . import props_hb_face_frame
from . import appliance_panels
from . import types_face_frame
from . import types_face_frame_corner
from . import menus_face_frame
from . import operators
from . import ui_face_frame
from . import dim_edit_overlay
from . import quiet_cages
from . import door_hardware_overlay
from . import glass_door_overlay
from . import cage_shape
from . import miter_joints
from . import door_vents
from . import vent_cutouts
from . import selected_card
from . import selected_products
from . import drill
from . import accessory_place
from . import steel_support
from . import end_shelf_ends
from ..common import pullout_options

NAMESPACE = "hb_face_frame"
MENU_NAME = "Face Frame"


def register():
    props_hb_face_frame.register()
    appliance_panels.register()
    menus_face_frame.register()
    steel_support.register()
    operators.register()
    ui_face_frame.register()
    dim_edit_overlay.register()
    quiet_cages.register()
    door_hardware_overlay.register()
    glass_door_overlay.register()
    cage_shape.register()
    miter_joints.register()
    door_vents.register()
    vent_cutouts.register()
    selected_card.register()
    selected_products.register()
    drill.register()
    accessory_place.register()
    pullout_options.register()
    end_shelf_ends.register()


def unregister():
    from . import finish_swatches
    finish_swatches.unregister()
    end_shelf_ends.unregister()
    pullout_options.unregister()
    accessory_place.unregister()
    drill.unregister()
    selected_products.unregister()
    selected_card.unregister()
    vent_cutouts.unregister()
    door_vents.unregister()
    miter_joints.unregister()
    cage_shape.unregister()
    glass_door_overlay.unregister()
    door_hardware_overlay.unregister()
    quiet_cages.unregister()
    dim_edit_overlay.unregister()
    ui_face_frame.unregister()
    operators.unregister()
    steel_support.unregister()
    menus_face_frame.unregister()
    appliance_panels.unregister()
    props_hb_face_frame.unregister()
