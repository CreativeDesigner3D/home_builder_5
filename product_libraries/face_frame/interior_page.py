"""The Interior page: an opening's interior, edited on a picture of it.

Picking a shelf, a roll-out box or any other interior part used to give
the part's size and a few of its menu commands; what the opening held,
and the way to change it, was in a dialog of lists. This page draws the
opening's interior instead -- the regions its fixed shelves and
divisions make, and the parts in each, where they are -- and lists what
the picked region holds below the picture: each item, its type (switch
it there), the few settings that matter for it, and a way to add more.

What the page edits is the region the pick sits in: the region itself,
the region an interior part stands in (parts all parent to the opening,
so that is worked out from where the part is), or the whole opening
when its interior is not split. Clicking a region in the picture picks
it. The data is the interior as it always was -- the opening's or the
region's interior_items -- so saved files, pricing and the drawings do
not change.

It is a page of the face frame card (selected_card), shown for an
interior part, an interior region, or an opening whose Interior page
was opened from its Opening page.
"""

import bpy
from mathutils import Matrix, Vector

from ... import hb_types
from ...hb_gpu_draw import draw_rect, draw_rect_outline, draw_text
from ...hb_gpu_ui import Theme, fit_text
from . import types_face_frame as tff
from . import solver_face_frame as solver

CANVAS_H = 170          # unscaled px
PAD = 8

# The opening whose Interior page is open from its Opening page (by name)
_shown_for = None
# The pick the item list was last lined up with, so a newly picked part
# selects its item once and a click in the list is not undone
_synced_pick = None
# What the page is on when that is not the active object: (anchor,
# opening, region, split) names. Region cages and splits are hidden, and
# Blender's viewport has no active object while a hidden one is active
# -- the inspector closed. So a visible object (the anchor) stays the
# pick and the page remembers the region or split; picking anything
# else in the viewport ends it.
_focus = None
# (split name, axis, px per metre) for the drag a press on a bar starts
_pending_drag = None

BAR_HIT_PX = 5          # unscaled: how near a bar a press takes it
MIN_REGION = 0.0508     # 2": the least a drag leaves either side

_SHELVES = ('ADJUSTABLE_SHELF', 'GLASS_SHELF', 'HALF_DEPTH_SHELF',
            'QUARTER_DEPTH_SHELF')

PART_FILL = (0.78, 0.66, 0.48, 0.95)        # wood
BAR_FILL = (0.55, 0.45, 0.32, 1.0)          # fixed shelves and divisions
BOX_FILL = (0.70, 0.58, 0.42, 0.85)         # roll-out / drawer boxes
OPENING_FILL = (0.10, 0.10, 0.11, 1.0)
PICK_LINE = (0.35, 0.80, 1.00, 1.0)
BAR_HOVER = (1.0, 1.0, 1.0, 0.45)


# ---- What the page is for ---------------------------------------------------

def is_interior_part(obj):
    return bool(obj is not None and obj.get('IS_FACE_FRAME_INTERIOR_PART'))


def opening_of(obj):
    while obj is not None:
        if obj.get(tff.TAG_OPENING_CAGE):
            return obj
        obj = obj.parent
    return None


def has_tree(opening):
    return any(c.get(tff.TAG_INTERIOR_SPLIT_NODE)
               or c.get(tff.TAG_INTERIOR_REGION) for c in opening.children)


def regions_of(opening):
    return [o for o in opening.children_recursive
            if o.get(tff.TAG_INTERIOR_REGION)]


def showing(opening):
    return opening is not None and opening.name == _shown_for


def show(opening_name):
    global _shown_for
    _shown_for = opening_name or None


def items_props(owner):
    """The property group holding `owner`'s interior_items, or None for
    a split opening (its items are on its regions)."""
    if owner is None:
        return None
    if owner.get(tff.TAG_INTERIOR_REGION):
        return owner.face_frame_interior_region
    if owner.get(tff.TAG_OPENING_CAGE) and not has_tree(owner):
        return owner.face_frame_opening
    return None


def owner_of(pick):
    """The region or opening whose interior the pick belongs to."""
    if pick is None:
        return None
    if pick.get(tff.TAG_INTERIOR_REGION) or pick.get(tff.TAG_OPENING_CAGE):
        return pick
    opening = opening_of(pick)
    if opening is None:
        return None
    if not has_tree(opening):
        return opening
    if pick.get('hb_part_role') in ('INTERIOR_FIXED_SHELF',
                                    'INTERIOR_DIVISION'):
        return opening          # a split itself: no one region
    frame = _Frame(opening)
    box = frame.part_box(pick)
    if box is None:
        return opening
    cx, cz = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    for region in regions_of(opening):
        r = frame.region_box(region)
        if r and r[0] <= cx <= r[2] and r[1] <= cz <= r[3]:
            return region
    return opening


# ---- Geometry, in the opening's front view ----------------------------------

class _Frame:
    """Boxes (x0, z0, x1, z1) in the opening's own X / Z."""

    def __init__(self, opening):
        self.opening = opening

    def _to_opening(self, obj):
        """`obj`'s matrix in the opening's space, from the local
        transforms: the region cages are hidden, and a hidden object's
        matrix_world is not kept current."""
        m = Matrix.Identity(4)
        while obj is not None and obj is not self.opening:
            m = obj.matrix_parent_inverse @ obj.matrix_basis @ m
            obj = obj.parent
        return m if obj is self.opening else None

    def _cage_box(self, obj):
        geo = hb_types.GeoNodeObject(obj)
        try:
            dx, dy, dz = (geo.get_input('Dim X'), geo.get_input('Dim Y'),
                          geo.get_input('Dim Z'))
        except Exception:
            return None
        m = self._to_opening(obj)
        if m is None:
            return None
        pts = [m @ Vector((x, y, z))
               for x in (0.0, dx) for y in (0.0, -dy) for z in (0.0, dz)]
        return _bounds(pts)

    def opening_box(self):
        geo = hb_types.GeoNodeObject(self.opening)
        try:
            dx, dz = geo.get_input('Dim X'), geo.get_input('Dim Z')
        except Exception:
            return None
        return (0.0, 0.0, dx, dz)

    def region_box(self, region):
        return self._cage_box(region)

    def part_box(self, part):
        if part.type not in ('MESH', 'CURVE', 'FONT'):
            return None
        m = self._to_opening(part)
        if m is None:
            return None
        pts = [m @ Vector(c) for c in part.bound_box]
        box = _bounds(pts)
        if box[2] - box[0] < 1e-5 and box[3] - box[1] < 1e-5:
            return None
        return box


def _bounds(pts):
    xs = [p.x for p in pts]
    zs = [p.z for p in pts]
    return (min(xs), min(zs), max(xs), max(zs))


def _tree_children(node):
    return sorted([c for c in node.children
                   if c.get(tff.TAG_INTERIOR_REGION)
                   or c.get(tff.TAG_INTERIOR_SPLIT_NODE)],
                  key=lambda c: c.get('hb_interior_child_index', 0))


def _node_size(node):
    return solver._read_interior_node_size(node)[0]


def splits_of(opening, obox):
    """Every split in the opening's tree, as dicts: node, axis, bar (the
    fixed shelf or division's box), box (the split's whole box) and its
    two children -- laid out as the cabinet lays the cages out."""
    out = []
    root = solver._interior_tree_root(opening)

    def walk(node, box):
        if not node.get(tff.TAG_INTERIOR_SPLIT_NODE):
            return
        kids = _tree_children(node)
        if len(kids) != 2:
            return
        sp = node.face_frame_interior_split
        t = sp.effective_thickness()
        a, b = _node_size(kids[0]), _node_size(kids[1])
        x0, z0, x1, z1 = box
        if sp.axis == 'H':
            bar = (x0, z0 + a, x1, z0 + a + t)
            boxes = ((x0, z0, x1, z0 + a),
                     (x0, z0 + a + t, x1, z0 + a + t + b))
        else:
            bar = (x0 + a, z0, x0 + a + t, z1)
            boxes = ((x0, z0, x0 + a, z1),
                     (x0 + a + t, z0, x0 + a + t + b, z1))
        out.append({'node': node, 'axis': sp.axis, 'bar': bar, 'box': box,
                    'children': kids})
        for kid, kbox in zip(kids, boxes):
            walk(kid, kbox)

    if root is not None and obox is not None:
        walk(root, obox)
    return out


def _split_entry(node):
    opening = opening_of(node)
    if opening is None:
        return None
    for sp in splits_of(opening, _Frame(opening).opening_box()):
        if sp['node'].name == node.name:
            return sp
    return None


def split_position(node):
    """A fixed shelf's bottom from the opening's bottom, or a division's
    left face from the opening's left side."""
    sp = _split_entry(node)
    if sp is None:
        return 0.0
    return sp['bar'][1] if sp['axis'] == 'H' else sp['bar'][0]


def _hold_spaces_before(node):
    """In a row with exact sizes in it, hold the spaces below / left of
    `node` as they stand: sharing the rest out again would move its part
    off the place it is being put."""
    axis = node.face_frame_interior_split.axis
    before, exact = [], False
    cur = node
    while True:
        kids = _tree_children(cur)
        exact = exact or any(k.get(tff.TAG_EXACT_SPACE) for k in kids)
        parent = cur.parent
        if (parent is None or not parent.get(tff.TAG_INTERIOR_SPLIT_NODE)
                or not parent.face_frame_interior_split.even_spacing
                or parent.face_frame_interior_split.axis != axis):
            break
        first = _tree_children(parent)[0]
        if first != cur:
            before.append(first)
        cur = parent
    if not exact:
        return
    with tff.suspend_recalc():
        for space in before:
            props = (space.face_frame_interior_region
                     if space.get(tff.TAG_INTERIOR_REGION)
                     else space.face_frame_interior_split)
            if not props.unlock_size:
                props.unlock_size = True


def set_first_size(node, size_a, total=None):
    """Give the lower / left side of `node` `size_a` and hold it; the
    other side takes the rest of the split's space."""
    kids = _tree_children(node)
    if len(kids) != 2:
        return
    _hold_spaces_before(node)
    props = [k.face_frame_interior_region if k.get(tff.TAG_INTERIOR_REGION)
             else k.face_frame_interior_split for k in kids]
    if total is None:
        total = props[0].size + props[1].size
    lo = min(MIN_REGION, total / 2.0)
    size_a = max(lo, min(total - lo, size_a))
    if props[1].unlock_size:
        props[1].unlock_size = False
    if abs(props[0].size - size_a) > 1e-6:
        props[0].size = size_a      # holds it, and rebuilds the cabinet
    elif not props[0].unlock_size:
        props[0].unlock_size = True


def set_split_position(node, value):
    sp = _split_entry(node)
    if sp is None:
        return
    origin = sp['box'][1] if sp['axis'] == 'H' else sp['box'][0]
    set_first_size(node, value - origin)


def split_label(node):
    return ("Fixed Shelf" if node.face_frame_interior_split.axis == 'H'
            else "Division")


def is_split_part(obj):
    return bool(obj is not None and obj.get('hb_part_role')
                in ('INTERIOR_FIXED_SHELF', 'INTERIOR_DIVISION'))


def split_of_part(part):
    """The split a fixed shelf or division part was built for."""
    opening = opening_of(part)
    if opening is None:
        return None
    frame = _Frame(opening)
    box = frame.part_box(part)
    if box is None:
        return None
    axis = 'H' if part.get('hb_part_role') == 'INTERIOR_FIXED_SHELF' else 'V'
    cx, cz = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    best = None
    for sp in splits_of(opening, frame.opening_box()):
        if sp['axis'] != axis:
            continue
        bx0, bz0, bx1, bz1 = sp['bar']
        if not (bx0 - 1e-3 <= cx <= bx1 + 1e-3
                and bz0 - 1e-3 <= cz <= bz1 + 1e-3):
            continue
        d = abs((bx0 + bx1) / 2.0 - cx) + abs((bz0 + bz1) / 2.0 - cz)
        if best is None or d < best[0]:
            best = (d, sp['node'])
    return best[1] if best else None


def part_of_split(node):
    """The fixed shelf or division part built for `node`, or None."""
    opening = opening_of(node)
    if opening is None:
        return None
    for part in _interior_parts(opening):
        if is_split_part(part) and split_of_part(part) is node:
            return part
    return None


def _bar_at(splits, view, mx, my, s):
    best = None
    tol = BAR_HIT_PX * s
    for sp in splits:
        x, y, w, h = view.rect(sp['bar'])
        if (x - tol <= mx <= x + w + tol and y - tol <= my <= y + h + tol):
            d = (abs(mx - (x + w / 2.0)) if sp['axis'] == 'V'
                 else abs(my - (y + h / 2.0)))
            if best is None or d < best[0]:
                best = (d, sp)
    return best[1] if best else None


def _interior_parts(opening):
    return [o for o in opening.children_recursive
            if is_interior_part(o) and o.visible_get()]


class _View:
    """Maps the opening's front view into the canvas rect."""

    def __init__(self, rect, box, s):
        rx, ry, rw, rh = rect
        pad = PAD * s
        w = max(box[2] - box[0], 1e-6)
        h = max(box[3] - box[1], 1e-6)
        self.k = min((rw - 2 * pad) / w, (rh - 2 * pad) / h)
        self.ox = rx + (rw - w * self.k) / 2.0 - box[0] * self.k
        self.oy = ry + (rh - h * self.k) / 2.0 - box[1] * self.k

    def rect(self, box, min_px=0.0):
        x0 = self.ox + box[0] * self.k
        y0 = self.oy + box[1] * self.k
        w = (box[2] - box[0]) * self.k
        h = (box[3] - box[1]) * self.k
        if w < min_px:
            x0 -= (min_px - w) / 2.0
            w = min_px
        if h < min_px:
            y0 -= (min_px - h) / 2.0
            h = min_px
        return (x0, y0, w, h)


# ---- The picture --------------------------------------------------------------

def _canvas(opening_name, owner_name, split_name=""):
    def paint(shader, font_id, rect, mx, my, s):
        _paint(shader, font_id, rect, mx, my, s, opening_name, owner_name,
               split_name)

    def hit(context, rect, mx, my):
        _hit(context, rect, mx, my, opening_name, owner_name)
    return {'height': CANVAS_H, 'paint': paint, 'hit': hit}


def _layout(opening_name, rect, s):
    opening = bpy.data.objects.get(opening_name)
    if opening is None:
        return None
    frame = _Frame(opening)
    obox = frame.opening_box()
    if obox is None:
        return None
    return opening, frame, obox, _View(rect, obox, s)


def _paint(shader, font_id, rect, mx, my, s, opening_name, owner_name,
           split_name=""):
    draw_rect(shader, *rect, Theme.PANEL_BG)
    laid = _layout(opening_name, rect, s)
    if laid is None:
        return
    opening, frame, obox, view = laid
    orect = view.rect(obox)
    draw_rect(shader, *orect, OPENING_FILL)
    regions = regions_of(opening) if has_tree(opening) else []
    splits = splits_of(opening, obox) if regions else []
    bar_hover = _bar_at(splits, view, mx, my, s)
    hover = (None if bar_hover is not None
             else _region_at(frame, view, regions, mx, my))
    for region in regions:
        box = frame.region_box(region)
        if box is None:
            continue
        r = view.rect(box)
        if region is hover:
            draw_rect(shader, *r, Theme.ROW_HOVER_BG)
        draw_rect_outline(shader, *r, Theme.PANEL_BORDER)
    # The parts, where they are: wood shelves, boxes, and the darker
    # fixed shelves and divisions that make the regions.
    for part in _interior_parts(opening):
        box = frame.part_box(part)
        if box is None:
            continue
        role = part.get('hb_part_role', '')
        if role in ('INTERIOR_FIXED_SHELF', 'INTERIOR_DIVISION'):
            color = BAR_FILL
        elif part.get('IS_DRAWER_BOX'):
            color = BOX_FILL
        else:
            color = PART_FILL
        r = view.rect(box, min_px=2.0 * s)
        draw_rect(shader, *r, color)
        if part.get('IS_DRAWER_BOX'):
            draw_rect_outline(shader, *r, BAR_FILL)
    # A bar under the cursor can be dragged or clicked: lit up. One
    # that builds no part is drawn as a line so it can still be found.
    for sp in splits:
        r = view.rect(sp['bar'], min_px=3.0 * s)
        if sp is bar_hover:
            draw_rect(shader, *r, BAR_HOVER)
        elif sp['node'].face_frame_interior_split.effective_thickness() <= 0:
            draw_rect(shader, *r, Theme.PANEL_BORDER)
    picked = next((sp for sp in splits if sp['node'].name == split_name),
                  None)
    if picked is not None:
        x, y, w, h = view.rect(picked['bar'], min_px=4.0 * s)
        draw_rect_outline(shader, x, y, w, h, PICK_LINE)
        draw_rect_outline(shader, x - s, y - s, w + 2 * s, h + 2 * s,
                          PICK_LINE)
        _paint_position(font_id, rect, picked, x, y, w, h, s)
    # The region (or the opening) the page is editing.
    owner = bpy.data.objects.get(owner_name) if owner_name else None
    if picked is None and owner is not None:
        box = (frame.region_box(owner) if owner.get(tff.TAG_INTERIOR_REGION)
               else obox)
        if box is not None:
            x, y, w, h = view.rect(box)
            # Two outlines, a pixel apart, for a line that reads as picked.
            draw_rect_outline(shader, x, y, w, h, PICK_LINE)
            draw_rect_outline(shader, x + s, y + s, w - 2 * s, h - 2 * s,
                              PICK_LINE)
    if regions and picked is None and (
            owner is None or not owner.get(tff.TAG_INTERIOR_REGION)):
        text = "Click a region, or drag a shelf or division"
        size = 11 * s
        draw_text(font_id, rect[0] + 6 * s, rect[1] + 5 * s, size,
                  Theme.TEXT_DIM, fit_text(font_id, size, text, rect[2] - 12 * s))


def _paint_position(font_id, rect, picked, x, y, w, h, s):
    """The picked split's From Bottom / From Left, beside it."""
    from ... import units
    try:
        us = bpy.context.scene.unit_settings
        value = split_position(picked['node'])
        text = units.unit_to_string(us, value)
    except Exception:
        return
    size = 11 * s
    if picked['axis'] == 'H':
        tx, ty = x + 6 * s, y + h + 4 * s
    else:
        tx, ty = x + w + 5 * s, y + 6 * s
    tx = min(tx, rect[0] + rect[2] - 60 * s)
    ty = min(ty, rect[1] + rect[3] - size - 2 * s)
    draw_text(font_id, tx, ty, size, PICK_LINE, text)


def _region_at(frame, view, regions, mx, my):
    best = None
    for region in regions:
        box = frame.region_box(region)
        if box is None:
            continue
        x, y, w, h = view.rect(box)
        if x <= mx <= x + w and y <= my <= y + h:
            if best is None or w * h < best[1]:
                best = (region, w * h)
    return best[0] if best else None


def _hit(context, rect, mx, my, opening_name, owner_name):
    """A press in the picture. What it does waits for the release, as
    the panel's buttons do, so the release is taken here and never
    reaches the viewport behind -- where it ran Blender's own click
    select and picked whatever was under the panel."""
    from ...operators import options_panel
    laid = _layout(opening_name, rect, _s())
    target = ""
    if laid is not None and has_tree(laid[0]):
        target = _press(laid, mx, my, owner_name)
        if target is None:
            return              # a bar: its drag takes the release
    options_panel._run_on_release('hb_face_frame.pick_interior',
                                  {'name': target})


def _press(laid, mx, my, owner_name):
    """The region a press picks ("" for none), or None when it started a
    drag of a bar."""
    opening, frame, obox, view = laid
    bar = _bar_at(splits_of(opening, obox), view, mx, my, _s())
    if bar is not None:
        # Drag it to move it; let go without moving to pick it.
        global _pending_drag
        _pending_drag = (bar['node'].name, bar['axis'], view.k)
        try:
            bpy.ops.hb_face_frame.drag_interior_split('INVOKE_DEFAULT')
        except Exception as ex:
            _pending_drag = None
            print('Home Builder: split drag failed: %s' % ex)
            return ""
        return None
    region = _region_at(frame, view, regions_of(opening), mx, my)
    if region is None or region.name == owner_name:
        return ""
    return region.name


def _s():
    from ...hb_gpu_ui import scale
    return scale()


def pick_split(context, node):
    """Pick a split: its part when it builds one, else the split itself
    as the page's focus."""
    part = part_of_split(node)
    if part is not None and part.visible_get():
        pick(context, part)
        return
    opening = opening_of(node)
    if opening is not None:
        focus(context, opening, split=node)


def _visible(context, obj):
    try:
        return (obj is not None
                and context.view_layer.objects.get(obj.name) is not None
                and obj.visible_get())
    except ReferenceError:
        return False


def _anchor(context, opening):
    """A visible object to stay the pick while the page is on a hidden
    region or split: the pick already made when it is one of this
    opening's, else the opening, a part in it, or its bay."""
    active = context.view_layer.objects.active
    if (_visible(context, active)
            and (active is opening or opening_of(active) is opening)):
        return active
    candidates = [opening]
    candidates += [o for o in opening.children_recursive
                   if is_interior_part(o)]
    candidates += list(opening.children_recursive)
    candidates.append(opening.parent)
    return next((o for o in candidates if _visible(context, o)), None)


def focus(context, opening, region=None, split=None, page='interior'):
    """Put the page on `region` or `split` of `opening` (neither: the
    opening's whole interior) without making the hidden cage active.
    page 'opening' is the Opening page of a hidden opening cage."""
    global _focus
    anchor = _anchor(context, opening)
    if anchor is None:
        # Nothing of the opening is visible: the cage it is, then.
        pick(context, region or opening)
        return
    pick(context, anchor)
    _focus = (anchor.name, opening.name,
              region.name if region is not None else "",
              split.name if split is not None else "", page)


def focused(context):
    """(opening, region or None, page) the page is on in place of the
    active object, or None when the focus is gone."""
    global _focus
    if not _focus:
        return None
    anchor, opening_name, region_name, _split, page = _focus
    active = context.view_layer.objects.active
    opening = bpy.data.objects.get(opening_name)
    if active is None or active.name != anchor or opening is None:
        _focus = None
        return None
    region = bpy.data.objects.get(region_name) if region_name else None
    if region_name and (region is None or opening_of(region) is not opening):
        region = None           # joined or gone: the opening's interior
    return opening, region, page


def _focused_split():
    if not _focus or not _focus[3]:
        return None
    return bpy.data.objects.get(_focus[3])


def pick(context, obj):
    """Make `obj` the pick, so the page follows it."""
    global _focus
    _focus = None
    view_layer = context.view_layer
    for o in context.selected_objects:
        try:
            o.select_set(False)
        except RuntimeError:
            pass
    try:
        obj.select_set(True)
    except RuntimeError:
        pass                    # a hidden cage: active is enough
    view_layer.objects.active = obj


# ---- The page -------------------------------------------------------------------

def _kind_items():
    from .props_hb_face_frame import Face_Frame_Interior_Item
    return Face_Frame_Interior_Item.INTERIOR_KIND_ITEMS


def kind_label(kind):
    return next((label for ident, label, _d in _kind_items()
                 if ident == kind), kind.replace('_', ' ').title())


def tray_shelf_label(it):
    """What the board over a set of tray dividers is called. In an upper
    it is a fixed shelf with storage above; in a base or tall cabinet
    the space it leaves above the trays is the roll storage."""
    obj = getattr(it, 'id_data', None)
    while obj is not None and not obj.get(tff.TAG_CABINET_CAGE):
        obj = obj.parent
    kind = obj.face_frame_cabinet.cabinet_type if obj is not None else ''
    return "Fixed Shelf Above" if kind == 'UPPER' else "Roll Storage"


def _summary(it):
    k = it.kind
    if k in _SHELVES:
        return "%d" % it.shelf_qty
    if k == 'ROLLOUT':
        n = len(it.rollout_boxes) or it.qty
        return "%d box%s" % (n, "" if n == 1 else "es")
    if k == 'PULLOUT_SHELF':
        return "%d" % it.qty
    if k == 'TRAY_DIVIDERS':
        return "%d" % it.tray_qty
    if k == 'ACCESSORY':
        return it.accessory_code or it.accessory_label
    return ""


def _item_label(it):
    if it.kind == 'ACCESSORY' and it.accessory_code:
        return it.accessory_label or it.accessory_code
    return kind_label(it.kind)


def _extra_nosing(o, prop='shelf_nosing_style'):
    from . import shelf_nosing
    return getattr(o, prop) in shelf_nosing.EXTRA_HEIGHT_STYLES


def _wide_nosing(o):
    from . import shelf_nosing
    return o.shelf_nosing_style in shelf_nosing.WIDTH_STYLES


def _render_kind(o):
    return tff.render_hint_kind(o.accessory_render) or ""


def _draw_divider_spaces(layout, item):
    """A divider accessory's spaces, sized like openings: unlock one to
    type its size, the locked ones share what is left."""
    n_spaces = min(item.accessory_qty + 1, len(item.divider_space_unlock))
    side = "Left" if item.divider_lengthwise else "Front"
    col = layout.column(align=True)
    for i in range(n_spaces):
        label = "Space %d" % (i + 1)
        if i == 0:
            label += " (%s)" % side
        unlocked = item.divider_space_unlock[i]
        row = col.row(align=True)
        field = row.row(align=True)
        field.enabled = unlocked
        field.prop(item, 'divider_space_sizes', index=i, text=label)
        row.prop(item, 'divider_space_unlock', index=i, text="",
                 icon='UNLOCKED' if unlocked else 'LOCKED')


def _item_fields(it, index=0, owner_name=""):
    """Every setting of an item, by its type -- all the interior dialog
    had, so the page is the one place an interior is edited."""
    f = [('enum', 'kind', "Type")]
    k = it.kind
    if k in _SHELVES:
        f += [
            ('bool', 'unlock_shelf_qty', "Set Count"),
            ('number', 'shelf_qty', "Shelves",
             {'when': lambda o: o.unlock_shelf_qty}),
            ('value', lambda o: "%d (auto)" % o.shelf_qty, "Shelves",
             {'when': lambda o: not o.unlock_shelf_qty}),
        ]
        if k not in ('HALF_DEPTH_SHELF', 'QUARTER_DEPTH_SHELF'):
            # Partial-depth shelves work out their own setback.
            f.append(('distance', 'shelf_setback', "Setback"))
        if k == 'GLASS_SHELF':
            f.append(('distance', 'glass_thickness', "Glass Thickness"))
        f += [
            ('distance', 'bottom_offset', "From Bottom"),
            ('enum', 'shelf_support', "Support"),
        ]
        if k != 'GLASS_SHELF':
            f += [
                ('enum', 'shelf_nosing_style', "Nosing"),
                ('distance', 'shelf_nosing_height', "Nosing Height",
                 {'when': _extra_nosing}),
                ('distance', 'shelf_nosing_width', "Nosing Width",
                 {'when': _wide_nosing}),
                ('actions', (("Apply Nosing to Room",
                              'hb_face_frame.apply_shelf_nosing_to_room',
                              {'index': index, 'target_name': owner_name},
                              None),), ""),
            ]
    elif k == 'PULLOUT_SHELF':
        f += [
            ('bool', 'unlock_qty', "Set Count"),
            ('number', 'qty', "Shelves", {'when': lambda o: o.unlock_qty}),
            ('value', lambda o: "%d (auto)" % o.qty, "Shelves",
             {'when': lambda o: not o.unlock_qty}),
            ('distance', 'pullout_thickness', "Thickness"),
            ('distance', 'distance_between', "Gap Between"),
            ('distance', 'bottom_gap', "Bottom Gap"),
            ('distance', 'item_setback', "Front Setback"),
            ('bool', 'hide_rollout_spacers', "Hide Spacer Ladders"),
            ('distance', 'rollout_spacer_height', "Ladder Height (0 = Full)",
             {'when': lambda o: not o.hide_rollout_spacers}),
        ]
    elif k == 'ROLLOUT':
        # The boxes themselves are listed above these (_rollout_blocks).
        f += [
            ('distance', 'distance_between', "Gap Between"),
            ('distance', 'bottom_gap', "Bottom Gap"),
            ('distance', 'item_setback', "Front Setback"),
            ('distance', 'rollout_depth', "Depth (0 = Auto)"),
            ('bool', 'hide_rollout_spacers', "Hide Spacer Ladders"),
            ('bool', 'rollout_bottom_fixed', "Bottom Box Fixed at Floor",
             {'when': lambda o: not o.hide_rollout_spacers}),
            ('distance', 'rollout_spacer_height', "Ladder Height (0 = Full)",
             {'when': lambda o: not o.hide_rollout_spacers}),
            ('bool', 'finger_scoop', "Finger Scoop"),
        ]
    elif k == 'TRAY_DIVIDERS':
        f += [
            ('number', 'tray_qty', "Dividers"),
            ('bool', 'tray_remove_shelf', "Remove " + tray_shelf_label(it)),
            ('distance', 'tray_opening_height', "Tray Divider Height",
             {'when': lambda o: not o.tray_remove_shelf}),
            ('distance', 'tray_divider_thickness', "Divider Thickness"),
            ('distance', 'tray_setback', "Setback"),
            ('distance', 'bottom_offset', "From Bottom"),
        ]
    elif k == 'VANITY_SHELVES':
        f += [
            ('distance', 'vanity_z', "Shelf Height"),
            ('distance', 'vanity_length', "Shelf Length"),
        ]
    elif k == 'CLOSET_ROD':
        f.append(('distance', 'rod_distance_from_top', "Distance From Top"))
    elif k == 'ACCESSORY':
        from . import accessory_models
        if it.accessory_code:
            f.append(('value', lambda o: o.accessory_code, "Code"))
        f += [
            ('text', 'accessory_label', "Label"),
            ('number', 'accessory_qty', "Quantity"),
            ('label', None, "This accessory is listed, not modeled",
             {'when': lambda o: not _render_kind(o)
              and accessory_models.model_for(o.accessory_code) is None}),
            ('enum', 'accessory_rack_side', "Rack Side",
             {'when': lambda o:
              accessory_models.has_rack_side(o.accessory_code)}),
            # A divider insert: its spaces and how far it crosses
            ('bool', 'divider_lengthwise', "Run Lengthwise",
             {'when': lambda o: _render_kind(o) == 'DIVIDER'}),
            ('native', 'divider_space_sizes', "Divider Space Sizes",
             {'when': lambda o: _render_kind(o) == 'DIVIDER',
              'draw': _draw_divider_spaces}),
            ('number', 'divider_span_from', "Cross From Space",
             {'when': lambda o: _render_kind(o) == 'DIVIDER'}),
            ('number', 'divider_span_to', "Cross To Space",
             {'when': lambda o: _render_kind(o) == 'DIVIDER'}),
            # Any other modeled insert: compartments and where it sits
            ('number', 'insert_slots', "Compartments (0 = Auto)",
             {'when': lambda o: _render_kind(o) in
              ('CUTLERY', 'TRAY', 'KNIFE_BLOCK')}),
        ]
        placed = lambda o: _render_kind(o) not in ('', 'DIVIDER')
        f += [
            ('enum', 'insert_half', "Place In", {'when': placed}),
            ('distance', 'insert_offset', "From Left (0 = Auto)",
             {'when': placed}),
            ('distance', 'insert_from_front', "From Front", {'when': placed}),
            ('distance', 'insert_width', "Width (0 = Auto)", {'when': placed}),
            ('distance', 'insert_depth', "Depth (0 = Auto)", {'when': placed}),
            ('distance', 'insert_height', "Height (0 = Auto)",
             {'when': placed}),
        ]
    else:
        from . import bar_storage
        if k in bar_storage.KINDS:
            # Sized from the opening by the catalog charts
            f.append(('label', None, "Auto-sized to the opening"))
    return tuple(f)


def _box_name(j, n):
    if n > 1 and j == 0:
        return "Top Box"
    if n > 1 and j == n - 1:
        return "Bottom Box"
    return "Box %d" % (j + 1)


def _rollout_blocks(context, it, item_index, owner):
    """A roll-out's boxes, top first as the stack numbers them: each
    with its height and a remove, Add Box, and the picked box's height
    (a standard size, or Custom to type one)."""
    from ...operators import options_panel
    from ... import units
    us = context.scene.unit_settings
    boxes = it.rollout_boxes
    n = len(boxes)
    out = []
    for j, box in enumerate(boxes):
        def click(j=j, it=it):
            it.rollout_boxes_index = j
        out.append(('list_row', {
            'key': ('rollout_box', owner.name, item_index, j),
            'text': _box_name(j, n),
            'summary': units.unit_to_string(us, box.height),
            'active': j == it.rollout_boxes_index,
            'click': click,
            'remove': ('hb_face_frame.remove_rollout_box',
                       {'item_index': item_index, 'box_index': j,
                        'target_name': owner.name}),
            'confirm': False,
        }))
    out.append(('actions', (
        _act("Add Box", 'hb_face_frame.add_rollout_box',
             {'item_index': item_index, 'target_name': owner.name}),
    )))
    j = it.rollout_boxes_index
    if 0 <= j < n:
        out.extend(options_panel.field_blocks(context, (
            ('enum', 'height_preset', "%s Height" % _box_name(j, n)),
            ('distance', 'height', "Custom Height",
             {'when': lambda o: o.height_preset == 'CUSTOM'}),
            ('enum', 'galley_top', "Top Opening"),
            ('bool', 'sink_duo', "U-Shaped Box"),
            ('distance', 'sink_duo_notch_width', "Notch Width",
             {'when': lambda o: o.sink_duo}),
            ('distance', 'sink_duo_notch_depth', "Notch Depth",
             {'when': lambda o: o.sink_duo}),
        ), boxes[j]))
    return out


def interior_summary(props):
    """One line for what an opening or region holds, or ""."""
    parts = []
    for it in props.interior_items:
        text = _item_label(it)
        extra = _summary(it)
        if extra and it.kind not in ('ACCESSORY',):
            text += " (%s)" % extra
        parts.append(text)
    return ", ".join(parts)


def _add_entries(owner_name):
    def entries(_context):
        out = []
        for ident, label, _d in _kind_items():
            if ident == 'ACCESSORY':
                continue        # Text, below with the catalog
            out.append((label, 'hb_face_frame.add_interior_item',
                        {'kind': ident, 'target_name': owner_name}))
        out.append(("", None, {}))
        out.append(("Text", 'hb_face_frame.add_interior_item',
                    {'kind': 'ACCESSORY', 'target_name': owner_name}))
        out.append(("Catalog Accessory...", 'hb_face_frame.add_interior_accessory',
                    {'target_name': owner_name, 'INVOKE': True}))
        return out
    return entries


def _act(label, op_id, kwargs=None, icon=None):
    return (label, op_id, dict(kwargs or {}), None, 1.0, icon)


def _sync_index(pick_obj, props):
    """A newly picked part selects the item that built it, once."""
    global _synced_pick
    if pick_obj is None or pick_obj.name == _synced_pick:
        return
    _synced_pick = pick_obj.name
    role = str(pick_obj.get('hb_part_role', '') or '')
    if not role or not is_interior_part(pick_obj):
        return
    for i, it in enumerate(props.interior_items):
        if (it.kind == role or role.startswith(it.kind)
                or it.kind.startswith(role.split('_')[0] + '_')):
            props.interior_items_index = i
            return


def _picked_split_node(opening, pick_obj):
    """The split the page is on: the picked fixed shelf or division's,
    or one picked in the picture that builds no part."""
    if is_split_part(pick_obj):
        return split_of_part(pick_obj)
    node = _focused_split()
    if pick_obj is None and node is not None and opening_of(node) is opening:
        return node
    return None


def _split_cmd(label, target, axis="", remove=False, icon=None):
    return _act(label, 'hb_face_frame.interior_page_split',
                {'target_name': target.name, 'axis': axis or 'H',
                 'remove': remove}, icon)


def _leaf_child(node):
    """A region directly under `node`: what remove_interior_split takes
    to name the split."""
    return next((c for c in _tree_children(node)
                 if c.get(tff.TAG_INTERIOR_REGION)), None)


def _split_blocks(context, node):
    from ...operators import options_panel
    sp = node.face_frame_interior_split
    kids = _tree_children(node)
    is_h = sp.axis == 'H'
    out = [('label', split_label(node))]
    # Where it sits, measured from the opening: type it, or drag.
    out.extend(options_panel.field_blocks(context, (
        ('distance', 'position', "From Bottom" if is_h else "From Left"),
    ), sp))
    names = ("Below", "Above") if is_h else ("Left", "Right")
    for kid, name in zip(kids, names):
        kp = (kid.face_frame_interior_region if kid.get(tff.TAG_INTERIOR_REGION)
              else kid.face_frame_interior_split)
        out.extend(options_panel.field_blocks(context, (
            ('distance', 'size', "Space %s" % name),
            ('bool', 'unlock_size', "Hold Space %s" % name),
        ), kp))
    fields = [
        ('bool', 'include_part', "Build %s" % split_label(node)),
        ('distance', 'divider_thickness', "Thickness",
         {'when': lambda o: o.include_part}),
    ]
    if is_h:
        # A face frame rail at the shelf replaces its nosing and setback
        shelf = lambda o: o.include_part and not o.add_face_frame
        fields += [
            ('distance', 'shelf_setback', "Setback", {'when': shelf}),
            ('enum', 'shelf_nosing_style', "Nosing", {'when': shelf}),
            ('distance', 'shelf_nosing_height', "Nosing Height",
             {'when': lambda o: shelf(o) and _extra_nosing(o)}),
            ('distance', 'shelf_nosing_width', "Nosing Width",
             {'when': lambda o: shelf(o) and _wide_nosing(o)}),
        ]
    fields += [
        ('bool', 'add_face_frame',
         "Face Frame Rail" if is_h else "Face Frame Stile"),
        ('distance', 'face_frame_width', "Face Frame Width",
         {'when': lambda o: o.add_face_frame}),
    ]
    out.extend(options_panel.field_blocks(context, tuple(fields), sp))
    out.append(('note', "Drag it in the picture to move it"))
    leaf = _leaf_child(node)
    row = []
    if leaf is not None:
        row.append(_split_cmd("Remove %s" % split_label(node), leaf,
                              remove=True, icon='delete'))
    for kid, name in zip(kids, names):
        if kid.get(tff.TAG_INTERIOR_REGION):
            row.append(_act("Space %s" % name, 'hb_face_frame.pick_interior',
                            {'name': kid.name}))
    if row:
        out.append(('actions', tuple(row)))
    return out


def _footer_row(opening):
    return ('actions', (
        _act("Opening", 'hb_face_frame.show_interior_page',
             {'opening_name': ""}),
        _act("More Options...", 'hb_face_frame.interior_options',
             {'opening_name': opening.name}),
    ))


def blocks(context, item):
    """The Interior page's blocks for a face frame card item."""
    from ...operators import options_panel
    _kind, _root, _bay, opening, pick_obj = item
    if opening is None:
        return []
    split = _picked_split_node(opening, pick_obj)
    owner = owner_of(pick_obj) if pick_obj is not None else opening
    props = None if split is not None else items_props(owner)
    out = [('canvas', _canvas(opening.name, owner.name if owner else "",
                              split.name if split is not None else ""))]
    if split is not None:
        out.extend(_split_blocks(context, split))
        out.append(('gap', None))
        out.append(_footer_row(opening))
        return out
    if props is None:
        out.append(('note', "This interior is split: click a region"))
        out.append(('gap', None))
        out.append(_footer_row(opening))
        return out
    _sync_index(pick_obj, props)
    if opening.face_frame_opening.front_type == 'DRAWER_FRONT':
        out.append(('actions', (
            _act("Drawer Interior...", 'hb_face_frame.drawer_interior'),)))
    where = "Region" if owner.get(tff.TAG_INTERIOR_REGION) else "Opening"
    out.append(('label', "In this %s" % where.lower()))
    items = props.interior_items
    if len(items) == 0:
        out.append(('note', "Nothing yet -- add something below"))
    for i, it in enumerate(items):
        def click(i=i, props=props):
            props.interior_items_index = i
        out.append(('list_row', {
            'key': ('interior', owner.name, i),
            'text': _item_label(it),
            'summary': _summary(it),
            'active': i == props.interior_items_index,
            'click': click,
            'remove': ('hb_face_frame.remove_interior_item',
                       {'index': i, 'target_name': owner.name}),
            'confirm': False,
        }))
    out.append(('actions', (
        _act("Shelves", 'hb_face_frame.add_interior_item',
             {'kind': 'ADJUSTABLE_SHELF', 'target_name': owner.name}),
        _act("Roll-outs", 'hb_face_frame.add_interior_item',
             {'kind': 'ROLLOUT', 'target_name': owner.name}),
        ("Add...", _add_entries(owner.name), None, None),
    )))
    idx = props.interior_items_index
    if 0 <= idx < len(items):
        it = items[idx]
        out.append(('gap', None))
        out.append(('label', _item_label(it)))
    if 0 <= idx < len(items) and items[idx].get(
            tff.FaceFrameCabinet.ROLLOUT_ABOVE_MARK):
        out.append(('note', "Rollouts above the drawer: right-click the "
                            "drawer box or a rollout to edit"))
    elif 0 <= idx < len(items):
        fields = _item_fields(it, idx, owner.name)
        # Type first, then a roll-out's boxes, then the rest
        out.extend(options_panel.field_blocks(context, fields[:1], it))
        if it.kind == 'ROLLOUT':
            out.extend(_rollout_blocks(context, it, idx, owner))
        out.extend(options_panel.field_blocks(context, fields[1:], it))
    # Split what is picked in two, or join it back to its neighbor.
    out.append(('gap', None))
    out.append(('label', "Split this %s" % where.lower()))
    row = [_split_cmd("Fixed Shelf", owner, 'H', icon='cab_split_h'),
           _split_cmd("Division", owner, 'V', icon='cab_split_v')]
    parent = owner.parent if owner.get(tff.TAG_INTERIOR_REGION) else None
    if parent is not None and parent.get(tff.TAG_INTERIOR_SPLIT_NODE):
        row.append(_split_cmd("Remove %s" % split_label(parent), owner,
                              remove=True, icon='delete'))
    out.append(('actions', tuple(row)))
    out.append(('actions', (
        _act("Pigeonholes...", 'hb_face_frame.add_interior_pigeonholes',
             {'target_name': owner.name}),)))
    out.append(('gap', None))
    out.append(_footer_row(opening))
    return out


# ---- Commands ----------------------------------------------------------------

class hb_face_frame_OT_show_interior_page(bpy.types.Operator):
    """Edit this opening's interior on a picture of it"""
    bl_idname = "hb_face_frame.show_interior_page"
    bl_label = "Interior"
    bl_options = {'INTERNAL'}

    opening_name: bpy.props.StringProperty(default="", options={'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        if self.opening_name:
            opening = bpy.data.objects.get(self.opening_name)
            if opening is None:
                return {'CANCELLED'}
            focus(context, opening)
        else:
            # Back to the Opening page of the opening on show
            found = focused(context)
            active = context.view_layer.objects.active
            opening = (found[0] if found else
                       opening_of(active) if active is not None else None)
            show(None)
            if opening is not None and _visible(context, opening):
                pick(context, opening)
            elif opening is not None:
                focus(context, opening, page='opening')
        for area in context.screen.areas if context.screen else ():
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class hb_face_frame_OT_pick_interior(bpy.types.Operator):
    """Pick this region of the interior"""
    bl_idname = "hb_face_frame.pick_interior"
    bl_label = "Pick Region"
    bl_options = {'INTERNAL'}

    name: bpy.props.StringProperty(default="", options={'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        obj = bpy.data.objects.get(self.name) if self.name else None
        if obj is None:
            return {'CANCELLED'}     # a press on nothing: just taken
        opening = opening_of(obj)
        if obj.get(tff.TAG_INTERIOR_REGION) and opening is not None:
            focus(context, opening, region=obj)
        else:
            pick(context, obj)
        _redraw(context)
        return {'FINISHED'}


class hb_face_frame_OT_interior_page_split(bpy.types.Operator):
    """Split this region with a fixed shelf or a division, or remove the
    split beside it, and keep the page on what is left"""
    bl_idname = "hb_face_frame.interior_page_split"
    bl_label = "Split Interior"
    bl_options = {'UNDO', 'INTERNAL'}

    target_name: bpy.props.StringProperty(default="", options={'SKIP_SAVE'})  # type: ignore
    axis: bpy.props.EnumProperty(
        items=(('H', "Fixed Shelf", ""), ('V', "Division", "")),
        default='H', options={'SKIP_SAVE'})  # type: ignore
    remove: bpy.props.BoolProperty(default=False, options={'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        target = bpy.data.objects.get(self.target_name)
        opening = opening_of(target) if target is not None else None
        if opening is None:
            self.report({'WARNING'}, "Pick an opening or region first")
            return {'CANCELLED'}
        before = {o.name for o in opening.children_recursive}
        if self.remove:
            result = bpy.ops.hb_face_frame.remove_interior_split(
                target_name=target.name)
        elif self.axis == 'H':
            result = bpy.ops.hb_face_frame.add_interior_fixed_shelf(
                target_name=target.name)
        else:
            result = bpy.ops.hb_face_frame.add_interior_division(
                target_name=target.name)
        if 'FINISHED' not in result:
            return {'CANCELLED'}
        new = [o for o in opening.children_recursive
               if o.name not in before]
        if self.remove:
            # The joined region, or the opening when the last split went
            leaf = next((o for o in new if o.get(tff.TAG_INTERIOR_REGION)),
                        None)
            focus(context, opening, region=leaf)
        else:
            # The new lower or left side, which holds what was there
            node = next((o for o in new
                         if o.get(tff.TAG_INTERIOR_SPLIT_NODE)), None)
            kids = _tree_children(node) if node is not None else []
            leaf = next((k for k in kids
                         if k.get(tff.TAG_INTERIOR_REGION)
                         and items_props(k) is not None
                         and len(items_props(k).interior_items)), None)
            leaf = leaf or (kids[0] if kids else None)
            if leaf is not None and leaf.get(tff.TAG_INTERIOR_REGION):
                focus(context, opening, region=leaf)
        _redraw(context)
        return {'FINISHED'}


class hb_face_frame_OT_drag_interior_split(bpy.types.Operator):
    """Drag a fixed shelf or division to move it; let go without moving
    to pick it. Esc or right-click puts it back"""
    bl_idname = "hb_face_frame.drag_interior_split"
    bl_label = "Move Interior Split"
    bl_options = {'UNDO', 'INTERNAL'}

    def invoke(self, context, event):
        global _pending_drag
        pending, _pending_drag = _pending_drag, None
        if pending is None:
            return {'CANCELLED'}
        self.split_name, self.axis, self.k = pending
        if not self._begin():
            return {'CANCELLED'}
        self.press = (event.mouse_x, event.mouse_y)
        self.dragging = False
        self.cancelled = False
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _begin(self):
        node = bpy.data.objects.get(self.split_name)
        if node is None or self.k <= 0:
            return False
        kids = _tree_children(node)
        if len(kids) != 2:
            return False
        self.kids = [k.name for k in kids]
        self.start = [solver._read_interior_node_size(k) for k in kids]
        self.total = self.start[0][0] + self.start[1][0]
        return True

    def _props(self, i):
        obj = bpy.data.objects.get(self.kids[i])
        if obj is None:
            return None
        return (obj.face_frame_interior_region
                if obj.get(tff.TAG_INTERIOR_REGION)
                else obj.face_frame_interior_split)

    def move_to(self, size_a):
        """Give the lower / left side `size_a`; the other side takes
        the rest."""
        node = bpy.data.objects.get(self.split_name)
        if node is None:
            return
        set_first_size(node, size_a, self.total)
        _redraw(bpy.context)

    def restore(self):
        for i in (0, 1):
            pr = self._props(i)
            if pr is None:
                continue
            size, unlock = self.start[i]
            pr.unlock_size = unlock
            pr.size = size
            pr.unlock_size = unlock

    def modal(self, context, event):
        if self.cancelled:
            # Put back; the button is still down, and its release is
            # taken here so it does not select in the viewport.
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                return {'CANCELLED'}
            return {'RUNNING_MODAL'}
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            dx = event.mouse_x - self.press[0]
            dy = event.mouse_y - self.press[1]
            delta = dx if self.axis == 'V' else dy
            if not self.dragging:
                if abs(delta) < 3:
                    return {'RUNNING_MODAL'}
                self.dragging = True
            self.move_to(self.start[0][0] + delta / self.k)
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if not self.dragging:
                node = bpy.data.objects.get(self.split_name)
                if node is not None:
                    pick_split(context, node)
                _redraw(context)
            return {'FINISHED'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            if self.dragging:
                self.restore()
            _redraw(context)
            self.cancelled = True
            return {'RUNNING_MODAL'}
        return {'RUNNING_MODAL'}


def _redraw(context):
    screen = getattr(context, 'screen', None)
    for area in screen.areas if screen else ():
        if area.type == 'VIEW_3D':
            area.tag_redraw()


classes = (hb_face_frame_OT_show_interior_page,
           hb_face_frame_OT_pick_interior,
           hb_face_frame_OT_interior_page_split,
           hb_face_frame_OT_drag_interior_split)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
