"""Which faces of a carcass part are finished.

A part carries two flags, Finish Top and Finish Bottom, one per face;
every carcass part faces out on its Bottom Surface and is finished there
unless told otherwise. Some sheet goods are only made the same on both
faces, so a part cut from one cannot be finished outside and lined
inside: a finished part is that material right through, and a part that
was never marked finished is the interior material right through.

The prefinished plywood interiors are a finish of their own: the top and
bottom of a box lined with one stay plywood right through where they
show, with nothing applied over them.
"""

PART_ROLE_KEY = 'hb_part_role'

# Sheet goods stocked only with the same face both sides.
TWO_SIDED_MATERIALS = frozenset(name.lower() for name in (
    'Cannes', 'Canvas', 'Cosmos', 'Dahlia', 'Dalia', 'Finesse', 'Novablack',
    'Phantom Charcoal', 'Phantom Ecru', 'Phantom Pearl', 'Pietra',
    'Samadhi', 'Sheer Linen', 'Veranda Teak',
))

# On a two-sided board these are finished only once marked: nobody sees
# the outside of a top, bottom or back until someone says they will.
_MARKED_ONLY_ROLES = ('TOP', 'BOTTOM', 'BACK', 'LEFT_BACK', 'RIGHT_BACK')

# Left bare on a box lined with a prefinished plywood, marked or not.
_BARE_PLY_ROLES = ('TOP', 'BOTTOM')

# The frame of a base assembly is structure under the cabinets, never a
# show face: it stays in the interior material whatever the cabinet wears.
_NEVER_FINISHED_ROLES = ('BASE_FRONT', 'BASE_BACK', 'BASE_LEFT_END',
                         'BASE_RIGHT_END', 'BASE_SUPPORT',
                         'BASE_SLEEPER_CLEAT', 'BASE_SLEEPER_CLEAT_LEFT',
                         'BASE_SLEEPER_CLEAT_RIGHT', 'BASE_FLOOR_CLEAT_FRONT',
                         'BASE_FLOOR_CLEAT_BACK',
                         # The boards a splitter puts between openings
                         # (drawer stretchers, fixed shelves, dividers)
                         # sit inside the box behind the fronts. They are
                         # made as plain cabinet parts, which face out on
                         # the bottom, so the role is what keeps them in
                         # the interior material.
                         'SPLITTER')


def is_two_sided(material_name):
    return (material_name or '').strip().lower() in TWO_SIDED_MATERIALS


def finished_faces(part, two_sided=False, ply_lined=False):
    """(top finished, bottom finished) for one carcass part. ``ply_lined``
    is asked by whoever picks the board for a cabinet lined with a
    prefinished plywood; the finish menus go by the marking alone."""
    if ply_lined and part.get(PART_ROLE_KEY) in _BARE_PLY_ROLES:
        return False, False
    if part.get(PART_ROLE_KEY) in _NEVER_FINISHED_ROLES:
        return False, False
    top = bool(part.get('Finish Top', False))
    if 'Finish Bottom' in part:
        bottom = bool(part['Finish Bottom'])
    else:
        bottom = not (two_sided
                      and part.get(PART_ROLE_KEY) in _MARKED_ONLY_ROLES)
    if two_sided:
        top = bottom = top or bottom
    return top, bottom
