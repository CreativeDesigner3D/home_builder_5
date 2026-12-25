"""Where the edge treatment on a face frame stile starts and stops.

An end stile carries it on its outer edge. A mid stile carries it where
one of the two bays beside it stops short of the other: past that bay's
end the stile's edge is open to view, the way an end stile's is.

A start or stop set by hand is a distance from a reference: the cabinet,
the stile, base molding, or the openings and fronts of the bay beside
the stile.
"""

from ...units import inch
from . import solver_face_frame as solver

FROM_ITEMS = [
    ('CABINET_BOTTOM', "Cabinet Bottom", "Up from the cabinet's bottom"),
    ('CABINET_TOP', "Cabinet Top", "Down from the cabinet's top"),
    ('STILE_BOTTOM', "Stile Bottom", "Up from the bottom of this stile"),
    ('BASE_MOLDING', "Base Molding", "Up from the top of the base molding "
     "along the cabinet, or from the stile's bottom without one"),
    ('OPENING_BOTTOM', "Opening Bottom", "Up from the bottom edge of the "
     "lowest opening beside the stile"),
    ('OPENING_TOP', "Opening Top", "Down from the top edge of the highest "
     "opening beside the stile"),
    ('FRONT_BOTTOM', "Door Bottom", "Up from the bottom of the lowest door "
     "or drawer front beside the stile"),
    ('FRONT_TOP', "Door Top", "Down from the top of the highest door or "
     "drawer front beside the stile"),
]
# References measured down from.
_DOWN = ('CABINET_TOP', 'OPENING_TOP', 'FRONT_TOP')
# A stop of 0 from one of these is the top of the stile.
_FROM_BOTTOM = ('CABINET_BOTTOM', 'STILE_BOTTOM')
_NO_FRONT = ('NONE', 'APPLIANCE')
# A bay raised no more than this is only clearing its toe kick.
KICK_STEP = inch(6.0)
# Shorter runs than this are not milled.
MIN_RUN = inch(1.0)


def _bay_edge(layout, root, bay_index, fronts, top):
    """Cabinet-local Z of the lowest bottom (``top`` False) or highest
    top of the bay's openings, or of the fronts on them. A bay with no
    front answers with its opening."""
    import bpy
    try:
        rects = solver.bay_openings(layout, bay_index)['leaves']
    except Exception:
        return None
    base = solver.bay_cage_position(layout, bay_index)[2]
    openings, laps = [], []
    for rect in rects:
        if top:
            z = (base + rect['cage_z'] + rect['cage_dim_z']
                 - rect['reveal_top'])
        else:
            z = base + rect['cage_z'] + rect['reveal_bottom']
        openings.append(z)
        obj = bpy.data.objects.get(rect.get('obj_name') or '')
        op = getattr(obj, 'face_frame_opening', None)
        if op is None or op.front_type in _NO_FRONT:
            continue
        lap = solver.front_overlay(rect, root.face_frame_cabinet, op,
                                   'top' if top else 'bottom')
        laps.append(z + lap if top else z - lap)
    values = laps if fronts and laps else openings
    if not values:
        return None
    return max(values) if top else min(values)


def height(layout, root, bay_index, z0, z1, ref, value, molding_top,
           stop=False):
    """Cabinet-local Z of a start / stop ``value`` measured from ``ref``
    on a stile running z0..z1 beside ``bay_index``. ``molding_top`` is
    called for the cabinet-local top of the base molding, or None."""
    if stop and ref in _FROM_BOTTOM and value == 0.0:
        return z1
    datum = {'CABINET_BOTTOM': 0.0, 'CABINET_TOP': layout.dim_z}.get(ref)
    if ref == 'BASE_MOLDING':
        datum = molding_top()
    elif ref in ('OPENING_BOTTOM', 'OPENING_TOP', 'FRONT_BOTTOM',
                 'FRONT_TOP'):
        datum = _bay_edge(layout, root, bay_index, ref.startswith('FRONT'),
                          ref.endswith('TOP'))
    if datum is None:
        datum = z0
    return datum - value if ref in _DOWN else datum + value


def exposed_steps(layout, gap_index):
    """The mid stile's edges left open by a bay that stops short:
    solver.mid_stile_steps without the ones that only clear a toe
    kick."""
    out = []
    for step in solver.mid_stile_steps(layout, gap_index):
        if step['end'] == 'BOTTOM' and layout.cabinet_type != 'UPPER':
            short = gap_index + (0 if step['side'] == 'LEFT' else 1)
            if solver.bay_bottom_z(layout, short) <= KICK_STEP:
                continue
        out.append(step)
    return out


def mid_stile_exposed(root, gap_index):
    """True when this mid stile has an edge to treat."""
    try:
        return bool(exposed_steps(solver.FaceFrameLayout(root), gap_index))
    except Exception:
        return False


def custom_runs(root):
    """The edge treatments set by hand on the cabinet, for a note on a
    drawing: [{key, x, side, z0, z1, start, stop}] in cabinet-local
    lengths. x is the treated edge, ``side`` the way it faces, z0 / z1
    the run, and start / stop the same run measured from the cabinet's
    bottom (an end stile) or the stile's own (a mid stile)."""
    from . import types_face_frame as types
    out = []
    try:
        cab = types._wrap_cabinet(root)
        layout = solver.FaceFrameLayout(root)
    except Exception:
        return out
    props = root.face_frame_cabinet
    for child in root.children:
        role = child.get('hb_part_role')
        if child.hide_viewport:
            continue
        if role in (types.PART_ROLE_LEFT_STILE, types.PART_ROLE_RIGHT_STILE):
            side = 'LEFT' if role == types.PART_ROLE_LEFT_STILE else 'RIGHT'
            if not getattr(props, f'ct_{side.lower()}_custom'):
                continue
            near, far = cab._corner_treatment_span(layout, role, side, child)
            z0 = child.location.z
            z1 = z0 + types.GeoNodeCutpart(child).get_input('Length')
            if z1 - far - z0 - near < MIN_RUN:
                continue
            out.append({'key': side.lower(), 'side': side,
                        'x': 0.0 if side == 'LEFT' else props.width,
                        'z0': z0 + near, 'z1': z1 - far,
                        'start': z0 + near, 'stop': z1 - far})
        elif role == types.PART_ROLE_MID_STILE:
            gap = child.get('hb_mid_stile_index', 0)
            if not (0 <= gap < len(props.mid_stile_widths)
                    and props.mid_stile_widths[gap].ct_custom):
                continue
            x, _y, z0 = solver.mid_stile_position(layout, gap)
            length, width, _t = solver.mid_stile_dims(layout, gap)
            for run in cab._mid_stile_treatment_runs(layout, gap):
                left = run['side'] == 'LEFT'
                lo, hi = run['near'], length - run['far']
                out.append({
                    'key': f"mid{gap}_{run['axis'].lower()}",
                    'side': run['side'],
                    'x': (x + run['offset'] if left
                          else x + width - run['offset']),
                    'z0': z0 + lo, 'z1': z0 + hi,
                    'start': lo, 'stop': hi})
    return out
