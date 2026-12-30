"""How a paneled end is built where a base cabinet stands beside it.

A tall cabinet's paneled end runs floor to top. With a base cabinet against
its lower part there are three other ways to build it, picked per end on the
applied panel (Face_Frame_Cabinet_Props.panel_beside_base):

- FINISHED_SIDE: the panel stops level with the top of the base cabinet and
  a flat finished board runs from there to the floor.
- FILL_IN: the panel still runs to the floor. A rail stands at the top of
  the base cabinet and the opening under it holds a flat unfinished panel.
- OPEN: the same frame with nothing in the lower opening.

The heights come from the base cabinet and from the doors beside the end:
the rail's top edge lines up with the top of the bottom rail of the door
that stands over the base cabinet. With no base cabinet there the end is
built full, whatever is picked.
"""

from ... import units

MODE_ITEMS = [
    ('FULL', "Full Panel",
     "The paneled end runs from the floor to the top"),
    ('FINISHED_SIDE', "Finished Side Below",
     "The panel stops level with the top of the base cabinet, with a "
     "flat finished side from there to the floor"),
    ('FILL_IN', "Fill-In Panel Below",
     "A rail at the top of the base cabinet, with a flat unfinished "
     "panel filling the opening below it"),
    ('OPEN', "Omit Fill-In",
     "A rail at the top of the base cabinet, with the opening below it "
     "left empty"),
]

# On the opening cage below the rail: its mode. The opening is rebuilt from
# the panel's pick each time, so it carries no settings of its own.
LOWER_OPENING_TAG = 'HB_BESIDE_BASE_OPENING'
# On the panel: the heights it was last built to, so a change to the base
# cabinet can tell whether this end has to follow.
BUILT_KEY = 'HB_BESIDE_BASE_BUILT'

RAIL_BELOW_TOP = units.inch(0.5)
BOTTOM_RAIL_TO_FLOOR = units.inch(3.0)
# The base cabinet has to stop at least this far short of the end's top.
MIN_PANEL_ABOVE = units.inch(12.0)
# How far over the base cabinet a door rail can be and still set the rail.
RAIL_SEARCH = units.inch(12.0)
_EPS = units.inch(0.03125)


def base_beside(cab_obj, side):
    """The base cabinet standing against the given end, or None."""
    from . import exposure
    left, right = exposure._find_immediate_face_frame_neighbors(cab_obj)
    base = left if side == 'LEFT' else right
    if base is None and cab_obj.parent is not None:
        base = exposure._meeting_end_neighbor(
            cab_obj, side.lower(), corners_only=True)
    if base is None or base.get('IS_LEG_PRODUCT'):
        return None
    props = base.face_frame_cabinet
    if props.cabinet_type not in ('BASE', 'LAP_DRAWER'):
        return None
    top = _top_in(base, cab_obj)
    if (top < MIN_PANEL_ABOVE
            or top > cab_obj.face_frame_cabinet.height - MIN_PANEL_ABOVE):
        return None
    return base


def _top_in(base, cab_obj):
    return (base.location.z + base.face_frame_cabinet.height
            - cab_obj.location.z)


def _stile_to_floor(base, side):
    """True when the base cabinet's stile against this end runs to the
    floor."""
    props = base.face_frame_cabinet
    facing = 'right' if side == 'LEFT' else 'left'
    return (props.toe_kick_type == 'FLUSH'
            or getattr(props, f'extend_{facing}_stile_to_floor'))


def mode_of(panel_obj):
    """The pick on an applied panel, FULL where it does not apply."""
    from . import types_face_frame as types_ff
    props = panel_obj.face_frame_cabinet
    if (props.panel_beside_base == 'FULL' or props.panel_x_frame
            or not props.panel_split_auto
            or panel_obj.get(types_ff.TAG_APPLIED_PANEL_SIDE)
            not in ('LEFT', 'RIGHT')):
        return 'FULL'
    return props.panel_beside_base


def panel_on(cab_obj, side):
    """The applied panel on one end of a cabinet, or None."""
    from . import types_face_frame as types_ff
    return next((c for c in cab_obj.children
                 if c.get(types_ff.TAG_APPLIED_PANEL_SIDE) == side), None)


def heights(cab_obj, side):
    """{'mode', 'base_top', 'to_floor'} for one end, or None when it is
    built full. Reads no doors, so it holds at any point of a recalc."""
    cab = cab_obj.face_frame_cabinet
    if (not cab.panel_frame_auto
            or getattr(cab, f'{side.lower()}_finished_end_condition')
            != 'PANELED'):
        return None
    panel_obj = panel_on(cab_obj, side)
    if panel_obj is None:
        return None
    mode = mode_of(panel_obj)
    if mode == 'FULL':
        return None
    base = base_beside(cab_obj, side)
    if base is None:
        return None
    return {'mode': mode, 'base_top': _top_in(base, cab_obj),
            'to_floor': _stile_to_floor(base, side)}


def plan(cab_obj, side):
    """heights() plus 'rail_top': where the rail over the base cabinet
    ends. Only once the cabinet's own doors have been sized."""
    info = heights(cab_obj, side)
    if info is not None:
        info['rail_top'] = _rail_top(cab_obj, side, info['base_top'])
    return info


def _rail_top(cab_obj, side, base_top):
    from . import applied_panel_sizing as sizing
    from . import types_face_frame as types_ff
    door_rail = sizing._door_rail_width(cab_obj)
    bays = sorted((c for c in cab_obj.children
                   if c.get(types_ff.TAG_BAY_CAGE)),
                  key=lambda b: b.face_frame_bay.bay_index)
    tops = []
    if bays and door_rail > 0.0:
        bay = bays[0] if side == 'LEFT' else bays[-1]
        tops = [sizing._z_in_cabinet(o, cab_obj) + door_rail
                for o in bay.children_recursive
                if o.get('hb_part_role') == 'DOOR']
        tops += [bay.location.z + r['z_bottom'] + r['splitter_width']
                 for r in sizing._detect_door_mid_rails(cab_obj, bay, bay)]
    near = [z for z in tops
            if base_top + RAIL_BELOW_TOP < z <= base_top + RAIL_SEARCH]
    if near:
        return min(near)
    return base_top + (door_rail or cab_obj.face_frame_cabinet.top_rail_width)


def fit_rails(info, rails, bay_z):
    """The panel's mid rails for this construction: the ones over the rail
    at the base cabinet as they are, and that rail itself where the frame
    runs on below it."""
    kept = [r for r in rails
            if r['z_bottom'] > 0.0
            and bay_z + r['z_bottom'] > info['rail_top'] + _EPS]
    if info['mode'] != 'FINISHED_SIDE':
        bottom = info['base_top'] - RAIL_BELOW_TOP
        kept.append({'z_bottom': max(0.0, bottom - bay_z),
                     'splitter_width': info['rail_top'] - bottom,
                     'beside_base': info['mode']})
    return kept


def bottom_rail(info, normal):
    """The panel's bottom rail width."""
    if info['mode'] == 'FINISHED_SIDE':
        return info['rail_top'] - info['base_top']
    return BOTTOM_RAIL_TO_FLOOR if info['to_floor'] else normal


def is_fill_in(part_obj):
    """True for the unfinished panel in the opening below the rail."""
    cur = part_obj.parent
    while cur is not None:
        tag = cur.get(LOWER_OPENING_TAG)
        if tag:
            return tag == 'FILL_IN'
        cur = cur.parent
    return False


def _signature(cab_obj, side):
    info = heights(cab_obj, side)
    if info is None:
        return ""
    return "%.5f %d" % (info['base_top'], info['to_floor'])


def stamp(cab_obj, panel_obj, side):
    """Remember what the panel was built to."""
    if panel_obj.face_frame_cabinet.panel_beside_base != 'FULL':
        panel_obj[BUILT_KEY] = _signature(cab_obj, side)
    elif BUILT_KEY in panel_obj:
        del panel_obj[BUILT_KEY]


def after_recalc(cab_obj):
    """Rebuild the taller cabinet beside a base cabinet when its end was
    built to a height the base cabinet no longer has."""
    if (cab_obj.parent is None
            or cab_obj.face_frame_cabinet.cabinet_type
            not in ('BASE', 'LAP_DRAWER')):
        return
    from . import exposure
    from . import types_face_frame as types_ff
    left, right = exposure._find_immediate_face_frame_neighbors(cab_obj)
    for other, side in ((left, 'RIGHT'), (right, 'LEFT')):
        if other is None:
            continue
        panel_obj = panel_on(other, side)
        if (panel_obj is not None and BUILT_KEY in panel_obj
                and panel_obj[BUILT_KEY] != _signature(other, side)):
            types_ff.recalculate_face_frame_cabinet(other)


def picked(props):
    """A construction was picked on an applied panel. The rails it sets go
    back to following it, then the cabinet rebuilds."""
    from . import types_face_frame as types_ff
    panel_obj = props.id_data
    with types_ff.suspend_recalc():
        if props.panel_beside_base != 'FULL':
            props.unlock_bottom_rail = False
            for child in panel_obj.children:
                if child.get(types_ff.TAG_BAY_CAGE):
                    child.face_frame_bay.unlock_bottom_rail = False


def shown(props):
    """True where the pick has something to say: a paneled end with a base
    cabinet beside it, or one that already has a pick."""
    from . import types_face_frame as types_ff
    panel_obj = props.id_data
    side = panel_obj.get(types_ff.TAG_APPLIED_PANEL_SIDE)
    host = panel_obj.parent
    if side not in ('LEFT', 'RIGHT') or host is None:
        return False
    if not props.panel_split_auto or props.panel_x_frame:
        return False
    if getattr(host.face_frame_cabinet,
               f'{side.lower()}_finished_end_condition') != 'PANELED':
        return False
    return (props.panel_beside_base != 'FULL'
            or base_beside(host, side) is not None)


def sets_rows(props):
    """True when the pick decides the panel's rows itself."""
    return props.panel_beside_base in ('FILL_IN', 'OPEN') and shown(props)
