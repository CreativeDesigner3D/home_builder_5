"""The blocking between a cabinet and its casters, as built.

Blocking is cut from stock plywood, in layers where one piece isn't thick
enough. On casters that adjust, the bottom rail and the reveal decide how
thick it has to be, so a pair that leaves an odd thickness is answered with
the nearest reveals that don't.
"""

import bpy

from ... import hb_types, units
from ..common import bun_foot

ROLE = 'CASTER_BLOCKING'
KEY = 'hb_blocking_key'


def boards(root, side='FRONT'):
    """One side's boards, from the caster up."""
    out = [c for c in root.children if c.get('hb_part_role') == ROLE
           and str(c.get(KEY, '')).split(' ')[0] == side]
    out.sort(key=lambda o: o.location.z)
    return out


def _size(board, name):
    return float(hb_types.GeoNodeCutpart(board).get_input(name))


def thickness(root):
    return sum(_size(b, 'Thickness') for b in boards(root))


def depth(root):
    found = boards(root)
    return _size(found[0], 'Width') if found else 0.0


def is_stock(root):
    """False when the blocking is a thickness no plywood adds up to."""
    total = thickness(root)
    return total <= 0.0 or bool(bun_foot.stock_layers(total))


def nearest(root):
    """[(change, thickness)]: what moving the bottom of the cabinet by
    ``change`` leaves for blocking, for the stock sizes either side."""
    if is_stock(root):
        return []
    total = thickness(root)
    step = bun_foot.BLOCKING_STEP
    low = int(total / step) * step
    return [(t - total, t) for t in (low, low + step) if t > 1e-6]


def reveals(root):
    """[(reveal, thickness)] nearest the one set, on casters that adjust."""
    cab = root.face_frame_cabinet
    if not bun_foot.caster_adjusts(cab.caster_type):
        return []
    out = [(cab.toe_kick_height + change, t) for change, t in nearest(root)]
    return [r for r in out
            if 0.0 < r[0] <= bun_foot.stock_height(cab.caster_type) + 1e-6]


def _dist(value):
    return units.unit_to_string(bpy.context.scene.unit_settings, value)


def text(root):
    """'3/4"', '1" (2 layers)', or that it is no stock thickness."""
    total = thickness(root)
    if total <= 0.0:
        return "None"
    layers = bun_foot.stock_layers(total)
    if not layers:
        return _dist(total) + ", not stock"
    if len(layers) == 1:
        return _dist(total)
    return "%s (%d layers)" % (_dist(total), len(layers))


def reveal_choices(root):
    """Menu entries that each set one of the nearest reveals."""
    return [("%s Reveal, %s Blocking" % (_dist(reveal), _dist(t)),
             'hb_face_frame.set_caster_reveal', {'reveal': reveal})
            for reveal, t in reveals(root)]
