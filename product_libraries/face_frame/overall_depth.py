"""Cabinet depth typed as the overall depth.

The box is built from ``cab.depth`` and an applied back (finished, boards,
paneled) is layered behind it. With Depth Includes Back on, the depth a
user types runs from the face frame to the outside of that back: the box
gives up the back's thickness and moves forward by it, so the front and
the outside of the back both stay where they were. ``back_depth_taken``
is what the box has given up so far; ``cab.depth`` stays the box, which is
what every part, neighbor and drawing already measures from.
"""
from ... import units

# A box is never taken below this to make room for its back.
MIN_BOX = units.inch(6.0)
_PANEL_BACK = units.inch(0.75)
_PANEL_CONDITIONS = ('PANELED', 'FALSE_FF', 'WORKING_FF')
_STOCK_CONDITIONS = ('FINISHED', 'BEADBOARD', 'SHIPLAP', 'V_GROOVE')
_EPS = 1e-6
# On a cabinet just created: it takes the setting once it stands in its
# place, so its move forward is measured from there. Cabinets drawn before
# the setting existed never carry it and keep the size they were drawn at.
NEW_KEY = 'HB_NEW_OVERALL_DEPTH'

# The box is being resized here: the depth's own update has nothing to do.
_holding = [False]


def holding():
    return _holding[0]


def applies(root):
    """True for a cabinet that builds an applied back behind a square box.
    Corner and angled cabinets, legs, shelves and panels do not."""
    from . import types_face_frame as tff
    if root is None or not root.get(tff.TAG_CABINET_CAGE):
        return False
    cab = root.face_frame_cabinet
    if (cab.cabinet_type == 'PANEL' or cab.corner_type != 'NONE'
            or cab.unlock_left_depth or cab.unlock_right_depth):
        return False
    cabinet = tff._wrap_cabinet(root)
    return (type(cabinet).recalculate is tff.FaceFrameCabinet.recalculate
            and cabinet._has_carcass())


def back_cover(cab):
    """How far the applied back stands behind the box, tight against it."""
    from . import solver_face_frame as solver
    condition = cab.back_finished_end_condition
    if condition in _STOCK_CONDITIONS:
        return solver.finished_back_thickness(cab, condition)
    return _PANEL_BACK if condition in _PANEL_CONDITIONS else 0.0


def offered(cab):
    """True when the setting changes something on this cabinet."""
    return back_cover(cab) > _EPS and applies(cab.id_data)


def own_back_optional(cab):
    """True when the cabinet's own back can be left out: its applied back
    closes the box, and nothing below the box hangs on the back."""
    from . import solver_face_frame as solver
    if cab.cabinet_type == 'UPPER' and any(
            getattr(cab, name, False) for name in (
                'extend_sides_down', 'extend_left_end_down',
                'extend_right_end_down')):
        return False
    return (cab.back_finished_end_condition in solver.CLOSING_BACKS
            and not solver.is_floating_vanity(cab)
            and applies(cab.id_data))


def settle(root):
    """Turn the setting on for a cabinet that has just been placed."""
    if NEW_KEY in root:
        del root[NEW_KEY]
        root.face_frame_cabinet.depth_includes_back = True


def _backed_up(root):
    from . import exposure
    return bool(exposure._find_back_abutting_cabinets(root))


def hold(root):
    """Bring the box in line with the back it carries now. Runs at the
    head of a recalculation, inside its reentrance guard."""
    cab = root.face_frame_cabinet
    if not cab.depth_includes_back and cab.back_depth_taken <= _EPS:
        return
    want = (back_cover(cab)
            if cab.depth_includes_back and applies(root) else 0.0)
    change = want - cab.back_depth_taken
    if abs(change) < _EPS or cab.depth - change < MIN_BOX:
        return
    from mathutils import Vector
    import bpy
    _holding[0] = True
    try:
        cab.depth -= change
    finally:
        _holding[0] = False
    cab.back_depth_taken = want
    if change < 0.0 and _backed_up(root):
        # The back came off because a run now stands against it: the box
        # can only grow forward.
        return
    root.location += root.matrix_basis.to_3x3().normalized() @ Vector(
        (0.0, -change, 0.0))
    # Neighbors are measured from world positions later in the rebuild.
    bpy.context.view_layer.update()


def get(cab):
    return cab.depth + cab.back_depth_taken


def put(cab, value):
    cab.depth = max(value - cab.back_depth_taken, units.inch(1.0))
