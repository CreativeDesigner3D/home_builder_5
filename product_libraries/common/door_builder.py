"""
Python-built door geometry (no geometry nodes).

First step of moving door construction off the CPM_5PIECEDOOR geometry
node modifier: a door is real parts -- left / right stiles, top / bottom
rails, an optional mid rail, and inset panel(s) -- laid out from a
Face_Frame_Door_Style's construction fields. The wood hood bay doors
build from this now; cabinet fronts can migrate in the wider door
overhaul (outer / inner / panel profiles become sweeps along these same
rects without changing callers).

door_layout returns DATA rather than objects so any consumer can realize
the parts its own way (driven cutparts, static meshes, a future profile
sweep). Every rect dimension is linear in the door's overall width W or
height H, expressed as a (coefficient, offset) pair: value = coef * W +
offset (x / w against W; z / h against H). A static builder just
evaluates the pairs (evaluate_layout, or build_door_mesh for a ready
mesh in cutpart-local space); a driven builder (the wood hood) composes
them into driver expressions so the parts track their cage.
"""

import math
import re

from ...units import inch


# Master switch for the python-built cabinet-front door path: True has
# assign_style_to_front build fronts with build_door_mesh; False
# restores the CPM_5PIECEDOOR modifier path.
USE_PYTHON_DOORS = True


# Construction fields read off a Face_Frame_Door_Style, with the
# fallbacks used when no style resolves (matching the property defaults
# in props_hb_face_frame).
DOOR_STYLE_FALLBACK = {
    'door_type': '5_PIECE',
    'stile_width': inch(3.0),
    'rail_width': inch(3.0),
    'add_mid_rail': False,
    'center_mid_rail': True,
    'mid_rail_width': inch(3.0),
    'mid_rail_location': inch(12.0),
    'panel_thickness': inch(0.5),
    'panel_inset': inch(0.25),
    # Grid dividers (no Face_Frame_Door_Style fields yet -- consumers
    # set these on the info dict): counts of equally spaced mid rails /
    # mid stiles splitting the field into panel cells. mid_rail_count
    # overrides the legacy single add_mid_rail when > 0.
    'mid_rail_count': 0,
    'mid_stile_count': 0,
    # Relative panel-cell sizes for the grid, consumer-set: a list of
    # positive weights per row (rail fractions, bottom-up) / per column
    # (stile fractions, left-to-right), normalized over the panel field.
    # None / empty -> equal cells; short lists pad at 1.0, extras are
    # ignored. E.g. [1, 2, 1] with 2 mid stiles = 1/4 - 1/2 - 1/4.
    'mid_rail_fractions': None,
    'mid_stile_fractions': None,
    # Per-side frame widths, also consumer-set: None falls back to the
    # uniform stile_width / rail_width (mid_stile_width to stile_width).
    # A per-side 0.0 is honored -- it drops that member so adjacent
    # doors can butt.
    'left_stile_width': None,
    'right_stile_width': None,
    'top_rail_width': None,
    'bottom_rail_width': None,
    'mid_stile_width': None,
    # Explicit mid-rail centerline as a (coef, offset) pair against the
    # door height. When set (and mid_rail_count is 0) it forces a single
    # mid rail there, winning over add_mid_rail / center_mid_rail /
    # mid_rail_location.
    'mid_rail_z': None,
}


def _frame_widths(info):
    """Effective member widths (left stile, right stile, mid stile,
    top rail, bottom rail, mid rail). The uniform widths are floored
    at 1/2"; per-side overrides fall back to them when None and are
    only floored at 0.0 so an explicit no-stile side stays empty."""
    sw = max(info['stile_width'], inch(0.5))
    rw = max(info['rail_width'], inch(0.5))
    mrw = max(info['mid_rail_width'], inch(0.5))

    def eff(key, base):
        v = info.get(key)
        return base if v is None else max(v, 0.0)

    return (eff('left_stile_width', sw), eff('right_stile_width', sw),
            eff('mid_stile_width', sw), eff('top_rail_width', rw),
            eff('bottom_rail_width', rw), mrw)


def parse_grid_ratios(text):
    """Parse a user ratio string into a list of positive weights, or
    None when empty / unparseable (callers treat None as equal cells).

    Accepts plain numbers or a/b fractions, separated by spaces,
    commas, colons, semicolons, pipes or dashes: "1 2 1", "1:2:1",
    "1/4 1/2 1/4" and "25-50-25" all mean quarter / half / quarter.
    Values are relative weights -- they need not sum to anything.
    """
    if text is None or not str(text).strip():
        return None
    vals = []
    for tok in re.split(r'[,\s;:|-]+', str(text).strip()):
        if not tok:
            continue
        try:
            if '/' in tok:
                num, den = tok.split('/', 1)
                val = float(num) / float(den)
            else:
                val = float(tok)
        except (ValueError, ZeroDivisionError):
            return None
        if val <= 0.0:
            return None
        vals.append(val)
    return vals or None


def _grid_fractions(info, key, n):
    """Normalized share of the panel field for each of ``n`` grid cells
    from the ``key`` weight list (see DOOR_STYLE_FALLBACK): short lists
    pad at 1.0, extras are ignored, non-positive entries count as 1.0.
    None / empty -> equal shares."""
    raw = list(info.get(key) or [])[:n]
    if not raw:
        return [1.0 / n] * n
    weights = []
    for val in raw:
        try:
            val = float(val)
        except (TypeError, ValueError):
            val = 1.0
        weights.append(val if val > 0.0 else 1.0)
    weights += [1.0] * (n - len(weights))
    total = sum(weights)
    return [w / total for w in weights]


def door_style_info(style=None):
    """Plain-dict snapshot of a door style's construction fields
    (DOOR_STYLE_FALLBACK for None / missing fields), so the layout math
    doesn't hold RNA references."""
    info = dict(DOOR_STYLE_FALLBACK)
    if style is not None:
        for key in info:
            info[key] = getattr(style, key, info[key])
    return info


def layout_min_size(info):
    """(min_width, min_height) below which the 5-piece layout collapses
    (members would overlap); at or under these the caller should build
    the door as a slab instead."""
    if info.get('door_type') == 'SLAB':
        return 0.0, 0.0
    lsw, rsw, msw, trw, brw, mrw = _frame_widths(info)
    k = max(int(info.get('mid_rail_count', 0) or 0), 0)
    if k == 0 and (info.get('add_mid_rail')
                   or info.get('mid_rail_z') is not None):
        k = 1
    m = max(int(info.get('mid_stile_count', 0) or 0), 0)
    return lsw + rsw + m * msw + inch(0.5), trw + brw + k * mrw + inch(0.5)


def door_layout(info):
    """Part rects for one door in door-local space: x across from the
    left edge, z up from the bottom edge. Returns a list of dicts:

      key       -- 'slab' / 'left_stile' / 'right_stile' / 'top_rail' /
                   'bottom_rail' / 'mid_rail' / 'mid_stile' / 'panel'
      name      -- display name ("Left Stile", ...)
      x, w      -- (coef, offset) against the door width
      z, h      -- (coef, offset) against the door height
      thickness -- None = the caller's door thickness (frame members /
                   slab); a float for the thinner panel
      y_inset   -- setback of the part's front face from the door's
                   front face (panels; 0 for frame members)

    Mid rails / mid stiles divide the field into a grid of panel
    cells: mid rails run the full field width, mid stiles run between
    the rails segmented per panel row (six-panel-door construction).
    Cells are equal unless ``mid_rail_fractions`` / ``mid_stile_
    fractions`` weight them (see DOOR_STYLE_FALLBACK).
    ``mid_rail_count`` overrides the legacy single
    add_mid_rail when > 0; an explicit ``mid_rail_z`` centerline pair
    wins over add_mid_rail. Per-side frame widths come from the
    left/right stile and top/bottom rail overrides when set (a 0.0
    side emits a zero-width member the realizers skip); mid stiles
    use mid_stile_width, falling back to the outer stile width.
    """
    if info.get('door_type') == 'SLAB':
        return [dict(key='slab', name="Slab", x=(0.0, 0.0), w=(1.0, 0.0),
                     z=(0.0, 0.0), h=(1.0, 0.0), thickness=None,
                     y_inset=0.0)]
    lsw, rsw, msw, trw, brw, mrw = _frame_widths(info)
    p_th = max(info['panel_thickness'], inch(0.125))
    p_in = max(info['panel_inset'], 0.0)
    k = max(int(info.get('mid_rail_count', 0) or 0), 0)
    m = max(int(info.get('mid_stile_count', 0) or 0), 0)
    mid_z = info.get('mid_rail_z')
    parts = [
        dict(key='left_stile', name="Left Stile", x=(0.0, 0.0), w=(0.0, lsw),
             z=(0.0, 0.0), h=(1.0, 0.0), thickness=None, y_inset=0.0),
        dict(key='right_stile', name="Right Stile", x=(1.0, -rsw),
             w=(0.0, rsw), z=(0.0, 0.0), h=(1.0, 0.0), thickness=None,
             y_inset=0.0),
        dict(key='bottom_rail', name="Bottom Rail", x=(0.0, lsw),
             w=(1.0, -(lsw + rsw)), z=(0.0, 0.0), h=(0.0, brw),
             thickness=None, y_inset=0.0),
        dict(key='top_rail', name="Top Rail", x=(0.0, lsw),
             w=(1.0, -(lsw + rsw)), z=(1.0, -trw), h=(0.0, trw),
             thickness=None, y_inset=0.0),
    ]
    # Panel rows as (z, h) linear pairs, with the mid rails between them.
    # Row i's bottom sits at brw + i mid rails + the field share of the
    # rows below it (cum); equal fractions reduce to the classic i/(k+1).
    if k > 0:
        fh = (1.0, -(trw + brw + k * mrw))    # field height, linear in H
        fracs = _grid_fractions(info, 'mid_rail_fractions', k + 1)
        rows = []
        cum = 0.0
        for i, frac in enumerate(fracs):
            if i >= 1:
                parts.append(dict(
                    key='mid_rail',
                    name="Mid Rail %d" % i if k > 1 else "Mid Rail",
                    x=(0.0, lsw), w=(1.0, -(lsw + rsw)),
                    z=(fh[0] * cum, fh[1] * cum + brw + (i - 1) * mrw),
                    h=(0.0, mrw), thickness=None, y_inset=0.0))
            rows.append(((fh[0] * cum, fh[1] * cum + brw + i * mrw),
                         (fh[0] * frac, fh[1] * frac)))
            cum += frac
    elif mid_z is not None or info.get('add_mid_rail'):
        # Single mid rail: the explicit centerline pair when given,
        # else the legacy centered / fixed-location fields. mz is the
        # rail's BOTTOM edge as a (coef, offset) pair.
        if mid_z is not None:
            mz = (mid_z[0], mid_z[1] - mrw / 2.0)
        elif info.get('center_mid_rail', True):
            mz = (0.5, -mrw / 2.0)
        else:
            mz = (0.0, max(info['mid_rail_location'], brw))
        parts.append(dict(key='mid_rail', name="Mid Rail", x=(0.0, lsw),
                          w=(1.0, -(lsw + rsw)), z=mz, h=(0.0, mrw),
                          thickness=None, y_inset=0.0))
        rows = [((0.0, brw), (mz[0], mz[1] - brw)),
                ((mz[0], mz[1] + mrw), (1.0 - mz[0], -trw - mz[1] - mrw))]
    else:
        rows = [((0.0, brw), (1.0, -(trw + brw)))]
    # Panel columns as (x, w) linear pairs; mid stiles between them,
    # one set per row (they butt the rails). Column c starts at lsw + c
    # mid stiles + the field share of the columns to its left (cum).
    if m > 0:
        fw = (1.0, -(lsw + rsw + m * msw))    # field width, linear in W
        fracs = _grid_fractions(info, 'mid_stile_fractions', m + 1)
        cols = []
        cum = 0.0
        for c, frac in enumerate(fracs):
            cols.append(((fw[0] * cum, fw[1] * cum + lsw + c * msw),
                         (fw[0] * frac, fw[1] * frac)))
            cum += frac
        # Mid stile j sits against the left edge of column j.
        stile_xs = [(cols[j][0][0], cols[j][0][1] - msw)
                    for j in range(1, m + 1)]
    else:
        cols = [((0.0, lsw), (1.0, -(lsw + rsw)))]
        stile_xs = []
    grid = len(rows) > 1 or len(cols) > 1
    for r, (rz, rh) in enumerate(rows):
        for j, sx in enumerate(stile_xs, start=1):
            name = ("Mid Stile %d-%d" % (r + 1, j) if len(rows) > 1
                    else ("Mid Stile %d" % j if m > 1 else "Mid Stile"))
            parts.append(dict(key='mid_stile', name=name,
                              x=sx, w=(0.0, msw), z=rz, h=rh,
                              thickness=None, y_inset=0.0))
        for c, (cx, cwid) in enumerate(cols):
            name = "Panel %d-%d" % (r + 1, c + 1) if grid else "Panel"
            parts.append(dict(key='panel', name=name, x=cx, w=cwid,
                              z=rz, h=rh, thickness=p_th, y_inset=p_in))
    return parts


def evaluate_layout(info, width, height):
    """door_layout realized at a concrete door size: the same part
    dicts with absolute rects alongside the linear pairs -- x0/x1
    across from the left edge, z0/z1 up from the bottom edge
    (door-local, meters)."""
    parts = []
    for part in door_layout(info):
        x0 = part['x'][0] * width + part['x'][1]
        z0 = part['z'][0] * height + part['z'][1]
        parts.append(dict(part,
                          x0=x0, x1=x0 + part['w'][0] * width + part['w'][1],
                          z0=z0, z1=z0 + part['h'][0] * height + part['h'][1]))
    return parts


# Material slot per part key for build_door_mesh, matching the
# (stile, rail, panel) triple it accepts.
_PART_MAT_SLOT = {
    'slab': 0, 'left_stile': 0, 'right_stile': 0, 'mid_stile': 0,
    'top_rail': 1, 'bottom_rail': 1, 'mid_rail': 1, 'panel': 2,
    'glass': 3, 'kerf_stile': 0, 'kerf_rail': 1,
}


def center_kerf_x(parts, width, eps=1e-6):
    """Door-local x of the center kerf line: the centerline of the mid
    stile nearest the middle of the door, or None when the door has no
    mid stile (the kerf runs down a mid stile)."""
    centers = [(p['x0'] + p['x1']) / 2.0 for p in parts
               if p['key'] == 'mid_stile' and p['x1'] - p['x0'] > eps]
    if not centers:
        return None
    return min(centers, key=lambda c: abs(c - width / 2.0))


def _apply_center_kerf(parts, width, thickness, kerf_w, kerf_d,
                       eps=1e-6):
    """Cut a center kerf (a square groove kerf_w wide, kerf_d deep in
    the front face) down the mid stile and through the rails it lines
    up with, so a single door reads as a pair. Each member the kerf
    crosses becomes two halves plus a thinner back piece under the
    groove. Returns the parts unchanged when there is no mid stile or
    the groove doesn't fit."""
    xc = center_kerf_x(parts, width, eps)
    if xc is None or kerf_w <= eps or kerf_d <= eps:
        return parts
    kerf_d = min(kerf_d, thickness - inch(0.125))
    if kerf_d <= eps:
        return parts
    k0, k1 = xc - kerf_w / 2.0, xc + kerf_w / 2.0
    kerf_keys = {'mid_stile': 'kerf_stile', 'top_rail': 'kerf_rail',
                 'bottom_rail': 'kerf_rail', 'mid_rail': 'kerf_rail'}
    out = []
    for p in parts:
        key = p['key']
        if (key not in kerf_keys or p.get('round_poly') is not None
                or p['thickness'] is not None or p['y_inset']
                or p['x0'] > k0 - eps or p['x1'] < k1 + eps
                or p['z1'] - p['z0'] <= eps):
            out.append(p)
            continue
        out.append(dict(p, x1=k0))
        out.append(dict(p, x0=k1))
        out.append(dict(p, key=kerf_keys[key], name=p['name'] + " Kerf",
                        x0=k0, x1=k1, thickness=thickness - kerf_d,
                        y_inset=kerf_d))
    return out


def center_kerf_rail_zs(parts, rails='', eps=1e-6):
    """Door-local z of each horizontal kerf line: the centerline of
    each mid rail, picked by ``rails`` -- 1-based rail numbers counted
    from the top ("1 3"); blank keeps every mid rail. [] when the door
    has no mid rail."""
    zs = []
    for p in parts:
        if p['key'] != 'mid_rail' or p['z1'] - p['z0'] <= eps:
            continue
        zc = (p['z0'] + p['z1']) / 2.0
        if not any(abs(zc - z) <= eps for z in zs):
            zs.append(zc)
    zs.sort(reverse=True)
    picks = set()
    for tok in str(rails or '').replace(',', ' ').split():
        try:
            picks.add(int(tok) - 1)
        except ValueError:
            continue
    if picks:
        zs = [z for i, z in enumerate(zs) if i in picks]
    return zs


def _apply_rail_kerf(parts, zs, thickness, kerf_w, kerf_d, eps=1e-6):
    """Cut a horizontal kerf (a square groove kerf_w tall, kerf_d deep
    in the front face) along each z in ``zs`` -- through the mid rail
    and across both stiles -- so a single door reads as two stacked
    doors. Each member the kerf crosses becomes a lower and an upper
    piece plus a thinner back piece under the groove."""
    if not zs or kerf_w <= eps or kerf_d <= eps:
        return parts
    kerf_d = min(kerf_d, thickness - inch(0.125))
    if kerf_d <= eps:
        return parts
    kerf_keys = {'left_stile': 'kerf_stile', 'right_stile': 'kerf_stile',
                 'mid_stile': 'kerf_stile', 'mid_rail': 'kerf_rail'}
    for zc in zs:
        k0, k1 = zc - kerf_w / 2.0, zc + kerf_w / 2.0
        out = []
        for p in parts:
            key = p['key']
            if (key not in kerf_keys or p.get('round_poly') is not None
                    or p['thickness'] is not None or p['y_inset']
                    or p['z0'] > k0 - eps or p['z1'] < k1 + eps
                    or p['x1'] - p['x0'] <= eps):
                out.append(p)
                continue
            out.append(dict(p, z1=k0))
            out.append(dict(p, z0=k1))
            out.append(dict(p, key=kerf_keys[key],
                            name=p['name'] + " Kerf",
                            z0=k0, z1=k1, thickness=thickness - kerf_d,
                            y_inset=kerf_d))
        parts = out
    return parts

# Per-row glass in an otherwise wood-panelled door (a split door with a
# glass top and a wood bottom): the glass lite is 1/4" stock set at the
# back of the frame with a small setback, whatever the wood panels do.
GLASS_LITE_THICKNESS = inch(0.25)
GLASS_LITE_BACK_SET = inch(0.125)


def panel_row_count(info, width, height):
    """Number of panel rows the layout produces at this size."""
    return len(_panel_rows(evaluate_layout(info, width, height)))


def _panel_rows(parts):
    """Distinct panel-row bottoms, TOP row first."""
    return sorted({round(p['z0'], 6) for p in parts if p['key'] == 'panel'},
                  reverse=True)


def _apply_glass_rows(parts, thickness, glass_rows):
    """Re-key the panel parts of the given rows (0 = TOP row) as glass
    lites: thin, at the back of the frame, material slot 'glass'.
    Returns the new part list."""
    if not glass_rows:
        return parts
    rows = _panel_rows(parts)
    wanted = {rows[i] for i in glass_rows if 0 <= i < len(rows)}
    if not wanted:
        return parts
    out = []
    for p in parts:
        if p['key'] == 'panel' and round(p['z0'], 6) in wanted:
            p = dict(p, key='glass', thickness=GLASS_LITE_THICKNESS,
                     y_inset=max(0.0, thickness - GLASS_LITE_THICKNESS
                                 - GLASS_LITE_BACK_SET))
        out.append(p)
    return out


def glass_cell_rects(info, width, height, glass_rows):
    """(x0, z0, w, h) of every glass cell (door-local: x across from the
    left edge, z up from the bottom) for the given rows -- what the
    drawings need to hatch per lite."""
    parts = _apply_glass_rows(evaluate_layout(info, width, height),
                              inch(0.75), glass_rows)
    return [(p['x0'], p['z0'], p['x1'] - p['x0'], p['z1'] - p['z0'])
            for p in parts if p['key'] == 'glass']


def _panel_grid(info, width, height):
    """Opening (panel-cell) rects from the layout, grouped into rows:
    [[(x0, z0, x1, z1), ...], ...] bottom row first, left to right."""
    rows = {}
    for p in evaluate_layout(info, width, height):
        if p['key'] != 'panel':
            continue
        rows.setdefault(round(p['z0'], 6), []).append(
            (p['x0'], p['z0'], p['x1'], p['z1']))
    return [sorted(rows[k]) for k in sorted(rows)]


def build_mitered_frame(info, width, height, thickness, member_section):
    """A MITERED door's frame as (verts, faces, slots) in front-cutpart
    local space (same space as build_door_mesh; slots index the stile /
    rail / panel materials). Panels are the caller's job.

    The whole member cross-section is one molding profile (door_profiles.
    member_section: u across the member from the OUTER edge, v from the
    front face, both ends closed to the door back). The section splits
    at its crest (the inner end of the front-most face) into an OUTER
    part and the INSIDE PROFILE:

    - the outer part sweeps once around the door outline, mitred only
      at the four outside corners, so the stiles and top / bottom rails
      run straight past any mid member;
    - the inside profile sweeps around each opening, mitred at the
      opening's own corners;
    - mid rails and mid stiles are flat members at the crest depth,
      butted between the stiles and haunched to the depth of the inside
      profile, so only that profile turns the corner at a junction.

    A mid member narrower than two inside profiles trims them to meet on
    its centerline. A section whose crest is its outer edge (the whole
    face is the inside profile) builds every mid member as the profile
    mirrored. The flat BACK face is filled separately: four quads from
    the door rect to the openings' hull plus strips across any mid
    members.
    """
    W, H, T = width, height, thickness
    rows = _panel_grid(info, W, H)
    if not rows:
        return [], [], []

    verts, faces, slots = [], [], []
    side_slots = (1, 0, 1, 0)   # bottom, right, top, left

    def emit(x, z, v):
        # Door-local (x across from left, z up, v deep from the front
        # face) into cutpart-local, matching build_door_mesh's mapping.
        verts.append((z, -x, T - v))
        return len(verts) - 1

    corners = ((0.0, 0.0), (W, 0.0), (W, H), (0.0, H))
    M = max(u for u, v in member_section)
    eps = 1e-6

    # Inside profile width P: from the opening edge out to the crest,
    # the inner end of the front-most face. v_crest is the depth the
    # flat mid members sit at.
    v_crest = min(v for u, v in member_section)
    u_crest = max(u for u, v in member_section if v <= v_crest + 1e-5)
    P = max(M - u_crest, 0.0)

    def inner_part(band):
        # (s, v) points, outer-edge end first, with s measured OUT from
        # the opening edge (s = M - u), trimmed to s <= band.
        if band >= M - eps:
            return [(M - u, v) for (u, v) in member_section]
        cut = M - band
        pts = list(member_section)
        out = []
        for i in range(len(pts) - 1, -1, -1):
            u, v = pts[i]
            if u >= cut - eps:
                out.append((M - u, v))
                continue
            if abs(out[-1][0] - band) > eps:
                u1, v1 = pts[i + 1]
                f = (cut - u1) / (u - u1)
                out.append((band, v1 + (v - v1) * f))
            break
        out.reverse()
        return out if len(out) > 1 else []

    def outer_part(band):
        # The rest of the section beyond inner_part(band): (s, v)
        # points from the outer edge (s = M) in to s = band.
        if band >= M - eps:
            return []
        cut = M - band
        pts = list(member_section)
        out = []
        for i, (u, v) in enumerate(pts):
            if u <= cut + eps:
                out.append((M - u, v))
                continue
            if out and abs(out[-1][0] - band) > eps:
                u0, v0 = pts[i - 1]
                f = (cut - u0) / (u - u0)
                out.append((band, v0 + (v - v0) * f))
            break
        return out if len(out) > 1 else []

    def split_at(sec, cut):
        # Add a point wherever the section crosses s = cut, so an edge
        # running past a narrower neighbour bends exactly on its
        # centerline instead of cutting the corner.
        if cut >= M - eps:
            return sec
        out = [sec[0]]
        for (s0, v0), (s1, v1) in zip(sec, sec[1:]):
            if (s0 - cut) * (s1 - cut) < -eps * eps:
                f = (cut - s0) / (s1 - s0)
                out.append((cut, v0 + (v1 - v0) * f))
            out.append((s1, v1))
        return out

    def sweep(x0, z0, x1, z1, e, sec, prev_b, next_b):
        # One side of a rect: the section swept along edge e, each end
        # mitred up to the neighbouring edge's band and square beyond.
        a_ids, b_ids = [], []
        for (sv, v) in sec:
            sp = min(sv, prev_b)
            sn = min(sv, next_b)
            if e == 0:      # bottom, left -> right
                a_ids.append(emit(x0 - sp, z0 - sv, v))
                b_ids.append(emit(x1 + sn, z0 - sv, v))
            elif e == 1:    # right, bottom -> top
                a_ids.append(emit(x1 + sv, z0 - sp, v))
                b_ids.append(emit(x1 + sv, z1 + sn, v))
            elif e == 2:    # top, right -> left
                a_ids.append(emit(x1 + sp, z1 + sv, v))
                b_ids.append(emit(x0 - sn, z1 + sv, v))
            else:           # left, top -> bottom
                a_ids.append(emit(x0 - sv, z1 + sp, v))
                b_ids.append(emit(x0 - sv, z0 - sn, v))
        for k in range(len(sec) - 1):
            faces.append((a_ids[k], a_ids[k + 1],
                          b_ids[k + 1], b_ids[k]))
            slots.append(side_slots[e])

    fx0 = min(c[0] for r in rows for c in r)
    fx1 = max(c[2] for r in rows for c in r)
    fz0 = rows[0][0][1]
    fz1 = rows[-1][0][3]

    # Outer part: once around the openings' hull, mitred at the four
    # outside corners only.
    outer = outer_part(P)
    if outer:
        for e in range(4):
            sweep(fx0, fz0, fx1, fz1, e, outer, M, M)

    # Inside profile around each opening. Each opening covers its rect
    # grown by its per-edge bands; whatever the hull grown by P leaves
    # uncovered is flat mid member at the crest.
    covered = []
    for r, row in enumerate(rows):
        for c, (x0, z0, x1, z1) in enumerate(row):
            # Band each opening edge may sweep: the full inside profile
            # on the door outline, at most half the mid member toward a
            # neighbour.
            bands = (
                P if r == 0 else min(P, (z0 - rows[r - 1][0][3]) / 2.0),
                P if c == len(row) - 1 else min(P, (row[c + 1][0] - x1) / 2.0),
                P if r == len(rows) - 1 else min(P, (rows[r + 1][0][1] - z1) / 2.0),
                P if c == 0 else min(P, (x0 - row[c - 1][2]) / 2.0),
            )
            covered.append((x0 - bands[3], z0 - bands[0],
                            x1 + bands[1], z1 + bands[2]))
            for e in range(4):
                sec = inner_part(bands[e])
                if not sec:
                    continue
                prev_b = bands[(e + 3) % 4]
                next_b = bands[(e + 1) % 4]
                sec = split_at(split_at(sec, prev_b), next_b)
                sweep(x0, z0, x1, z1, e, sec, prev_b, next_b)

    def quad(x0, z0, x1, z1, v, slot):
        if x1 - x0 <= 1e-9 or z1 - z0 <= 1e-9:
            return
        a = emit(x0, z0, v)
        b = emit(x1, z0, v)
        c = emit(x1, z1, v)
        d = emit(x0, z1, v)
        faces.append((d, c, b, a))
        slots.append(slot)

    # Flat mid members: split the hull grown by P on every covered-rect
    # edge and fill the cells no opening covers. Cells in a mid rail
    # band take the rail material, the rest (mid stiles) the stile.
    gx0, gz0, gx1, gz1 = fx0 - P, fz0 - P, fx1 + P, fz1 + P
    xs = sorted({gx0, gx1} | {x for rc in covered for x in (rc[0], rc[2])
                              if gx0 < x < gx1})
    zs = sorted({gz0, gz1} | {z for rc in covered for z in (rc[1], rc[3])
                              if gz0 < z < gz1})
    rail_bands = [(rows[r][0][3], rows[r + 1][0][1])
                  for r in range(len(rows) - 1)]
    for i in range(len(xs) - 1):
        for j in range(len(zs) - 1):
            cx = (xs[i] + xs[i + 1]) / 2.0
            cz = (zs[j] + zs[j + 1]) / 2.0
            if any(rc[0] < cx < rc[2] and rc[1] < cz < rc[3]
                   for rc in covered):
                continue
            on_rail = any(lo < cz < hi for lo, hi in rail_bands)
            quad(xs[i], zs[j], xs[i + 1], zs[j + 1], v_crest,
                 1 if on_rail else 0)

    # Flat back face: door rect down to the openings' hull, strips
    # across the mid members.
    Bc = ((fx0, fz0), (fx1, fz0), (fx1, fz1), (fx0, fz1))
    for c in range(4):
        a0 = emit(*corners[c], T)
        a1 = emit(*corners[(c + 1) % 4], T)
        b1 = emit(*Bc[(c + 1) % 4], T)
        b0 = emit(*Bc[c], T)
        faces.append((b0, b1, a1, a0))
        slots.append(side_slots[c])
    for r in range(len(rows) - 1):
        quad(fx0, rows[r][0][3], fx1, rows[r + 1][0][1], T, 1)
    for row in rows:
        for c in range(len(row) - 1):
            quad(row[c][2], row[c][1], row[c + 1][0], row[c][3], T, 0)
    return verts, faces, slots


def _resample_loop(loop, n):
    """Resample a CLOSED loop to n points by cumulative length."""
    if len(loop) == n:
        return list(loop)
    m = len(loop)
    d = [0.0]
    for i in range(m):
        a = loop[i]
        b = loop[(i + 1) % m]
        d.append(d[-1] + ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
    total = d[-1] or 1.0
    out = []
    j = 0
    for k in range(n):
        t = total * k / n
        while j < m - 1 and d[j + 1] < t:
            j += 1
        a = loop[j]
        b = loop[(j + 1) % m]
        seg = (d[j + 1] - d[j]) or 1.0
        f = (t - d[j]) / seg
        out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
    return out


def _emit_strip_rings(verts, faces, slots, part, thickness,
                      loop_rail, loop_stile, scope='ALL',
                      top_pts=None, bottom_pts=None):
    """Applied sticking strip around one opening cell: a closed
    cross-section swept along the opening perimeter, mitred at the
    corners like a real applied molding, seated against the
    rectangular members. u runs from the member edge INTO the opening,
    v from the front face. With different rail / stile loops the
    corner mitre planes are closed with transition strips. top_pts /
    bottom_pts sweep the strip along a shaped (arched) edge instead of
    the straight one (ignored for scope RAILS -- no shaped series uses
    it). Skipped (returns False) when the cell is too small for the
    strips."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    wr = max(u for u, v in loop_rail)
    ws = max(u for u, v in loop_stile)
    if x1 - x0 <= 2.0 * ws + 1e-6 or z1 - z0 <= 2.0 * wr + 1e-6:
        return False

    def emit(x, z, v):
        verts.append((z, -x, thickness - v))
        return len(verts) - 1

    if scope == 'RAILS':
        # Straight strips along the opening's top and bottom edges
        # only, flat ends at the vertical opening edges closed with
        # the loop cross-section as an ngon cap.
        n = len(loop_rail)
        for edge_z, dz, flip in ((z1, -1.0, False), (z0, 1.0, True)):
            b0 = len(verts)
            for (u, v) in loop_rail:
                emit(x0, edge_z + dz * u, v)
            b1 = len(verts)
            for (u, v) in loop_rail:
                emit(x1, edge_z + dz * u, v)
            for k in range(n):
                k2 = (k + 1) % n
                q = (b0 + k, b0 + k2, b1 + k2, b1 + k)
                if flip:
                    q = q[::-1]
                faces.append(q)
                slots.append(_PART_MAT_SLOT['mid_rail'])
            caps = ((b0, not flip), (b1, flip))
            for base, rev in caps:
                idx = list(range(base, base + n))
                if rev:
                    idx.reverse()
                faces.append(tuple(idx))
                slots.append(_PART_MAT_SLOT['mid_rail'])
        return True

    mixed = loop_rail is not loop_stile
    if mixed:
        n = max(len(loop_rail), len(loop_stile))
        lr = _resample_loop(loop_rail, n)
        ls = _resample_loop(loop_stile, n)
    else:
        lr = ls = loop_rail
        n = len(lr)
    secs = (lr, ls, lr, ls)   # bottom, right, top, left
    # Perimeter stations (shaped cells add curve stations along the
    # top / bottom edge); each side closes on the next side's corner,
    # so the flat rect reduces to the classic 4-corner ring pairs.
    by_side = [[], [], [], []]
    for st in _cell_perimeter(part, top_pts, bottom_pts):
        by_side[st[2]].append(st)
    ring_first = []
    ring_last = []
    for s in range(4):
        sec = secs[s]
        seq = by_side[s] + [by_side[(s + 1) % 4][0]]
        bases = []
        for (pos, dv, _s) in seq:
            base = len(verts)
            for (u, v) in sec:
                emit(pos[0] + dv[0] * u, pos[1] + dv[1] * u, v)
            bases.append(base)
        for i in range(len(bases) - 1):
            a, b = bases[i], bases[i + 1]
            for k in range(n):
                k2 = (k + 1) % n
                faces.append((a + k, a + k2, b + k2, b + k))
                slots.append(_PART_MAT_SLOT['mid_rail' if s % 2 == 0
                                            else 'mid_stile'])
        ring_first.append(bases[0])
        ring_last.append(bases[-1])
    if mixed:
        for s in range(4):
            a = ring_last[s]
            b = ring_first[(s + 1) % 4]
            for k in range(n):
                k2 = (k + 1) % n
                faces.append((a + k, a + k2, b + k2, b + k))
                slots.append(_PART_MAT_SLOT['mid_rail'])
    return True


# Flat left in the middle of a raised panel its raise had to be cut for.
_RAISE_MIN_FIELD = inch(0.125)


def _raise_to_fit(points, half):
    """A raise (field end first) cut off where the cutters would meet in
    a cell ``half`` its size from edge to center; unchanged when it
    fits, or when hardly any of it would be left."""
    limit = half - _RAISE_MIN_FIELD / 2.0
    if points[0][0] <= limit or limit <= points[0][0] / 3.0:
        return points
    for i, (u, v) in enumerate(points):
        if u <= limit:
            u0, v0 = points[i - 1]
            f = (limit - u0) / (u - u0)
            return [(limit, v0 + (v - v0) * f)] + points[i:]
    return points


def _emit_raised_panel(verts, faces, slots, part, thickness, panel_section,
                       top_pts=None, bottom_pts=None):
    """Raised panel for one opening cell, appended to the caller's
    lists in cutpart-local space: a mitred sweep of the panel section
    around the cell (field end first, u inward from the cell edge, v
    behind the field plane), a flat field plate, and a back plate
    flush with the door back like a flat panel. The field plane sits
    at the part's y_inset. A section with its own ``back`` depth ends the
    panel there instead of at the door back; one marked ``clip`` keeps
    the part of the raise that fits a small cell. top_pts / bottom_pts
    run the raise along a shaped (arched) edge -- the cathedral raised panel -- via the
    shared perimeter-station sweep. Returns False -- caller keeps the
    flat box -- when the cell is too small for the raise."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    points = panel_section['points']
    if panel_section.get('clip'):
        points = _raise_to_fit(points, min(x1 - x0, z1 - z0) / 2.0)
    fu = points[0][0]
    if min(x1 - x0, z1 - z0) <= 2.0 * fu + 1e-6:
        return False
    pf = part['y_inset']
    back_v = panel_section.get('back') or thickness - pf
    if back_v <= 1e-9:
        return False
    sec = [(u, min(v, back_v)) for (u, v) in points]
    if sec[-1][1] < back_v - 1e-9:
        sec.append((sec[-1][0], back_v))

    def emit(x, z, v):
        verts.append((z, -x, thickness - (pf + v)))
        return len(verts) - 1

    stations = _cell_perimeter(part, top_pts, bottom_pts)
    n = len(sec)
    m = len(stations)
    base = len(verts)
    for (pos, dv, _s) in stations:
        for (u, v) in sec:
            emit(pos[0] + dv[0] * u, pos[1] + dv[1] * u, v)
    for c in range(m):
        a = base + c * n
        b = base + ((c + 1) % m) * n
        for k in range(n - 1):
            faces.append((a + k, a + k + 1, b + k + 1, b + k))
            slots.append(2)
    # Field plate between the rings' field points. Where a shaped edge
    # meets a side, the first curve stations' field points can land a
    # hair past the side's own field line (the offset of a short curve
    # segment folds back at the corner); the plate leaves those out so
    # its outline stays simple instead of crossing itself.
    lo, hi = x0 + fu - 1e-6, x1 - fu + 1e-6
    field = [base + c * n for c, (pos, dv, _s) in enumerate(stations)
             if lo <= pos[0] + dv[0] * sec[0][0] <= hi]
    if len(field) < 3:
        field = [base + c * n for c in range(m)]
    faces.append(tuple(field))
    slots.append(2)
    # Back plate between the rings' back points.
    faces.append(tuple(base + (m - 1 - c) * n + n - 1 for c in range(m)))
    slots.append(2)
    return True


def _groove_section(style):
    """Cross-section of one panel groove: [(du, dv), ...] walked left
    to right across the groove (du in [-half, +half] off the groove
    centerline, dv depth into the panel face, 0 at the face). KERF is
    a plain square kerf slot; BEAD is the classic quirk-bead-quirk
    beadboard cut with the bead crest just below the face."""
    if style == 'KERF':
        hw = inch(0.0625)                 # 1/8 wide slot
        d = inch(0.09375)                 # 3/32 deep
        return [(-hw, 0.0), (-hw, d), (hw, d), (hw, 0.0)]
    if style == 'VEE':
        # 90-degree vee: half-width equals depth, so 1/8" deep reads as a
        # 1/4"-wide groove at the face -- the standard v-groove cut.
        d = inch(0.125)
        return [(-d, 0.0), (0.0, d), (d, 0.0)]
    q = inch(0.0625)                      # quirk width each side
    r = inch(0.09)                        # bead radius
    d = inch(0.11)                        # quirk depth (crest d - r below face)
    pts = [(-(r + q), 0.0), (-(r + q), d)]
    for i in range(13):
        a = math.pi * i / 12.0
        pts.append((-r * math.cos(a), d - r * math.sin(a)))
    pts += [(r + q, d), (r + q, 0.0)]
    return pts


def _emit_grooved_panel(verts, faces, slots, part, thickness, grooves,
                        top_pts=None, bottom_pts=None):
    """Flat recessed panel as a full-height prism with groove
    cross-sections cut into its front face (beadboard / kerf-grooved
    panel choices). Grooves run vertically at ``grooves['spacing']``,
    the pattern centered so the middle plank straddles the panel
    centerline; grooves that would land within a margin of the panel
    edge are dropped. top_pts / bottom_pts (shaped polylines in
    absolute coords) carry the prism's ends up into an arched edge, so
    the boards and their grooves run to the curve like real boards
    cut to it. Returns False -- the caller keeps the plain box -- when
    no groove fits."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    th = thickness if part['thickness'] is None else part['thickness']
    zf = thickness - part['y_inset']
    zb = zf - th
    width = x1 - x0
    spacing = grooves.get('spacing', 0.0)
    if spacing <= 0.0 or zb < 0.0:
        return False
    sec = _groove_section(grooves.get('style', 'BEAD'))
    hw = max(du for du, dv in sec)
    if max(dv for du, dv in sec) >= th:
        return False
    margin = max(2.0 * hw, 0.004)
    k = 1 + int(width / spacing)
    centers = []
    for i in range(-k, k + 1):
        c = width / 2.0 + (i + 0.5) * spacing
        if c - hw >= margin and c + hw <= width - margin:
            centers.append(c)
    if not centers:
        return False
    centers.sort()
    # A shaped end is sampled at its curve stations along both faces
    # (the flat stretches between grooves), so each board's end follows
    # the curve instead of cutting a chord under it.
    stations = sorted({x for pts in (top_pts, bottom_pts) if pts
                       for x, _z in pts if x0 + 1e-6 < x < x1 - 1e-6})
    gaps = [(x0 + c - hw - 1e-6, x0 + c + hw + 1e-6) for c in centers]
    front = [(x0 + c, [(x0 + c + du, zf - dv) for du, dv in reversed(sec)])
             for c in centers]
    front += [(x, [(x, zf)]) for x in stations
              if not any(a <= x <= b for a, b in gaps)]
    front.sort(key=lambda g: -g[0])
    # Closed cross-section loop in (layout x, depth): back face, up the
    # right edge, then the front face right to left with the grooves
    # dropped in, closing down the left edge.
    loop = [(x0, zb)] + [(x, zb) for x in stations] + [(x1, zb), (x1, zf)]
    for _x, pts in front:
        loop.extend(pts)
    loop.append((x0, zf))
    n = len(loop)
    base = len(verts)

    def end_z(pts, x, flat):
        z = _interp_pts(pts, x) if pts else None
        return flat if z is None else z

    for end in ('bottom', 'top'):
        for (lx, dz) in loop:
            xm = (end_z(bottom_pts, lx, z0) if end == 'bottom'
                  else end_z(top_pts, lx, z1))
            verts.append((xm, -lx, dz))
    for i in range(n):
        j = (i + 1) % n
        faces.append((base + i, base + n + i, base + n + j, base + j))
        slots.append(2)
    # End caps (planar concave ngons; buried against the rails).
    faces.append(tuple(base + i for i in range(n)))
    slots.append(2)
    faces.append(tuple(base + 2 * n - 1 - i for i in range(n)))
    slots.append(2)
    return True


# ---- Shaped (arched) opening edges ---------------------------------

def shape_rise(curve, w):
    """Peak rise of a shaped opening edge across a cell of width w.
    Proportions read off the catalog series drawings; capped so wide
    doors keep believable arches."""
    if curve == 'CROWN':
        return min(0.16 * w, inch(1.75))
    return min(0.20 * w, inch(2.25))    # ARCH


# Standard arched top: the arch rises ARCH_RISE into the rail on every
# door whatever its width, so the rail keeps its width at the stiles
# and is ARCH_RISE narrower at the crest; at least ARCH_MIN_CREST of
# rail stays at the crest.
ARCH_RISE = inch(1.0)
ARCH_MIN_CREST = inch(1.0)


def arch_rise(rail_widths):
    """The standard arch's rise into rails of these widths (the shaped
    ones: top, and bottom for a double arch); 0 when a rail is too
    narrow to take any arch."""
    return max(0.0, min([ARCH_RISE] + [r - ARCH_MIN_CREST
                                       for r in rail_widths]))


def _shape_curve_pts(curve, w, rise, segs=16):
    """Shaped opening-edge polyline across a cell of width w:
    [(x, rise), ...] left to right, x in [0, w], rise >= 0, both
    endpoints at 0. ARCH is the circular eyebrow arc through the peak;
    CROWN the cathedral ogee (reverse curves rising to a flat-topped
    center hump). Returns None for a degenerate span."""
    if rise <= 1e-6 or w <= 1e-6:
        return None
    if curve == 'CROWN':
        p0, p1, p2, p3 = ((0.0, 0.0), (0.22 * w, 0.0),
                          (0.30 * w, rise), (0.5 * w, rise))
        m = max(segs // 2, 4)
        half = []
        for i in range(m + 1):
            t = i / m
            mt = 1.0 - t
            half.append((mt ** 3 * p0[0] + 3.0 * mt * mt * t * p1[0]
                         + 3.0 * mt * t * t * p2[0] + t ** 3 * p3[0],
                         mt ** 3 * p0[1] + 3.0 * mt * mt * t * p1[1]
                         + 3.0 * mt * t * t * p2[1] + t ** 3 * p3[1]))
        pts = half + [(w - x, z) for (x, z) in reversed(half[:-1])]
    else:
        radius = (rise * rise + (w * 0.5) ** 2) / (2.0 * rise)
        cx, cz = w * 0.5, rise - radius
        a0 = math.atan2(-cz, -cx)
        a1 = math.atan2(-cz, w - cx)
        pts = []
        for i in range(segs + 1):
            a = a0 + (a1 - a0) * i / segs
            pts.append((cx + radius * math.cos(a),
                        max(cz + radius * math.sin(a), 0.0)))
    pts[0] = (0.0, 0.0)
    pts[-1] = (w, 0.0)
    return pts


def _cell_perimeter(part, top_pts=None, bottom_pts=None):
    """Sweep stations around a cell perimeter, counter-clockwise from
    the bottom-left corner: [(pos, dir, side)] where a swept section
    point at inward distance u sits at ``pos + dir * u`` (dir is the
    angle-bisector mitre direction, stretched 1/(1 + n1.n2) so offset
    edges meet -- the flat-rect corners reduce to the classic (1, 1)
    diagonals) and side is 0..3 (bottom / right / top / left).
    top_pts / bottom_pts replace the straight top / bottom edge with
    shaped polylines in absolute coords, left to right."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    bot = list(bottom_pts) if bottom_pts else [(x0, z0), (x1, z0)]
    top = (list(reversed(top_pts)) if top_pts
           else [(x1, z1), (x0, z1)])
    sides = (bot, [bot[-1], top[0]], top, [top[-1], bot[0]])

    def seg_normal(a, b):
        tx, tz = b[0] - a[0], b[1] - a[1]
        length = math.hypot(tx, tz) or 1.0
        return (-tz / length, tx / length)

    def mitre(na, nb):
        d = max(1.0 + na[0] * nb[0] + na[1] * nb[1], 0.2)
        return ((na[0] + nb[0]) / d, (na[1] + nb[1]) / d)

    stations = []
    for s in range(4):
        poly = sides[s]
        prev = sides[(s - 1) % 4]
        stations.append((poly[0],
                         mitre(seg_normal(prev[-2], prev[-1]),
                               seg_normal(poly[0], poly[1])), s))
        for i in range(1, len(poly) - 1):
            stations.append((poly[i],
                             mitre(seg_normal(poly[i - 1], poly[i]),
                                   seg_normal(poly[i], poly[i + 1])), s))
    return stations


def _clip_half(poly, a, b, c):
    """Sutherland-Hodgman clip of a convex polygon [(x, z), ...] to the
    half-plane a*x + b*z <= c."""
    out = []
    n = len(poly)
    for i in range(n):
        p = poly[i]
        q = poly[(i + 1) % n]
        fp = a * p[0] + b * p[1] - c
        fq = a * q[0] + b * q[1] - c
        if fp <= 1e-12:
            out.append(p)
        if (fp < -1e-12 and fq > 1e-12) or (fp > 1e-12 and fq < -1e-12):
            t = fp / (fp - fq)
            out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
    return out


# Flat face left on a mullion bar between the profiles cut into it; a bar
# too narrow for both profiles grows to keep it.
_MULLION_MIN_FLAT = inch(0.25)

# Straight patterns, whose lites are rectangles.
_LITE_PATTERNS = frozenset({'GRID', 'MISSION', 'PRAIRIE'})

# Wood Mullion lites high, by door height.
_GRID_ROWS = ((inch(24.0), 2), (inch(36.0), 3), (inch(48.0), 4))


def grid_lites_high(door_height):
    """Lites high a Wood Mullion door gets by its height."""
    for limit, rows in _GRID_ROWS:
        if door_height <= limit + 1e-6:
            return rows
    return 5


def _mullion_lites(pattern, w, h, bw, ws=0.0, wr=0.0, rows=0, cols=0,
                   door_height=None):
    """(lites, bars) of a straight mullion pattern over a w x h cell, as
    (x0, z0, x1, z1) rects in cell-local coords, or None when the cell is
    too small for it.

    ``ws`` / ``wr`` are the widths of the profile cut into the uprights
    and the crosspieces. The cell and each lite run to the far side of
    that profile, so what shows of a lite is its rect less the profile,
    and a bar's rect is the flat between its two profiles."""
    fx = max(bw - 2.0 * ws, _MULLION_MIN_FLAT) if ws > 0.0 else bw
    fz = max(bw - 2.0 * wr, _MULLION_MIN_FLAT) if wr > 0.0 else bw
    least_w = 2.0 * ws + inch(1.0)
    least_h = 2.0 * wr + inch(1.0)

    def split(length, n, flat):
        size = (length - (n - 1) * flat) / n
        return [(i * (size + flat), i * (size + flat) + size)
                for i in range(n)]

    if pattern == 'GRID':
        if rows <= 0:
            rows = grid_lites_high(h if door_height is None else door_height)
        if cols <= 0:
            cols = 2
        columns = split(w, cols, fx)
        if columns[0][1] <= least_w:
            columns = [(0.0, w)]
        while rows > 1 and split(h, rows, fz)[0][1] <= least_h:
            rows -= 1
        bands = split(h, rows, fz)
        if len(columns) == 1 and len(bands) == 1:
            return None
        grid = [(columns, bands)]
    elif pattern == 'MISSION':
        # Three equal lites across the top third.
        top = (h - 2.0 * wr) / 3.0 + 2.0 * wr
        columns = split(w, 3, fx)
        if (columns[0][1] <= least_w or top <= least_h
                or h - top - fz <= least_h):
            return None
        z = h - top - fz
        bars = [(0.0, z, w, z + fz)]
        bars += [(a[1], z + fz, b[0], h)
                 for a, b in zip(columns, columns[1:])]
        lites = [(0.0, 0.0, w, z)]
        lites += [(x0, z + fz, x1, h) for x0, x1 in columns]
        return lites, bars
    elif pattern == 'PRAIRIE':
        # A 2 x 2 lite in each corner.
        mx = inch(2.0) + 2.0 * ws
        mz = inch(2.0) + 2.0 * wr
        if (w - 2.0 * (mx + fx) <= least_w
                or h - 2.0 * (mz + fz) <= least_h):
            return None
        columns = [(0.0, mx), (mx + fx, w - mx - fx), (w - mx, w)]
        bands = [(0.0, mz), (mz + fz, h - mz - fz), (h - mz, h)]
        grid = [(columns, bands)]
    else:
        return None
    columns, bands = grid[0]
    lites = [(x0, z0, x1, z1) for x0, x1 in columns for z0, z1 in bands]
    # Uprights run through, crosspieces butt between them.
    bars = [(a[1], 0.0, b[0], h) for a, b in zip(columns, columns[1:])]
    bars += [(x0, a[1], x1, b[0]) for x0, x1 in columns
             for a, b in zip(bands, bands[1:])]
    return lites, bars


def _mullion_layout(pattern, w, h, bw, rows=0, cols=0, door_height=None):
    """Bar footprints for a straight-bar mullion pattern over a w x h
    opening: a list of convex polygons [(x, z), ...] in opening-local
    coords. Muntin construction: verticals run through, horizontals
    butt between them; the X pattern half-laps its falling diagonal
    around the rising one. Patterns follow the catalog's Enhanced Panel
    Options specs (catalog pdf 143-144):

    GRID    -- Wood Mullion: 2 equal lites across, rows by the door
               height chart (grid_lites_high). ``rows`` / ``cols``
               override the lites-high / lites-across counts when > 0
               (per-front user override).
    MISSION -- (3) equal-width lites at the top, 1/3 of the opening
               height; plain glass below.
    PRAIRIE -- border bars leaving a 2 x 2 lite in each corner.
    X       -- corner-to-corner diagonals.

    Returns [] when the opening is too small for the pattern."""
    hb = bw / 2.0
    polys = []
    if pattern in _LITE_PATTERNS:
        found = _mullion_lites(pattern, w, h, bw, rows=rows, cols=cols,
                               door_height=door_height)
        return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1)]
                for x0, z0, x1, z1 in (found[1] if found else ())]
    if pattern == 'FRAME':
        # Inner trim frame: a border of bars around the opening perimeter
        # (Glass / Speaker Cloth on shape-width series like Konza). Bars
        # sit flush against the opening edges; verticals run through,
        # horizontals butt between them, like the straight patterns.
        if w <= 2.0 * bw + inch(1.0) or h <= 2.0 * bw + inch(1.0):
            return []
        for xa in (0.0, w - bw):
            polys.append([(xa, 0.0), (xa + bw, 0.0),
                          (xa + bw, h), (xa, h)])
        for za in (0.0, h - bw):
            polys.append([(bw, za), (w - bw, za),
                          (w - bw, za + bw), (bw, za + bw)])
        return polys
    if pattern == 'X':
        rect = ((1.0, 0.0, w), (-1.0, 0.0, 0.0), (0.0, 1.0, h),
                (0.0, -1.0, 0.0))

        def strip_quad(p0, p1):
            dx, dz = p1[0] - p0[0], p1[1] - p0[1]
            length = math.hypot(dx, dz)
            if length <= 1e-9:
                return None
            nx, nz = -dz / length, dx / length
            poly = [(p0[0] + nx * hb, p0[1] + nz * hb),
                    (p1[0] + nx * hb, p1[1] + nz * hb),
                    (p1[0] - nx * hb, p1[1] - nz * hb),
                    (p0[0] - nx * hb, p0[1] - nz * hb)]
            for (a, b, c) in rect:
                poly = _clip_half(poly, a, b, c)
                if len(poly) < 3:
                    return None
            return poly

        rising = strip_quad((0.0, 0.0), (w, h))
        falling = strip_quad((0.0, h), (w, 0.0))
        if rising:
            polys.append(rising)
        if falling and rising:
            length = math.hypot(w, h)
            nx, nz = -h / length, w / length      # rising centerline normal
            for pc in (_clip_half(falling, nx, nz, -hb),
                       _clip_half(falling, -nx, -nz, -hb)):
                if len(pc) >= 3:
                    polys.append(pc)
        elif falling:
            polys.append(falling)
    return polys


def _emit_prism(verts, faces, slots, poly, x_off, z_off, z_front, z_back,
                slot):
    """Planar polygon in cell-local (x, z) coords as a prism between
    two depth planes (mesh space, front cap toward +z). Winding is
    normalized from the polygon's signed area, so callers can pass
    loops in either order. Skips degenerate polygons."""
    pts = [(z_off + pz, -(x_off + px)) for (px, pz) in poly]
    n = len(pts)
    if n < 3:
        return
    area = sum(pts[i][0] * pts[(i + 1) % n][1]
               - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
    if abs(area) < 1e-10:
        return
    if area < 0.0:
        pts.reverse()
    base = len(verts)
    for (mx, my) in pts:
        verts.append((mx, my, z_front))
    for (mx, my) in pts:
        verts.append((mx, my, z_back))
    faces.append(tuple(base + i for i in range(n)))
    slots.append(slot)
    faces.append(tuple(base + n + (n - 1 - i) for i in range(n)))
    slots.append(slot)
    for i in range(n):
        j = (i + 1) % n
        faces.append((base + i, base + n + i, base + n + j, base + j))
        slots.append(slot)


def _curve_clip_planes(pts, x_off, z_off, below):
    """Half-plane (a, b, c) triples for _clip_half keeping the region
    below (or above) a shaped-edge polyline, cell-local coords. Chord
    half-planes under-fill slightly where the curve is convex -- bars
    end a hair short instead of poking through the rail."""
    planes = []
    for i in range(len(pts) - 1):
        px, pz = pts[i][0] - x_off, pts[i][1] - z_off
        qx, qz = pts[i + 1][0] - x_off, pts[i + 1][1] - z_off
        a = -(qz - pz)
        b = qx - px
        c = a * px + b * pz
        if not below:
            a, b, c = -a, -b, -c
        planes.append((a, b, c))
    return planes


def _clip_to_curves(poly, top_pts, bottom_pts, x_off, z_off):
    """Convex polygon (cell-local) clipped under a shaped top edge and
    above a shaped bottom edge: a list of convex pieces. A curve that
    bulges one way only (an arch) clips with its chord half-planes in
    one piece. One with reverse curves (a crown's ogee) would lose
    whatever an extended chord cuts off, so it is cut in vertical
    strips, one per chord, each clipped by its own chord only."""
    pieces = [poly]
    for pts, below in ((top_pts, True), (bottom_pts, False)):
        if not pts:
            continue
        planes = _curve_clip_planes(pts, x_off, z_off, below)
        turns = []
        for i in range(len(pts) - 2):
            (ax, az), (bx, bz), (cx, cz) = pts[i], pts[i + 1], pts[i + 2]
            cr = (bx - ax) * (cz - bz) - (bz - az) * (cx - bx)
            if abs(cr) > 1e-12:
                turns.append(cr > 0.0)
        one_way = all(t == turns[0] for t in turns) if turns else True
        out = []
        for piece in pieces:
            if one_way:
                for (a, b, c) in planes:
                    piece = _clip_half(piece, a, b, c)
                    if len(piece) < 3:
                        break
                if len(piece) >= 3:
                    out.append(piece)
                continue
            n = len(planes)
            for i, (a, b, c) in enumerate(planes):
                strip = piece
                if i > 0:
                    strip = _clip_half(strip, -1.0, 0.0,
                                       -(pts[i][0] - x_off))
                if len(strip) >= 3 and i < n - 1:
                    strip = _clip_half(strip, 1.0, 0.0,
                                       pts[i + 1][0] - x_off)
                if len(strip) >= 3:
                    strip = _clip_half(strip, a, b, c)
                if len(strip) >= 3:
                    out.append(strip)
        pieces = out
    return pieces


def _emit_shaped_panel(verts, faces, slots, part, thickness, top_pts,
                       bottom_pts):
    """Flat panel for a shaped cell: the front-face outline with its
    top / bottom edge following the shaped curve, extruded through the
    panel thickness at the part's y_inset."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    th = thickness if part['thickness'] is None else part['thickness']
    zf = thickness - part['y_inset']
    zb = zf - th
    if zb < -1e-9:
        zb = 0.0
    loop = list(bottom_pts) if bottom_pts else [(x0, z0), (x1, z0)]
    loop += list(reversed(top_pts)) if top_pts else [(x1, z1), (x0, z1)]
    out = []
    for p in loop:
        if not out or abs(p[0] - out[-1][0]) > 1e-9 \
                or abs(p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    _emit_prism(verts, faces, slots, out, 0.0, 0.0, zf, zb,
                _PART_MAT_SLOT[part['key']])
    return True


# Curved mullion bar centerlines (Gothic / Double Gothic / Double Bow
# / Interloken), traced from the catalog Enhanced Panel Options
# drawings (pdf 144): normalized to the glass opening (x across, z up,
# 0..1), one polyline per bar SEGMENT -- the drawings split bars at
# their crossings, so segments butt half-lap style; segment tips are
# pre-extended past the crossings / glass edges and get trimmed by the
# opening clip.
_CURVED_MULLION_BARS = {
    'GOTHIC': (
        ((0.500, -0.120), (0.500, 0.021), (0.500, 0.063), (0.500,
         0.104), (0.500, 0.146), (0.500, 0.188), (0.500, 0.230),
         (0.500, 0.271), (0.500, 0.313), (0.500, 0.355), (0.500,
         0.396), (0.500, 0.438), (0.500, 0.480), (0.500, 0.621)),
        ((1.055, 0.393), (1.017, 0.526), (1.005, 0.563), (0.981,
         0.615), (0.973, 0.632), (0.955, 0.666), (0.934, 0.699),
         (0.911, 0.730), (0.886, 0.759), (0.860, 0.787), (0.832,
         0.813), (0.803, 0.838), (0.774, 0.860), (0.673, 0.943)),
        ((0.323, 0.944), (0.223, 0.861), (0.194, 0.839), (0.165,
         0.814), (0.137, 0.787), (0.110, 0.760), (0.086, 0.730),
         (0.062, 0.699), (0.042, 0.666), (0.023, 0.632), (0.015,
         0.615), (-0.009, 0.563), (-0.020, 0.526), (-0.058, 0.393)),
        ((0.502, 0.384), (0.492, 0.521), (0.488, 0.559), (0.476,
         0.617), (0.468, 0.636), (0.452, 0.671), (0.433, 0.704),
         (0.410, 0.734), (0.386, 0.763), (0.360, 0.790), (0.333,
         0.816), (0.304, 0.840), (0.276, 0.861), (0.172, 0.941)),
        ((0.825, 0.941), (0.722, 0.861), (0.693, 0.840), (0.664,
         0.816), (0.637, 0.790), (0.611, 0.763), (0.587, 0.734),
         (0.565, 0.704), (0.546, 0.671), (0.529, 0.636), (0.522,
         0.617), (0.509, 0.559), (0.505, 0.521), (0.495, 0.384)),
        ((0.323, 0.837), (0.211, 0.904), (0.194, 0.914), (0.176,
         0.923), (0.159, 0.933), (0.141, 0.942), (0.124, 0.950),
         (0.105, 0.959), (0.087, 0.967), (0.069, 0.975), (0.051,
         0.982), (0.039, 0.987), (0.030, 0.990), (-0.087, 1.034)),
        ((0.822, 0.837), (0.710, 0.904), (0.693, 0.914), (0.675,
         0.923), (0.658, 0.933), (0.640, 0.942), (0.622, 0.950),
         (0.604, 0.959), (0.586, 0.967), (0.568, 0.975), (0.550,
         0.982), (0.538, 0.987), (0.529, 0.990), (0.412, 1.034)),
        ((1.084, 1.034), (0.967, 0.990), (0.958, 0.987), (0.947,
         0.982), (0.928, 0.975), (0.910, 0.967), (0.892, 0.959),
         (0.874, 0.950), (0.856, 0.942), (0.839, 0.933), (0.821,
         0.923), (0.803, 0.914), (0.787, 0.904), (0.675, 0.837)),
        ((0.583, 1.034), (0.466, 0.990), (0.457, 0.987), (0.445,
         0.982), (0.427, 0.975), (0.409, 0.967), (0.391, 0.959),
         (0.372, 0.950), (0.355, 0.942), (0.337, 0.933), (0.320,
         0.923), (0.302, 0.914), (0.285, 0.904), (0.173, 0.837)),
    ),
    'DBL_GOTHIC': (
        ((0.823, 0.943), (0.707, 0.850), (0.650, 0.802), (0.599,
         0.748), (0.554, 0.687), (0.524, 0.625), (0.508, 0.541),
         (0.508, 0.462), (0.523, 0.387), (0.554, 0.318), (0.599,
         0.256), (0.648, 0.199), (0.704, 0.152), (0.823, 0.051)),
        ((0.323, 0.943), (0.207, 0.850), (0.150, 0.802), (0.099,
         0.748), (0.054, 0.687), (0.024, 0.625), (0.008, 0.541),
         (0.008, 0.462), (0.023, 0.387), (0.054, 0.318), (0.099,
         0.256), (0.148, 0.199), (0.204, 0.152), (0.323, 0.051)),
        ((0.175, 0.060), (0.290, 0.153), (0.348, 0.200), (0.399,
         0.255), (0.444, 0.316), (0.474, 0.378), (0.490, 0.462),
         (0.490, 0.541), (0.474, 0.616), (0.443, 0.685), (0.399,
         0.747), (0.349, 0.804), (0.293, 0.851), (0.174, 0.952)),
        ((0.674, 0.051), (0.793, 0.152), (0.849, 0.199), (0.899,
         0.256), (0.943, 0.318), (0.974, 0.387), (0.990, 0.462),
         (0.990, 0.541), (0.974, 0.625), (0.944, 0.687), (0.899,
         0.748), (0.848, 0.802), (0.790, 0.850), (0.675, 0.943)),
        ((0.823, 0.837), (0.711, 0.904), (0.695, 0.914), (0.677,
         0.923), (0.659, 0.933), (0.641, 0.942), (0.624, 0.950),
         (0.606, 0.959), (0.588, 0.967), (0.569, 0.975), (0.551,
         0.982), (0.539, 0.987), (0.530, 0.990), (0.413, 1.034)),
        ((0.323, 0.837), (0.211, 0.904), (0.195, 0.914), (0.177,
         0.923), (0.159, 0.933), (0.141, 0.942), (0.124, 0.950),
         (0.106, 0.959), (0.087, 0.967), (0.069, 0.975), (0.051,
         0.982), (0.039, 0.987), (0.030, 0.990), (-0.087, 1.034)),
        ((0.413, -0.031), (0.530, 0.013), (0.539, 0.016), (0.551,
         0.021), (0.569, 0.028), (0.588, 0.036), (0.606, 0.044),
         (0.624, 0.052), (0.641, 0.061), (0.659, 0.070), (0.677,
         0.079), (0.695, 0.089), (0.711, 0.099), (0.823, 0.166)),
        ((-0.087, -0.031), (0.030, 0.013), (0.039, 0.016), (0.051,
         0.021), (0.069, 0.028), (0.087, 0.036), (0.106, 0.044),
         (0.124, 0.052), (0.141, 0.061), (0.159, 0.070), (0.177,
         0.079), (0.195, 0.089), (0.211, 0.099), (0.323, 0.166)),
        ((0.174, 0.165), (0.286, 0.099), (0.303, 0.089), (0.320,
         0.079), (0.338, 0.070), (0.356, 0.061), (0.373, 0.052),
         (0.392, 0.044), (0.410, 0.036), (0.428, 0.028), (0.446,
         0.021), (0.458, 0.016), (0.467, 0.013), (0.584, -0.031)),
        ((0.674, 0.165), (0.786, 0.099), (0.803, 0.089), (0.820,
         0.079), (0.838, 0.070), (0.856, 0.061), (0.874, 0.052),
         (0.892, 0.044), (0.910, 0.036), (0.928, 0.028), (0.946,
         0.021), (0.958, 0.016), (0.967, 0.013), (1.084, -0.031)),
        ((0.584, 1.034), (0.467, 0.990), (0.458, 0.987), (0.446,
         0.982), (0.428, 0.975), (0.410, 0.967), (0.392, 0.959),
         (0.373, 0.950), (0.356, 0.942), (0.338, 0.933), (0.321,
         0.923), (0.303, 0.914), (0.286, 0.904), (0.174, 0.837)),
        ((1.084, 1.034), (0.967, 0.990), (0.958, 0.987), (0.946,
         0.982), (0.928, 0.975), (0.910, 0.967), (0.892, 0.959),
         (0.874, 0.950), (0.856, 0.942), (0.838, 0.933), (0.821,
         0.923), (0.803, 0.914), (0.786, 0.904), (0.674, 0.837)),
    ),
    'DBL_BOW': (
        ((1.083, 1.036), (0.958, 0.985), (0.909, 0.964), (0.854,
         0.939), (0.801, 0.911), (0.750, 0.879), (0.700, 0.843),
         (0.652, 0.803), (0.609, 0.759), (0.570, 0.710), (0.538,
         0.656), (0.521, 0.615), (0.508, 0.532), (0.491, 0.384)),
        ((0.491, 0.617), (0.508, 0.468), (0.521, 0.385), (0.538,
         0.344), (0.570, 0.290), (0.609, 0.241), (0.652, 0.197),
         (0.700, 0.157), (0.750, 0.121), (0.801, 0.089), (0.854,
         0.061), (0.909, 0.036), (0.958, 0.015), (1.083, -0.036)),
        ((-0.085, -0.036), (0.039, 0.015), (0.088, 0.036), (0.143,
         0.061), (0.196, 0.089), (0.248, 0.121), (0.298, 0.157),
         (0.345, 0.197), (0.388, 0.241), (0.427, 0.290), (0.460,
         0.344), (0.477, 0.385), (0.489, 0.468), (0.506, 0.617)),
        ((0.506, 0.384), (0.489, 0.532), (0.477, 0.615), (0.460,
         0.656), (0.427, 0.710), (0.388, 0.759), (0.345, 0.803),
         (0.298, 0.843), (0.248, 0.879), (0.196, 0.911), (0.143,
         0.939), (0.088, 0.964), (0.039, 0.985), (-0.085, 1.036)),
    ),
    'INTERLOKEN': (
        ((0.411, 0.032), (0.537, 0.077), (0.582, 0.094), (0.634,
         0.114), (0.685, 0.137), (0.734, 0.164), (0.783, 0.193),
         (0.829, 0.227), (0.871, 0.263), (0.910, 0.305), (0.944,
         0.353), (0.970, 0.406), (0.977, 0.470), (0.995, 0.616)),
        ((0.995, 0.384), (0.977, 0.530), (0.970, 0.594), (0.944,
         0.647), (0.910, 0.695), (0.871, 0.737), (0.829, 0.773),
         (0.783, 0.807), (0.734, 0.836), (0.685, 0.863), (0.634,
         0.886), (0.582, 0.906), (0.537, 0.923), (0.411, 0.968)),
        ((0.586, 0.968), (0.460, 0.923), (0.415, 0.906), (0.363,
         0.886), (0.313, 0.863), (0.263, 0.836), (0.214, 0.807),
         (0.168, 0.773), (0.127, 0.737), (0.087, 0.695), (0.053,
         0.647), (0.028, 0.594), (0.021, 0.530), (0.003, 0.384)),
        ((0.003, 0.616), (0.021, 0.470), (0.028, 0.406), (0.053,
         0.353), (0.087, 0.305), (0.127, 0.263), (0.168, 0.227),
         (0.214, 0.193), (0.263, 0.164), (0.313, 0.137), (0.363,
         0.114), (0.415, 0.094), (0.460, 0.077), (0.586, 0.032)),
    ),
}


def _curved_bar_polys(pattern, w, h, bw):
    """Strip polygons for a curved mullion pattern: the traced
    centerline segments scaled to the opening, offset to constant
    bar-width strips along their local normals, and clipped to the
    opening rect. Non-uniform door aspects stretch the pattern like
    the catalog's own min-size envelopes."""
    hb = bw / 2.0
    rect = ((1.0, 0.0, w), (-1.0, 0.0, 0.0), (0.0, 1.0, h),
            (0.0, -1.0, 0.0))
    polys = []
    for line in _CURVED_MULLION_BARS[pattern]:
        pts = [(x * w, z * h) for (x, z) in line]
        n = len(pts)
        left = []
        right = []
        for i in range(n):
            a = pts[max(i - 1, 0)]
            b = pts[min(i + 1, n - 1)]
            tx, tz = b[0] - a[0], b[1] - a[1]
            tl = math.hypot(tx, tz) or 1.0
            nx, nz = -tz / tl, tx / tl
            left.append((pts[i][0] + nx * hb, pts[i][1] + nz * hb))
            right.append((pts[i][0] - nx * hb, pts[i][1] - nz * hb))
        poly = left + right[::-1]
        for (a, b, c) in rect:
            poly = _clip_half(poly, a, b, c)
            if len(poly) < 3:
                break
        if len(poly) >= 3:
            polys.append(poly)
    return polys


def _emit_profiled_mullion(verts, faces, slots, part, thickness, spec,
                           loop_rail, loop_stile, scope, door_height):
    """A straight mullion pattern whose lites each carry the door's
    inside profile, the bars profiled on both sides like the members.
    Takes the place of the profile round the whole cell. Returns False
    when the pattern doesn't fit."""
    depth = spec.get('depth', 0.0)
    if depth <= 1e-6 or spec.get('pattern') not in _LITE_PATTERNS:
        return False
    x_off, z_off = part['x0'], part['z0']
    ws = 0.0 if scope == 'RAILS' else max(u for u, v in loop_stile)
    wr = max(u for u, v in loop_rail)
    found = _mullion_lites(
        spec['pattern'], part['x1'] - x_off, part['z1'] - z_off,
        spec.get('bar_width', inch(0.875)), ws, wr,
        rows=int(spec.get('rows', 0) or 0), cols=int(spec.get('cols', 0) or 0),
        door_height=door_height)
    if found is None:
        return False
    lites, bars = found
    for x0, z0, x1, z1 in bars:
        _emit_prism(verts, faces, slots,
                    [(x0, z0), (x1, z0), (x1, z1), (x0, z1)], x_off, z_off,
                    thickness, thickness - depth, 0)
    for x0, z0, x1, z1 in lites:
        _emit_strip_rings(verts, faces, slots,
                          dict(part, x0=x_off + x0, x1=x_off + x1,
                               z0=z_off + z0, z1=z_off + z1),
                          thickness, loop_rail, loop_stile, scope=scope)
    return True


def _emit_mullion_bars(verts, faces, slots, part, thickness, spec,
                       top_pts=None, bottom_pts=None, door_height=None):
    """Mullion bars over a glass opening cell: each _mullion_layout
    polygon becomes a prism from the door's front face back to the
    glass plane (spec['depth'] behind the face). Bars index the stile
    material slot; on shaped cells they are clipped under / above the
    curve. Returns False when the pattern doesn't fit or the depth is
    degenerate."""
    x_off, z_off = part['x0'], part['z0']
    w = part['x1'] - x_off
    h = part['z1'] - z_off
    depth = spec.get('depth', 0.0)
    if depth <= 1e-6 or w <= 0.0 or h <= 0.0:
        return False
    bw = spec.get('bar_width', inch(0.875))
    pattern = spec.get('pattern', 'GRID')
    curved = pattern in _CURVED_MULLION_BARS
    polys = (_curved_bar_polys(pattern, w, h, bw) if curved
             else _mullion_layout(pattern, w, h, bw,
                                  rows=int(spec.get('rows', 0) or 0),
                                  cols=int(spec.get('cols', 0) or 0),
                                  door_height=door_height))
    if not polys:
        return False
    z_front = thickness
    z_back = thickness - depth
    for i, poly in enumerate(polys):
        # Curved segments tuck under their partner at crossings; a
        # hair of depth stagger keeps those coplanar faces from
        # fighting.
        off = (i + 1) * 0.0002 if curved else 0.0
        for piece in _clip_to_curves(poly, top_pts, bottom_pts,
                                     x_off, z_off):
            _emit_prism(verts, faces, slots, piece, x_off, z_off,
                        z_front - off, z_back - off, 0)
    return True


def _lattice_layout(w, h, sw, gap):
    """Stave footprints for a lattice over a w x h cell: two lists of
    convex polygons [(x, z), ...] in cell-local coords, the rising
    (+45 degree) staves and the falling (-45 degree) ones. Staves are
    ``sw`` wide with ``gap`` clear between them, measured square to
    the stave, and each family is centered on the cell center. Returns
    ([], []) when the cell is too small for a stave."""
    if w <= 0.0 or h <= 0.0 or sw <= 0.0:
        return [], []
    pitch = sw + max(gap, 0.0)
    r2 = math.sqrt(2.0)
    cell = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    families = []
    # (a, b): the stave's cross axis; d = (a*x + b*z) / sqrt(2) is the
    # signed distance across the staves.
    for a, b in ((1.0, -1.0), (1.0, 1.0)):
        ds = [(a * x + b * z) / r2 for (x, z) in cell]
        d_lo, d_hi = min(ds), max(ds)
        d_c = (d_lo + d_hi) / 2.0
        k_lo = int(math.floor((d_lo - d_c - sw / 2.0) / pitch))
        k_hi = int(math.ceil((d_hi - d_c + sw / 2.0) / pitch))
        polys = []
        for k in range(k_lo, k_hi + 1):
            dk = d_c + k * pitch
            poly = _clip_half(cell, a / r2, b / r2, dk + sw / 2.0)
            if len(poly) >= 3:
                poly = _clip_half(poly, -a / r2, -b / r2, -(dk - sw / 2.0))
            if len(poly) >= 3:
                polys.append(poly)
        families.append(polys)
    return families[0], families[1]


def _emit_lattice(verts, faces, slots, part, thickness, spec,
                  top_pts=None, bottom_pts=None):
    """Lattice panel: solid wood staves in place of the panel, two
    layers at the panel plane -- the rising staves in front, the
    falling staves directly behind -- each spec['stave_thickness']
    thick. Staves take the panel material slot. Shaped cells clip the
    staves under / above the curve. Returns False when no stave fits."""
    x_off, z_off = part['x0'], part['z0']
    w = part['x1'] - x_off
    h = part['z1'] - z_off
    st = spec.get('stave_thickness', inch(0.0625))
    # A shaped cell's curve rises above (dips below) the cell box: lay
    # the staves out over the full span, then clip them to the curve.
    z_lo, z_hi = 0.0, h
    if top_pts:
        z_hi = max(z_hi, max(pz for (_px, pz) in top_pts) - z_off)
    if bottom_pts:
        z_lo = min(z_lo, min(pz for (_px, pz) in bottom_pts) - z_off)
    rising, falling = _lattice_layout(
        w, z_hi - z_lo, spec.get('bar_width', inch(0.625)),
        spec.get('gap', inch(0.625)))
    if not rising and not falling:
        return False
    if z_lo:
        rising = [[(x, z + z_lo) for (x, z) in p] for p in rising]
        falling = [[(x, z + z_lo) for (x, z) in p] for p in falling]
    zf = thickness - part['y_inset']
    slot = _PART_MAT_SLOT['panel']
    for layer, polys in enumerate((rising, falling)):
        z_front = zf - layer * st
        for poly in polys:
            for piece in _clip_to_curves(poly, top_pts, bottom_pts,
                                         x_off, z_off):
                _emit_prism(verts, faces, slots, piece, x_off, z_off,
                            z_front, z_front - st, slot)
    return True


# Part keys whose boxes may carry the door's outer edge profile. Panels
# and mid members never do: a zero-width outer member exposing them to
# the outline is the butted-mirror-pair case, where the shared edge is
# not an outer edge and correctly stays square.
_OUTLINE_EDGE_KEYS = {'slab', 'left_stile', 'right_stile',
                      'top_rail', 'bottom_rail'}


def _emit_edge_profiled_box(verts, faces, slots, part, thickness, section,
                            width, height):
    """Frame member / slab box with the door's outer edge profile cut
    along the sides that lie on the door outline. One section ring per
    box corner, raised-panel style: a side on the outline offsets its
    rings inward by the section's u (a door corner where two outline
    sides meet mitres on the diagonal); an interior side keeps u = 0,
    so the cut ends in a flat silhouette that butts the neighbouring
    member's identical cut at part joints. Returns False -- the caller
    keeps the plain box -- when no side is on the outline, the section
    is too wide for the part, or the part is not a full-thickness
    front-face member."""
    if part['thickness'] is not None or part['y_inset']:
        return False
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    tol = 1e-6
    on_l = x0 <= tol
    on_r = x1 >= width - tol
    on_b = z0 <= tol
    on_t = z1 >= height - tol
    if not (on_l or on_r or on_b or on_t):
        return False
    sec = [(u, min(v, thickness)) for (u, v) in section]
    if sec[-1][1] < thickness - 1e-9:
        sec.append((sec[-1][0], thickness))
    u_max = max(u for u, v in sec)
    if u_max <= 0.0:
        return False
    if ((int(on_l) + int(on_r)) * u_max >= (x1 - x0) - tol
            or (int(on_b) + int(on_t)) * u_max >= (z1 - z0) - tol):
        return False
    corners = ((x0, z0), (x1, z0), (x1, z1), (x0, z1))
    dirs = ((1.0, 1.0), (-1.0, 1.0), (-1.0, -1.0), (1.0, -1.0))
    gate_x = (on_l, on_r, on_r, on_l)
    gate_z = (on_b, on_b, on_t, on_t)
    n = len(sec)
    base = len(verts)
    slot = _PART_MAT_SLOT[part['key']]
    for (cx, cz), (dx, dz), sx, sz in zip(corners, dirs, gate_x, gate_z):
        for (u, v) in sec:
            verts.append((cz + (dz * u if sz else 0.0),
                          -(cx + (dx * u if sx else 0.0)),
                          thickness - v))
    for c in range(4):
        a = base + c * n
        b = base + ((c + 1) % 4) * n
        for k in range(n - 1):
            faces.append((a + k, a + k + 1, b + k + 1, b + k))
            slots.append(slot)
    # Front plate between the rings' face points, back plate between
    # their back corners.
    faces.append((base + 0 * n, base + 1 * n, base + 2 * n, base + 3 * n))
    slots.append(slot)
    faces.append((base + 3 * n + n - 1, base + 2 * n + n - 1,
                  base + 1 * n + n - 1, base + 0 * n + n - 1))
    slots.append(slot)
    return True


def _emit_shaped_rail(verts, faces, slots, part, thickness, curve_segs,
                      side, outer_section, width, height):
    """Top / bottom rail whose opening edge follows the shaped
    curve(s): a ring loop around the part perimeter -- edge-profile
    section rings at the four corners (outline gates as in
    _emit_edge_profiled_box), plain through-thickness rings at each
    curve station -- latticed ring to ring with ngon front / back
    caps. curve_segs are per-cell absolute polylines along the shaped
    edge (the edge stays flat between them, over mid stiles); side is
    'TOP' for a top rail (curve on its bottom edge) or 'BOTTOM'."""
    x0, x1 = part['x0'], part['x1']
    z0, z1 = part['z0'], part['z1']
    tol = 1e-6
    on_l = x0 <= tol
    on_r = x1 >= width - tol
    on_b = z0 <= tol
    on_t = z1 >= height - tol
    stations = []
    for seg in curve_segs:
        for (sx, sz) in seg:
            if sx <= x0 + tol or sx >= x1 - tol:
                continue
            stations.append((sx, sz))
    if not stations:
        return False
    edge_z = z0 if side == 'TOP' else z1
    peak = max(abs(sz - edge_z) for (sx, sz) in stations)
    sec = None
    if outer_section is not None:
        sec = [(u, min(v, thickness)) for (u, v) in outer_section]
        if sec[-1][1] < thickness - 1e-9:
            sec.append((sec[-1][0], thickness))
        u_max = max(u for u, v in sec)
        # The curve eats into the rail: the profile must fit the
        # material left above (below) the peak.
        if (u_max >= (z1 - z0) - peak - tol
                or (int(on_l) + int(on_r)) * u_max >= (x1 - x0) - tol):
            sec = None
    if sec is None:
        sec = [(0.0, 0.0), (0.0, thickness)]
    n = len(sec)
    slot = _PART_MAT_SLOT[part['key']]

    rings = []

    def ring_at(px, pz, ox, oz):
        base = len(verts)
        for (u, v) in sec:
            verts.append((pz + oz * u, -(px + ox * u), thickness - v))
        rings.append(base)

    corners = ((x0, z0), (x1, z0), (x1, z1), (x0, z1))
    dirs = ((1.0, 1.0), (-1.0, 1.0), (-1.0, -1.0), (1.0, -1.0))
    gate_x = (on_l, on_r, on_r, on_l)
    gate_z = (on_b, on_b, on_t, on_t)
    for c in range(4):
        (cx, cz), (dx, dz) = corners[c], dirs[c]
        ring_at(cx, cz,
                dx if gate_x[c] else 0.0,
                dz if gate_z[c] else 0.0)
        if c == 0 and side == 'TOP':
            for (sx, sz) in stations:
                ring_at(sx, sz, 0.0, 0.0)
        elif c == 2 and side == 'BOTTOM':
            for (sx, sz) in reversed(stations):
                ring_at(sx, sz, 0.0, 0.0)
    m = len(rings)
    for i in range(m):
        a = rings[i]
        b = rings[(i + 1) % m]
        for k in range(n - 1):
            faces.append((a + k, a + k + 1, b + k + 1, b + k))
            slots.append(slot)
    faces.append(tuple(rings))
    slots.append(slot)
    faces.append(tuple(r + n - 1 for r in reversed(rings)))
    slots.append(slot)
    return True


# ---- Round-top doors (quarter / half circle) ------------------------
#
# Catalog quarter / half circle doors: the door OUTLINE is arced, not
# just the panel opening. One circle drives the whole top -- the outline rides it,
# the opening rides a concentric circle one rail width in, and the
# stiles are cut where the outline crosses them. The rail comes out a
# curved member of constant (perpendicular) width, the way it is cut
# in the shop.
#
# The radius is derived from the door, never entered:
#   QUARTER / OUTSIDE  centre on the tall stile's OUTER edge, R below
#                      the top -- R = the door width, so the arc lands
#                      tangent on the far outer edge.
#   QUARTER / INSIDE   centre on the tall stile's INNER edge, so
#                      R = width - that stile and the stile keeps a
#                      square top.
#   HALF               centre on the door centreline, R = width / 2.
# In every case R is the horizontal run from the centre to the far
# outer edge and the springline sits at z = height - R.

ROUND_TOP_KINDS = ('QUARTER', 'HALF')
ROUND_TOP_HANDS = ('LEFT', 'RIGHT')
ROUND_TOP_RADII = ('OUTSIDE', 'INSIDE')
ROUND_TOP_SEGS = 24

# A stile counts as cut by the outline only when the arc eats more
# than this into its square top; under that it keeps its rectangular
# part, and with it the outer edge profile.
_ROUND_CUT_TOL = inch(0.02)


def _arc_z(x_c, z_c, r, x):
    """Height of the circle's upper half at x, or None outside it."""
    dx = x - x_c
    if abs(dx) > r + 1e-9:
        return None
    return z_c + math.sqrt(max(r * r - dx * dx, 0.0))


def _arc_span(x_c, z_c, r, x0, x1, segs=ROUND_TOP_SEGS):
    """Upper half of the circle over its overlap with [x0, x1], as an
    absolute (x, z) polyline in ascending x with the endpoints landing
    exactly on the span. None when the circle doesn't reach it."""
    lo = max(x0, x_c - r)
    hi = min(x1, x_c + r)
    if hi - lo <= 1e-9:
        return None
    a_lo = math.acos(max(min((lo - x_c) / r, 1.0), -1.0))
    a_hi = math.acos(max(min((hi - x_c) / r, 1.0), -1.0))
    pts = [(x_c + r * math.cos(a_lo + (a_hi - a_lo) * i / segs),
            z_c + r * math.sin(a_lo + (a_hi - a_lo) * i / segs))
           for i in range(segs + 1)]
    pts[0] = (lo, _arc_z(x_c, z_c, r, lo))
    pts[-1] = (hi, _arc_z(x_c, z_c, r, hi))
    return pts


def _interp_pts(pts, x):
    """Height of an ascending-x polyline at x, or None off its ends."""
    if x < pts[0][0] - 1e-9 or x > pts[-1][0] + 1e-9:
        return None
    for i in range(len(pts) - 1):
        x0, z0 = pts[i]
        x1, z1 = pts[i + 1]
        if x0 - 1e-9 <= x <= x1 + 1e-9:
            if x1 - x0 <= 1e-12:
                return z0
            return z0 + (z1 - z0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def round_top_layout(info, width, height, spec):
    """Round-top geometry for a door, as (geom, None) or (None, reason).

    ``spec`` is dict(kind='QUARTER'|'HALF', hand='LEFT'|'RIGHT',
    radius_mode='OUTSIDE'|'INSIDE'); hand names the TALL side and is
    ignored for HALF. The reason string is written for the user -- the
    caller reports it and builds the door square.

    geom keys:
      'outline'  outline arc, ascending x (the curved silhouette)
      'opening'  concentric opening arc clipped / padded to the panel
                 field, ascending x
      'band'     the outline over the panel field (the rail's back)
      'centre_x' arc centre across the door (its height is z_spring)
      'radius'   R -- consumers that need to offset the curve (the face
                 frame member above the door) rebuild it concentric
      'z_spring' springline height (height - R)
      'x_open'   (left, right) panel-field edges the rail lands on
      'cuts'     per stile key, the outline segment crossing it when
                 the arc cuts that stile, else None
    """
    kind = (spec.get('kind') or '').upper()
    if kind not in ROUND_TOP_KINDS:
        return None, "Unknown door shape"
    if info.get('door_type') == 'SLAB':
        return None, "A slab door has no rails to curve"
    hand = (spec.get('hand') or 'RIGHT').upper()
    mode = (spec.get('radius_mode') or 'OUTSIDE').upper()
    lsw, rsw, msw, trw, brw, mrw = _frame_widths(info)
    x_open_l, x_open_r = lsw, width - rsw
    if x_open_r - x_open_l <= inch(1.0):
        return None, "Door is too narrow for its stiles"

    if kind == 'HALF':
        x_c = width / 2.0
        r = width / 2.0
        ox0, ox1 = 0.0, width
    elif hand == 'LEFT':
        x_c = 0.0 if mode == 'OUTSIDE' else lsw
        r = width - x_c
        ox0, ox1 = x_c, width
    else:
        x_c = width if mode == 'OUTSIDE' else width - rsw
        r = x_c
        ox0, ox1 = 0.0, x_c
    if r <= trw + inch(0.25):
        return None, "Door is too narrow for a curved rail"
    z_spring = height - r

    # The springline has to clear everything the curve does not
    # replace -- the bottom rail, or a mid rail on a split door -- and
    # still leave a panel worth cutting.
    below = brw
    for part in evaluate_layout(info, width, height):
        if part['key'] == 'mid_rail':
            below = max(below, part['z1'])
    if z_spring < below + inch(1.0):
        need = below + inch(1.0) + r
        return None, ('Door is too short for this shape: %.2f" wide '
                      'needs at least %.2f" tall'
                      % (width / inch(1.0), need / inch(1.0)))

    outline = _arc_span(x_c, z_spring, r, ox0, ox1)
    band = _arc_span(x_c, z_spring, r,
                     max(ox0, x_open_l), min(ox1, x_open_r))
    opening = _arc_span(x_c, z_spring, r - trw,
                        max(ox0, x_open_l), min(ox1, x_open_r))
    if not outline or not band or not opening:
        return None, "Door is too small for this shape"
    # A stile wider or narrower than the rail leaves the opening arc
    # short of the panel field: run the rail's inner edge flat out to
    # the field edge.
    if opening[0][0] > x_open_l + 1e-9:
        opening.insert(0, (x_open_l, opening[0][1]))
    if opening[-1][0] < x_open_r - 1e-9:
        opening.append((x_open_r, opening[-1][1]))
    if (opening[0][1] >= band[0][1] - 1e-9
            or opening[-1][1] >= band[-1][1] - 1e-9):
        return None, "Door is too small for this shape"

    cuts = {}
    for key, (sx0, sx1) in (('left_stile', (0.0, lsw)),
                            ('right_stile', (width - rsw, width))):
        seg = _arc_span(x_c, z_spring, r,
                        max(sx0, ox0), min(sx1, ox1))
        if seg is not None and min(p[1] for p in seg) < height - _ROUND_CUT_TOL:
            cuts[key] = seg
        else:
            cuts[key] = None
    return dict(outline=outline, opening=opening, band=band,
                z_spring=z_spring, x_open=(x_open_l, x_open_r),
                centre_x=x_c, radius=r, cuts=cuts), None


def _apply_round_top(parts, geom):
    """Rework a square door's part rects for a round top: cut stiles
    become polygons, the straight top rail becomes the curved band, and
    the top row of cells (with any mid stile in it) follows the opening
    arc. Returns (parts, top_pts_by_part_id)."""
    opening = geom['opening']
    x_open_l, x_open_r = geom['x_open']
    out = []
    for part in parts:
        if part['key'] == 'top_rail':
            continue
        seg = geom['cuts'].get(part['key'])
        if seg is not None and part['key'] in ('left_stile', 'right_stile'):
            poly = ([(part['x0'], part['z0']), (part['x1'], part['z0'])]
                    + list(reversed(seg)))
            out.append(dict(part, z1=max(p[1] for p in seg),
                            round_poly=poly))
            continue
        out.append(dict(part))
    # The curved rail as its own part: the outline across the panel
    # field, down the field edge and back along the opening arc.
    band_poly = list(geom['band']) + list(reversed(opening))
    zs = [p[1] for p in band_poly]
    out.append(dict(key='top_rail', name="Top Rail",
                    x=(0.0, x_open_l), w=(0.0, x_open_r - x_open_l),
                    z=(0.0, min(zs)), h=(0.0, max(zs) - min(zs)),
                    thickness=None, y_inset=0.0,
                    x0=x_open_l, x1=x_open_r, z0=min(zs), z1=max(zs),
                    round_poly=band_poly))
    # Top row: cells take the arc as their top edge; a mid stile in the
    # row stops under the lowest point of the arc across its width.
    cells = [p for p in out if p['key'] in ('panel', 'glass')
             and p['x1'] > p['x0'] and p['z1'] > p['z0']]
    top_pts = {}
    if not cells:
        return out, top_pts
    z_top = max(p['z1'] for p in cells)
    for part in out:
        if part.get('round_poly') is not None:
            continue
        if part['z1'] < z_top - 1e-6 or part['x1'] <= part['x0']:
            continue
        if part['key'] not in ('panel', 'glass', 'mid_stile'):
            continue
        span = [p for p in opening
                if part['x0'] - 1e-9 <= p[0] <= part['x1'] + 1e-9]
        for x_edge in (part['x0'], part['x1']):
            z_edge = _interp_pts(opening, x_edge)
            if z_edge is None:
                continue
            if not span or x_edge < span[0][0] - 1e-9:
                span.insert(0, (x_edge, z_edge))
            elif x_edge > span[-1][0] + 1e-9:
                span.append((x_edge, z_edge))
        if len(span) < 2:
            continue
        if part['key'] == 'mid_stile':
            part['z1'] = min(p[1] for p in span)
        else:
            part['z1'] = max(p[1] for p in span)
            top_pts[id(part)] = span
    return out, top_pts


def build_door_mesh(mesh, info, width, height, thickness, materials=None,
                    outer_section=None, inner_section=None,
                    panel_section=None, inner_rail_section=None,
                    inner_stile_section=None, member_section=None,
                    applied_section=None, applied_scope='ALL',
                    panel_grooves=None, mullion=None, shape=None,
                    glass_rows=None, round_top=None, open_center=False,
                    back_section=None, back_rail_section=None,
                    inner_scope='ALL'):
    """Replace ``mesh``'s geometry with the door built as static boxes
    in front-cutpart local space: the door height runs along +X from
    the bottom edge at x=0, the width along -Y (a front cutpart with
    Mirror Y set) with the door's LEFT edge at y=0 -- for a face-frame
    front that is the viewer's left, unlike the CPM_5PIECEDOOR node,
    which rendered its Left / Right stile inputs on the opposite
    sides from their names. The front face is at z=thickness; panels
    sit back from it by their y_inset and use their own thickness.

    FRAMED doors keep every member a rectangular box part (stiles full
    height, rails between) and render the inside profile as an APPLIED
    STICKING STRIP: a closed cross-section (door_profiles.
    sticking_strip) swept around each opening perimeter, mitred at the
    corners like a real applied molding, via inner_section (or
    inner_rail_section / inner_stile_section for series that run
    different strips on rails and stiles); ``back_section`` is the part
    of the same edge behind the panel (``back_rail_section`` on the
    rails when theirs differs). ``inner_scope`` 'RAILS' leaves the
    stiles square. MITERED doors pass
    member_section instead and build through build_frame_geometry.
    With ``panel_section`` (door_profiles.panel_profile_section) panels
    build as raised panels instead, falling back to the flat box per
    cell when the cell is too small for the raise; ``panel_grooves``
    (dict(style='BEAD'|'KERF', spacing=<m>), ignored when a raise is
    active) cuts vertical beadboard / kerf grooves into flat panels
    via _emit_grooved_panel. outer_section (an
    edge_profile_section / named_edge_section sweep section) cuts the
    door's outer edge profile into the members and slabs whose sides
    lie on the door outline (_emit_edge_profiled_box), falling back to
    square edges per part when the section doesn't fit.

    ``shape`` (dict(curve='ARCH'|'CROWN', double=bool, rise=<m cap>,
    fixed=bool -- rise is the exact rise, not a cap))
    arches the top opening edge -- and the bottom for the Double
    shapes -- per top/bottom-row cell: the rails' opening edges follow
    the curve (_emit_shaped_rail), flat panels become shaped prisms,
    raised panels and sticking strips sweep the curved perimeter, and
    mullion bars clip under it. The caller widens the shaped rails by
    the peak rise so the catalog rail width survives at the crest.

    ``round_top`` (dict(kind='QUARTER'|'HALF', hand=, radius_mode=),
    see round_top_layout) arcs the door's OUTLINE as well as its
    opening -- the catalog quarter / half circle doors. It replaces
    ``shape``: the top rail becomes a curved band between two
    concentric arcs, the stiles the arc crosses are cut to it, and the
    top row of cells follows the opening arc. Members cut by the arc
    build with square edges (the outer edge profile stays on the
    straight members). A door too small for the arc builds square.

    ``glass_rows`` (set of panel-row indices, 0 = TOP row) turns those
    rows' panels into glass lites (thin, at the back of the frame,
    material slot 3) regardless of the style's panel kind -- a split
    door with a glass top and a wood bottom. Sticking strips and
    mullions still sweep those cells; raises and grooves do not.

    ``open_center`` leaves every opening empty: the frame (stiles,
    rails, sticking) is built and the panels / glass are not, for a
    front the appliance behind it shows through.

    ``materials`` is an optional (stile, rail, panel[, glass]) tuple
    assigned as the mesh's material slots; face material indices are
    set either way (mid stiles index as stiles, mid rails as rails).
    Zero-size members (e.g. a per-side stile width of 0.0) are skipped.
    """
    verts, faces, face_slots = build_door_geometry(
        info, width, height, thickness, outer_section=outer_section,
        inner_section=inner_section, panel_section=panel_section,
        inner_rail_section=inner_rail_section,
        inner_stile_section=inner_stile_section,
        member_section=member_section, applied_section=applied_section,
        applied_scope=applied_scope, panel_grooves=panel_grooves,
        mullion=mullion, shape=shape, glass_rows=glass_rows,
        round_top=round_top, open_center=open_center,
        back_section=back_section, back_rail_section=back_rail_section,
        inner_scope=inner_scope)
    mesh.clear_geometry()
    mesh.from_pydata(verts, [], faces)
    # Slots first: clearing materials drops the material_index layer.
    if materials is not None:
        mesh.materials.clear()
        for mat in materials:
            mesh.materials.append(mat)
    attr = (mesh.attributes.get('material_index')
            or mesh.attributes.new('material_index', 'INT', 'FACE'))
    attr.data.foreach_set('value', face_slots)
    mesh.update()
    mark_raise_edges(mesh)


# Blender's own name for the Freestyle edge marks of a mesh.
FREESTYLE_EDGE_ATTR = 'freestyle_edge'


def raise_edges(mesh):
    """Edge indices that show a raised panel's shape from the front: the
    outline of its flat field and the mitre at each corner of the raise.

    The raise leaves the field at a shallow angle, less than a drawing's
    crease angle, so without a mark a raised panel draws as a flat one.
    Read off the geometry (front-cutpart local space, front face toward
    +Z), so it finds them on doors built before the marks were made. The
    steps along a curved raise are not included. Empty for a flat, a
    grooved or a glass panel.
    """
    polys = mesh.polygons
    slot = _PART_MAT_SLOT['panel']
    loops = mesh.loops
    around = {}
    for poly in polys:
        if poly.material_index != slot or poly.normal.z < -0.05:
            continue
        for li in poly.loop_indices:
            around.setdefault(loops[li].edge_index, []).append(poly.index)

    def slope(poly):
        # The way a raise face leans, or None when it is flat or upright.
        n = poly.normal
        if not 0.05 < n.z < 0.9995:
            return None
        return math.atan2(n.y, n.x)

    def turned(a, b):
        d = abs(a - b) % (2.0 * math.pi)
        d = min(d, 2.0 * math.pi - d)
        return math.radians(30.0) < d < math.radians(150.0)

    marked = set()
    stack = []
    for poly in polys:
        if poly.material_index != slot or poly.normal.z <= 0.9995:
            continue
        outline, leans, whole = [], [], True
        for li in poly.loop_indices:
            edge = loops[li].edge_index
            others = [i for i in around[edge] if i != poly.index]
            if not others:
                # A shaped field can leave out the raise's corner points.
                continue
            if len(others) != 1 or polys[others[0]].normal.z > 0.9995:
                whole = False
                break
            outline.append((edge, others[0]))
            lean = slope(polys[others[0]])
            if lean is not None:
                leans.append(lean)
            elif polys[others[0]].normal.z > 0.05:
                whole = False
                break
        # A field falls away on every side; a strip between two grooves
        # only on two that face each other.
        if not whole or len(outline) < 3:
            continue
        if leans and not any(turned(a, leans[0]) for a in leans):
            continue
        stack.extend(i for _e, i in outline)
        if leans:
            marked.update(e for e, _i in outline)
    # The raise itself: every face reached from a field's outline.
    seen = set()
    while stack:
        index = stack.pop()
        if index in seen:
            continue
        seen.add(index)
        poly = polys[index]
        if poly.normal.z > 0.9995:
            continue
        lean = slope(poly)
        for li in poly.loop_indices:
            edge = loops[li].edge_index
            for other in around.get(edge, ()):
                if other == index:
                    continue
                lean_b = slope(polys[other])
                if lean is not None and lean_b is not None \
                        and turned(lean, lean_b):
                    marked.add(edge)
                if other not in seen:
                    stack.append(other)
    return marked


def mark_raise_edges(mesh):
    """Mark a door mesh's raised panel edges (raise_edges) for the
    drawings, which draw marked edges at any angle. Returns the count."""
    marked = raise_edges(mesh)
    attr = mesh.attributes.get(FREESTYLE_EDGE_ATTR)
    if not marked:
        if attr is not None:
            mesh.attributes.remove(attr)
        return 0
    if attr is None:
        attr = mesh.attributes.new(FREESTYLE_EDGE_ATTR, 'BOOLEAN', 'EDGE')
    attr.data.foreach_set('value',
                          [i in marked for i in range(len(mesh.edges))])
    return len(marked)


def mark_saved_doors(objects):
    """mark_raise_edges on the doors of a file saved before the marks."""
    done = set()
    for obj in objects:
        if obj.type != 'MESH' or 'HB_DOOR_FRAME' not in obj \
                or obj.library is not None or obj.data.library is not None \
                or obj.data.name in done:
            continue
        done.add(obj.data.name)
        if FREESTYLE_EDGE_ATTR not in obj.data.attributes:
            mark_raise_edges(obj.data)


def _sticking_within_members(parts, ws, wr, eps=1e-6):
    """Parts with every panel / glass cell grown by the sticking strip
    widths (``ws`` across on its left / right edges, ``wr`` on its top /
    bottom) and the members reshaped around the grown cells: a member
    edge that faces a cell moves back by that strip width, and a member
    end that butts such an edge moves forward to meet it (a rail end
    into a stile's trimmed band, a mid stile end into a rail's), so the
    boxes still tile the frame without overlapping."""
    cells = [p for p in parts if p['key'] in ('panel', 'glass')
             and p['x1'] - p['x0'] > eps and p['z1'] - p['z0'] > eps]
    if not cells or (ws <= eps and wr <= eps):
        return parts

    def _span(a0, a1, b0, b1):
        return min(a1, b1) - max(a0, b0) > eps

    def _faces_cell(p, side):
        # Does the member edge on ``side`` border a cell?
        for c in cells:
            if side == 'x0' and abs(p['x0'] - c['x1']) < eps \
                    and _span(p['z0'], p['z1'], c['z0'], c['z1']):
                return True
            if side == 'x1' and abs(p['x1'] - c['x0']) < eps \
                    and _span(p['z0'], p['z1'], c['z0'], c['z1']):
                return True
            if side == 'z0' and abs(p['z0'] - c['z1']) < eps \
                    and _span(p['x0'], p['x1'], c['x0'], c['x1']):
                return True
            if side == 'z1' and abs(p['z1'] - c['z0']) < eps \
                    and _span(p['x0'], p['x1'], c['x0'], c['x1']):
                return True
        return False

    members = [p for p in parts if p['key'] not in ('panel', 'glass', 'slab')
               and p['x1'] - p['x0'] > eps and p['z1'] - p['z0'] > eps]
    trims = {id(p): {s: _faces_cell(p, s) for s in ('x0', 'x1', 'z0', 'z1')}
             for p in members}

    def _butts_trimmed(p, side):
        # Does the member end on ``side`` butt another member's edge
        # that faces a cell (and so moves back)?
        for q in members:
            if q is p:
                continue
            t = trims[id(q)]
            if side == 'x0' and t['x1'] and abs(p['x0'] - q['x1']) < eps \
                    and _span(p['z0'], p['z1'], q['z0'], q['z1']):
                return True
            if side == 'x1' and t['x0'] and abs(p['x1'] - q['x0']) < eps \
                    and _span(p['z0'], p['z1'], q['z0'], q['z1']):
                return True
            if side == 'z0' and t['z1'] and abs(p['z0'] - q['z1']) < eps \
                    and _span(p['x0'], p['x1'], q['x0'], q['x1']):
                return True
            if side == 'z1' and t['z0'] and abs(p['z1'] - q['z0']) < eps \
                    and _span(p['x0'], p['x1'], q['x0'], q['x1']):
                return True
        return False

    out = []
    for p in parts:
        if p['key'] in ('panel', 'glass') and any(p is c for c in cells):
            out.append(dict(p, x0=p['x0'] - ws, x1=p['x1'] + ws,
                            z0=p['z0'] - wr, z1=p['z1'] + wr))
            continue
        if not any(p is m for m in members):
            out.append(p)
            continue
        t = trims[id(p)]
        x0, x1, z0, z1 = p['x0'], p['x1'], p['z0'], p['z1']
        if t['x0']:
            x0 += ws
        elif _butts_trimmed(p, 'x0'):
            x0 -= ws
        if t['x1']:
            x1 -= ws
        elif _butts_trimmed(p, 'x1'):
            x1 += ws
        if t['z0']:
            z0 += wr
        elif _butts_trimmed(p, 'z0'):
            z0 -= wr
        if t['z1']:
            z1 -= wr
        elif _butts_trimmed(p, 'z1'):
            z1 += wr
        if x1 - x0 <= eps or z1 - z0 <= eps:
            # Member narrower than its sticking: keep the nominal build.
            return parts
        out.append(dict(p, x0=x0, x1=x1, z0=z0, z1=z1))
    return out


def build_door_geometry(info, width, height, thickness,
                        outer_section=None, inner_section=None,
                        panel_section=None, inner_rail_section=None,
                        inner_stile_section=None, member_section=None,
                        applied_section=None, applied_scope='ALL',
                        panel_grooves=None, mullion=None, shape=None,
                        glass_rows=None, round_top=None, open_center=False,
                        back_section=None, back_rail_section=None,
                        inner_scope='ALL'):
    """The door build_door_mesh makes, as plain (verts, faces, slots)
    lists in the same space -- for a mesh, or a picture of the door
    (door_picture)."""
    mitered = (member_section is not None
               and info.get('door_type') != 'SLAB')
    if mitered:
        verts, faces, face_slots = build_mitered_frame(
            info, width, height, thickness, member_section)
    else:
        verts = []
        faces = []
        face_slots = []
    parts = evaluate_layout(info, width, height)
    # The sticking is machined into the stiles and rails, so it lives
    # inside the member widths: pull the member boxes back and open the
    # cells by the strip widths, keeping the visible opening edge at
    # the nominal member width. Round tops keep the nominal layout (the
    # arc geometry is derived from it separately).
    if (not mitered and info.get('door_type') != 'SLAB'
            and round_top is None
            and (inner_section is not None
                 or inner_rail_section is not None
                 or inner_stile_section is not None)):
        _lr = inner_rail_section or inner_section or inner_stile_section
        _ls = inner_stile_section or inner_section or inner_rail_section
        parts = _sticking_within_members(
            parts, (0.0 if inner_scope == 'RAILS'
                    else max(u for u, v in _ls)),
            max(u for u, v in _lr))
    if glass_rows and info.get('door_type') != 'SLAB':
        parts = _apply_glass_rows(parts, thickness, glass_rows)
    # Round top (quarter / half circle): the arc owns the door's whole
    # top, so it supersedes an arched-opening shape. A door the arc
    # doesn't fit keeps its square parts.
    round_pts = {}
    if (round_top is not None and not mitered
            and info.get('door_type') != 'SLAB'):
        round_geom, _reason = round_top_layout(info, width, height,
                                               round_top)
        if round_geom is not None:
            parts, round_pts = _apply_round_top(parts, round_geom)
            shape = None
    # Shaped (arched) top / bottom opening edges: one curve per cell in
    # the top row (and bottom row for the Double shapes), the rails'
    # opening edges following the same polylines. shape['rise'] caps
    # the rise at the band the caller widened the rail by.
    shaped_top = {}
    shaped_bottom = {}
    top_rail_segs = []
    bottom_rail_segs = []
    if (shape is not None and not mitered
            and info.get('door_type') != 'SLAB'):
        curve = shape.get('curve', 'ARCH')
        cap = shape.get('rise')
        panels = [p for p in parts if p['key'] in ('panel', 'glass')
                  and p['x1'] > p['x0'] and p['z1'] > p['z0']]
        rows = []
        if panels:
            z_top = max(p['z1'] for p in panels)
            rows.append(('top', [p for p in panels
                                 if abs(p['z1'] - z_top) < 1e-6]))
            if shape.get('double'):
                z_bot = min(p['z0'] for p in panels)
                rows.append(('bottom', [p for p in panels
                                        if abs(p['z0'] - z_bot) < 1e-6]))
        for where, row in rows:
            for p in sorted(row, key=lambda q: q['x0']):
                w = p['x1'] - p['x0']
                rise = shape_rise(curve, w)
                if cap is not None:
                    rise = cap if shape.get('fixed') else min(rise, cap)
                c = _shape_curve_pts(curve, w, rise)
                if not c:
                    continue
                if where == 'top':
                    pts = [(p['x0'] + x, p['z1'] + r) for (x, r) in c]
                    shaped_top[id(p)] = pts
                    top_rail_segs.append(pts)
                else:
                    pts = [(p['x0'] + x, p['z0'] - r) for (x, r) in c]
                    shaped_bottom[id(p)] = pts
                    bottom_rail_segs.append(pts)
    shaped_top.update(round_pts)
    # Center kerf (faux pair of doors): a groove down the mid stile
    # and through the rails, split out of the member boxes. The
    # HORIZONTAL direction runs along the mid rail(s) and across the
    # stiles instead (two stacked doors); BOTH cuts the two.
    if (not mitered and info.get('door_type') != 'SLAB'
            and (info.get('center_kerf_width') or 0.0) > 0.0):
        k_dir = info.get('center_kerf_direction') or 'VERTICAL'
        k_w = info['center_kerf_width']
        k_d = info.get('center_kerf_depth') or 0.0
        k_zs = (center_kerf_rail_zs(parts, info.get('center_kerf_rails'))
                if k_dir in ('HORIZONTAL', 'BOTH') else [])
        if k_dir in ('VERTICAL', 'BOTH'):
            parts = _apply_center_kerf(parts, width, thickness, k_w, k_d)
        if k_zs:
            parts = _apply_rail_kerf(parts, k_zs, thickness, k_w, k_d)
    # A LATTICE mullion spec builds the panel itself (_emit_lattice)
    # instead of bars over it.
    lattice = (mullion is not None and info.get('door_type') != 'SLAB'
               and mullion.get('pattern') == 'LATTICE')
    cells = []
    for part in parts:
        if mitered and part['key'] not in ('panel', 'glass'):
            continue
        if part['x1'] - part['x0'] <= 0.0 or part['z1'] - part['z0'] <= 0.0:
            continue
        if part['key'] in ('panel', 'glass'):
            cells.append(part)
        t_pts = shaped_top.get(id(part))
        b_pts = shaped_bottom.get(id(part))
        # Round-top members are polygons, not boxes: the curved rail
        # and any stile the outline arc cuts.
        r_poly = part.get('round_poly')
        if r_poly is not None:
            r_th = thickness if part['thickness'] is None else part['thickness']
            r_zf = thickness - part['y_inset']
            _emit_prism(verts, faces, face_slots, r_poly, 0.0, 0.0,
                        r_zf, r_zf - r_th, _PART_MAT_SLOT[part['key']])
            continue
        # Lattice: staves replace the panel (a shaped cell that fits no
        # stave falls through to the plain panel below).
        if (part['key'] == 'panel' and lattice
                and _emit_lattice(verts, faces, face_slots, part,
                                  thickness, mullion, t_pts, b_pts)):
            continue
        if (part['key'] == 'panel' and panel_section is not None
                and _emit_raised_panel(verts, faces, face_slots, part,
                                       thickness, panel_section,
                                       t_pts, b_pts)):
            continue
        # Shaped cells: the boards run up into the arch and end on it.
        if (part['key'] == 'panel' and panel_section is None
                and panel_grooves is not None
                and _emit_grooved_panel(verts, faces, face_slots, part,
                                        thickness, panel_grooves,
                                        t_pts, b_pts)):
            continue
        # Shaped flat cell (a glass lite in a shaped row too).
        if (part['key'] in ('panel', 'glass') and (t_pts or b_pts)
                and _emit_shaped_panel(verts, faces, face_slots, part,
                                       thickness, t_pts, b_pts)):
            continue
        if (part['key'] == 'top_rail' and top_rail_segs
                and _emit_shaped_rail(verts, faces, face_slots, part,
                                      thickness, top_rail_segs, 'TOP',
                                      outer_section, width, height)):
            continue
        if (part['key'] == 'bottom_rail' and bottom_rail_segs
                and _emit_shaped_rail(verts, faces, face_slots, part,
                                      thickness, bottom_rail_segs, 'BOTTOM',
                                      outer_section, width, height)):
            continue
        if (outer_section is not None and not mitered
                and part['key'] in _OUTLINE_EDGE_KEYS
                and _emit_edge_profiled_box(verts, faces, face_slots, part,
                                            thickness, outer_section,
                                            width, height)):
            continue
        th = thickness if part['thickness'] is None else part['thickness']
        zf = thickness - part['y_inset']
        x0, x1 = part['z0'], part['z1']
        y0, y1 = -part['x1'], -part['x0']
        z0, z1 = zf - th, zf
        b = len(verts)
        verts.extend([(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                      (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)])
        faces.extend([(b, b + 3, b + 2, b + 1), (b + 4, b + 5, b + 6, b + 7),
                      (b, b + 1, b + 5, b + 4), (b + 1, b + 2, b + 6, b + 5),
                      (b + 2, b + 3, b + 7, b + 6), (b + 3, b, b + 4, b + 7)])
        face_slots.extend([_PART_MAT_SLOT[part['key']]] * 6)
    # Cells whose mullion bars carry the inside profile, and the height
    # of the door each cell would be the only panel of.
    profiled = set()
    one_row = len({round(c['z0'], 6) for c in cells}) == 1

    def door_height(part):
        if one_row:
            return height
        return (part['z1'] - part['z0'] + info.get('top_rail_width', 0.0)
                + info.get('bottom_rail_width', 0.0))

    # Applied sticking strips: members stay rectangular parts; the
    # inside profile sweeps each opening perimeter as its own molding
    # loop seated against them.
    if (not mitered and info.get('door_type') != 'SLAB'
            and (inner_section is not None
                 or inner_rail_section is not None
                 or inner_stile_section is not None)):
        lr = inner_rail_section or inner_section or inner_stile_section
        ls = inner_stile_section or inner_section or inner_rail_section
        for part in cells:
            shaped = id(part) in shaped_top or id(part) in shaped_bottom
            if (mullion is not None and not lattice and not shaped
                    and _emit_profiled_mullion(
                        verts, faces, face_slots, part, thickness, mullion,
                        lr, ls, inner_scope, door_height(part))):
                profiled.add(id(part))
            for rail, stile in ((lr, ls), (back_rail_section or back_section,
                                           back_section or back_rail_section)):
                if rail is None or (rail is lr and id(part) in profiled):
                    continue
                _emit_strip_rings(verts, faces, face_slots, part, thickness,
                                  rail, stile, scope=inner_scope,
                                  top_pts=shaped_top.get(id(part)),
                                  bottom_pts=shaped_bottom.get(id(part)))
    # Applied decorative molding: another loop around each opening,
    # seated proud on the door face (door_profiles.applied_strip).
    if (not mitered and info.get('door_type') != 'SLAB'
            and applied_section is not None):
        for part in cells:
            _emit_strip_rings(verts, faces, face_slots, part, thickness,
                              applied_section, applied_section,
                              scope=applied_scope,
                              top_pts=shaped_top.get(id(part)),
                              bottom_pts=shaped_bottom.get(id(part)))
    # Mullion bars over glass openings (dict(pattern=..., bar_width=,
    # depth=) -- see _mullion_layout / _emit_mullion_bars). Independent
    # of the frame construction, so mitered doors get them too.
    if (info.get('door_type') != 'SLAB' and mullion is not None
            and not lattice):
        for part in cells:
            if id(part) in profiled:
                continue
            _emit_mullion_bars(verts, faces, face_slots, part, thickness,
                               mullion,
                               top_pts=shaped_top.get(id(part)),
                               bottom_pts=shaped_bottom.get(id(part)),
                               door_height=door_height(part))
    if info.get('door_type') == 'SLAB' and info.get('dish'):
        _dish_slab(verts, faces, face_slots, thickness, *info['dish'])
    if open_center and info.get('door_type') != 'SLAB':
        verts, faces, face_slots = _drop_open_cells(verts, faces, face_slots)
    return verts, faces, face_slots


def _dish_slab(verts, faces, slots, thickness, diameter, depth,
               around=32, rings=6):
    """Work a round dish into the middle of a slab's face: the flat of
    the face is cut round it and the dish, part of a sphere, set in. A
    face too small for the dish is left alone."""
    fronts = [i for i, f in enumerate(faces) if len(f) == 4
              and all(abs(verts[k][2] - thickness) < 1e-7 for k in f)]
    if len(fronts) != 1 or depth >= thickness:
        return False
    at = fronts[0]
    quad = [verts[k] for k in faces[at]]
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    r = diameter / 2.0
    if min(max(xs) - min(xs), max(ys) - min(ys)) <= diameter + 1e-6:
        return False
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    ball = (r * r + depth * depth) / (2.0 * depth)
    slot = slots[at]
    loops = []
    for j in range(rings):
        rad = r * (1.0 - j / rings)
        z = thickness - (math.sqrt(ball * ball - rad * rad) - (ball - depth))
        loops.append(range(len(verts), len(verts) + around))
        for i in range(around):
            a = 2.0 * math.pi * i / around
            verts.append((cx + rad * math.cos(a), cy + rad * math.sin(a), z))
    verts.append((cx, cy, thickness - depth))
    bottom = len(verts) - 1
    # The flat, in four pieces: a corner to the next, back along the
    # quarter of the rim between them.
    corners = {}
    for k in faces[at]:
        corners[(verts[k][0] > cx, verts[k][1] > cy)] = k
    order = [corners[(True, True)], corners[(False, True)],
             corners[(False, False)], corners[(True, False)]]
    q = around // 4
    rim = loops[0]
    del faces[at], slots[at]
    for c in range(4):
        # Corner c stands on the rim's 45 degree point.
        start = q // 2 + c * q
        arc = [rim[(start + i) % around] for i in range(q, -1, -1)]
        faces.append((order[c], order[(c + 1) % 4], *arc))
        slots.append(slot)
    for a, b in zip(loops, loops[1:]):
        for i in range(around):
            n = (i + 1) % around
            faces.append((a[i], a[n], b[n], b[i]))
            slots.append(slot)
    last = loops[-1]
    for i in range(around):
        faces.append((last[i], last[(i + 1) % around], bottom))
        slots.append(slot)
    return True


_OPEN_CENTER_SLOTS = frozenset({_PART_MAT_SLOT['panel'],
                                _PART_MAT_SLOT['glass']})


def _drop_open_cells(verts, faces, face_slots):
    """(verts, faces, slots) without the panel and glass faces, and
    without the vertices only those faces used."""
    keep = [(f, sl) for f, sl in zip(faces, face_slots)
            if sl not in _OPEN_CENTER_SLOTS]
    used = sorted({i for f, _sl in keep for i in f})
    remap = {old: new for new, old in enumerate(used)}
    return ([verts[i] for i in used],
            [tuple(remap[i] for i in f) for f, _sl in keep],
            [sl for _f, sl in keep])


# ---- Door pictures ---------------------------------------------------
#
# A front as the viewer sees it, drawn from the geometry the door is
# built from -- the style tiles use it, so a tile can never show a door
# the style does not make.

# Light for the picture shading, door-local (across, up, toward the
# viewer): from the upper left, in front.
_PICTURE_LIGHT = (-0.45, 0.6, 1.0)
# Faces within this angle of each other read as one surface (a swept
# profile's facets); a sharper turn draws an edge.
_PICTURE_CREASE_COS = math.cos(math.radians(25.0))


def _triangulate(poly):
    """Ear-clip a simple polygon [(x, z), ...] into index triples."""
    n = len(poly)
    if n < 3:
        return []
    area = sum(poly[i][0] * poly[(i + 1) % n][1]
               - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
    idx = list(range(n)) if area > 0.0 else list(range(n - 1, -1, -1))
    tris = []

    def inside(p, a, b, c):
        d1 = (p[0] - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (p[1] - b[1])
        d2 = (p[0] - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (p[1] - c[1])
        d3 = (p[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (p[1] - a[1])
        return not ((d1 < 0 or d2 < 0 or d3 < 0)
                    and (d1 > 0 or d2 > 0 or d3 > 0))

    guard = 0
    while len(idx) > 3 and guard < 4 * n:
        guard += 1
        m = len(idx)
        for k in range(m):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % m]
            a, b, c = poly[i0], poly[i1], poly[i2]
            cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if cross <= 1e-14:
                continue
            if any(inside(poly[j], a, b, c) for j in idx
                   if j not in (i0, i1, i2)):
                continue
            tris.append((i0, i1, i2))
            del idx[k]
            break
        else:
            break
    if len(idx) >= 3:
        # Whatever ear clipping could not settle: a fan.
        for k in range(1, len(idx) - 1):
            tris.append((idx[0], idx[k], idx[k + 1]))
    return tris


def _solid_orientation(verts, faces):
    """Per face, +1 / -1 to turn its winding outward, from the signed
    volume of the solid it belongs to (faces joined by shared vertices):
    the builders do not all wind their parts the same way. 0 for a face
    of an open surface, which reads as two-sided."""
    parent = list(range(len(verts)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for f in faces:
        root = find(f[0])
        for i in f[1:]:
            parent[find(i)] = root
    vol = {}
    for f in faces:
        a = verts[f[0]]
        c = find(f[0])
        for k in range(1, len(f) - 1):
            b, d = verts[f[k]], verts[f[k + 1]]
            vol[c] = vol.get(c, 0.0) + (
                a[0] * (b[1] * d[2] - b[2] * d[1])
                - a[1] * (b[0] * d[2] - b[2] * d[0])
                + a[2] * (b[0] * d[1] - b[1] * d[0]))
    out = []
    for f in faces:
        v = vol.get(find(f[0]), 0.0)
        out.append(0 if abs(v) < 1e-15 else (1 if v > 0.0 else -1))
    return out


def door_picture(verts, faces, slots, width, height, thickness):
    """The door seen from the front, from build_door_geometry output:
    the faces that face the viewer, flattened, shaded and ordered back
    to front, plus the edges worth drawing (outlines, part joints and
    creases -- not the facets of a swept profile).

    Door-local coords, x across from the left edge and z up from the
    bottom. Returns dict(w, h, tris=[(x, z), ...] three per triangle,
    shade=[0..1 per triangle], slot=[material slot per triangle],
    edges=[((x0, z0), (x1, z1)), ...])."""
    lx, lz, ly = _PICTURE_LIGHT
    ll = math.sqrt(lx * lx + lz * lz + ly * ly)
    lx, lz, ly = lx / ll, lz / ll, ly / ll
    flat = ly
    signs = _solid_orientation(verts, faces)
    front = []
    for fi, f in enumerate(faces):
        pts = [verts[i] for i in f]
        n = [0.0, 0.0, 0.0]
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        ln = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if ln <= 1e-12:
            continue
        sign = signs[fi] or (1 if n[2] > 0.0 else -1)
        ln *= sign
        if n[2] / ln < 0.05:
            continue
        # Mesh space: x up the door, -y across, +z toward the viewer.
        across, up, out = -n[1] / ln, n[0] / ln, n[2] / ln
        lit = max(across * lx + up * lz + out * ly, 0.0) / flat
        depth = sum(p[2] for p in pts) / len(pts)
        recess = max(thickness - depth, 0.0) / max(thickness, 1e-6)
        shade = max(min(lit * (1.0 - 0.45 * recess), 1.0), 0.0)
        front.append((depth, fi, (across, up, out), shade))
    front.sort(key=lambda q: q[0])
    tris = []
    shades = []
    tri_slots = []
    normals = {}
    edge_faces = {}
    for depth, fi, nrm, shade in front:
        f = faces[fi]
        poly = [(-verts[i][1], verts[i][0]) for i in f]
        for (a, b, c) in _triangulate(poly):
            tris.extend((poly[a], poly[b], poly[c]))
            shades.append(shade)
            tri_slots.append(slots[fi])
        normals[fi] = nrm
        for k in range(len(f)):
            key = (min(f[k], f[k - 1]), max(f[k], f[k - 1]))
            edge_faces.setdefault(key, []).append(fi)
    edges = []
    for (i, j), fis in edge_faces.items():
        if len(fis) == 2:
            na, nb = normals[fis[0]], normals[fis[1]]
            if (na[0] * nb[0] + na[1] * nb[1] + na[2] * nb[2]
                    >= _PICTURE_CREASE_COS):
                continue
        edges.append(((-verts[i][1], verts[i][0]),
                      (-verts[j][1], verts[j][0])))
    return dict(w=width, h=height, tris=tris, shade=shades, slot=tri_slots,
                edges=edges)
