"""The list of suggestions under a text field while it is typed into.

A text field on a panel page asks for one with two keys in its dict:

    ('text', 'code', "Code", {
        'suggest': fn(owner, text) -> rows, best first,
        'suggest_pick': fn(owner, row)})

Each row is a dict: 'lead' (short, bold, at the left), 'text', and
'note' (dim, at the right); anything else in it is the caller's own and
comes back with the pick. fn is called with the text as it stands every
time it changes; with no text it returns everything there is.

The list opens with the first key typed, or the down arrow. The arrows
walk it, Enter or a click takes a row; with no row walked to, Enter
keeps what was typed, so the list never stands in the way of a value
that is not on it.

options_panel's typing operator drives this; the list draws from a
handler of its own, added as typing starts so it lies over the panels,
and gone when typing ends.
"""

import bpy
import gpu

from ..hb_gpu_draw import draw_rect, draw_text, point_in_rect
from ..hb_gpu_ui import (
    ScrollList,
    Theme,
    begin_clip,
    end_clip,
    fit_text,
    paint_frame,
    scale,
    semibold_font,
    text_width,
    vcenter_baseline,
)

# Unscaled px
ROW_H = 20
FONT = 10
PAD = 4
GAP = 8             # between a row's columns
MIN_W = 380
MAX_ROWS = 10       # shown at once; the rest scroll
LEAD_W = 90         # the widest the bold column gets

NO_MATCH = "No match - Enter keeps what you typed"

_state = None       # see start(); None while nothing is being suggested
_handle = None
# Where the field being typed into was painted this redraw, noted by the
# page's painter and used up by the list's: a field scrolled out of
# sight is not painted, and then neither is its list.
_anchor = None


def start(region, owner_fn, suggest, pick):
    """Begin suggesting for a field in `region`. owner_fn() -> the
    owner, built fresh each time."""
    global _state, _handle
    stop()
    _state = {
        'region': region.as_pointer() if region is not None else 0,
        'owner': owner_fn, 'suggest': suggest, 'pick': pick,
        'open': False, 'rows': [], 'at': -1, 'hover': -1,
        'list': ScrollList(bar_width=4, bar_pad=4, min_rows=1),
        'box': None, 'hits': [], 'follow': False,
    }
    _handle = bpy.types.SpaceView3D.draw_handler_add(
        _draw, (), 'WINDOW', 'POST_PIXEL')


def stop():
    global _state, _handle, _anchor
    _state = _anchor = None
    if _handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
        except Exception:
            pass
        _handle = None


def active():
    return _state is not None


def note_anchor(rect, clip):
    """The field's row as it was just painted; `clip` is what it was
    painted inside, or None."""
    global _anchor
    if clip is not None:
        mid = rect[1] + rect[3] / 2.0
        if not clip[1] <= mid <= clip[1] + clip[3]:
            return
    _anchor = rect


def search(text):
    """Fill the list for `text` and open it."""
    st = _state
    if st is None:
        return
    try:
        st['rows'] = list(st['suggest'](st['owner'](), text) or ())
    except Exception as ex:
        print('Home Builder: suggestions failed: %s' % ex)
        st['rows'] = []
    st['open'] = True
    st['at'] = st['hover'] = -1
    st['list'].offset = 0.0


def picked_row():
    """The row walked to with the arrows, or None."""
    st = _state
    if st is None or not st['open'] or not 0 <= st['at'] < len(st['rows']):
        return None
    return st['rows'][st['at']]


def take(owner, row):
    """Hand the row to the field's own pick."""
    _state['pick'](owner, row)


def key(event):
    """The arrow keys. True when the list used the event."""
    st = _state
    if (st is None or event.value != 'PRESS'
            or event.type not in {'UP_ARROW', 'DOWN_ARROW',
                                  'PAGE_UP', 'PAGE_DOWN'}):
        return False
    step = {'UP_ARROW': -1, 'DOWN_ARROW': 1, 'PAGE_UP': -MAX_ROWS,
            'PAGE_DOWN': MAX_ROWS}[event.type]
    if not st['open']:
        if step > 0:
            search("")
        return True
    n = len(st['rows'])
    if n:
        # Up from the first row goes back to the typing.
        at = st['at'] + step
        st['at'] = min(max(at, -1 if step == -1 else 0), n - 1)
        st['follow'] = True
    return True


def mouse(event):
    """One mouse event with its region position. None when it is not the
    list's; 'USED', or the row clicked."""
    st = _state
    if st is None or not st['open'] or st['box'] is None:
        return None
    mx, my = event.mouse_region_x, event.mouse_region_y
    over = point_in_rect(mx, my, st['box'])
    row = next((i for i, rect in st['hits'] if over
                and point_in_rect(mx, my, rect)), -1)
    if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
        changed = row != st['hover']
        st['hover'] = row
        return 'USED' if over or changed else None
    if not over:
        return None
    if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
        st['list'].scroll_by(-3 if event.type == 'WHEELUPMOUSE' else 3,
                             ROW_H * scale())
        return 'USED'
    if event.type == 'LEFTMOUSE':
        if event.value in {'PRESS', 'DOUBLE_CLICK'} and row >= 0:
            return st['rows'][row]
        return 'USED'
    return None


def box_rect(anchor, region_w, region_h, n, s):
    """(x, y, w, h) of the list: under the field, or over it where there
    is more room there."""
    w = min(max(anchor[2], MIN_W * s), region_w - 2 * PAD * s)
    x = min(max(anchor[0], PAD * s), region_w - w - PAD * s)
    want = min(max(n, 1), MAX_ROWS) * ROW_H * s + 2 * PAD * s
    gap = 2 * s
    below = anchor[1] - gap - PAD * s
    above = region_h - (anchor[1] + anchor[3]) - gap - PAD * s
    least = ROW_H * s + 2 * PAD * s
    if below >= want or below >= above:
        h = max(min(want, below), least)
        return (x, anchor[1] - gap - h, w, h)
    h = max(min(want, above), least)
    return (x, anchor[1] + anchor[3] + gap, w, h)


def _draw():
    global _anchor
    st = _state
    region = bpy.context.region
    if st is None or region is None or region.as_pointer() != st['region']:
        return
    anchor, _anchor = _anchor, None
    if anchor is None or not st['open']:
        st['box'], st['hits'] = None, []
        return
    try:
        _paint(st, anchor, region)
    except Exception as ex:
        print('Home Builder: suggestion list failed: %s' % ex)


def _paint(st, anchor, region):
    s = scale()
    rows = st['rows']
    box = box_rect(anchor, region.width, region.height, len(rows), s)
    st['box'], st['hits'] = box, []
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    paint_frame(shader, box, bg=Theme.PANEL_BG[:3] + (1.0,),
                border=Theme.BTN_BORDER)
    shader.bind()
    font, bold, size = 0, semibold_font(), FONT * s
    pad, row_h = PAD * s, ROW_H * s
    inner = (box[0] + pad, box[1] + pad, box[2] - 2 * pad, box[3] - 2 * pad)
    if not rows:
        draw_text(font, inner[0] + pad, vcenter_baseline(inner, font, size),
                  size, Theme.TEXT_HEADER,
                  fit_text(font, size, NO_MATCH, inner[2] - 2 * pad))
        gpu.state.blend_set('NONE')
        return
    lst = st['list']
    content_h = len(rows) * row_h
    list_h, _scrolls, bar = lst.measure(content_h, inner[3], row_h)
    if st['follow'] and st['at'] >= 0:
        lst.scroll_into_view(st['at'] * row_h, row_h, list_h)
    st['follow'] = False
    lst.clamp(content_h, list_h)
    top = inner[1] + inner[3]
    row_w = inner[2] - bar
    track, thumb = lst.bar_rects(inner[0], inner[2], top, list_h, content_h,
                                 row_h)
    if track is not None:
        draw_rect(shader, *track, Theme.SCROLLBAR_TRACK)
        draw_rect(shader, *thumb, Theme.SCROLLBAR_THUMB)
    lead_w = min(max(text_width(bold, size, str(r.get('lead', "")))
                     for r in rows), LEAD_W * s)
    prev = begin_clip(inner)
    try:
        for i, t, b in lst.visible(range(len(rows)), top, top - list_h,
                                   lambda _i: row_h):
            row = rows[i]
            rect = (inner[0], b, row_w, row_h)
            st['hits'].append((i, rect))
            if i == st['at']:
                draw_rect(shader, *rect, Theme.ACCENT_BG)
            elif i == st['hover']:
                draw_rect(shader, *rect, Theme.BTN_HOVER_BG)
            base = vcenter_baseline(rect, font, size)
            x = rect[0] + pad
            right = rect[0] + rect[2] - pad
            note = str(row.get('note', "") or "")
            if note:
                nw = text_width(font, size, note)
                draw_text(font, right - nw, base, size,
                          Theme.TEXT_NORMAL if i == st['at']
                          else Theme.TEXT_HEADER, note)
                right -= nw + GAP * s
            lead = str(row.get('lead', "") or "")
            if lead:
                draw_text(bold, x, base, size, Theme.TEXT_PRIMARY,
                          fit_text(bold, size, lead, lead_w))
                x += lead_w + GAP * s
            draw_text(font, x, base, size,
                      Theme.TEXT_PRIMARY if i in (st['at'], st['hover'])
                      else Theme.TEXT_NORMAL,
                      fit_text(font, size, str(row.get('text', "") or ""),
                               max(right - x, 1.0)))
            shader.bind()
    finally:
        end_clip(prev)
    gpu.state.blend_set('NONE')
