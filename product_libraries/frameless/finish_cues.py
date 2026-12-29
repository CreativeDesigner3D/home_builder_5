"""Finished ends and fixed shelves marked in the solid viewport.

A closet run paints a finished end panel and a fixed shelf each in the
room's marking colour for it, so where a run is finished and what holds
it square read off the viewport without generating a drawing. Frameless
cabinets do the same. Their finished ends - a side, back, top or bottom
finished in the cabinet material, an applied slab / five-piece panel
over it, or an applied bottom panel or light valance under the box -
wear the finished colour. Their fixed boards - every fixed shelf
(a fixed shelf added to an interior, and the board between stacked
openings) and the top stretchers - wear the fixed shelf colour. The
colours mean construction, not material. Everything else keeps the
colour it would have had.

The marking is ``obj.color`` only. Drawings show a room through a
collection instance, and Workbench colours an instance by the instance
object, so the marking never reaches a printed page.
"""

import bpy

# Stamped on a part painted with a marking, so a part that stops being
# finished can be put back, and a later repaint (a selection mode, the
# style colours) knows to keep the marking. The value says which:
# CUE_FIXED for a fixed board, anything else (True in older files) for a
# finished part.
CUE_KEY = 'hb_finish_cue'
CUE_FINISHED = 'FINISHED'
CUE_FIXED = 'FIXED'

# The sides whose finish is marked: every carcass side that can be
# finished. Most cabinets come with an unfinished top, so a finished one
# is worth seeing.
CUE_SIDES = ('LEFT', 'RIGHT', 'BACK', 'LEFT_BACK', 'RIGHT_BACK', 'TOP',
             'BOTTOM')

# Finish parts hung under the box: an applied bottom panel and a light
# valance are always finished.
CUE_ROLES = ('FINISHED_BOTTOM', 'LIGHT_VALANCE', 'LIGHT_VALANCE_LEFT')

# Carcass boards that are fixed in place: the top stretchers.
FIXED_ROLES = ('FRONT_STRETCHER', 'BACK_STRETCHER')

_DEFAULT_FINISHED = (0.45, 0.85, 0.45, 1.0)
_DEFAULT_FIXED = (1.0, 0.66, 0.40, 1.0)
_PLAIN = (1.0, 1.0, 1.0, 1.0)


def marking_color(obj=None, kind=CUE_FINISHED):
    """The room's colour for a finished part or a fixed board, shared
    with the closet library so a room reads the same whatever it is
    built from."""
    try:
        from ..closets import types_closets
        if kind == CUE_FIXED:
            return tuple(types_closets.lock_shelf_color(obj))
        return tuple(types_closets.finished_part_color(obj))
    except Exception:
        return _DEFAULT_FIXED if kind == CUE_FIXED else _DEFAULT_FINISHED


def cue_color(obj):
    """The marking colour when ``obj`` is a marked part, else None."""
    if obj is None:
        return None
    cue = obj.get(CUE_KEY)
    if not cue:
        return None
    return marking_color(obj, CUE_FIXED if cue == CUE_FIXED
                         else CUE_FINISHED)


def _plain_color(obj):
    """What the part wears unmarked: its style colour, or white."""
    try:
        from ..face_frame import props_hb_face_frame
        return (props_hb_face_frame.style_color_for_object(
            obj, highlight=False) or _PLAIN)
    except Exception:
        return _PLAIN


def finished_parts(cabinet_obj):
    """The parts of a frameless cabinet that finish one of CUE_SIDES,
    and its CUE_ROLES parts."""
    from .operators import ops_finished_ends
    from . import solver_frameless
    parts = []
    carcass = None
    for side in CUE_SIDES:
        condition = ops_finished_ends.finish_condition(cabinet_obj, side)
        if condition in ('SLAB', '5PIECE'):
            for child in cabinet_obj.children:
                if child.get('IS_APPLIED_END_' + side):
                    parts.append(child)
                    parts.extend(c for c in child.children_recursive
                                 if not c.get('IS_2D_ANNOTATION'))
        elif condition == 'FINISHED':
            if carcass is None:
                carcass = solver_frameless.carcass_parts(cabinet_obj)
            part = carcass.get(ops_finished_ends.FINISH_SIDE_ROLES[side])
            if part is not None:
                parts.append(part)
    if carcass is None:
        carcass = solver_frameless.carcass_parts(cabinet_obj)
    parts.extend(carcass[role] for role in CUE_ROLES if role in carcass)
    return parts


def fixed_parts(cabinet_obj):
    """The fixed boards of a frameless cabinet: its top stretchers and
    the board of every stacked split (a fixed shelf in an interior, or
    the board between openings one over another)."""
    from . import solver_frameless as sf
    carcass = sf.carcass_parts(cabinet_obj)
    parts = [carcass[role] for role in FIXED_ROLES if role in carcass]
    for obj in cabinet_obj.children_recursive:
        if (obj.get(sf.SPLITTER_VERTICAL_TAG)
                or obj.get(sf.INTERIOR_SPLITTER_VERTICAL_TAG)):
            parts.extend(part for (role, _i), part
                         in sf.split_parts(obj).items()
                         if role == 'SPLITTER')
    return parts


def mark_part(obj):
    """Mark one finished part as it is made (a bottom panel or valance
    picked on the card), without waiting for the cabinet's repaint."""
    obj[CUE_KEY] = CUE_FINISHED
    obj.color = marking_color(obj)


def mark_fixed(obj):
    """Mark one fixed board as it is solved. Left alone when it already
    wears the colour, so a solve does not touch it again."""
    color = marking_color(obj, CUE_FIXED)
    if obj.get(CUE_KEY) != CUE_FIXED:
        obj[CUE_KEY] = CUE_FIXED
    if tuple(round(c, 4) for c in obj.color) != tuple(
            round(c, 4) for c in color):
        obj.color = color


def mark_cabinet(cabinet_obj):
    """Paint a frameless cabinet's finished ends and fixed boards in
    their marking colours and put back any part that is no longer
    marked. Returns how many parts are marked."""
    if cabinet_obj is None or not cabinet_obj.get('IS_FRAMELESS_CABINET_CAGE'):
        return 0
    try:
        fixed = fixed_parts(cabinet_obj)
        marked = finished_parts(cabinet_obj)
    except Exception:
        return 0
    # A part both fixed and finished shows as finished.
    marked_names = {o.name for o in marked}
    fixed = [o for o in fixed if o.name not in marked_names]
    marked_names.update(o.name for o in fixed)
    fixed_color = marking_color(cabinet_obj, CUE_FIXED)
    for obj in fixed:
        obj[CUE_KEY] = CUE_FIXED
        obj.color = fixed_color
    color = marking_color(cabinet_obj)
    for obj in marked:
        obj[CUE_KEY] = CUE_FINISHED
        obj.color = color
    for obj in cabinet_obj.children_recursive:
        if obj.get(CUE_KEY) and obj.name not in marked_names:
            del obj[CUE_KEY]
            obj.color = _plain_color(obj)
    return len(marked)


def mark_scene(scene=None):
    """Mark every frameless cabinet in a room (or every room)."""
    objs = scene.objects if scene is not None else bpy.data.objects
    total = 0
    for obj in objs:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            total += mark_cabinet(obj)
    return total
