"""Stock sizes for corner drawer cabinets.

The drawers in a pie cut drawer corner slide between two fixed channel
walls, so a product line may only build the cabinet in certain leg
sizes, always with the same stiles. A library that has such a list
registers it here; with nothing registered a corner drawer cabinet
takes any size and the style's stiles.

Sizes are in meters. The limit applies when a leg is edited or a
cabinet is placed; a saved cabinet keeps its size until then. A stile
the user has unlocked and widened adds its extra width to the leg on
its side, so the opening still comes out at the stock width.
"""
from ... import units

STILE_WIDTH = units.inch(1.5)

_sizes = ()


def register_sizes(sizes):
    global _sizes
    _sizes = tuple(sorted(sizes))


def unregister_sizes():
    global _sizes
    _sizes = ()


def applies(corner_type):
    return bool(_sizes) and corner_type == 'PIE_CUT_DRAWER'


def nearest(size):
    """The stock size closest to `size`, or `size` when none are set."""
    if not _sizes:
        return size
    return min(_sizes, key=lambda s: abs(s - size))


def _extra(cab_props, side):
    """How far an unlocked stile runs past the stock stile width."""
    if not getattr(cab_props, f'unlock_{side}_stile'):
        return 0.0
    return max(0.0, getattr(cab_props, f'{side}_stile_width') - STILE_WIDTH)


def leg_targets(cab_props, leg):
    """(width, depth) for the stock size the edited leg is nearest to.
    `leg` is 'width' or 'depth'. The right stile stands at the end of
    the width leg, the left one at the end of the depth leg."""
    extra = {'width': _extra(cab_props, 'right'),
             'depth': _extra(cab_props, 'left')}
    size = nearest(getattr(cab_props, leg) - extra[leg])
    return (size + extra['width'], size + extra['depth'])
