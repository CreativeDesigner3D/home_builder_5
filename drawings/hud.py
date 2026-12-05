"""The drawings preview's on-screen controls.

Three groups of buttons, drawn like the rest of the viewport HUD:

- down the left, the page list: each room, and the sheets of that room
  under it,
- a bar at the bottom centre: previous / next sheet, and the View,
  Sheet, Paper and Print menus that open upward from it (as Show
  Elevation's bar does), close,
- a small toolbar over the view that is selected on the sheet, with
  what can be done to that view (its scale, its place, its sections).

`layout(st, area)` is the one description of what is on screen: a list
of (id, rect, label, state) in region pixels, used both to draw and to
find what is under the cursor, so the two can never disagree.
"""

import blf
import gpu
from gpu_extras.batch import batch_for_shader

from .. import hb_gpu_ui
from ..hb_gpu_draw import (draw_glyphs, draw_lines, draw_round_rect,
                           draw_round_rect_outline, draw_soft_shadow,
                           get_visible_window_bounds, point_in_rect)
from . import sheets

Theme = hb_gpu_ui.Theme
SELECTED = (0.20, 0.52, 0.95, 1.0)
HOVERED = (0.20, 0.52, 0.95, 0.45)
FONT = 12.0
BUTTON = 28.0
GAP = 3.0

# What each button says when the cursor rests on it.
HINTS = {
    'PREV': "Previous sheet", 'NEXT': "Next sheet",
    'FIT': "Fit the sheet in the view",
    'REFRESH': "Read the model again",
    'PRINT': "Write the sheets to a PDF and open it",
    'RESET': "Put every sheet back to the automatic layout",
    'CLOSE': "Back to the 3D model",
    'PRINT_CHOSEN': "Write the ticked sheets to a PDF and open it",
    'CHOOSE_CANCEL': "Back without printing",
    'MOVE_TO': "Then click the sheet in the page list to move this view to",
    'SEND_BACK': "Put this view back on the sheet it came from",
    'SCALE_DOWN': "Draw this view at the next smaller scale",
    'SCALE_UP': "Draw this view at the next larger scale",
    'HOME': "Put this view back where the layout placed it",
    'ADD_CUT': "Then click on the elevation where the section should cut",
    'REMOVE': "Take this section off the drawings",
    'TOGETHER': "Keep this wall's sections on its elevation's sheet, "
                "or on sheets of their own",
    'ADD_NOTE': "Then click on the view where the note should go",
    'NOTE_EDIT': "Type this note again",
    'NOTE_LEADER': "Point this note at something, or take its leader off",
    'NOTE_REMOVE': "Take this note off the drawing",
    'ADD_DIM': "Click two points on the view, then where the dimension "
               "line goes",
    'DIM_REMOVE': "Take this dimension off the drawing",
    'CROP': "Then drag a box round the part of this view to keep",
    'UNCROP': "Show all of this view again",
}


def _s():
    try:
        return hb_gpu_ui.scale()
    except Exception:
        return 1.0


def _wide(label, s, pad=22.0):
    blf.size(0, FONT * s)
    return blf.dimensions(0, label)[0] + pad * s


def _row(items, x_centre, y, s):
    """Lay (id, label, width, state) out in a row centred on x_centre."""
    total = sum(w for _i, _l, w, _st in items) + GAP * s * (len(items) - 1)
    x = x_centre - total / 2.0
    out = []
    for ident, label, w, state in items:
        out.append((ident, (x, y, w, BUTTON * s), label, state))
        x += w + GAP * s
    return out


def selected_item(st):
    """The placed view that is selected, on the sheet on show."""
    key = st.get('selected')
    placed = st.get('placed') or []
    if not key or st['page'] >= len(placed):
        return None
    return next((it for it in placed[st['page']] if it['key'] == key), None)


def view_rect(st, item):
    """A placed view's box in region pixels (x, y, w, h)."""
    rect = st.get('rect')
    if rect is None:
        return None
    x, y, f = rect
    bx0, by0, bx1, by1 = item['box']
    return (x + bx0 * f, y + by0 * f, (bx1 - bx0) * f, (by1 - by0) * f)


def _bar(st, bounds, scene, s):
    xmin, xmax, ymin, _ymax = bounds
    count = len(st.get('compiled') or ())
    names = st.get('names') or []
    title = "No sheets"
    if count:
        name = names[st['page']] if st['page'] < len(names) else ""
        rooms = st.get('rooms') or []
        if len(set(rooms)) > 1 and st['page'] < len(rooms):
            name = f"{rooms[st['page']]} - {name}"
        title = f"{st['page'] + 1} of {count}   {name}".rstrip()
    items = []
    if count > 1:
        items.append(('PREV', None, BUTTON * s, None))
    items.append(('TITLE', title, _wide(title, s, 28.0), 'TITLE'))
    if count > 1:
        items.append(('NEXT', None, BUTTON * s, None))
    if st.get('choosing') is not None:
        # Picking the sheets to print: the page list ticks them.
        n = len(st['choosing'])
        label = "Print 1 Sheet" if n == 1 else f"Print {n} Sheets"
        items.append(('PRINT_CHOSEN', label, _wide(label, s), 'ON'))
        items.append(('CHOOSE_CANCEL', "Cancel", _wide("Cancel", s), None))
        return _row(items, (xmin + xmax) / 2.0, ymin + 16 * s, s)
    for key, label in BAR_MENUS:
        if menu_items(st, scene, key):
            items.append(('MENU:' + key, label, _wide(label, s) + 12 * s,
                          'ON' if st.get('menu') == key else None))
    items.append(('CLOSE', "Close", _wide("Close", s), None))
    return _row(items, (xmin + xmax) / 2.0, ymin + 16 * s, s)


LIST_W = 190.0              # the page list down the left
ROW_H = 24.0
HEAD_H = 26.0


def list_width(st):
    """Pixels the page list takes from the left of the view, gap
    included: none when there is only one sheet."""
    if len(st.get('names') or ()) < 2:
        return 0.0
    return (LIST_W + 20.0) * _s()


def _fit_label(label, room, s):
    blf.size(0, FONT * s)
    if blf.dimensions(0, label)[0] <= room:
        return label
    while label and blf.dimensions(0, label + "...")[0] > room:
        label = label[:-1]
    return label + "..."


def _pages(st, bounds, s):
    """The page list: each room's name, the sheets of that room under
    it. It scrolls (st['list_scroll']) when the set is longer than the
    view, keeping the sheet on show in sight."""
    xmin, _xmax, ymin, ymax = bounds
    names = st.get('names') or []
    if len(names) < 2:
        return []
    rooms = st.get('rooms') or [''] * len(names)
    order = list(dict.fromkeys(rooms))
    x, w = xmin + 10 * s, LIST_W * s
    rows = []                   # (ident, label, height, state)
    for room in order:
        if len(order) > 1:
            rows.append((('ROOM', room), room.upper(), HEAD_H * s, 'HEAD'))
        for i, name in enumerate(names):
            if rooms[i] == room:
                state = 'ROW_ON' if i == st['page'] else 'ROW'
                if st.get('choosing') is not None:
                    state = 'CHECK_ON' if i in st['choosing'] else 'CHECK'
                rows.append((('TAB', i), f"{i + 1}   {name}", ROW_H * s,
                             state))
    top = ymax - 10 * s
    bottom = ymin + (BUTTON + 40) * s
    room = top - bottom
    total = sum(h for _i, _l, h, _st in rows)
    scroll = min(max(st.get('list_scroll', 0.0), 0.0),
                 max(0.0, total - room))
    # The sheet on show is kept in sight, unless the list was scrolled
    # since it came up.
    if st.get('list_page') != st['page']:
        st['list_page'], st['list_free'] = st['page'], False
    y = 0.0
    for ident, _label, h, state in rows:
        if state == 'ROW_ON' and not st.get('list_free'):
            if y < scroll:
                scroll = y
            elif y + h > scroll + room:
                scroll = y + h - room
        y += h
    st['list_scroll'] = scroll
    out = [('PANEL', (x - 4 * s, max(bottom, top - total) - 4 * s,
                      w + 8 * s, min(room, total) + 8 * s), None, 'LABEL')]
    y = top + scroll
    for ident, label, h, state in rows:
        y -= h
        if y < bottom - 1 or y + h > top + 1:
            continue
        pad = 10 * s
        out.append((ident, (x, y, w, h - 2 * s),
                    _fit_label(label, w - 2 * pad, s), state))
    return out


def sheet_info(st):
    """What the sheet on show says about itself (sheets.compose):
    {'kind', 'id', 'options': [(kind, label, shown)], 'preset',
    'renamed'}."""
    info = st.get('sheet_info') or []
    return (info[st['page']] or {}) if st.get('page', 0) < len(info) else {}


# The bar's menus, left to right: (key, label). A menu is on the bar
# when it has rows; its rows are menu_items'.
BAR_MENUS = (('VIEW', "View"), ('SHEET', "Sheet"), ('PAPER', "Paper"),
             ('PRINT', "Print"))
MENU_LINE = (None, "", "", None, False)


def _count(n):
    return "1 sheet" if n == 1 else f"{n} sheets"


def menu_items(st, scene, menu):
    """[(part, label, hint, check, enabled)] of a bar menu. `check` is
    True / False for a row that is ticked or not, None for an action;
    `part` is what a click on the row does, None for a line."""
    count = len(st.get('compiled') or ())
    info = sheet_info(st) if count else {}
    if menu == 'VIEW':
        rows = [('FIT', "Fit", "The whole sheet in the view", None, True),
                ('REFRESH', "Refresh", "Read the model again", None, True)]
        if scene is not None:
            rows += [MENU_LINE,
                     ('DECIMAL', "Decimal Inches",
                      "25.875\" instead of 25 7/8\", on every sheet",
                      sheets.em.show_option(scene, 'DECIMAL'), True),
                     ('TITLES', "View Titles",
                      "The bubble, name and scale under each view, on "
                      "every sheet", sheets.titles_shown(scene), True)]
        marked = [i for i in st.get('sheet_info') or () if i.get('has_marks')]
        if marked:
            rows.append(('MARKS_ALL', "Elevation Markers",
                         "On the plans of every sheet",
                         all(i.get('marks', True) for i in marked), True))
        if scene is not None and sheets.has_layout_edits(scene):
            rows += [MENU_LINE,
                     ('RESET', "Reset Layout",
                      "Every sheet of this room back to the automatic "
                      "layout", None, True)]
        return rows
    if menu == 'SHEET':
        if not info.get('id'):
            return []
        rows = [('SHOW:' + kind, label, "", shown, True)
                for kind, label, shown in info.get('options') or ()]
        if info.get('has_marks'):
            rows.append(('MARKS', "Elevation Markers",
                         "On the plan, pointing at each elevation",
                         bool(info.get('marks', True)), True))
        presets = sheets.SHEET_PRESETS.get(info.get('kind'), ())
        if presets:
            rows.append(MENU_LINE)
            rows += [('PRESET:' + name, label, "",
                      info.get('preset') == name, True)
                     for name, label, _hidden in presets]
        if rows:
            rows.append(MENU_LINE)
        rows += [('RENAME', "Rename Sheet...", "", None, True),
                 ('SHEET_UP', "Move Sheet Up", "", None, True),
                 ('SHEET_DOWN', "Move Sheet Down", "", None, True),
                 ('SHEET_ADD', "Add Blank Sheet",
                  "To move views onto", None, True)]
        if info.get('added'):
            rows.append(('SHEET_REMOVE', "Remove This Sheet",
                         "Its views go back where they came from", None,
                         True))
        else:
            rows.append(('SHEET_RESET', "Reset This Sheet",
                         "Its views and name back to the rule", None, True))
        return rows
    if menu == 'PAPER':
        if not info.get('id'):
            return []
        held = info.get('paper') or sheets.DEFAULT_PAPER
        rows = [('PAPER:' + key, label, "", held == key, True)
                for key, label in sheets.em.SHEET_PAPERS]
        rows += [MENU_LINE,
                 ('PAPER_ALL', "Use for Every Sheet",
                  "Every sheet of the set on " + sheets.em.paper_label(held),
                  None, count > 1)]
        return rows
    if menu == 'PRINT':
        if not count:
            return []
        rooms = st.get('rooms') or []
        room = rooms[st['page']] if st['page'] < len(rooms) else ""
        in_room = sum(1 for r in rooms if r == room)
        names = st.get('names') or []
        return [('PRINT:PAGE', "This Sheet",
                 names[st['page']] if st['page'] < len(names) else "",
                 None, True),
                ('PRINT:ROOM', "This Room",
                 f"{room}: {_count(in_room)}", None, in_room > 1),
                ('PRINT:ALL', "All Sheets",
                 f"The whole set: {_count(count)}", None, count > 1),
                MENU_LINE,
                ('PRINT:PICK', "Choose Sheets...",
                 "Tick the sheets to print in the page list", None,
                 count > 1)]
    return []


def _menu_layout(st, bounds, scene, bar, s):
    """The open menu standing on its bar button: [(part, rect, label,
    ('MENU', hint, check, enabled))] after the menu's own panel
    ('MENU_PANEL', rect, None, 'LABEL')."""
    menu = st.get('menu')
    button = next((rect for ident, rect, _l, _st in bar
                   if ident == 'MENU:' + str(menu)), None)
    items = menu_items(st, scene, menu) if menu else []
    if button is None or not items:
        return []
    pad = 6 * s

    def row_h(part, hint):
        return 9 * s if part is None else (38 * s if hint else 26 * s)
    lead = 22 * s if any(c is not None for _p, _l, _h, c, _e in items) \
        else 0.0
    blf.size(0, FONT * s)
    text_w = max(blf.dimensions(0, label)[0] for _p, label, *_r in items)
    blf.size(0, 10.5 * s)
    text_w = max([text_w] + [blf.dimensions(0, hint)[0]
                             for _p, _l, hint, *_r in items])
    w = max(button[2], lead + text_w + 2 * pad + 18 * s)
    h = sum(row_h(part, hint) for part, _l, hint, *_r in items) + 2 * pad
    xmin, xmax, _ymin, _ymax = bounds
    x = min(max(button[0], xmin + 8 * s), xmax - 8 * s - w)
    y = button[1] + button[3] + 6 * s
    out = [('MENU_PANEL', (x, y, w, h), None, 'LABEL')]
    top = y + h - pad
    for part, label, hint, check, enabled in items:
        rh = row_h(part, hint)
        top -= rh
        out.append((part, (x + pad, top, w - 2 * pad, rh), label,
                    ('MENU', hint, check, enabled, lead)))
    return out


def _draw_menu(shader, rows, hover, s):
    # The panel first, the rows over it (layout lists it last, so the
    # rows are found first under the cursor).
    rows = sorted(rows, key=lambda r: r[0] != 'MENU_PANEL')
    for ident, rect, label, state in rows:
        rx, ry, rw, rh = rect
        shader.bind()
        if ident == 'MENU_PANEL':
            draw_soft_shadow(shader, rx, ry, rw, rh, 8 * s)
            draw_round_rect(shader, rx, ry, rw, rh, 6 * s, Theme.PANEL_BG)
            continue
        _tag, hint, check, enabled, lead = state
        if ident is None:
            draw_lines(shader, [(rx + 6 * s, ry + rh / 2.0),
                                (rx + rw - 6 * s, ry + rh / 2.0)],
                       Theme.SEPARATOR)
            continue
        if enabled and hover == ident:
            draw_round_rect(shader, rx, ry, rw, rh, 4 * s,
                            Theme.ROW_HOVER_BG)
        cx = rx + 8 * s
        if check is not None:
            b = 13 * s
            by = ry + (rh - b) / 2.0
            if check:
                draw_round_rect(shader, cx, by, b, b, 3 * s, Theme.ACCENT_BG)
                draw_lines(shader, [
                    (cx + b * 0.22, by + b * 0.52),
                    (cx + b * 0.42, by + b * 0.30),
                    (cx + b * 0.42, by + b * 0.30),
                    (cx + b * 0.80, by + b * 0.74)], Theme.TEXT_PRIMARY)
            else:
                draw_round_rect_outline(shader, cx, by, b, b, 3 * s,
                                        Theme.TEXT_HEADER)
        cx = rx + 8 * s + lead
        blf.size(0, FONT * s)
        blf.color(0, *(Theme.TEXT_PRIMARY if enabled else Theme.TEXT_DIM))
        blf.position(0, cx, ry + (rh * 0.54 if hint else rh * 0.32), 0)
        draw_glyphs(0, label)
        if hint:
            blf.size(0, 10.5 * s)
            blf.color(0, *(Theme.TEXT_HEADER if enabled
                           else Theme.TEXT_DIM))
            blf.position(0, cx, ry + rh * 0.18, 0)
            draw_glyphs(0, hint)


LIST_STATES = ('HEAD', 'ROW', 'ROW_ON', 'CHECK', 'CHECK_ON')


def _draw_list(shader, listed, hover, s):
    """The page list's rows: the sheet on show lit, the room names
    small over their sheets, the text from the left."""
    for ident, (rx, ry, rw, rh), label, state in listed:
        hovered = hover == ident
        if state == 'ROW_ON':
            shader.bind()
            draw_round_rect(shader, rx, ry, rw, rh, 4 * s, Theme.ACCENT_BG)
        elif hovered:
            shader.bind()
            draw_round_rect(shader, rx, ry, rw, rh, 4 * s,
                            Theme.BTN_HOVER_BG)
        size = FONT * s * (0.85 if state == 'HEAD' else 1.0)
        blf.size(0, size)
        th = blf.dimensions(0, "Ag")[1]
        bright = hovered or state == 'ROW_ON'
        blf.color(0, *(Theme.TEXT_PRIMARY if bright else Theme.TEXT_NORMAL))
        pad = (8 if state == 'HEAD' else 14) * s
        if state in ('CHECK', 'CHECK_ON'):
            # A box, filled when the view is on the sheet.
            b = 10 * s
            bx, by = rx + pad, ry + (rh - b) / 2.0
            shader.bind()
            if state == 'CHECK_ON':
                draw_round_rect(shader, bx, by, b, b, 2 * s, SELECTED)
                draw_lines(shader, [(bx + 2 * s, by + 5 * s),
                                    (bx + 4 * s, by + 2.5 * s),
                                    (bx + 4 * s, by + 2.5 * s),
                                    (bx + 8 * s, by + 8 * s)],
                           (1.0, 1.0, 1.0, 1.0))
            else:
                draw_round_rect_outline(shader, bx, by, b, b, 2 * s,
                                        Theme.BTN_BORDER)
            pad += b + 8 * s
        y = ry + (rh - th) / 2.0 + 1
        if state == 'HEAD':
            y = ry + 4 * s
        blf.position(0, rx + pad, y, 0)
        draw_glyphs(0, label)


def over_list(st, area, mx, my):
    """True when (mx, my) is over the page list."""
    for ident, rect, _label, _state in _pages(
            st, get_visible_window_bounds(area), _s()):
        if ident == 'PANEL':
            return point_in_rect(mx, my, rect)
    return False


def selected_note(st):
    """The note that is selected, on the sheet on show."""
    sel = st.get('note_sel')
    notes = st.get('notes') or []
    if not sel or st['page'] >= len(notes):
        return None
    return next((n for n in notes[st['page']]
                 if n['view']['key'] == sel[0] and n['index'] == sel[1]),
                None)


def selected_dim(st):
    """The added dimension that is selected, on the sheet on show."""
    sel = st.get('dim_sel')
    dims = st.get('dims') or []
    if not sel or st['page'] >= len(dims):
        return None
    return next((d for d in dims[st['page']]
                 if d['view']['key'] == sel[0] and d['index'] == sel[1]),
                None)


def sheet_rect(st, box):
    """A box in sheet points as (x, y, w, h) in region pixels."""
    rect = st.get('rect')
    if rect is None:
        return None
    x, y, f = rect
    return (x + box[0] * f, y + box[1] * f, (box[2] - box[0]) * f,
            (box[3] - box[1]) * f)


def _note_tools(st, bounds, s):
    entry = selected_note(st)
    box = sheet_rect(st, entry['box']) if entry else None
    if box is None or st.get('typing'):
        return []
    leader = "Remove Leader" if entry.get('tip') else "Add Leader"
    items = [('NOTE_EDIT', "Edit Text", _wide("Edit Text", s), None),
             ('NOTE_LEADER', leader, _wide(leader, s),
              'ON' if st.get('pick') == 'TIP' else None),
             ('NOTE_REMOVE', "Remove Note", _wide("Remove Note", s), None)]
    xmin, xmax, ymin, ymax = bounds
    total = sum(w for _i, _l, w, _st in items) + GAP * s * (len(items) - 1)
    cx = min(max(box[0] + box[2] / 2.0, xmin + total / 2.0 + 8 * s),
             xmax - total / 2.0 - 8 * s)
    y = min(box[1] + box[3] + 10 * s, ymax - (3 * BUTTON + 30) * s)
    return _row(items, cx, y, s)


def _dim_tools(st, bounds, s):
    entry = selected_dim(st)
    box = sheet_rect(st, entry['box']) if entry else None
    if box is None:
        return []
    items = [('DIM_REMOVE', "Remove Dimension",
              _wide("Remove Dimension", s), None)]
    xmin, xmax, ymin, ymax = bounds
    total = items[0][2]
    cx = min(max(box[0] + box[2] / 2.0, xmin + total / 2.0 + 8 * s),
             xmax - total / 2.0 - 8 * s)
    y = min(box[1] + box[3] + 10 * s, ymax - (3 * BUTTON + 30) * s)
    return _row(items, cx, y, s)


def _tools(st, bounds, scene, s):
    """The toolbar of the selected view, over the view."""
    if st.get('dim_sel'):
        return _dim_tools(st, bounds, s)
    if st.get('note_sel'):
        return _note_tools(st, bounds, s)
    item = selected_item(st)
    box = view_rect(st, item) if item else None
    if box is None:
        return []
    items = []
    n = item.get('n')
    if n in sheets.SCALE_TEXT:
        text = sheets.SCALE_TEXT[n] + " = 1'"
        items += [('SCALE_DOWN', "-", BUTTON * s, None),
                  ('SCALE', text, _wide(text, s, 16.0), 'LABEL'),
                  ('SCALE_UP', "+", BUTTON * s, None)]
    kept = sheets.edits(scene) if scene is not None else None
    if kept and item['key'] in kept['moved']:
        items.append(('HOME', "Reset Position",
                      _wide("Reset Position", s), None))
    wall = item.get('wall')
    # An island's side is drawn as a wall but has no sections to cut.
    if getattr(sheets.em.wall_object(wall or ''), 'is_stand_in', False):
        wall = None
    if item['kind'] == 'ELEVATION' and wall:
        items.append(('ADD_CUT', "+ Section", _wide("+ Section", s),
                      'ON' if st.get('pick') == 'CUT' else None))
    if item['kind'] == 'SECTION':
        items.append(('REMOVE', "Remove Section",
                      _wide("Remove Section", s), None))
    if wall and item['kind'] in ('ELEVATION', 'SECTION') and kept is not None:
        label = ("Sections on Own Sheet" if kept['together'].get(wall)
                 else "Sections on This Sheet")
        if item['kind'] == 'SECTION' and not kept['together'].get(wall):
            label = "Sections with Elevation"
        items.append(('TOGETHER', label, _wide(label, s), None))
    if item.get('k') and item.get('origin'):
        items.append(('ADD_NOTE', "+ Note", _wide("+ Note", s),
                      'ON' if st.get('pick') == 'NOTE' else None))
        items.append(('ADD_DIM', "+ Dimension", _wide("+ Dimension", s),
                      'ON' if st.get('pick') == 'DIM' else None))
    if item.get('k'):
        items.append(('CROP', "Crop", _wide("Crop", s),
                      'ON' if st.get('pick') == 'CROP' else None))
    if item.get('cropped'):
        items.append(('UNCROP', "Remove Crop", _wide("Remove Crop", s),
                      None))
    if item['kind'] in sheets.MOVABLE and len(st.get('names') or ()) > 1:
        items.append(('MOVE_TO', "Move to Sheet", _wide("Move to Sheet", s),
                      'ON' if st.get('pick') == 'MOVE_TO' else None))
        if item.get('guest'):
            items.append(('SEND_BACK', "Back to Its Sheet",
                          _wide("Back to Its Sheet", s), None))
    if not items:
        return []
    xmin, xmax, ymin, ymax = bounds
    bx, by, bw, bh = box
    total = sum(w for _i, _l, w, _st in items) + GAP * s * (len(items) - 1)
    cx = min(max(bx + bw / 2.0, xmin + total / 2.0 + 8 * s),
             xmax - total / 2.0 - 8 * s)
    top_limit = ymax - (BUTTON + 20) * s
    y = by + bh + 10 * s
    if y > top_limit:
        y = max(ymin + (BUTTON + 30) * s, min(top_limit, by + bh - 40 * s))
    return _row(items, cx, y, s)


def layout(st, area, scene=None):
    if area is None:
        return []
    s = _s()
    bounds = get_visible_window_bounds(area)
    # The page list last: hit() takes the first thing under the cursor,
    # and its panel stands behind its rows.
    pages = _pages(st, bounds, s)
    bar = _bar(st, bounds, scene, s)
    # The open menu first: it stands over everything else.
    menu = _menu_layout(st, bounds, scene, bar, s)
    return (menu[1:] + menu[:1] + [p for p in pages if p[0] != 'PANEL']
            + bar + _tools(st, bounds, scene, s)
            + [p for p in pages if p[0] == 'PANEL'])


def hit(st, area, scene, mx, my):
    """The id of the button at a region point, or None. Labels (the
    sheet's name, the scale's text) are not buttons."""
    for ident, rect, _label, state in layout(st, area, scene):
        if isinstance(state, tuple):
            if point_in_rect(mx, my, rect):
                return ident if ident and state[3] else 'LABEL'
            continue
        if state in ('TITLE', 'LABEL'):
            if point_in_rect(mx, my, rect):
                return 'LABEL'          # over the HUD, but nothing to press
            continue
        if point_in_rect(mx, my, rect):
            return ident
    return None


def _outline(shader, rect, color, width):
    x, y, w, h = rect
    gpu.state.line_width_set(width)
    shader.uniform_float('color', color)
    batch_for_shader(shader, 'LINE_LOOP', {'pos': [
        (x, y), (x + w, y), (x + w, y + h), (x, y + h)]}).draw(shader)
    gpu.state.line_width_set(1.0)


PROGRESS_FILL = (0.20, 0.52, 0.95, 1.0)
PROGRESS_SHEEN = (1.0, 1.0, 1.0, 0.22)


def _ellipsize(text, size, room):
    blf.size(0, size)
    if blf.dimensions(0, text)[0] <= room:
        return text
    while text and blf.dimensions(0, text + "…")[0] > room:
        text = text[:-1]
    return text + "…"


def draw_progress(st, region):
    """The reading under way, as a card in the middle of the viewport:
    a sheet glyph, what is being read, a bar filling sheet by sheet (a
    sliding band while the rooms are read and the count is not known),
    how far along, and that Esc gives up. What was on show before stays
    under it, dimmed."""
    import time
    loading = st.get('loading')
    if not loading:
        return
    s = _s()
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    shader.bind()
    if st.get('compiled'):
        draw_round_rect(shader, 0, 0, region.width, region.height, 1,
                        (0.0, 0.0, 0.0, 0.35))
    w, h = 400 * s, 126 * s
    x = round((region.width - w) / 2.0)
    y = round((region.height - h) / 2.0)
    pad = 20 * s
    draw_soft_shadow(shader, x, y, w, h, 12 * s, spread=14 * s, alpha=0.35)
    draw_round_rect(shader, x, y, w, h, 12 * s, Theme.PANEL_BG)
    draw_round_rect_outline(shader, x, y, w, h, 12 * s, Theme.PANEL_BORDER)
    # A sheet of paper, its corner folded over.
    gx, gw, gh = x + pad, 26 * s, 34 * s
    gy = y + h - pad - gh
    fold = 8 * s
    shader.bind()
    draw_round_rect(shader, gx, gy, gw, gh - fold, 2 * s,
                    (0.93, 0.94, 0.96, 1.0))
    draw_round_rect(shader, gx, gy, gw - fold, gh, 2 * s,
                    (0.93, 0.94, 0.96, 1.0))
    tri = batch_for_shader(shader, 'TRIS', {'pos': [
        (gx + gw - fold, gy + gh), (gx + gw - fold, gy + gh - fold),
        (gx + gw, gy + gh - fold)]})
    shader.uniform_float('color', (0.68, 0.72, 0.80, 1.0))
    tri.draw(shader)
    for k in range(3):
        ly = gy + gh - fold - (6 + 6 * k) * s
        draw_lines(shader, [(gx + 5 * s, ly),
                            (gx + gw - (5 + 6 * (k == 2)) * s, ly)],
                   (0.55, 0.60, 0.70, 1.0))
    tx = gx + gw + 14 * s
    room = x + w - pad - tx
    font = hb_gpu_ui.semibold_font()
    blf.size(font, 15 * s)
    blf.color(font, *Theme.TEXT_PRIMARY)
    blf.position(font, tx, gy + gh - 15 * s, 0)
    draw_glyphs(font, "Preparing drawings")
    label = _ellipsize(loading.get('label') or "", 11.5 * s, room)
    blf.size(0, 11.5 * s)
    blf.color(0, *Theme.TEXT_NORMAL)
    blf.position(0, tx, gy + 2 * s, 0)
    draw_glyphs(0, label)
    # The bar.
    bx, bw, bh = x + pad, w - 2 * pad, 6 * s
    by = y + 38 * s
    shader.bind()
    draw_round_rect(shader, bx, by, bw, bh, bh / 2.0, Theme.SCROLLBAR_TRACK)
    total, done = loading.get('total'), loading.get('done') or 0
    if total:
        frac = min(max(done / float(total), 0.0), 1.0)
        fw = max(bh, bw * frac)
        draw_round_rect(shader, bx, by, fw, bh, bh / 2.0, PROGRESS_FILL)
        draw_round_rect(shader, bx, by + bh / 2.0, fw, bh / 2.0, bh / 4.0,
                        PROGRESS_SHEEN)
        right = f"{done} of {total} sheets  ·  {round(frac * 100)}%"
    else:
        # The count is not known yet: a band slides along the track.
        band = bw * 0.28
        t = (time.perf_counter() * 0.6) % 1.0
        bx0 = bx + (bw + band) * t - band
        lo, hi = max(bx, bx0), min(bx + bw, bx0 + band)
        if hi - lo > 1.0:
            draw_round_rect(shader, lo, by, hi - lo, bh, bh / 2.0,
                            PROGRESS_FILL)
        right = "Reading the rooms"
    blf.size(0, 10.5 * s)
    blf.color(0, *Theme.TEXT_HEADER)
    blf.position(0, bx, y + 16 * s, 0)
    draw_glyphs(0, "Esc to cancel")
    rw = blf.dimensions(0, right)[0]
    blf.position(0, bx + bw - rw, y + 16 * s, 0)
    draw_glyphs(0, right)


def draw(st, area, scene):
    """Outlines of the hovered and selected views, then the buttons."""
    s = _s()
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    shader.bind()
    placed = st.get('placed') or []
    on_sheet = placed[st['page']] if st['page'] < len(placed) else []
    hover_key = st.get('hover_view')
    for item in on_sheet:
        rect = view_rect(st, item)
        if rect is None:
            continue
        pad = 5 * s
        grown = (rect[0] - pad, rect[1] - pad, rect[2] + 2 * pad,
                 rect[3] + 2 * pad)
        if item['key'] == st.get('selected'):
            _outline(shader, grown, SELECTED, 2.0)
        elif item['key'] == hover_key and not st.get('move'):
            _outline(shader, grown, HOVERED, 1.0)
    # The selected note: its text boxed, a handle on its leader's tip.
    entry = selected_note(st)
    if entry is not None and not st.get('typing'):
        rect = sheet_rect(st, entry['box'])
        if rect is not None:
            pad = 3 * s
            _outline(shader, (rect[0] - pad, rect[1] - pad,
                              rect[2] + 2 * pad, rect[3] + 2 * pad),
                     SELECTED, 2.0)
        if entry.get('tip'):
            x, y, f = st['rect']
            tx, ty = x + entry['tip'][0] * f, y + entry['tip'][1] * f
            h = 4 * s
            shader.bind()
            draw_round_rect(shader, tx - h, ty - h, 2 * h, 2 * h, h,
                            SELECTED)
    dim = selected_dim(st)
    if dim is not None:
        rect = sheet_rect(st, dim['box'])
        if rect is not None:
            _outline(shader, rect, SELECTED, 2.0)
    if st.get('pick') == 'DIM' and st.get('rect'):
        _draw_dim_draft(shader, st, scene, s)
    drag = st.get('crop_drag')
    if drag and st.get('rect'):
        x, y, f = st['rect']
        (ax, ay), (bx, by) = drag['a'], drag['b']
        shader.bind()
        draw_round_rect(shader, x + min(ax, bx) * f, y + min(ay, by) * f,
                        abs(bx - ax) * f, abs(by - ay) * f, 0,
                        (0.20, 0.52, 0.95, 0.08))
        _outline(shader, (x + min(ax, bx) * f, y + min(ay, by) * f,
                          abs(bx - ax) * f, abs(by - ay) * f), SELECTED, 1.5)
    typing = st.get('typing')
    if typing and st.get('rect'):
        _draw_typing(shader, st, typing, s)
    parts = layout(st, area, scene)
    hover = st.get('hover')
    menu = [p for p in parts if p[0] == 'MENU_PANEL'
            or isinstance(p[3], tuple)]
    parts = [p for p in parts if p not in menu]
    for ident, rect, _label, _state in parts:
        if ident == 'PANEL':
            shader.bind()
            draw_soft_shadow(shader, *rect, 6 * s)
            draw_round_rect(shader, *rect, 6 * s, Theme.BTN_BG)
    parts = [p for p in parts if p[0] != 'PANEL']
    listed = [p for p in parts if p[3] in LIST_STATES]
    parts = [p for p in parts if p[3] not in LIST_STATES]
    _draw_list(shader, listed, hover, s)
    # One soft shadow under each row of buttons.
    rows = {}
    for _ident, rect, _label, _state in parts:
        rows.setdefault(round(rect[1]), []).append(rect)
    for rects in rows.values():
        x0 = min(r[0] for r in rects)
        x1 = max(r[0] + r[2] for r in rects)
        draw_soft_shadow(shader, x0, rects[0][1], x1 - x0, rects[0][3],
                         6 * s)
    hint = None
    for ident, rect, label, state in parts:
        rx, ry, rw, rh = rect
        hovered = hover == ident and state not in ('TITLE', 'LABEL')
        if state in ('TITLE', 'ON'):
            bg = Theme.ACCENT_BG
        elif state == 'LABEL':
            bg = Theme.NEUTRAL_BG
        else:
            bg = Theme.BTN_HOVER_BG if hovered else Theme.BTN_BG
        shader.bind()
        draw_round_rect(shader, rx, ry, rw, rh, 5 * s, bg)
        if state is None or state == 'ON':
            draw_round_rect_outline(shader, rx, ry, rw, rh, 5 * s,
                                    Theme.BTN_BORDER)
        if ident in ('PREV', 'NEXT'):
            cx, cy = rx + rw / 2.0, ry + rh / 2.0
            a = 4 * s
            d = -1 if ident == 'PREV' else 1
            draw_lines(shader, [(cx - d * a * 0.6, cy + a),
                                (cx + d * a * 0.6, cy),
                                (cx + d * a * 0.6, cy),
                                (cx - d * a * 0.6, cy - a)],
                       Theme.GLYPH_HOVER if hovered else Theme.GLYPH)
        elif label:
            blf.size(0, FONT * s)
            tw = blf.dimensions(0, label)[0]
            th = blf.dimensions(0, "Ag")[1]
            bright = hovered or state in ('TITLE', 'ON')
            blf.color(0, *(Theme.TEXT_PRIMARY if bright
                           else Theme.TEXT_NORMAL))
            menu_button = isinstance(ident, str) and ident.startswith('MENU:')
            tx = rx + (rw - tw - (12 * s if menu_button else 0.0)) / 2.0
            blf.position(0, tx, ry + (rh - th) / 2.0 + 1, 0)
            draw_glyphs(0, label)
            if menu_button:
                # A small chevron: the menu opens upward.
                cx, cy = tx + tw + 9 * s, ry + rh / 2.0
                a = 3 * s
                shader.bind()
                draw_lines(shader, [(cx - a, cy - a * 0.5),
                                    (cx, cy + a * 0.5), (cx, cy + a * 0.5),
                                    (cx + a, cy - a * 0.5)],
                           Theme.TEXT_PRIMARY if bright
                           else Theme.TEXT_NORMAL)
        if hovered:
            key = ident if isinstance(ident, str) else None
            if key in HINTS:
                hint = (rect, HINTS[key])
    banner = None
    if st.get('typing'):
        banner = ("Type the note.  Enter: done   Shift+Enter: new line   "
                  "Esc: cancel")
    elif st.get('pick') == 'NOTE':
        banner = "Click on the view where the note should go"
    elif st.get('pick') == 'TIP':
        banner = "Click on what the note should point at"
    elif st.get('pick') == 'DIM':
        pending = st.get('dim_draft')
        count = len(pending['pts']) if pending else 0
        banner = ("Click the next point to carry the chain on   "
                  "Esc: start a new one" if pending and pending.get('chain')
                  else "Click where the dimension line goes  (beside: "
                  "height, above or below: width)" if count == 2
                  else "Click the %s point to measure  (it holds to line "
                       "ends)   Esc: done" % ("second" if count else "first"))
    elif st.get('pick') == 'CROP':
        banner = "Drag a box round the part of the view to keep   Esc: cancel"
    elif st.get('choosing') is not None:
        banner = "Tick the sheets to print in the page list   Esc: cancel"
    elif st.get('pick') == 'MOVE_TO':
        banner = "Click the sheet in the page list to move the view to   " \
                 "Esc: cancel"
    elif st.get('pick') == 'CUT':
        banner = "Click on the elevation where the section should cut"
    elif st.get('note'):
        banner = st['note']
    if banner:
        xmin, xmax, ymin, _ymax = get_visible_window_bounds(area)
        blf.size(0, 11 * s)
        tw = blf.dimensions(0, banner)[0]
        blf.color(0, *(Theme.TEXT_PRIMARY if st.get('pick')
                       or st.get('typing') else Theme.TEXT_NORMAL))
        blf.position(0, (xmin + xmax) / 2.0 - tw / 2.0,
                     ymin + (BUTTON + 26) * s, 0)
        draw_glyphs(0, banner)
    if menu:
        _draw_menu(shader, menu, hover, s)
    elif hint is not None:
        _draw_hint(shader, hint[0], hint[1], s, area)
    gpu.state.blend_set('NONE')


def _draw_hint(shader, rect, text, s, area):
    rx, ry, rw, rh = rect
    xmin, xmax, _ymin, ymax = get_visible_window_bounds(area)
    blf.size(0, 11 * s)
    tw = blf.dimensions(0, text)[0]
    th = blf.dimensions(0, "Ag")[1]
    w, h = tw + 14 * s, th + 10 * s
    x = min(max(rx + (rw - w) / 2.0, xmin + 4 * s), xmax - w - 4 * s)
    y = ry + rh + 6 * s
    if y + h > ymax:
        y = ry - h - 6 * s
    shader.bind()
    draw_soft_shadow(shader, x, y, w, h, 4 * s)
    draw_round_rect(shader, x, y, w, h, 4 * s, Theme.BTN_BG)
    blf.color(0, *Theme.TEXT_PRIMARY)
    blf.position(0, x + 7 * s, y + (h - th) / 2.0 + 1, 0)
    draw_glyphs(0, text)


def _draw_dim_draft(shader, st, scene, s):
    """The dimension being drawn: its points so far, a mark where the
    cursor holds to a line's end, and once both points are down the
    dimension itself, following the cursor, with its value."""
    x, y, f = st['rect']
    to_px = lambda p: (x + p[0] * f, y + p[1] * f)
    pending = st.get('dim_draft')
    pts = list(pending['pts']) if pending else []
    cursor, snapped = st.get('dim_cursor') or (None, False)
    shader.bind()
    h = 4 * s
    for p in pts:
        px, py = to_px(p)
        draw_round_rect(shader, px - h, py - h, 2 * h, 2 * h, h, SELECTED)
    if cursor is None:
        return
    cx, cy = to_px(cursor)
    if len(pts) < 2 and snapped:
        draw_round_rect_outline(shader, cx - h - 1, cy - h - 1, 2 * h + 2,
                                2 * h + 2, 1, SELECTED)
    chain = pending.get('chain') if pending else None
    if chain is not None and len(pts) == 1:
        # A chain carried on: the next dimension, from the last point
        # to the cursor, on the chain's line.
        pts = [pts[0], cursor]
        cursor = chain[0]
        cx, cy = to_px(cursor)
    elif len(pts) == 1:
        draw_lines(shader, [to_px(pts[0]), (cx, cy)], HOVERED)
        return
    if len(pts) != 2:
        return
    a, b = pts
    axis = chain[1] if chain is not None else sheets.dim_axis(a, b, cursor)
    (ax, ay), (bx, by) = to_px(a), to_px(b)
    if axis == 'V':
        segs = [(ax, ay), (cx, ay), (bx, by), (cx, by), (cx, ay), (cx, by)]
        tx, ty = cx + 6 * s, (ay + by) / 2.0
    else:
        segs = [(ax, ay), (ax, cy), (bx, by), (bx, cy), (ax, cy), (bx, cy)]
        tx, ty = (ax + bx) / 2.0, cy + 6 * s
    draw_lines(shader, segs, SELECTED)
    value = sheets.dim_value(a, b, axis)
    k = pending['k']
    try:
        from ..operators import elevation_mode as em
        text = em.format_length(scene, value / k) if scene else ""
    except Exception:
        text = ""
    if text:
        blf.size(0, 12 * s)
        tw = blf.dimensions(0, text)[0]
        blf.color(0, *SELECTED)
        blf.position(0, tx - (0 if axis == 'V' else tw / 2.0), ty, 0)
        draw_glyphs(0, text)


def _draw_typing(shader, st, typing, s):
    """The note being typed: a field on the sheet where it will stand,
    at the size it will print at this zoom."""
    x, y, f = st['rect']
    ax, ay = x + typing['at'][0] * f, y + typing['at'][1] * f
    size = max(9.0 * s, 6.5 * f)
    rows = (typing['text'] + "|").split('\n')
    blf.size(0, size)
    w = max(max(blf.dimensions(0, r)[0] for r in rows), 60 * s) + 12 * s
    step = size * 1.3
    h = step * len(rows) + 8 * s
    bx, by = ax - 6 * s, ay - h / 2.0
    shader.bind()
    draw_soft_shadow(shader, bx, by, w, h, 4 * s)
    draw_round_rect(shader, bx, by, w, h, 4 * s, (1.0, 1.0, 1.0, 1.0))
    draw_round_rect_outline(shader, bx, by, w, h, 4 * s, SELECTED)
    blf.color(0, 0.0, 0.0, 0.0, 1.0)
    for i, row in enumerate(rows):
        blf.position(0, bx + 6 * s, by + h - 4 * s - step * (i + 1)
                     + size * 0.3, 0)
        draw_glyphs(0, row)
