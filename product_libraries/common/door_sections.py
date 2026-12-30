"""True cross-sections of the framed door series.

Each series is held the way the shop's section drawing shows it: the
profile cut into the frame member, the groove in the member's inner edge,
the panel seated in that groove, and any molding applied to the face.
The 3D doors sweep them (the "Sweep sections" at the end) and a drawing
of a door cut through takes them whole (section). door_profiles.py
carries the cutter shapes a style with its own profile picks uses.

All sizes are inches on 3/4" stock. Points are (u, v): u from the
opening edge of the member, negative into the member and positive over
the panel; v from the door's front face toward its back, negative for a
molding standing proud of the face.
"""

STOCK = 0.75

# Groove: (front wall, back wall, depth into the member).
_GROOVE = (0.375, 0.625, 0.5)
_GROOVE_MITERED = (0.40625, 0.625, 0.625)

# ---- Profiles cut into the member's front inner edge ----------------
# From the front face to the groove's front wall.

_PLAIN = ((0.0, 0.0), (0.0, 0.375))

_OGEE = (
    (-0.249, 0), (-0.249, 0.098), (-0.224, 0.097), (-0.198, 0.101),
    (-0.149, 0.118), (-0.104, 0.144), (-0.065, 0.179), (-0.034, 0.221),
    (-0.012, 0.268), (0, 0.319), (0, 0.375),
)

_COVE = (
    (-0.224, 0), (-0.223, 0.091), (-0.178, 0.096), (-0.137, 0.108),
    (-0.099, 0.129), (-0.066, 0.156), (-0.038, 0.189), (-0.018, 0.226),
    (-0.005, 0.268), (0, 0.312), (0, 0.375),
)

_SCOOP_CHAMFER = (
    (-0.177, 0), (0, 0.178), (0, 0.375),
)

_SLOPE = (
    (-0.158, 0), (0, 0.375),
)

_CURLED_COVE = (
    (-0.239, 0), (-0.239, 0.129), (-0.162, 0.138), (-0.129, 0.15),
    (-0.098, 0.166), (-0.07, 0.188), (-0.046, 0.213), (-0.026, 0.242),
    (-0.011, 0.274), (0, 0.321), (-0.006, 0.344), (-0.012, 0.354),
    (-0.027, 0.375),
)

_BENTON_COVE = (
    (-0.23, 0), (-0.23, 0.13), (-0.195, 0.133), (-0.155, 0.14),
    (-0.118, 0.154), (-0.084, 0.175), (-0.055, 0.202), (-0.03, 0.233),
    (-0.012, 0.269), (-0.001, 0.308), (0, 0.333), (-0.011, 0.355),
    (-0.028, 0.37), (-0.053, 0.375),
)

_QUIRK_BEAD = (
    (-0.301, 0), (-0.301, 0.121), (-0.239, 0.119), (-0.23, 0.073),
    (-0.219, 0.053), (-0.204, 0.035), (-0.186, 0.02), (-0.144, 0),
    (-0.095, 0), (-0.073, 0.009), (-0.053, 0.02), (-0.035, 0.035),
    (-0.02, 0.053), (-0.009, 0.073), (0, 0.095), (0, 0.121), (0, 0.375),
)

_STEPPED_OGEE = (
    (-0.453, 0), (-0.453, 0.045), (-0.418, 0.047), (-0.384, 0.054),
    (-0.351, 0.064), (-0.32, 0.079), (-0.291, 0.097), (-0.266, 0.118),
    (-0.242, 0.143), (-0.223, 0.171), (-0.201, 0.193), (-0.151, 0.231),
    (-0.094, 0.257), (-0.032, 0.271), (0, 0.273), (0, 0.375),
)

_WIDE_SLOPE = (
    (-0.687, 0), (-0.687, 0.093), (0, 0.249), (0, 0.375),
)

_STEP = (
    (-0.272, 0), (-0.272, 0.189), (0, 0.189), (0, 0.375),
)

_CHAMFER = (
    (-0.177, 0), (0, 0.175), (0, 0.375),
)

_SOFT_OGEE = (
    (-0.377, 0), (-0.34, 0.054), (-0.318, 0.077), (-0.266, 0.114),
    (-0.207, 0.137), (-0.142, 0.149), (-0.111, 0.16), (-0.083, 0.176),
    (-0.058, 0.197), (-0.036, 0.221), (-0.019, 0.248), (-0.006, 0.279),
    (0, 0.311), (0, 0.375),
)

# Back inner corners that are rounded over.

_CURLED_BACK = (
    (-0.029, 0.625), (-0.018, 0.627), (-0.005, 0.634), (0, 0.646),
)

# ---- Glass -----------------------------------------------------------
# The groove gives way to a rabbet open to the back, the pane against
# the wall the groove's front stood on.

_GLASS = 0.125
# How far the rabbet runs into the member from the opening edge. Where a
# molding covers the edge the member runs out under it instead (< 0).
_GLASS_RABBET = 0.36
_GLASS_LEDGE = -0.23

# ---- Raised panels, groove wall to field -----------------------------

_RAISE_OGEE = (
    (0.063, 0.375), (0.277, 0.362), (0.492, 0.334), (0.7, 0.296),
    (0.732, 0.283), (0.756, 0.263), (0.773, 0.237), (0.781, 0.205),
    (0.795, 0.168), (0.817, 0.14), (0.831, 0.129), (0.847, 0.12),
    (0.882, 0.113), (1.027, 0.113), (1.029, 0.076), (1.044, 0.041),
    (1.056, 0.026), (1.088, 0),
)

_RAISE_BEVEL = (
    (0, 0.375), (1.614, 0.072), (1.614, 0),
)

_RAISE_CURVE = (
    (0, 0.375), (0.161, 0.366), (0.32, 0.343), (0.481, 0.312),
    (0.636, 0.271), (0.791, 0.217), (0.94, 0.154), (1.085, 0.082),
    (1.225, 0),
)

_RAISE_STEPPED_OGEE = (
    (0.081, 0.381), (0.137, 0.38), (0.196, 0.374), (0.254, 0.366),
    (0.312, 0.353), (0.369, 0.338), (0.425, 0.319), (0.48, 0.297),
    (0.576, 0.251), (0.664, 0.218), (0.754, 0.196), (0.847, 0.185),
    (0.896, 0.185), (0.909, 0.18), (0.919, 0.16), (0.919, 0.14),
    (0.924, 0.128), (0.935, 0.12), (0.969, 0.109), (1.002, 0.094),
    (1.032, 0.074), (1.059, 0.05),
)

_RAISE_BENTON = (
    (-0.017, 0.375), (1.103, 0.241), (1.11, 0.197), (1.126, 0.158),
    (1.152, 0.125), (1.185, 0.099), (1.224, 0.083), (1.266, 0.077),
    (1.321, 0.077), (1.321, 0.05),
)

_RAISE_SWEEP = (
    (0.241, 0.375), (0.376, 0.36), (0.442, 0.347), (0.507, 0.33),
    (0.633, 0.285), (0.815, 0.197), (0.911, 0.161), (0.976, 0.142),
    (1.043, 0.127), (1.144, 0.111), (1.247, 0.104), (1.349, 0.103),
    (1.422, 0),
)

_RAISE_STEP = (
    (1.225, 0.375), (1.225, 0.064),
)

_RAISE_FACETED = (
    (0, 0.375), (0.688, 0.317), (0.718, 0.3), (0.725, 0.291),
    (0.733, 0.27), (1.103, 0.116), (1.103, 0),
)

_RAISE_MITERED = (
    (0.498, 0.406), (0.583, 0.394), (0.599, 0.387), (0.652, 0.375),
    (0.781, 0.324), (0.873, 0.296), (1.042, 0.268), (1.053, 0.258),
    (1.06, 0.242), (1.067, 0.21), (1.079, 0.18), (1.095, 0.153),
    (1.116, 0.13), (1.14, 0.11), (1.168, 0.095), (1.198, 0.084),
    (1.232, 0.079), (1.242, 0.072), (1.245, 0),
)

# ---- Mitered members, outer back corner to groove --------------------

_MEMBER_HARMONY = (
    (-3, 0.75), (-2.987, 0.252), (-2.978, 0.211), (-2.965, 0.192),
    (-2.918, 0.158), (-2.874, 0.135), (-2.792, 0.101), (-2.634, 0.057),
    (-2.477, 0.025), (-2.332, 0.009), (-2.25, 0.006), (-2.219, 0),
    (-1.998, 0), (-1.956, 0.018), (-1.923, 0.048), (-1.911, 0.067),
    (-1.897, 0.11), (-1.884, 0.126), (-1.82, 0.123), (-1.805, 0.111),
    (-1.792, 0.067), (-1.764, 0.032), (-1.746, 0.018), (-1.704, 0),
    (-1.658, 0), (-1.616, 0.018), (-1.598, 0.032), (-1.583, 0.048),
    (-1.571, 0.067), (-1.562, 0.088), (-1.558, 0.111), (-1.55, 0.121),
    (-0.449, 0.123), (-0.434, 0.111), (-0.421, 0.067), (-0.409, 0.048),
    (-0.376, 0.018), (-0.334, 0), (-0.287, 0), (-0.245, 0.018),
    (-0.212, 0.048), (-0.2, 0.067), (-0.191, 0.088), (-0.186, 0.11),
    (-0.179, 0.121), (-0.084, 0.126), (-0.066, 0.13), (-0.034, 0.147),
    (-0.021, 0.16), (-0.004, 0.192), (0, 0.21), (0, 0.359), (0, 0.375),
    (-0.01, 0.386), (-0.025, 0.40625),
)

_MEMBER_MELVILLE = (
    (-2.585, 0.75), (-2.585, 0), (-0.845, 0), (0, 0.327), (0, 0.375),
)

_MEMBER_NANTUCKET = (
    (-3, 0.75), (-2.99, 0.189), (-2.987, 0.152), (-2.977, 0.119),
    (-2.962, 0.088), (-2.942, 0.061), (-2.917, 0.038), (-2.888, 0.02),
    (-2.856, 0.007), (-2.821, 0), (-2.786, 0), (-2.752, 0.006),
    (-2.72, 0.018), (-2.691, 0.036), (-2.666, 0.058), (-2.645, 0.085),
    (-2.629, 0.116), (-2.614, 0.164), (-2.604, 0.175), (-2.591, 0.183),
    (-2.575, 0.185), (-2.552, 0.182), (-2.54, 0.175), (-2.525, 0.153),
    (-2.523, 0), (-0.968, 0), (-0.968, 0.113), (-0.962, 0.129),
    (-0.952, 0.144), (-0.937, 0.153), (-0.919, 0.157), (-0.906, 0.155),
    (-0.894, 0.149), (-0.877, 0.129), (-0.874, 0.113), (-0.874, 0.034),
    (-0.811, 0.037), (-0.77, 0.05), (-0.741, 0.066), (-0.678, 0.113),
    (-0.669, 0.126), (-0.631, 0.157), (-0.621, 0.17), (-0.574, 0.208),
    (-0.546, 0.223), (-0.489, 0.242), (-0.435, 0.255), (-0.401, 0.283),
    (-0.265, 0.283), (-0.248, 0.268), (-0.238, 0.237), (-0.228, 0.223),
    (-0.204, 0.202), (-0.173, 0.19), (-0.139, 0.19), (-0.123, 0.195),
    (-0.108, 0.202), (-0.084, 0.223), (-0.068, 0.252), (-0.064, 0.268),
    (-0.051, 0.283), (0, 0.283), (0, 0.362), (0, 0.378), (-0.01, 0.389),
    (-0.025, 0.40625),
)

_MEMBER_PROVIDENCE = (
    (-3, 0.75), (-2.993, 0.184), (-2.98, 0.116), (-2.945, 0.061),
    (-2.892, 0.02), (-2.826, 0), (-2.757, 0.004), (-2.696, 0.03),
    (-2.647, 0.076), (-2.618, 0.137), (-2.386, 0.079), (-2.148, 0.036),
    (-1.909, 0.01), (-1.669, 0), (-1.428, 0.01), (-1.189, 0.036),
    (-0.952, 0.079), (-0.716, 0.139), (-0.703, 0.094), (-0.677, 0.056),
    (-0.64, 0.028), (-0.595, 0.013), (-0.547, 0.013), (-0.502, 0.027),
    (-0.465, 0.054), (-0.438, 0.092), (-0.339, 0.125), (-0.307, 0.144),
    (-0.279, 0.169), (-0.205, 0.184), (-0.174, 0.202), (-0.142, 0.227),
    (-0.107, 0.243), (-0.066, 0.25), (-0.027, 0.272), (-0.004, 0.31),
    (0, 0.352), (-0.018, 0.389), (-0.033, 0.40625),
)

_MITERED_BACK = (
    (-0.049, 0.626), (-0.038, 0.63), (-0.018, 0.643), (-0.005, 0.663),
    (0, 0.686),
)

# ---- Applied moldings ------------------------------------------------

_APPLIED_BECKONY = (
    (-1.573, 0), (-1.573, -0.189), (-1.567, -0.216), (-1.554, -0.236),
    (-1.533, -0.25), (-1.445, -0.255), (-1.425, -0.306), (-1.399, -0.354),
    (-1.366, -0.396), (-1.328, -0.433), (-1.285, -0.464), (-1.237, -0.489),
    (-1.186, -0.506), (-1.132, -0.515), (-1.077, -0.516), (-1.024, -0.509),
    (-0.973, -0.494), (-0.924, -0.472), (-0.88, -0.443), (-0.84, -0.407),
    (-0.805, -0.365), (-0.778, -0.315), (-0.723, -0.312), (-0.7, -0.302),
    (-0.68, -0.287), (-0.623, -0.227), (-0.589, -0.207), (-0.533, -0.189),
    (-0.405, -0.187), (-0.385, -0.173), (-0.371, -0.153), (-0.369, 0),
)

_APPLIED_CLOVER = (
    (-1.115, 0), (-1.103, -0.036), (-1.085, -0.065), (-1.064, -0.091),
    (-1.038, -0.112), (-1.009, -0.129), (-0.978, -0.141), (-0.945, -0.147),
    (-0.91, -0.147), (-0.898, -0.17), (-0.881, -0.189), (-0.862, -0.207),
    (-0.841, -0.221), (-0.794, -0.24), (-0.742, -0.246), (-0.716, -0.245),
    (-0.691, -0.24), (-0.643, -0.221), (-0.622, -0.207), (-0.603, -0.189),
    (-0.587, -0.17), (-0.574, -0.147), (-0.54, -0.147), (-0.506, -0.141),
    (-0.475, -0.129), (-0.446, -0.112), (-0.42, -0.091), (-0.399, -0.065),
    (-0.382, -0.036), (-0.369, 0),
)

# ---- Series ----------------------------------------------------------
# run      profile cut into the member (five-piece doors)
# rail     the rails' profile, when it is not the stiles' run
# member   the whole member face, outer back corner first (mitered doors)
# faces    parts of a member's face that take up a change of width, in
#          the order tried
# raise    raised panel's front, from the groove wall to its field
# back     the member's back inner corner, when it is not square
# groove   when it is not the standard one
# applied  molding on the face
# panel    (front, back) of a recessed panel thicker than the groove
# glass    (stiles, rails) rabbet for glass, when it is not the standard


def _member(points, *faces):
    return {'member': points, 'faces': faces, 'back': _MITERED_BACK,
            'groove': _GROOVE_MITERED, 'raise': _RAISE_MITERED}


SECTIONS = {
    'Beckony': {'run': _OGEE, 'raise': _RAISE_OGEE,
                'applied': _APPLIED_BECKONY},
    'Benton': {'run': _BENTON_COVE, 'raise': _RAISE_BENTON,
               'back': _CURLED_BACK},
    'Bristol': {'run': ((0.0, 0.0), (0.0, 0.125)),
                'groove': (0.125, 0.375, 0.5)},
    'Brunswick': {'run': _PLAIN, 'glass': (0.5, _GLASS_LEDGE)},
    'Century': {'run': _SCOOP_CHAMFER, 'raise': _RAISE_CURVE},
    'Classic': {'run': _OGEE, 'raise': _RAISE_OGEE},
    'Clover': {'run': _OGEE, 'raise': _RAISE_OGEE,
               'applied': _APPLIED_CLOVER},
    'Colonial': {'run': _COVE, 'raise': _RAISE_BEVEL},
    'Craftsman': {'run': _SLOPE},
    'Fairway': {'run': _CURLED_COVE, 'raise': _RAISE_STEPPED_OGEE,
                'back': _CURLED_BACK},
    'Hampton': {'run': _QUIRK_BEAD},
    'Harmony': _member(_MEMBER_HARMONY, (-1.5, -0.5), (-2.9, -0.5)),
    'Havana': {'run': _STEPPED_OGEE, 'raise': _RAISE_SWEEP},
    'Highlander': {'run': _PLAIN, 'raise': _RAISE_STEP},
    'Joviso': {'run': _PLAIN, 'raise': _RAISE_FACETED},
    'Kelli': {'run': _PLAIN, 'glass': (_GLASS_LEDGE, _GLASS_LEDGE)},
    'Konza': {'run': ((0.0, 0.0), (0.0, 0.09375)),
              'groove': (0.09375, 0.40625, 0.3125),
              'panel': (0.09375, 0.71875)},
    'Marketplace': {'run': _WIDE_SLOPE},
    'Melville': {'member': _MEMBER_MELVILLE, 'faces': ((-2.5, -0.9),)},
    'Metro': {'run': _STEP},
    'Montana': {'run': _CHAMFER, 'rail': _COVE, 'raise': _RAISE_BEVEL},
    'Montauk': {'run': _PLAIN, 'rail': _WIDE_SLOPE, 'glass': (0.5, 0.5)},
    'Nantucket': _member(_MEMBER_NANTUCKET, (-2.52, -0.97)),
    'Providence': _member(_MEMBER_PROVIDENCE, (-2.617, -0.717)),
    'Shaker': {'run': _PLAIN},
    'Traditional': {'run': _SOFT_OGEE, 'raise': _RAISE_CURVE},
    'Victorian': {'run': _PLAIN,
                  'glass': (_GLASS_LEDGE, _GLASS_LEDGE)},
}

# Smallest piece of a member's face left when it narrows.
_MIN_FACE = 0.02


def has_section(series):
    """True when the series has a section here."""
    return series in SECTIONS


def _to_width(points, faces, width):
    """A mitered member's face at ``width``: one part of it stretches or
    shrinks, everything on either side keeps its size."""
    delta = width - max(-u for u, _v in points)
    if abs(delta) < 1e-6:
        return list(points)
    for a, b in faces:
        if b - a + delta < _MIN_FACE:
            continue
        k = (b - a + delta) / (b - a)
        return [(u if u >= b else b - (b - u) * k if u > a
                 else u - delta, v) for u, v in points]
    return list(points)


def _outer(edge, width, limit):
    """The member's outer edge, back corner first. ``edge`` is a door edge
    section, u in from the door's edge, front face end first."""
    if not edge:
        return [(-width, STOCK), (-width, 0.0)]
    pts = [(-width + u, v) for u, v in reversed(edge)]
    if pts[0][1] < STOCK - 1e-6:
        pts.insert(0, (pts[0][0], STOCK))
    return [p for p in pts if p[0] < limit - 1e-6]


def grooved_frame(run, width, edge=None, groove=_GROOVE, back=None,
                  rabbet=None):
    """Closed outline of a member with ``run`` cut into its front inner
    edge and the panel groove, or a ``rabbet`` for glass, behind it."""
    return _close(_outer(edge, width, run[0][0]) + list(run), groove, back,
                  rabbet)


def _close(face, groove, back=None, rabbet=None):
    """A member's face carried round the groove, or the rabbet for glass,
    to its back corner."""
    g0, g1, depth = groove
    pts = list(face)
    if abs(pts[-1][1] - g0) > 1e-6:
        pts.append((pts[-1][0], g0))
    if rabbet is not None:
        return pts + [(-rabbet, g0), (-rabbet, STOCK)]
    pts += [(-depth, g0), (-depth, g1)]
    pts += list(back) if back else [(0.0, g1)]
    pts.append((0.0, STOCK))
    return pts


def panel_lines(groove, start, raised=None, faces=None, run=2.5,
                shoulder=0.0):
    """The panel's front and back lines, from the member to ``run`` past
    the opening edge. ``start`` is where its front leaves the groove."""
    g0, g1, _depth = groove
    front = [(start, g0)]
    back = [(0.0, g1)]
    if raised:
        front += [p for p in raised if p[0] > start + 1e-6 or p[1] != g0]
    elif faces:
        # A panel thicker than the groove steps out to its own faces
        # ``shoulder`` clear of the member.
        for line, wall, face in ((front, g0, faces[0]), (back, g1, faces[1])):
            if abs(face - wall) > 1e-4:
                line += [(shoulder, wall), (shoulder, face)]
    out = []
    for line in (front, back):
        line = _cut_at(line, run)
        if line[-1][0] < run - 1e-6:
            line.append((run, line[-1][1]))
        out.append(line)
    return out


def _cut_at(line, run):
    """The part of a line up to u = run."""
    out = [line[0]]
    for a, b in zip(line, line[1:]):
        if b[0] > run + 1e-9:
            t = (run - a[0]) / (b[0] - a[0])
            out.append((run, a[1] + (b[1] - a[1]) * t))
            break
        out.append(b)
    return out


def section(series, width, raised=False, panel=None, edge=None, run=2.5,
            rail=False, glass=False):
    """The door cut across one frame member, or None for a series that has
    no section here.

    width   -- member width
    raised  -- raised panel, where the series makes one
    panel   -- thickness of a recessed panel, None for the groove's
    edge    -- outer door edge, [(u in from the door's edge, v)]; a
               mitered member has its own
    run     -- how far past the opening edge the panel is drawn
    rail    -- cut a rail instead of a stile, for a series whose rails
               have a profile of their own
    glass   -- a pane of glass in place of the panel

    Returns dict(frame=closed outline, panel=[front line, back line],
    applied=closed outline or None).
    """
    spec = SECTIONS.get(series)
    if spec is None:
        return None
    groove = spec.get('groove', _GROOVE)
    g0, g1, _depth = groove
    # A thick panel's own frame holds its glass.
    glass = glass and 'panel' not in spec
    rabbet = (spec.get('glass', (_GLASS_RABBET, _GLASS_RABBET))[bool(rail)]
              if glass else None)
    if 'member' in spec:
        pts = _to_width(spec['member'], spec['faces'], width)
        frame = _close(pts, groove, spec.get('back'), rabbet)
        leave = pts[-1][0]
    else:
        cut = _run(spec, rail)
        frame = grooved_frame(cut, width, edge, groove, spec.get('back'),
                              rabbet)
        leave = cut[-1][0]
    if glass:
        return {'frame': frame,
                'panel': [[(max(leave, -rabbet), g0), (run, g0)],
                          [(-rabbet, g0 + _GLASS), (run, g0 + _GLASS)]],
                'applied': list(spec['applied']) if spec.get('applied')
                else None}
    shape = spec.get('raise') if raised else None
    faces = spec.get('panel')
    shoulder = 0.0
    if shape is None and faces is None and panel is not None \
            and abs(panel - (g1 - g0)) > 0.05:
        faces = (max(g1 - panel, 0.0), g1)
        shoulder = 0.03125
    applied = spec.get('applied')
    return {'frame': frame,
            'panel': panel_lines(groove, leave, shape, faces, run, shoulder),
            'applied': list(applied) if applied else None}


# ---- Sweep sections for the 3D doors ---------------------------------
# The same shapes the way door_builder sweeps them: meters, scaled to
# the door's thickness, u running into the opening from the edge the
# strips start at. A door's members stop short of the opening by the
# profile's width and its cells grow by it, so that edge is the
# opening edge less the profile width.

_INCH = 0.0254


def _scales(thickness):
    return _INCH, thickness / STOCK


def _wall(spec):
    return spec.get('groove', _GROOVE)


def _run(spec, rail=False):
    return (spec.get('rail') if rail else None) or spec.get('run', ())


def _run_width(spec, rail=False):
    """How far a five-piece series' profile cuts into its stiles, or its
    rails."""
    return max((-u for u, _v in _run(spec, rail)), default=0.0)


def rails_differ(series):
    """True when the series' rails have a profile of their own."""
    return 'rail' in SECTIONS[series]


def _loop(points):
    """Points without repeats, as a counter-clockwise closed loop."""
    out = []
    for p in points:
        if not out or abs(p[0] - out[-1][0]) > 1e-9 \
                or abs(p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    area = sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(out, out[1:] + out[:1]))
    return out[::-1] if area < 0.0 else out


def sticking_loop(series, thickness, panel_front=None, rail=False):
    """The member's profiled front inner edge, in front of the panel, or
    None for a series with a square one. ``panel_front`` is the face of
    a flat panel, None to stop at the groove. ``rail`` gives the rails'
    edge, the stiles' otherwise."""
    spec = SECTIONS[series]
    w = _run_width(spec, rail)
    if w <= 0.0:
        return None
    ku, kv = _scales(thickness)
    pts = [((u + w) * ku, v * kv) for u, v in _run(spec, rail)]
    floor = _wall(spec)[0] * kv
    if panel_front is not None:
        floor = min(panel_front, thickness)
    pts = [(u, min(v, floor)) for u, v in pts]
    return _loop(pts + [(pts[-1][0], floor), (0.0, floor)])


def back_loop(series, thickness, rail=False):
    """The member's inner edge behind the panel, or None for a series
    whose member stops square at the opening."""
    spec = SECTIONS[series]
    w = _run_width(spec, rail)
    if w <= 0.0:
        return None
    ku, kv = _scales(thickness)
    pts = ([(-w, _wall(spec)[1])]
           + list(spec.get('back') or [(0.0, _wall(spec)[1])])
           + [(0.0, STOCK), (-w, STOCK)])
    return _loop([((u + w) * ku, v * kv) for u, v in pts])


def applied_loop(series, thickness):
    """The molding on the member's face, or None."""
    spec = SECTIONS[series]
    if not spec.get('applied'):
        return None
    w = _run_width(spec)
    ku = _scales(thickness)[0]
    return _loop([((u + w) * ku, v * ku) for u, v in spec['applied']])


def raised_field(series, thickness):
    """(thickness, inset) of a raised panel: its field back from the door
    face and its back at the groove's back wall. None for a series that
    makes no raised panel."""
    spec = SECTIONS[series]
    if not spec.get('raise'):
        return None
    kv = _scales(thickness)[1]
    inset = spec['raise'][-1][1]
    return (_wall(spec)[1] - inset) * kv, inset * kv


def raised_section(series, thickness, panel_front):
    """Raised panel sweep, as door_profiles.panel_profile_section gives
    it, or None. ``back`` is the panel's back behind its field, there
    when the field sits where the section has it; a panel set further
    back runs to the door's back, its raise squeezed to fit. ``clip``
    lets a panel too small for the whole raise build with what fits."""
    spec = SECTIONS[series]
    if not spec.get('raise'):
        return None
    ku, kv = _scales(thickness)
    w = _run_width(spec)
    g0, g1, _depth = _wall(spec)
    field = spec['raise'][-1][1]
    pts = [((u + w) * ku, (v - field) * kv)
           for u, v in reversed(spec['raise'])]
    if pts[-1][0] > 1e-9:
        pts.append((0.0, (g0 - field) * kv))
    depth = max(v for _u, v in pts)
    room = thickness - panel_front
    out = dict(points=pts, field_u=pts[0][0], clip=True)
    if abs(panel_front - field * kv) < 1e-6:
        out['back'] = (g1 - field) * kv
    elif depth > room > 0.0:
        out['points'] = [(u, v * room / depth) for u, v in pts]
    return out


def member_sweep(series, thickness, width):
    """A mitered series' whole member ``width`` inches wide, as
    door_profiles.member_section gives it: u from the outer edge, both
    ends at the door's back. None for a five-piece series."""
    spec = SECTIONS[series]
    if 'member' not in spec:
        return None
    ku, kv = _scales(thickness)
    pts = _to_width(spec['member'], spec['faces'], width)
    m = max(-u for u, _v in pts)
    # The opening wall runs straight to the back: the groove is behind
    # the panel's edge.
    face = []
    for u, v in pts:
        face.append((u, v))
        if u > -1e-6:
            break
    return [((u + m) * ku, v * kv) for u, v in face + [(0.0, STOCK)]]
