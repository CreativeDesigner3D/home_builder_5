"""A paneled end's layout, as a picture at the top of its inspector pages.

A paneled end (and any other panel: an applied back, a loose panel) is a
frame of stiles and rails around one or more openings, each with a front
of its own. Which one a setting would change was hard to tell from a name
like "Opening 3", and an opening left empty has nothing in the viewport to
click. The picture draws the whole frame from the front with each opening
named for what fills it; a click on an opening shows that opening's page.

The opening cages are hidden, and their fronts are built again on every
change, so neither can stay the pick. One of the panel's own stiles or
rails does instead, and the opening is remembered by its place in the
panel (bay and number), which holds through a rebuild.
"""

import bpy

from ...hb_gpu_draw import draw_rect, draw_rect_outline, draw_text
from ...hb_gpu_ui import Theme, fit_text, text_width
from . import interior_page as ip
from . import panel_beside_base
from . import types_face_frame as tff

CANVAS_H = 200          # unscaled px

FRAME_ROLES = (
    tff.PART_ROLE_LEFT_STILE, tff.PART_ROLE_RIGHT_STILE,
    tff.PART_ROLE_TOP_RAIL, tff.PART_ROLE_BOTTOM_RAIL,
    tff.PART_ROLE_MID_STILE, tff.PART_ROLE_MID_RAIL,
    tff.PART_ROLE_BAY_MID_RAIL, tff.PART_ROLE_BAY_MID_STILE,
)

FRAME_FILL = ip.PART_FILL
PANEL_FILL = (0.56, 0.47, 0.35, 0.95)
EMPTY_FILL = ip.OPENING_FILL
FRONT_TEXT = (0.08, 0.07, 0.05, 1.0)

# (panel name, opening key, anchor name) while the page is on an opening
# picked in the picture.
_pick = None


def shown(root):
    """True for a panel, which gets the picture."""
    return root is not None and root.face_frame_cabinet.cabinet_type == 'PANEL'


def openings(root):
    return [o for o in root.children_recursive
            if o.get(tff.TAG_OPENING_CAGE)
            and tff.find_cabinet_root(o) is root]


def frame_parts(root):
    return [o for o in root.children_recursive
            if o.get('hb_part_role') in FRAME_ROLES
            and tff.find_cabinet_root(o) is root and o.visible_get()]


def label(opening):
    """What fills an opening, in a word or two."""
    op = opening.face_frame_opening
    prop = ('inset_panel_type' if op.front_type == 'INSET_PANEL'
            else 'front_type')
    value = getattr(op, prop)
    if value == 'NONE':
        return "Empty"
    items = op.bl_rna.properties[prop].enum_items
    return items[value].name if value in items else value.title()


def follows_base(opening):
    """True for the opening a paneled end's Beside Base Cabinet choice
    fills: it is set again from that choice on every change."""
    return bool(opening.get(panel_beside_base.LOWER_OPENING_TAG))


# ---- The opening picked in the picture --------------------------------------

def pick(context, opening):
    """Show `opening`'s page. False when nothing of the panel can be the
    pick."""
    from . import applied_panel_sizing
    global _pick
    root = tff.find_cabinet_root(opening)
    # Not a rail or stile inside a bay: those are built again too.
    anchor = next((p for p in frame_parts(root)
                   if p.parent is root and ip._visible(context, p)), None)
    if anchor is None:
        return False
    key = applied_panel_sizing._opening_key(opening)
    ip.pick(context, anchor)
    _pick = (root.name, key, anchor.name)
    return True


def focused(context):
    """The opening picked in the picture, while its anchor stays the
    active object, or None."""
    from . import applied_panel_sizing
    global _pick
    if _pick is None:
        return None
    root_name, key, anchor = _pick
    active = context.view_layer.objects.active
    root = bpy.data.objects.get(root_name)
    if (active is None or active.name != anchor or root is None
            or tff.find_cabinet_root(active) is not root):
        _pick = None
        return None
    found = next((o for o in openings(root)
                  if applied_panel_sizing._opening_key(o) == key), None)
    if found is None:
        _pick = None            # the panel was laid out another way
    return found


# ---- The picture --------------------------------------------------------------

def blocks(root, opening_obj, part_obj):
    """The picture as inspector blocks, with the picked opening or stile
    / rail marked."""
    if not shown(root) or not openings(root):
        return []
    root_name = root.name
    marked = opening_obj.name if opening_obj is not None else ""
    if not marked and part_obj is not None:
        marked = part_obj.name

    def paint(shader, font_id, rect, mx, my, s):
        _paint(shader, font_id, rect, mx, my, s, root_name, marked)

    def hit(_context, rect, mx, my):
        _hit(rect, mx, my, root_name)
    out = [('canvas', {'height': CANVAS_H, 'paint': paint, 'hit': hit})]
    if not marked:
        out.append(('note', "Click an opening to change it"))
    elif opening_obj is not None and follows_base(opening_obj):
        out.append(('note', "Set by the panel's Beside Base Cabinet choice"))
    return out


def _layout(root_name, rect, s):
    root = bpy.data.objects.get(root_name)
    if root is None:
        return None
    frame = ip._Frame(root)
    box = frame.opening_box()
    if box is None:
        return None
    return root, frame, ip._View(rect, box, s)


def _opening_at(laid, mx, my):
    root, frame, view = laid
    for opening in openings(root):
        box = frame.region_box(opening)
        if box is None:
            continue
        x, y, w, h = view.rect(box)
        if x <= mx <= x + w and y <= my <= y + h:
            return opening
    return None


def _paint(shader, font_id, rect, mx, my, s, root_name, marked):
    draw_rect(shader, *rect, Theme.PANEL_BG)
    laid = _layout(root_name, rect, s)
    if laid is None:
        return
    root, frame, view = laid
    hover = _opening_at(laid, mx, my)
    labels, outline = [], None
    for opening in openings(root):
        box = frame.region_box(opening)
        if box is None:
            continue
        r = view.rect(box)
        empty = opening.face_frame_opening.front_type == 'NONE'
        draw_rect(shader, *r, EMPTY_FILL if empty else PANEL_FILL)
        if opening is hover:
            draw_rect(shader, *r, ip.BAR_HOVER)
        labels.append((r, label(opening),
                       Theme.TEXT_DIM if empty else FRONT_TEXT))
        if opening.name == marked:
            outline = r
    for part in frame_parts(root):
        box = frame.part_box(part)
        if box is None:
            continue
        r = view.rect(box, min_px=2.0 * s)
        draw_rect(shader, *r, FRAME_FILL)
        draw_rect_outline(shader, *r, ip.BAR_FILL)
        if part.name == marked:
            outline = r
    if outline is not None:
        x, y, w, h = outline
        draw_rect_outline(shader, x, y, w, h, ip.PICK_LINE)
        draw_rect_outline(shader, x + s, y + s, w - 2 * s, h - 2 * s,
                          ip.PICK_LINE)
    size = 10 * s
    for (x, y, w, h), text, color in labels:
        if w < 22 * s or h < size + 2 * s:
            continue
        text = fit_text(font_id, size, text, w - 4 * s)
        draw_text(font_id, x + (w - text_width(font_id, size, text)) / 2.0,
                  y + (h - size) / 2.0, size, color, text)


def _hit(rect, mx, my, root_name):
    """A press: the opening is picked on release, as the panel's buttons
    are, so the release never reaches the viewport behind."""
    from ...operators import options_panel
    laid = _layout(root_name, rect, ip._s())
    opening = _opening_at(laid, mx, my) if laid is not None else None
    options_panel._run_on_release(
        'hb_face_frame.pick_panel_opening',
        {'name': opening.name if opening is not None else ""})


class hb_face_frame_OT_pick_panel_opening(bpy.types.Operator):
    """Show this opening of the panel"""
    bl_idname = "hb_face_frame.pick_panel_opening"
    bl_label = "Pick Opening"
    bl_options = {'INTERNAL'}

    name: bpy.props.StringProperty(default="", options={'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        opening = bpy.data.objects.get(self.name) if self.name else None
        if opening is None or not opening.get(tff.TAG_OPENING_CAGE):
            return {'CANCELLED'}     # a press on nothing: just taken
        if not pick(context, opening):
            return {'CANCELLED'}
        ip._redraw(context)
        return {'FINISHED'}


def register():
    bpy.utils.register_class(hb_face_frame_OT_pick_panel_opening)


def unregister():
    try:
        bpy.utils.unregister_class(hb_face_frame_OT_pick_panel_opening)
    except RuntimeError:
        pass
