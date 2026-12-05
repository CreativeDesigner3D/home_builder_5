"""The drawing set: sheets of placed views, as plain data.

    {'sheets': [{'views': [{'kind': 'ELEVATION', 'wall': 'Wall.001'},
                           {'kind': 'PLAN', 'wall': 'Wall.001'}]},
                {'views': [{'kind': 'SECTION', 'wall': 'Wall.001',
                            'x': 0.66}]}]}

The set is made by rule each time it is asked for, so nothing has to be
created, kept in step or cleaned up, and a wall added to the room is on
the next sheet without anyone asking. What the user changes is kept as
a short list of edits laid over the rule (a view moved, a scale chosen,
a wall's section cuts, sections kept on their elevation's sheet), keyed
to the wall they belong to, so the edits survive the rule running again.

The composer turns a sheet into one Drawing: it gives each view its
room, lines views up on each other's anchors, and adds what belongs to
the sheet rather than to a view -- titles, the marks that point from
one view to another, the border.
"""

import json

from .. import hb_pdf
from ..operators import elevation_mode as em
from . import draft, island, scope, views
from .drawing import Drawing, crop as crop_drawing

PAPER = (17 * 72.0, 11 * 72.0)
DEFAULT_PAPER = 'TABLOID'      # the paper PAPER is, by the Page menu's keys
MARGIN = 18.0
SET_PROP = 'HB_DRAWING_SET'
SECTION_COLUMN = 285.0      # width a section takes with its dimensions
SECTIONS_A_SHEET = 4
SECTIONS_WITH_ELEVATION = 2
DETAILS_GAP = 12.0          # beside the column of detail cards
DETAILS_TOP = 54.0          # kept clear over and under it
ISO_WIDTH = 230.0           # the wall's 3D view over its detail cards
ISO_HEIGHT = 210.0
ISO_MIN_HEIGHT = 90.0       # less room than this and it is left off
PLAN_OVER = 24.0            # from the elevation's top up to its plan strip
SECTION_SCALES = ((12, '1"'),(16, '3/4"'), (24, '1/2"'), (32, '3/8"'))


# ---- Sheet furniture ---------------------------------------------------------
#
# What is on every sheet whatever it shows. Another add-on may draw its
# own (a title block): fn(page, context, sheet, width, height) returning
# the rectangle (x0, y0, x1, y1) left for the views, or None to leave the
# sheet to the one registered before it. `sheet` carries 'number',
# 'count' and the sheet's own data.

_furniture = []


def register_sheet_furniture(fn):
    if fn not in _furniture:
        _furniture.append(fn)


def unregister_sheet_furniture(fn):
    if fn in _furniture:
        _furniture.remove(fn)


def _plain_furniture(page, context, sheet, width, height):
    page.stroke_color(draft.INK)
    page.line_width(1.0)
    page.rect(MARGIN, MARGIN, width - 2 * MARGIN, height - 2 * MARGIN,
              stroke=True)
    label = (f"{context.scene.name}   -   SHEET {sheet['number']} "
             f"OF {sheet['count']}")
    page.fill_color(draft.INK)
    page.text(width - MARGIN - 8.0 - hb_pdf.text_width(label, 7.0),
              MARGIN + 7.0, label, 7.0)
    return (MARGIN, MARGIN + 14.0, width - MARGIN, height - MARGIN)


# ---- The set -------------------------------------------------------------------
#
# Another add-on may add to the rule-made set (a cover sheet of its own
# view kind): fn(scene, data) changes `data` in place.

_set_extensions = []


def register_set_extension(fn):
    if fn not in _set_extensions:
        _set_extensions.append(fn)


def unregister_set_extension(fn):
    if fn in _set_extensions:
        _set_extensions.remove(fn)


def default_set(scene, room_index=0):
    """The set made by rule: for each wall with products, its plan strip
    over its elevation, then the sections the user has cut (+ Section)
    on the sheets after.
    `room_index` is the room's place among the project's rooms, for an
    extension that adds something once for the whole project."""
    sheets = []
    kept = edits(scene)
    walls = [wall for wall in scope.room_walls(scene)
             if any(it.kind != 'OPENING'
                    for it in views.wall_items(scene, wall))]
    # A room with products on more than one wall gets a plan and a 3D
    # view of the whole room. Each wall's sheet shows the run whole: its
    # plan strip over its elevation, its 3D view and its detail cards.
    islands = [g for g in island.islands(scene)
               if island.sides(scene, g)]
    whole_room = len(walls) > 1 or (walls and islands)
    if whole_room:
        # A house room says which room it is: one scene holds them all.
        source = scope.current()
        here = ({'room': source.room}
                if source is not None and source.room else {})
        sheets.append({'views': [{'kind': 'ROOM_ISO', **here}]})
        sheets.append({'views': [{'kind': 'ROOM_PLAN', **here}]})
    cuts = []
    for wall in walls:
        on_sheet = [{'kind': 'ELEVATION', 'wall': wall.name},
                    {'kind': 'PLAN', 'wall': wall.name},
                    {'kind': 'ISO', 'wall': wall.name},
                    {'kind': 'DETAILS', 'wall': wall.name}]
        mine = [{'kind': 'SECTION', 'wall': wall.name, 'x': x}
                for x in _wall_cuts(scene, wall, kept)]
        if kept['together'].get(wall.name):
            on_sheet += mine[:SECTIONS_WITH_ELEVATION]
            mine = mine[SECTIONS_WITH_ELEVATION:]
        sheets.append({'views': on_sheet, 'alone': not whole_room})
        cuts += mine
    # Each island on a sheet of its own: its four sides round its plan.
    for group in islands:
        sides = island.sides(scene, group)
        front = sides['FRONT'].name
        sheets.append({'island': group.name, 'views': [
            {'kind': 'ELEVATION', 'wall': sides[s].name}
            for s in island.SIDES] + [
            {'kind': 'ISLAND_PLAN', 'wall': front},
            {'kind': 'ISO', 'wall': front}]})
    # The sections of every wall share sheets, after the walls.
    for i in range(0, len(cuts), SECTIONS_A_SHEET):
        sheets.append({'views': cuts[i:i + SECTIONS_A_SHEET]})
    data = {'sheets': sheets, 'room_index': room_index}
    for extend in list(_set_extensions):
        try:
            extend(scene, data)
        except Exception as exc:
            print(f"Drawings: set extension: {exc}")
    return data


# ---- The user's edits ----------------------------------------------------------

EDIT_KEYS = ('moved', 'scales', 'cuts', 'together', 'notes', 'dims',
             'crops', 'sheets', 'on_sheet', 'order', 'added')
LAYOUT_KEYS = ('moved', 'scales', 'cuts', 'together', 'crops', 'sheets',
               'on_sheet', 'order', 'added')
SCALE_LADDER = (8, 12, 16, 24, 32, 48, 64, 96)      # the n of 1:n


def edits(scene):
    """{'moved': {view key: [dx, dy] in points}, 'scales': {view key: n},
    'cuts': {wall: [metres along it, ...]}, 'together': {wall: True},
    'notes': {view key: [{'x', 'y', 'text', 'tip'}]},
    'dims': {view key: [{'a', 'b', 'at', 'axis'}]},
    'crops': {view key: [x0, y0, x1, y1]},
    'sheets': {sheet id: {'hide': [view kind, ...], 'name': str,
                          'paper': 'LETTER' | 'LEGAL' | 'TABLOID',
                          'marks': False when its plans leave off the
                          elevation markers}},
    'on_sheet': {view key: sheet id it was moved to},
    'order': {'ids': [sheet id, ...]}, 'added': {sheet id: {}}}
    -- a note's place, a crop,
    its leader's tip and a dimension's points are in the view's own
    metres, so they stay on what they point at when the view is moved
    or drawn at another scale."""
    try:
        data = json.loads(scene.get(SET_PROP) or '{}')
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: (data.get(k) if isinstance(data.get(k), dict) else {})
            for k in EDIT_KEYS}


def store_edits(scene, data):
    if not any(data.get(k) for k in EDIT_KEYS):
        if SET_PROP in scene:
            del scene[SET_PROP]
    else:
        scene[SET_PROP] = json.dumps({k: data.get(k) or {}
                                      for k in EDIT_KEYS})


def view_key(view):
    """What an edit to a view is kept under: its kind and its wall, and
    for a section where along the wall it is cut."""
    parts = [str(view.get('kind')), str(view.get('wall') or '')]
    if view.get('room'):
        parts.append(str(view['room']))
    if view.get('kind') == 'SECTION':
        parts.append(str(int(round((view.get('x') or 0.0) * 1000))))
    return ':'.join(parts)


def _wall_cuts(scene, wall, data):
    # Sections are the user's to add (+ Section); none are cut by rule.
    kept = data['cuts'].get(wall.name)
    if isinstance(kept, list):
        return [float(x) for x in kept]
    return []


def move_view(scene, key, dx, dy):
    data = edits(scene)
    old = data['moved'].get(key) or [0.0, 0.0]
    new = [round(old[0] + dx, 2), round(old[1] + dy, 2)]
    if abs(new[0]) < 0.5 and abs(new[1]) < 0.5:
        data['moved'].pop(key, None)
    else:
        data['moved'][key] = new
    store_edits(scene, data)


def step_scale(scene, key, current, larger):
    """Draw the view one drafting scale larger or smaller than `current`
    (the n of 1:n it is drawn at now)."""
    ladder = list(SCALE_LADDER)
    i = min(range(len(ladder)), key=lambda j: abs(ladder[j] - current))
    i = max(0, min(len(ladder) - 1, i + (-1 if larger else 1)))
    data = edits(scene)
    data['scales'][key] = ladder[i]
    store_edits(scene, data)
    return ladder[i]


def add_cut(scene, wall, x, current=None):
    """Cut a section at `x` metres along `wall`. `current` is the
    wall's cuts as they stand on the sheets (so a room that is not on
    screen need not be read to find them)."""
    data = edits(scene)
    cuts = (list(current) if current is not None
            else _wall_cuts(scene, wall, data))
    if all(abs(x - c) > 0.02 for c in cuts):
        data['cuts'][wall.name] = sorted(round(c, 4) for c in cuts + [x])
        store_edits(scene, data)


def remove_cut(scene, wall, x, current=None):
    data = edits(scene)
    cuts = (list(current) if current is not None
            else _wall_cuts(scene, wall, data))
    data['cuts'][wall.name] = [round(c, 4) for c in cuts
                               if abs(c - x) > 0.002]
    store_edits(scene, data)


def toggle_together(scene, wall_name):
    """Keep a wall's sections on its elevation's sheet, or on sheets of
    their own."""
    data = edits(scene)
    if data['together'].pop(wall_name, None) is None:
        data['together'][wall_name] = True
    store_edits(scene, data)


def home_view(scene, key):
    """Put a moved view back where the layout places it."""
    data = edits(scene)
    if data['moved'].pop(key, None) is not None:
        store_edits(scene, data)


def reset_edits(scene):
    """Back to the automatic layout. Typed notes and added dimensions
    are kept: they are part of the drawing, not of where it sits."""
    kept = edits(scene)
    store_edits(scene, {'notes': kept['notes'], 'dims': kept['dims']})


def has_layout_edits(scene):
    kept = edits(scene)
    return any(kept[k] for k in LAYOUT_KEYS)


# ---- What is on each sheet --------------------------------------------------
#
# The rule decides which sheets there are and which views each one may
# show; the user picks which of those it does show, and what the sheet
# is called. Kept by the sheet's id, so a sheet keeps its choices while
# the model under it changes.

# Views a sheet can go without, by the kind of sheet: (kind, label).
SHEET_OPTIONS = {
    'WALL': (('PLAN', "Plan strip"), ('ISO', "3D view"),
             ('DETAILS', "Details")),
    'ISLAND': (('ISO', "3D view"),),
}
# Named sets of views a sheet leaves off: (name, label, hidden kinds).
SHEET_PRESETS = {
    'WALL': (('FULL', "Plan, 3D and elevation", ()),
             ('DETAILS', "Elevation and details", ('PLAN', 'ISO')),
             ('ELEVATION', "Elevation only", ('PLAN', 'ISO', 'DETAILS'))),
    'ISLAND': (('FULL', "Sides, plan and 3D", ()),
               ('NO_ISO', "Sides and plan", ('ISO',))),
}
# What a sheet hides before the user has chosen: a company's drawing
# standard sets it (set_default_hidden) for every new job.
_default_hidden = {}
_alone = set()              # ids of the wall sheets that are a whole room


def set_default_hidden(kind, hidden):
    """The views a kind of sheet ('WALL', 'ISLAND') leaves off until the
    user says otherwise. 'WALL:ALONE' is a room drawn on its one wall
    sheet (no plan or 3D sheet of its own); it follows 'WALL' unless
    set."""
    _default_hidden[kind] = tuple(hidden or ())


def sheet_id(sheet):
    """(kind of sheet, id) for a sheet the user can lay out: a wall's
    sheet, an island's, the room's plan or 3D, or one named by an
    extension. (None, None) for the rest (the sheets of sections)."""
    if sheet.get('added'):
        return 'ADDED', str(sheet['added'])
    if sheet.get('island'):
        return 'ISLAND', 'ISLAND:' + str(sheet['island'])
    kinds = [v.get('kind') for v in sheet.get('views', ())]
    for view in sheet.get('views', ()):
        if view.get('kind') == 'ELEVATION':
            return 'WALL', 'WALL:' + str(view.get('wall'))
    for kind in ('ROOM_PLAN', 'ROOM_ISO'):
        if kind in kinds:
            view = sheet['views'][kinds.index(kind)]
            return kind, ':'.join([kind] + ([str(view['room'])]
                                            if view.get('room') else []))
    if sheet.get('name'):
        return 'NAMED', 'NAMED:' + str(sheet['name'])
    # A sheet an extension adds (a spec page) is known by its first view;
    # the sheets of sections change with the cuts and have no id.
    views_on = sheet.get('views') or ()
    if views_on and all(v.get('kind') != 'SECTION' for v in views_on):
        return 'OTHER', 'SHEET:' + view_key(views_on[0])
    return None, None


def sheet_hidden(kept, kind, sid):
    conf = kept['sheets'].get(sid) or {}
    if isinstance(conf.get('hide'), list):
        return tuple(conf['hide'])
    if sid in _alone and kind + ':ALONE' in _default_hidden:
        return _default_hidden[kind + ':ALONE']
    return _default_hidden.get(kind, ())


def _sheet_conf(scene, sid, change):
    data = edits(scene)
    conf = dict(data['sheets'].get(sid) or {})
    change(conf)
    conf = {k: v for k, v in conf.items() if v is not None}
    if conf:
        data['sheets'][sid] = conf
    else:
        data['sheets'].pop(sid, None)
    store_edits(scene, data)


def show_sheet_view(scene, kind, sid, view_kind, shown):
    hidden = [k for k in sheet_hidden(edits(scene), kind, sid)
              if k != view_kind]
    if not shown:
        hidden.append(view_kind)
    _sheet_conf(scene, sid, lambda c: c.update(hide=hidden))


def set_sheet_preset(scene, sid, hidden):
    _sheet_conf(scene, sid, lambda c: c.update(hide=list(hidden)))


def rename_sheet(scene, sid, name):
    name = (name or '').strip()
    _sheet_conf(scene, sid, lambda c: c.update(name=name or None))


def set_sheet_paper(scene, sid, paper):
    """Print the sheet on `paper` (a key of em.SHEET_PAPERS); the
    default paper is not kept."""
    if paper == DEFAULT_PAPER:
        paper = None
    _sheet_conf(scene, sid, lambda c: c.update(paper=paper))


def show_sheet_marks(scene, sid, shown):
    """Draw the elevation markers on the sheet's plans, or leave them
    off."""
    _sheet_conf(scene, sid, lambda c: c.update(
        marks=None if shown else False))


def reset_sheet(scene, sid):
    """The sheet back to its rule: its views and its name."""
    _sheet_conf(scene, sid, lambda c: c.clear())


# Views that can go to another sheet: the ones a sheet is not built
# round (a wall's elevation and plan strip, an island's sides and plan
# stay where they are).
MOVABLE = ('ISO', 'DETAILS', 'ROOM_PLAN', 'ROOM_ISO')


def move_to_sheet(scene, key, sid):
    """Put the view `key` on the sheet `sid`, or back on its own with
    None. It starts in the new sheet's free corner, unmoved."""
    data = edits(scene)
    if sid:
        data['on_sheet'][key] = sid
    else:
        data['on_sheet'].pop(key, None)
    data['moved'].pop(key, None)
    store_edits(scene, data)


def move_sheet(scene, ids, sid, step):
    """Move sheet `sid` `step` places along `ids`, the room's sheets as
    they stand (their ids, in order)."""
    ids = [i for i in ids if i]
    if sid not in ids:
        return False
    i = ids.index(sid)
    j = max(0, min(len(ids) - 1, i + step))
    if i == j:
        return False
    ids.insert(j, ids.pop(i))
    data = edits(scene)
    data['order'] = {'ids': ids}
    store_edits(scene, data)
    return True


def add_sheet(scene):
    """A blank sheet at the end of the room's, for views moved to it.
    Returns its id."""
    data = edits(scene)
    n = 1
    while f"ADDED:{n}" in data['added']:
        n += 1
    sid = f"ADDED:{n}"
    data['added'][sid] = {}
    data['sheets'][sid] = {'name': f"Sheet {n}"}
    store_edits(scene, data)
    return sid


def remove_sheet(scene, sid):
    """Take an added sheet off; the views on it go back home."""
    data = edits(scene)
    data['added'].pop(sid, None)
    data['sheets'].pop(sid, None)
    data['on_sheet'] = {k: v for k, v in data['on_sheet'].items()
                        if v != sid}
    store_edits(scene, data)


def _arrange(kept, sheets):
    """The user's sheet changes over the rule's sheets: the added blank
    sheets, views moved from one sheet to another (marked '_guest',
    '_home'), sheets left with nothing on them dropped, and the sheets
    put in the user's order."""
    for sid in kept['added']:
        sheets.append({'views': [], 'added': sid})
    for sheet in sheets:
        _lay_out_sheet(kept, sheet)
    by_id = {sh['_id']: sh for sh in sheets if sh.get('_id')}
    for sheet in sheets:
        for view in list(sheet['views']):
            key = view_key(view)
            target = by_id.get(kept['on_sheet'].get(key))
            if (target is None or target is sheet
                    or view.get('kind') not in MOVABLE):
                continue
            sheet['views'].remove(view)
            view['_guest'], view['_home'] = True, sheet.get('_id')
            target['views'].append(view)
    sheets[:] = [sh for sh in sheets
                 if sh['views'] or sh.get('added')]
    order = kept['order'].get('ids')
    if isinstance(order, list) and order:
        # Sheets the user has placed take the slots of the sheets that
        # can be placed, in the user's order. One the order does not
        # know (a new wall, a sheet that came back) goes after the sheet
        # it follows by rule.
        slots = [i for i, sh in enumerate(sheets) if sh.get('_id')]
        rule = [sheets[i]['_id'] for i in slots]
        ids = [sid for sid in order if sid in rule]
        for n, sid in enumerate(rule):
            if sid in ids:
                continue
            before = next((r for r in reversed(rule[:n]) if r in ids), None)
            ids.insert(ids.index(before) + 1 if before else 0, sid)
        by_id = {sheets[i]['_id']: sheets[i] for i in slots}
        for i, sid in zip(slots, ids):
            sheets[i] = by_id[sid]


def _lay_out_sheet(kept, sheet):
    """Mark a sheet with its id and the user's choices: the views it
    leaves off go, '_options' says which could show and which do,
    '_preset' which named set it matches."""
    kind, sid = sheet_id(sheet)
    sheet['_kind'], sheet['_id'] = kind, sid
    if sid is None:
        return
    if sheet.get('alone'):
        _alone.add(sid)
    else:
        _alone.discard(sid)
    conf = kept['sheets'].get(sid) or {}
    if conf.get('name'):
        sheet['name'] = str(conf['name'])
        sheet['_renamed'] = True
    sheet['_marks'] = conf.get('marks') is not False
    if conf.get('paper') in em._SHEET_INCHES:
        sheet['paper'] = em.paper_points(conf['paper'])
        sheet['_paper'] = conf['paper']
    hidden = sheet_hidden(kept, kind, sid)
    there = {v.get('kind') for v in sheet['views']}
    sheet['_options'] = [(k, label, k not in hidden)
                         for k, label in SHEET_OPTIONS.get(kind, ())
                         if k in there]
    sheet['_preset'] = next(
        (name for name, _label, h in SHEET_PRESETS.get(kind, ())
         if set(h) & there == set(hidden) & there), None)
    sheet['views'] = [v for v in sheet['views']
                      if v.get('kind') not in hidden
                      or v.get('kind') not in dict(
                          SHEET_OPTIONS.get(kind, ()))]


# ---- Typed notes ---------------------------------------------------------------
#
# A note belongs to a view. On an elevation it is the wall's own note,
# the one the Elevation View types and prints, so the wall says the
# same thing wherever it is drawn. On any other view it is kept with
# the set's edits under the view's key.

def _view_ident(view):
    return (view.get('kind'), view.get('wall'),
            view.get('_key') or view.get('key'))


def view_notes(scene, view):
    """[{'x', 'y', 'text', 'tip': [x, y] | None}] in the view's metres."""
    import bpy
    kind, wall_name, key = _view_ident(view)
    if kind == 'ELEVATION':
        wall = em.wall_object(wall_name or '')
        if wall is None:
            return []
        return [{'x': n['x'], 'y': n['z'], 'text': n['text'],
                 'tip': list(n['tip']) if n['tip'] else None,
                 'turn': n.get('turn', 0)}
                for n in em._user_notes(wall)]
    out = []
    for n in edits(scene)['notes'].get(key) or ():
        try:
            tip = n.get('tip')
            out.append({'x': float(n['x']), 'y': float(n['y']),
                        'text': str(n.get('text', '')),
                        'tip': [float(tip[0]), float(tip[1])] if tip
                        else None})
        except Exception:
            continue
    return out


def set_view_notes(scene, view, notes):
    import bpy
    kind, wall_name, key = _view_ident(view)
    notes = [n for n in notes if (n.get('text') or '').strip()]
    if kind == 'ELEVATION':
        wall = em.wall_object(wall_name or '')
        if wall is None:
            return
        em._set_user_notes(wall, [
            {'x': round(n['x'], 5), 'z': round(n['y'], 5),
             'text': n['text'], 'turn': int(n.get('turn', 0)),
             'tip': ([round(n['tip'][0], 5), round(n['tip'][1], 5)]
                     if n.get('tip') else None)} for n in notes])
    else:
        data = edits(scene)
        if notes:
            data['notes'][key] = [
                {'x': round(n['x'], 5), 'y': round(n['y'], 5),
                 'text': n['text'],
                 'tip': ([round(n['tip'][0], 5), round(n['tip'][1], 5)]
                         if n.get('tip') else None)} for n in notes]
        else:
            data['notes'].pop(key, None)
        store_edits(scene, data)
    views.touch(scene)


def _draw_notes(page, scene):
    """Draw each placed view's notes (an elevation's are already in its
    drawing) and note where every note landed, for picking."""
    found = page.info.setdefault('notes', [])
    for item in page.info.get('placed', ()):
        if not item.get('k') or not item.get('origin'):
            continue
        ox, oy = item['origin']
        k = item['k']
        for index, n in enumerate(view_notes(scene, item)):
            at = (ox + n['x'] * k, oy + n['y'] * k)
            tip = ((ox + n['tip'][0] * k, oy + n['tip'][1] * k)
                   if n.get('tip') else None)
            if item['kind'] == 'ELEVATION':
                box, _lines = draft.note_box(at, n['text'], tip)
            else:
                box = draft.note(page, at, n['text'], tip)
            found.append({'view': {'kind': item['kind'], 'wall': item['wall'],
                                   'key': item['key']},
                          'index': index, 'at': at, 'tip': tip, 'box': box,
                          'origin': item['origin'], 'k': k,
                          'text': n['text']})


# ---- Added dimensions ----------------------------------------------------------
#
# A dimension the user adds belongs to a view, kept with the set's edits
# under the view's key: its two points and a third, where its line runs,
# all in the view's metres. It measures across ('H') or up ('V').

def _pair(p):
    return [float(p[0]), float(p[1])]


def view_dims(scene, view):
    """[{'a', 'b', 'at': [x, y], 'axis': 'H' | 'V'}] in the view's metres."""
    out = []
    for d in edits(scene)['dims'].get(_view_ident(view)[2]) or ():
        try:
            out.append({'a': _pair(d['a']), 'b': _pair(d['b']),
                        'at': _pair(d['at']),
                        'axis': 'V' if d.get('axis') == 'V' else 'H'})
        except Exception:
            continue
    return out


def set_view_dims(scene, view, dims):
    key = _view_ident(view)[2]
    data = edits(scene)
    if dims:
        data['dims'][key] = [
            {k: [round(d[k][0], 5), round(d[k][1], 5)]
             for k in ('a', 'b', 'at')} | {'axis': d['axis']} for d in dims]
    else:
        data['dims'].pop(key, None)
    # Drawn over the placed views when the sheet is laid out: the views
    # themselves stay as they are, so only the sheets are laid out again.
    store_edits(scene, data)


def dim_axis(a, b, at):
    """Which way a dimension from a to b measures, from where its line
    is put: beside the two points it is up ('V'), above or below them
    across ('H')."""
    out_x = max(min(a[0], b[0]) - at[0], at[0] - max(a[0], b[0]), 0.0)
    out_y = max(min(a[1], b[1]) - at[1], at[1] - max(a[1], b[1]), 0.0)
    if out_x == out_y:
        return 'H' if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else 'V'
    return 'V' if out_x > out_y else 'H'


def dim_value(a, b, axis):
    return abs(b[1] - a[1]) if axis == 'V' else abs(b[0] - a[0])


def draw_dim(page, a, b, at, axis, text, size=7.0):
    """One added dimension in sheet points: the dimension line through
    `at`, extension lines back to a and b. Returns its box."""
    w = hb_pdf.text_width(text, size) + 6.0
    page.stroke_color(draft.GREY)
    page.line_width(0.4)
    if axis == 'V':
        x = at[0]
        y0, y1 = sorted((a[1], b[1]))
        right = x >= (a[0] + b[0]) / 2.0
        draft.dim_v(page, y0, y1, x, text, size=size,
                    side=1 if right else -1)
        page.stroke_color(draft.GREY)
        page.line_width(0.4)
        for p in (a, b):
            d = 1.0 if x > p[0] else -1.0
            if abs(x - p[0]) > 4.0:
                page.lines([((p[0] + d * 3.0, p[1]), (x + d * 4.0, p[1]))])
        return ((x - 6.0, y0 - 4.0, x + w + 4.0, y1 + 4.0) if right
                else (x - w - 4.0, y0 - 4.0, x + 6.0, y1 + 4.0))
    y = at[1]
    x0, x1 = sorted((a[0], b[0]))
    draft.dim_h(page, x0, x1, y, text, size=size)
    page.stroke_color(draft.GREY)
    page.line_width(0.4)
    for p in (a, b):
        d = 1.0 if y > p[1] else -1.0
        if abs(y - p[1]) > 4.0:
            page.lines([((p[0], p[1] + d * 3.0), (p[0], y + d * 4.0))])
    cx = (x0 + x1) / 2.0
    return (min(x0, cx - w / 2.0) - 4.0, y - 6.0,
            max(x1, cx + w / 2.0) + 4.0, y + size + 6.0)


def _draw_dims(page, scene):
    """Draw each placed view's added dimensions and note where each one
    landed, for picking."""
    found = page.info.setdefault('dims', [])
    for item in page.info.get('placed', ()):
        if not item.get('k') or not item.get('origin'):
            continue
        ox, oy = item['origin']
        k = item['k']
        for index, d in enumerate(view_dims(scene, item)):
            value = dim_value(d['a'], d['b'], d['axis'])
            if value < 1e-5:
                continue
            a, b, at = [(ox + d[n][0] * k, oy + d[n][1] * k)
                        for n in ('a', 'b', 'at')]
            box = draw_dim(page, a, b, at, d['axis'],
                           em.format_length(scene, value))
            found.append({'view': {'kind': item['kind'], 'wall': item['wall'],
                                   'key': item['key']},
                          'index': index, 'box': box, 'a': a, 'b': b,
                          'at': at, 'origin': item['origin'], 'k': k})


def sheet_name(scene, sheet):
    """A short name for a sheet, from what is on it: 'Plan', 'Wall 2',
    'Sections S1-S3'."""
    kinds = [v.get('kind') for v in sheet.get('views', ())]
    if sheet.get('name'):
        return str(sheet['name'])
    if sheet.get('island'):
        return str(sheet['island'])
    # A sheet keeps the name of what it was made for when that view has
    # been moved to another sheet.
    if sheet.get('_kind') == 'ROOM_PLAN':
        return "Plan"
    if sheet.get('_kind') == 'ROOM_ISO':
        return "3D"
    for view in sheet.get('views', ()):
        if view.get('kind') == 'ELEVATION':
            return _wall_title(scene, view.get('wall')).title()
    if 'ROOM_PLAN' in kinds:
        return "Plan"
    if 'ROOM_ISO' in kinds:
        return "3D"
    marks = [v.get('_mark') for v in sheet.get('views', ())
             if v.get('kind') == 'SECTION' and v.get('_mark')]
    if marks:
        return ("Section " + marks[0] if len(marks) == 1
                else f"Sections {marks[0]}-{marks[-1]}")
    if kinds:
        return str(kinds[0]).replace('_', ' ').title()
    return "Sheet"


def drawing_set(scene, counters=None, source=None):
    """The room's set with every view marked: '_mark' (A, S1), '_sheet'
    (the sheet it is on), and on an elevation '_cuts', the sections cut
    from its wall, wherever they ended up.

    `counters` carries the numbering on from the room before, so a
    project's sheets, elevation letters and section numbers run
    through every room: {'sheets', 'letters', 'sections', 'rooms'}.
    It is moved on to where this room ends.

    `source` (scope.Source) is the part of the project being drawn; one
    with a make_set of its own fills its sheets in place of the rule."""
    if counters is None:
        counters = {}
    first_sheet = counters.get('sheets', 0)
    first_letter = counters.get('letters', 0)
    own = source is not None and source.make_set is not None
    if own:
        data = {'sheets': [], 'room_index': counters.get('rooms', 0)}
        source.make_set(scene, data)
    else:
        data = default_set(scene, counters.get('rooms', 0))
    kept = edits(scene)
    sheets = [{'views': [dict(v) for v in s.get('views', [])
                         if isinstance(v, dict)],
               'island': s.get('island'), 'name': s.get('name'),
               'paper': s.get('paper'), 'label': s.get('label'),
               'added': s.get('added'), 'alone': s.get('alone')}
              for s in data['sheets']]
    _arrange(kept, sheets)
    for sheet in sheets:
        for view in sheet['views']:
            key = view_key(view)
            view['_key'] = key
            view['_move'] = tuple(kept['moved'].get(key) or (0.0, 0.0))
            if key in kept['scales']:
                view['scale'] = int(kept['scales'][key])
            if key in kept['crops']:
                view['_crop'] = kept['crops'][key]
    letters, cuts = {}, {}
    n_sections = counters.get('sections', 0)
    for number, sheet in enumerate(sheets, first_sheet + 1):
        sheet['_number'] = number
        for view in sheet['views']:
            view['_sheet'] = sheet.get('label') or number
            wall = view.get('wall')
            if view.get('kind') == 'ELEVATION':
                letters.setdefault(
                    wall, (_letter(first_letter + len(letters)), number))
                view['_mark'] = letters[wall][0]
            elif view.get('kind') == 'SECTION':
                n_sections += 1
                view['_mark'] = f"S{n_sections}"
                cuts.setdefault(wall, []).append(
                    (view.get('x') or 0.0, view['_mark'], number))
    for sheet in sheets:
        for view in sheet['views']:
            wall = view.get('wall')
            if view.get('kind') == 'ELEVATION':
                view['_cuts'] = cuts.get(wall, [])
            elif view.get('kind') == 'PLAN' and wall in letters:
                view['_mark'], view['_looks_from'] = letters[wall]
            elif view.get('kind') == 'ROOM_PLAN':
                view['_marks'] = dict(letters)
    counters['sheets'] = first_sheet + len(sheets)
    counters['letters'] = first_letter + len(letters)
    counters['sections'] = n_sections
    if not own:
        counters['rooms'] = counters.get('rooms', 0) + 1
    return sheets


def _room_title(scene):
    """What the room on the sheet is called: the source's title (a house
    room), else its scene's name."""
    source = scope.current()
    return source.title if source is not None else scene.name


def _letter(i):
    return chr(ord('A') + i % 26) * (i // 26 + 1)


# ---- Composing a sheet ---------------------------------------------------------

def _wall_title(scene, wall_name):
    number = scope.wall_numbers(scene).get(wall_name)
    if number is not None:
        return f"WALL {number}"
    return str(wall_name).upper()


_titles = [True]


def titles_shown(scene):
    """Whether the sheets title their views (a bubble, the view's name,
    its scale): one switch for the set, kept on each room."""
    return not em.show_option(scene, 'NO_TITLES')


def _sheet_legend(page, scene, wall_names, area):
    """The walls' legends in the sheet's top left corner, one under
    another. `wall_names`: a wall's name or a list of them."""
    if isinstance(wall_names, str) or wall_names is None:
        wall_names = [wall_names]
    x0, y0, x1, y1 = area
    saved = em._print_scale
    em._print_scale = s = em.PRINT_TEXT_SCALE
    try:
        for name in wall_names:
            wall = em.wall_object(name or '')
            if wall is None:
                continue
            here = {'page': (x0, y0, x1, y1)}
            box = em._legend_box(scene, wall, None, here, s)
            if box is None:
                continue
            em._print_legend(page, scene, wall, None, here, s)
            y1 -= box[3] + 10.0
    except Exception as exc:
        print(f"Drawings: legend: {exc}")
    finally:
        em._print_scale = saved


def _view_title(page, *args, **kw):
    if _titles[0]:
        draft.view_title(page, *args, **kw)


def _scale_text(label):
    return (label or 'NOT TO SCALE').replace('-0"', '')


def _scale_n(drawing):
    """The n of 1:n a drawing was made at."""
    k = (drawing.info or {}).get('k')
    return int(round(72.0 / 0.0254 / k)) if k else None


def set_crop(scene, key, box):
    """Keep only `box` (x0, y0, x1, y1 in the view's metres) of a view,
    or with None show all of it again."""
    data = edits(scene)
    if box:
        x0, x1 = sorted((box[0], box[2]))
        y0, y1 = sorted((box[1], box[3]))
        data['crops'][key] = [round(v, 5) for v in (x0, y0, x1, y1)]
    else:
        data['crops'].pop(key, None)
    store_edits(scene, data)
    views.touch(scene)


def _put(page, view, drawing, x, y, zero=(0.0, 0.0)):
    """Set a view on the sheet at (x, y), cut to the user's crop, and
    note where it landed. `zero` is where the view's own zero is in its
    drawing, which the crop is measured from."""
    box = view.get('_crop')
    frame = None
    if box:
        k = (drawing.info or {}).get('k') or 1.0
        frame = (zero[0] + box[0] * k, zero[1] + box[1] * k,
                 zero[0] + box[2] * k, zero[1] + box[3] * k)
        drawing = crop_drawing(drawing, frame)
    drawing.place(page, x, y)
    _placed(page, view, drawing, x, y, origin=(x + zero[0], y + zero[1]),
            frame=frame)
    return drawing


def _shows(page, x, y=None, pad=0.0):
    """False when the view just placed was cropped and (x, y) on the
    sheet -- or with no y, x across it -- is cut away: a marker pointing
    at what is no longer drawn is left off."""
    placed = page.info.get('placed') or ()
    if not placed or not placed[-1].get('cropped'):
        return True
    x0, y0, x1, y1 = placed[-1]['box']
    return (x0 - pad <= x <= x1 + pad
            and (y is None or y0 - pad <= y <= y1 + pad))


def _placed(page, view, drawing, x, y, origin=None, frame=None):
    """Note where a view landed on the sheet, for whatever lets the
    user pick it up there. `origin` is where the view's own zero is on
    the sheet; with its 'k' (points to the metre, 1 for a view that has
    no scale) it turns a place on the sheet into a place in the view."""
    # A cropped view is as big as its crop, whatever is left inside.
    bx0, by0, bx1, by1 = frame or drawing.bounds()
    page.info.setdefault('placed', []).append({
        'key': view.get('_key'), 'kind': view.get('kind'),
        'wall': view.get('wall'), 'x': view.get('x'),
        'box': (x + bx0, y + by0, x + bx1, y + by1),
        'n': _scale_n(drawing),
        'k': (drawing.info or {}).get('k') or 1.0,
        'origin': origin or (x, y), 'cropped': frame is not None,
        'guest': bool(view.get('_guest'))})


SCALE_TEXT = {8: '1 1/2"', 12: '1"', 16: '3/4"', 24: '1/2"', 32: '3/8"',
              48: '1/4"', 64: '3/16"', 96: '1/8"'}


def _fit_section(context, view, height):
    """The section at the largest scale that stands in `height`, or at
    the scale the user chose for it."""
    if view.get('scale') in SCALE_TEXT:
        n = view['scale']
        drawing = views.resolve(context, dict(view, k=72.0 / 0.0254 / n),
                                0.0, 0.0)
        return drawing, f"{SCALE_TEXT[n]} = 1'"
    for n, text in SECTION_SCALES:
        k = 72.0 / 0.0254 / n
        drawing = views.resolve(context, dict(view, k=k), 0.0, 0.0)
        if drawing is None:
            return None, None
        _x0, y0, _x1, y1 = drawing.bounds()
        if y1 - y0 <= height:
            break
    return drawing, f"{text} = 1'"


def compose(context, sheets, index, count=None):
    """Sheet `index` of `sheets` (from drawing_set) as one Drawing.
    `count` is how many sheets the whole set has when these are only
    one room's part of it."""
    scene = context.scene
    sheet = sheets[index]
    _titles[0] = titles_shown(scene)
    width, height = sheet.get('paper') or PAPER
    page = Drawing(width, height)
    source = scope.current()
    page.info['room'] = source.title if source is not None else scene.name
    page.info['scene'] = scene.name
    page.info['name'] = sheet_name(scene, sheet)
    page.info['sheet'] = {'kind': sheet.get('_kind'), 'id': sheet.get('_id'),
                          'options': list(sheet.get('_options') or ()),
                          'preset': sheet.get('_preset'),
                          'renamed': bool(sheet.get('_renamed')),
                          'added': bool(sheet.get('added')),
                          'paper': sheet.get('_paper') or DEFAULT_PAPER,
                          'marks': sheet.get('_marks', True),
                          'has_marks': any(v.get('kind') in ('PLAN',
                                                             'ROOM_PLAN')
                                           for v in sheet['views'])}
    info = {'number': sheet.get('_number', index + 1),
            'count': count or len(sheets), 'sheet': sheet}
    area = None
    for furniture in reversed(_furniture):
        area = furniture(page, context, info, width, height)
        if area is not None:
            break
    if area is None:
        area = _plain_furniture(page, context, info, width, height)
    x0, y0, x1, y1 = area

    # Views moved here from other sheets take a strip at the right; the
    # sheet's own views are laid out in what is left.
    guests = [v for v in sheet['views'] if v.get('_guest')]
    whole = (x0, y0, x1, y1)
    if guests:
        x1 -= _guests_width(context, guests, whole)
    if sheet.get('island'):
        _compose_island(context, page, dict(sheet, views=[
            v for v in sheet['views'] if not v.get('_guest')]),
            (x0, y0, x1, y1))
        _compose_guests(context, page, guests, whole)
        _draw_notes(page, scene)
        _draw_dims(page, scene)
        return page
    by_kind = {}
    for view in sheet['views']:
        if not view.get('_guest'):
            by_kind.setdefault(view.get('kind'), []).append(view)
    sections = by_kind.get('SECTION', [])
    elevations = by_kind.get('ELEVATION', [])
    plans = by_kind.get('PLAN', [])

    # Sections stand in columns from the right; an elevation takes what
    # is left, with its plan strip over it.
    column_x = x1 - SECTION_COLUMN * len(sections)
    if not elevations:
        column_x = x0
    # The wall seen in 3D stands in a column of its own at the left,
    # centred up the sheet as the elevation is; the elevation and its
    # plan strip start to the right of it.
    room = (y1 - y0) - 2 * DETAILS_TOP
    left_x = x0
    for view in by_kind.get('ISO', [])[:1]:
        # On a smaller paper the 3D view is smaller in step, so the
        # elevation keeps its share of the sheet.
        f = min(1.0, width / PAPER[0])
        if not elevations or min(ISO_HEIGHT * f, room) < ISO_MIN_HEIGHT:
            break
        iso_w, iso_h = view.get('size') or (ISO_WIDTH * f, ISO_HEIGHT * f)
        d = views.resolve(context, view, iso_w, min(iso_h, room))
        if d is None:
            continue
        dx = x0 + DETAILS_GAP + view['_move'][0]
        dy = (y0 + DETAILS_TOP + max(0.0, (room - d.height) / 2.0)
              + view['_move'][1])
        _put(page, view, d, dx, dy)
        left_x = x0 + d.width + 3 * DETAILS_GAP
    # The detail cards in a column between the elevation and its
    # sections, centred up the sheet (clear of a logo in the corner).
    cards = by_kind.get('DETAILS', [])[:1]
    card_d = (views.resolve(context, cards[0], 0.0, room)
              if cards else None)
    column = []
    if card_d is not None:
        column.append((cards[0], card_d))
    if column:
        col_w = max(d.width for _v, d in column)
        tall = (sum(d.height for _v, d in column)
                + DETAILS_GAP * 2 * (len(column) - 1))
        column_x -= col_w + DETAILS_GAP
        y = y0 + DETAILS_TOP + max(0.0, (room - tall) / 2.0) + tall
        for view, d in column:
            y -= d.height
            dx = column_x + (col_w - d.width) / 2.0 + view['_move'][0]
            dy = y + view['_move'][1]
            _put(page, view, d, dx, dy)
            y -= DETAILS_GAP * 2
        column_x -= DETAILS_GAP
    for view in by_kind.get('ROOM_ISO', [])[:1]:
        d = views.resolve(context, view, x1 - x0 - 80.0,
                          (y1 - y0) - 2 * DETAILS_TOP - 40.0)
        if d is None:
            continue
        dx = x0 + (x1 - x0 - d.width) / 2.0 + view['_move'][0]
        dy = (y0 + 50.0 + ((y1 - y0) - 50.0 - d.height) / 2.0
              + view['_move'][1])
        _put(page, view, d, dx, dy)
        _view_title(page, x0 + 40.0, y0 + 30.0, '3D', view['_sheet'],
                         f"3D: {_room_title(scene).upper()}", "")
    if elevations:
        elev = elevations[0]
        plan = next((p for p in plans if p.get('wall') == elev.get('wall')),
                    None)
        plan_room = 0.0
        if plan is not None:
            depth = plan.get('depth') or 44.0 * draft.INCH
            plan_room = depth * views.HALF_INCH_SCALE + 70.0
        e = views.resolve(context, dict(elev, legend=False),
                          column_x - left_x, (y1 - y0) - plan_room)
        _sheet_legend(page, scene, elev.get('wall'), (x0, y0, x1, y1))
        if e is not None:
            ex, ey = left_x + elev['_move'][0], y0 + elev['_move'][1]
            ax, ay = e.anchors['wall_start']
            k = e.info['k']
            _put(page, elev, e, ex, ey, zero=(ax, ay))
            _view_title(
                page, ex + 40.0, ey + 30.0, elev['_mark'], elev['_sheet'],
                f"ELEVATION: {_wall_title(scene, elev.get('wall'))}",
                _scale_text(e.info.get('scale')),
                width=min(250.0, column_x - left_x - 80.0))
            mark_y = ey + e.anchors['wall_top'][1] + 30.0
            if page.info['placed'][-1].get('cropped'):
                # Over the top of the crop, when it cuts the wall's top off.
                mark_y = min(mark_y, page.info['placed'][-1]['box'][3] + 30.0)
            for x_cut, mark, number in elev.get('_cuts', ()):
                if not _shows(page, ex + ax + x_cut * k):
                    continue
                draft.section_marker(page, ex + ax + x_cut * k, mark_y,
                                     mark, number)
            if plan is not None:
                p = views.resolve(context, dict(plan, k=k), 0.0, 0.0)
                if p is not None:
                    px = ex + ax + plan['_move'][0]
                    # At the top of the sheet, or down over the
                    # elevation when that is drawn small, clear of its
                    # dimensions and the marker between them.
                    py = y1 - 6.0 - p.info['top']
                    try:
                        low = (ey + e.bounds()[3] + PLAN_OVER
                               - min(p.bounds()[1], p.anchors['marker'][1]
                                     - 20.0))
                        py = min(py, low)
                    except Exception:
                        pass
                    py += plan['_move'][1]
                    _put(page, plan, p, px, py)
                    mx, my = p.anchors['marker']
                    if sheet.get('_marks', True) and _shows(
                            page, px + mx, py + my, 40.0):
                        draft.elevation_marker(page, px + mx, py + my,
                                               elev['_mark'], elev['_sheet'])
    for view in by_kind.get('ROOM_PLAN', [])[:1]:
        room = views.resolve(context, view, column_x - x0 if elevations
                             else x1 - x0, (y1 - y0) - 50.0)
        if room is None:
            continue
        rx, ry = x0 + view['_move'][0], y0 + 50.0 + view['_move'][1]
        _put(page, view, room, rx, ry,
             zero=room.anchors.get('origin', (0.0, 0.0)))
        _view_title(page, x0 + 40.0, y0 + 30.0, 'P', view['_sheet'],
                         f"PLAN: {_room_title(scene).upper()}",
                         _scale_text(room.info.get('scale')))
        for wall_name, (mark, number) in (
                view.get('_marks', {}) if sheet.get('_marks', True)
                else {}).items():
            at = room.anchors.get('marker:' + wall_name)
            if at is not None and _shows(page, rx + at[0], ry + at[1],
                                         40.0):
                draft.elevation_marker_toward(
                    page, rx + at[0], ry + at[1], (at[2], at[3]),
                    mark, number)
    # Any other kind of view is sized by its own drawing: they stand in
    # a row from the top left of what the others left free. One whose
    # drawing has a 'title' in its info is titled under it.
    cursor = x0 + 22.0
    for view in sheet['views']:
        if view.get('_guest') or view.get('kind') in (
                'ELEVATION', 'PLAN', 'SECTION',
                                'ROOM_PLAN', 'DETAILS', 'ISO',
                                'ROOM_ISO'):
            continue
        d = views.resolve(context, view, x1 - cursor, y1 - y0)
        if d is None:
            continue
        ox, oy = cursor + view['_move'][0], (y1 - 22.0 - d.height
                                             + view['_move'][1])
        _put(page, view, d, ox, oy)
        if d.info.get('title'):
            _view_title(page, ox + 18.0, max(oy - 26.0, y0 + 30.0),
                             d.info.get('mark') or '', view['_sheet'],
                             str(d.info['title']).upper(),
                             _scale_text(d.info.get('scale')),
                             width=min(250.0, max(d.width, 150.0)))
        cursor += d.width + 22.0
    for i, view in enumerate(sections):
        s, scale = _fit_section(context, view, (y1 - y0) - 110.0)
        if s is None:
            continue
        wall_x = (column_x + SECTION_COLUMN * (i + 1) - 90.0
                  + view['_move'][0])
        base_y = y0 + view['_move'][1]
        _put(page, view, s, wall_x, base_y + 92.0)
        _view_title(page, wall_x - 130.0, base_y + 26.0, view['_mark'],
                         view['_sheet'],
                         f"SECTION: {_wall_title(scene, view.get('wall'))}",
                         scale, width=150.0)
    _compose_guests(context, page, guests, whole)
    _draw_notes(page, scene)
    _draw_dims(page, scene)
    return page


# How much of the sheet a view moved onto it may take at first, as
# parts of the drawing area (width, height); the user scales and drags
# it from there.
GUEST_SIZE = {'ISO': (0.3, 0.45), 'ROOM_ISO': (0.4, 0.5),
              'ROOM_PLAN': (0.5, 0.6), 'DETAILS': (0.0, 0.8)}


def _guest_drawing(context, view, area):
    x0, y0, x1, y1 = area
    fw, fh = GUEST_SIZE.get(view.get('kind'), (0.3, 0.45))
    return views.resolve(context, view, (x1 - x0) * fw, (y1 - y0) * fh)


def _guests_width(context, guests, area):
    total = 0.0
    for view in guests:
        d = _guest_drawing(context, view, area)
        if d is not None:
            b = d.bounds()
            total += (b[2] - b[0]) + 30.0
    return min(total + 10.0, (area[2] - area[0]) * 0.6)


def _compose_guests(context, page, guests, area):
    """Views moved onto this sheet from their own: in a row along the
    bottom from the right, where a sheet's own views leave the most room
    (elevations stand on the bottom from the left, but are shorter than
    the sheet), each titled."""
    x0, y0, x1, y1 = area
    scene = context.scene
    cursor = x1 - 22.0
    for view in guests:
        d = _guest_drawing(context, view, area)
        if d is None:
            continue
        b = d.bounds()
        ox = cursor - (b[2] - b[0]) - b[0] + view['_move'][0]
        oy = y0 + 50.0 - b[1] + view['_move'][1]
        zero = (d.anchors.get('origin', (0.0, 0.0))
                if view.get('kind') == 'ROOM_PLAN' else (0.0, 0.0))
        _put(page, view, d, ox, oy, zero=zero)
        title = {'ROOM_PLAN': f"PLAN: {_room_title(scene).upper()}",
                 'ROOM_ISO': f"3D: {_room_title(scene).upper()}",
                 'ISO': "3D"}.get(view.get('kind'))
        if title:
            _view_title(page, ox + b[0] + 18.0, oy + b[1] - 26.0,
                             'P' if view.get('kind') == 'ROOM_PLAN' else '3D',
                             view['_sheet'], title,
                             _scale_text(d.info.get('scale'))
                             if view.get('kind') == 'ROOM_PLAN' else "",
                             width=min(250.0, max(b[2] - b[0], 150.0)))
        cursor -= (b[2] - b[0]) + 30.0


ISLAND_GAP = 26.0           # between an island's views
ISLAND_TITLE = 34.0         # under each, for its title
ISLAND_SCALES = (12, 16, 24, 32, 48, 64)
ISLAND_TITLES = ("FRONT", "BACK", "LEFT END", "RIGHT END")


def _compose_island(context, page, sheet, area):
    """An island's sheet: its front over its plan over its back down
    the middle, an end each side of the plan, its 3D view in the corner
    left free -- all four sides at one scale, the largest that fits."""
    whole = area
    x0, y0, x1, y1 = area
    x0, y0, x1, y1 = x0 + 20.0, y0 + 10.0, x1 - 20.0, y1 - 20.0
    # The sides' legends go in the sheet's corner, not each side's.
    elevs = [dict(v, legend=False) for v in sheet['views']
             if v.get('kind') == 'ELEVATION'][:4]
    plan_v = next((v for v in sheet['views']
                   if v.get('kind') == 'ISLAND_PLAN'), None)
    isos = [v for v in sheet['views'] if v.get('kind') == 'ISO']
    iso_v = isos[0] if isos else None
    cards_v = next((v for v in sheet['views']
                    if v.get('kind') == 'DETAILS'), None)
    if len(elevs) < 4 or plan_v is None:
        return
    # 'back_on_top' on the plan: the back over the plan over the front,
    # and each 3D view (front, back) beside the side it shows.
    back_on_top = bool(plan_v.get('back_on_top'))
    if back_on_top and len(isos) > 1:
        isos = [isos[1], isos[0]] + isos[2:]
        iso_v = isos[0]

    def ext(d):
        b = d.bounds()
        return b, b[2] - b[0], b[3] - b[1]

    def drawn(n):
        k = 72.0 / 0.0254 / n
        ds = [views.resolve(context, dict(v, scale=v.get('scale') or n),
                            x1 - x0, y1 - y0) for v in elevs]
        p = views.resolve(context, dict(plan_v, k=k), 0.0, 0.0)
        if any(d is None for d in ds) or p is None:
            return None
        return k, ds, p

    def measure(ds, p):
        F, B, L, R = (ext(d) for d in ds)
        P = ext(p)
        centre = max(F[1], P[1], B[1])
        return ((F, B, L, R, P, centre),
                L[1] + R[1] + centre + 2 * ISLAND_GAP,
                F[2] + P[2] + B[2] + 2 * ISLAND_GAP + 3 * ISLAND_TITLE)

    # Draw once at a trial scale: a view's size is its model size at the
    # scale plus what its dimensions and text take, which do not scale,
    # so the largest scale that fits is known without drawing each one.
    trial = 24
    got = drawn(trial)
    if got is None:
        return
    k_t, ds, p = got
    _parts, wide_t, tall_t = measure(ds, p)
    # Across: an end, the front, an end. Down: front, plan, back.
    length, height = em._wall_dims(em.wall_object(elevs[0]['wall']))[:2]
    depth = em._wall_dims(em.wall_object(elevs[2]['wall']))[0]
    model_w = length + 2 * depth
    model_h = 2 * height + depth
    n_fit = ISLAND_SCALES[-1]
    for n in ISLAND_SCALES:
        k = 72.0 / 0.0254 / n
        if (wide_t + model_w * (k - k_t) <= x1 - x0
                and tall_t + model_h * (k - k_t) <= y1 - y0):
            n_fit = n
            break
    n = trial
    if n_fit != trial:
        again = drawn(n_fit)
        if again is not None:
            got, n = again, n_fit
    k, ds, p = got
    (F, B, L, R, P, centre), wide, tall = measure(ds, p)
    left = x0 + max(0.0, (x1 - x0 - wide) / 2.0)
    cx = left + L[1] + ISLAND_GAP + centre / 2.0
    top = y1 - max(0.0, (y1 - y0 - tall) / 2.0)
    scale = SCALE_TEXT.get(n, '')
    scale = scale + " = 1'-0\"" if scale else ''

    def put(view, d, e, x, y, title, mark):
        """Set view `d` with its box's bottom left at (x, y)."""
        (bx0, by0, bx1, _by1), w, _h = e
        dx = x - bx0 + view['_move'][0]
        dy = y - by0 + view['_move'][1]
        zero = d.anchors.get('wall_start', (0.0, 0.0))
        _put(page, view, d, dx, dy, zero=zero)
        _view_title(page, x + view['_move'][0] - 13.0,
                         y + view['_move'][1] - 20.0, mark,
                         view.get('_sheet', ''), title,
                         _scale_text(d.info.get('scale') or scale),
                         width=max(120.0, min(220.0, w - 20.0)))

    # Down the middle: the front, its plan lined up under it, the back
    # (or the other way up). The front lines up with the plan.
    p_ws = p.anchors['wall_start'][0]
    px = cx - (P[0][0] + P[0][2]) / 2.0
    f_ws = ds[0].anchors['wall_start'][0]
    fx = px + p_ws - f_ws + F[0][0]           # the front's box left
    bx = cx - B[1] / 2.0
    if back_on_top:
        by_ = top - B[2]
        put(elevs[1], ds[1], B, bx, by_, ISLAND_TITLES[1],
            elevs[1].get('_mark'))
        py = by_ - ISLAND_TITLE - ISLAND_GAP - P[2]
        put(plan_v, p, P, px + P[0][0], py, "PLAN", "P")
        fy = py - ISLAND_TITLE - ISLAND_GAP - F[2]
        put(elevs[0], ds[0], F, fx, fy, ISLAND_TITLES[0],
            elevs[0].get('_mark'))
        low_x0, low_x1 = fx, fx + F[1]
        top_x1 = bx + B[1]
    else:
        fy = top - F[2]
        put(elevs[0], ds[0], F, fx, fy, ISLAND_TITLES[0],
            elevs[0].get('_mark'))
        py = fy - ISLAND_TITLE - ISLAND_GAP - P[2]
        put(plan_v, p, P, px + P[0][0], py, "PLAN", "P")
        by_ = py - ISLAND_TITLE - ISLAND_GAP - B[2]
        put(elevs[1], ds[1], B, bx, by_, ISLAND_TITLES[1],
            elevs[1].get('_mark'))
        low_x0, low_x1 = bx, bx + B[1]
        top_x1 = fx + F[1]
    # The ends either side of the plan.
    mid = py + P[2] / 2.0
    put(elevs[2], ds[2], L, cx - centre / 2.0 - ISLAND_GAP - L[1],
        mid - L[2] / 2.0, ISLAND_TITLES[2], elevs[2].get('_mark'))
    put(elevs[3], ds[3], R, cx + centre / 2.0 + ISLAND_GAP,
        mid - R[2] / 2.0, ISLAND_TITLES[3], elevs[3].get('_mark'))
    # The 3D view in the top right corner, when there is room for it.
    corner_y1 = mid - max(L[2], R[2]) / 2.0 - ISLAND_TITLE
    if iso_v is not None:
        ix0 = max(cx + centre / 2.0, top_x1) + ISLAND_GAP
        iy0 = mid + R[2] / 2.0 + ISLAND_TITLE
        _island_iso(context, page, iso_v, (ix0, iy0, x1, y1))
    # A second 3D view (from the other corner) in the bottom left.
    for view in isos[1:2]:
        _island_iso(context, page, view,
                    (x0, y0, low_x0 - ISLAND_GAP, corner_y1))
    # The detail cards in the bottom right.
    if cards_v is not None:
        cx0 = max(cx + centre / 2.0, low_x1) + ISLAND_GAP
        room = corner_y1 - y0
        d = views.resolve(context, cards_v, 0.0, room) if room > 60.0 \
            else None
        if d is not None:
            dx = cx0 + max(0.0, (x1 - cx0 - d.width) / 2.0)
            dy = corner_y1 - d.height
            _put(page, cards_v, d, dx + cards_v['_move'][0],
                 dy + cards_v['_move'][1])
    _sheet_legend(page, context.scene, [v.get('wall') for v in elevs],
                  whole)


def _island_iso(context, page, view, box):
    """An island's 3D view centred in `box`, when there is room."""
    ix0, iy0, ix1, iy1 = box
    w, h = ix1 - ix0, iy1 - iy0
    if w < 150.0 or h < 110.0:
        return
    d = views.resolve(context, view, min(w, ISO_WIDTH * 1.4),
                      min(h, ISO_HEIGHT * 1.4))
    if d is None:
        return
    b = d.bounds()
    dx = ix0 + (w - (b[2] - b[0])) / 2.0 - b[0]
    dy = iy0 + (h - (b[3] - b[1])) / 2.0 - b[1]
    _put(page, view, d, dx + view['_move'][0], dy + view['_move'][1])


def compose_all(context):
    """The sheets of the room on screen alone."""
    sheets = drawing_set(context.scene)
    return [compose(context, sheets, i) for i in range(len(sheets))]


def project_rooms():
    """The project's room scenes, in the order the project lists them.
    A house is one scene: its rooms are sources within it
    (project_sources)."""
    return list(dict.fromkeys(s.scene for s in scope.room_sources()))


def project_sources(context=None):
    """What the project's set is drawn from, in print order: each room,
    and whatever another add-on adds (scope.register_source_provider)."""
    return scope.sources(context)


_page_cache = {}
_index = []


def set_index():
    """While the project's set is composed: every sheet in it, in order,
    as {'number', 'label', 'room', 'name'} -- for a cover sheet's index."""
    return [dict(entry) for entry in _index]


def compose_project(context):
    """Every source's sheets as one set: numbered straight through, the
    marks of one room carrying on from the room before. A sheet whose
    room has not changed since it was last composed is reused."""
    steps = compose_steps(context)
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def compose_steps(context):
    """compose_project a step at a time, for a caller that shows its
    progress: yields {'done', 'total', 'label'} before each room is read
    and each sheet is drawn (total is None until the rooms are read),
    and returns the pages. Every pause is outside a room's context
    override, which cannot be held while Blender runs other events."""
    sources = project_sources(context)
    scenes = list(dict.fromkeys(s.scene for s in sources))
    pages = []
    with views.showing_cages(scenes):
        counters = {}
        made = []
        for source in sources:
            yield {'done': 0, 'total': None,
                   'label': f"Reading {source.title}"}
            with views.in_room(context, source.scene) as ctx,                     scope.active(source):
                try:
                    sheets = drawing_set(ctx.scene, counters, source)
                    # Named here, with the source active: a wall is
                    # numbered within its room.
                    names = [sheet_name(ctx.scene, sh) for sh in sheets]
                    made.append((source, sheets, names))
                except Exception as exc:
                    print(f"Drawings: {source.title}: {exc}")
        count = counters.get('sheets', 0)
        _index[:] = [{'number': sheet.get('_number'),
                      'label': sheet.get('label') or '',
                      'room': source.title, 'name': name}
                     for source, sheets, names in made
                     for sheet, name in zip(sheets, names)]
        total = sum(len(sheets) for _s, sheets, _n in made)
        live = set()
        done = 0
        for source, sheets, names in made:
            if not sheets:
                continue
            room = source.scene
            stamp = (views._project_generation(room),
                     room.get(SET_PROP) or '', count)
            for i, sheet in enumerate(sheets):
                key = (source.key, i, sheet.get('_number'),
                       json.dumps(sheet, sort_keys=True, default=str))
                live.add(key)
                hit = _page_cache.get(key)
                if hit is None or hit[0] != stamp:
                    # Only a sheet that has to be drawn is worth a pause.
                    yield {'done': done, 'total': total,
                           'label': f"Drawing {names[i]}  ·  "
                                    f"{source.title}"}
                    with views.in_room(context, room) as ctx,                             scope.active(source):
                        hit = (stamp, compose(ctx, sheets, i, count))
                    _page_cache[key] = hit
                pages.append(hit[1])
                done += 1
        for key in [k for k in _page_cache if k not in live]:
            del _page_cache[key]
    return pages


def write_pdf(context, path, pages=None):
    """The project's set as a PDF. Returns the path written (beside
    `path` under another name when a viewer has that file locked)."""
    if pages is None:
        pages = compose_project(context)
    doc = hb_pdf.Document()
    for drawing in pages:
        drawing.place(doc.add_page(drawing.width, drawing.height))
    return em._print_save(doc, path)
