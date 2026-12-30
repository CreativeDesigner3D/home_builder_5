"""What each face of a half wall is made of.

A finished face is a flat skin, or carries the same conditions a loose
back does: v-groove is carved into the skin, beadboard and shiplap are
built from their boards with the skin as the backer (applied_boards.py), and
a paneled face is a panel of rails, stiles and inset panels standing where
the skin would. The front and the back are set apart from each other; the
texture settings are shared by both, as a cabinet's ends share theirs. An
unfinished face stays a plain skin whatever its condition says.

Only the face frame half wall has them. The settings are prompts on the
product, so its dialog and the inspector both edit them, and the
product's solver calls in here.
"""

import math

from ...units import inch
from . import applied_boards, loose_back

FRONT = 'FRONT'
BACK = 'BACK'
FACES = (FRONT, BACK)

CONDITION_KEYS = {FRONT: 'Front Condition', BACK: 'Back Condition'}
FINISH_KEYS = {FRONT: ('Finish Front', True), BACK: ('Finish Back', False)}

BEAD_PATTERN_KEY = 'Beadboard Pattern'
BEAD_MATERIAL_KEY = 'Beadboard Material'
SHIPLAP_WIDTH_KEY = 'Shiplap Width'
SHIPLAP_DIRECTION_KEY = 'Shiplap Direction'
V_GROOVE_KEY = 'V-Groove Spacing'
# 0 follows each face's type.
BACKER_KEY = 'Backer Thickness'

_BEAD_PATTERNS = (('STANDARD', "Standard"), ('WIDE', "Wide"))
_BEAD_MATERIALS = (('SOLID', "Solid Wood"), ('MDF', "MDF"))
_SHIPLAP_WIDTHS = ((4.0, "4\""), (5.0, "5\""), (6.0, "6\""))
_SHIPLAP_DIRECTIONS = (('HORIZONTAL', "Horizontal"), ('VERTICAL', "Vertical"))

# Prompt -> the condition it belongs to.
TEXTURE_KEYS = {
    BEAD_PATTERN_KEY: 'BEADBOARD',
    BEAD_MATERIAL_KEY: 'BEADBOARD',
    SHIPLAP_WIDTH_KEY: 'SHIPLAP',
    SHIPLAP_DIRECTION_KEY: 'SHIPLAP',
    V_GROOVE_KEY: 'V_GROOVE',
}
KEYS = tuple(CONDITION_KEYS.values()) + tuple(TEXTURE_KEYS) + (BACKER_KEY,)

# A panel's rails and stiles are this thick, whatever the skin is.
PANEL_THICKNESS = inch(0.75)


def has_conditions(root):
    from . import types_face_frame as tff
    return bool(root is not None and root.get('PART_TYPE') == 'HALF_WALL'
                and root.get(tff.TAG_PRODUCT_CAGE))


def add_prompts(root):
    """Give a half wall the prompts it lacks (one built before them)."""
    if not has_conditions(root) or all(key in root for key in KEYS):
        return
    names = [label for _id, label, _tip in loose_back.CONDITION_ITEMS]
    choices = {
        CONDITION_KEYS[FRONT]: (0, names),
        CONDITION_KEYS[BACK]: (0, names),
        BEAD_PATTERN_KEY: (0, [i[1] for i in _BEAD_PATTERNS]),
        BEAD_MATERIAL_KEY: (0, [i[1] for i in _BEAD_MATERIALS]),
        SHIPLAP_WIDTH_KEY: (2, [i[1] for i in _SHIPLAP_WIDTHS]),
        SHIPLAP_DIRECTION_KEY: (0, [i[1] for i in _SHIPLAP_DIRECTIONS]),
    }
    for key, (value, items) in choices.items():
        if key not in root:
            root.home_builder.add_property(key, 'COMBOBOX', value,
                                           combobox_items=items)
    if V_GROOVE_KEY not in root:
        root.home_builder.add_property(V_GROOVE_KEY, 'DISTANCE', inch(4.0))
    if BACKER_KEY not in root:
        root.home_builder.add_property(BACKER_KEY, 'DISTANCE', 0.0)
        root.id_properties_ui(BACKER_KEY).update(
            description="The backer behind beadboard or shiplap. 0 is the "
                        "standard: 1/2\" beadboard, 3/4\" shiplap. "
                        "Shiplap takes 1/2\" to 3/4\"")


def _pick(root, key, items, default):
    try:
        index = int(root.get(key, default))
    except (TypeError, ValueError):
        index = default
    return items[index if 0 <= index < len(items) else default][0]


def finished(root, face):
    key, default = FINISH_KEYS[face]
    return bool(root.get(key, default))


def covers_ends(root, face):
    """True when the face runs edge to edge, over the end panels."""
    return has_conditions(root) and finished(root, face)


def condition(root, face):
    """The condition the face is built to: FINISHED (flat) when it is
    unfinished or the half wall has none."""
    if not has_conditions(root) or not finished(root, face):
        return 'FINISHED'
    return _pick(root, CONDITION_KEYS[face], loose_back.CONDITION_ITEMS, 0)


def unused_prompts(root):
    """The prompts that change nothing as the half wall is set now."""
    if not has_conditions(root):
        return KEYS
    used = {condition(root, face) for face in FACES}
    return tuple(
        [CONDITION_KEYS[f] for f in FACES if not finished(root, f)]
        + [key for key, cond in TEXTURE_KEYS.items() if cond not in used]
        + ([] if any(applied_boards.is_built_up(c) for c in used)
           else [BACKER_KEY]))


def _bead_material(root):
    return _pick(root, BEAD_MATERIAL_KEY, _BEAD_MATERIALS, 0)


def _typed_backer(root):
    return float(root.get(BACKER_KEY, 0.0) or 0.0)


def boards_of(root, face):
    """(condition, stock, wide pattern, shiplap width, upright, backer) of
    a face built from boards."""
    cond = condition(root, face)
    return (cond, _bead_material(root),
            _pick(root, BEAD_PATTERN_KEY, _BEAD_PATTERNS, 0) == 'WIDE',
            inch(_pick(root, SHIPLAP_WIDTH_KEY, _SHIPLAP_WIDTHS, 2)),
            _pick(root, SHIPLAP_DIRECTION_KEY,
                  _SHIPLAP_DIRECTIONS, 0) == 'VERTICAL',
            applied_boards.backer_thickness(cond, _typed_backer(root)))


def thickness(root, face, skin):
    """How much of the wall's depth the face takes up."""
    cond = condition(root, face)
    if cond == 'PANELED':
        return max(skin, PANEL_THICKNESS)
    if applied_boards.is_built_up(cond):
        return applied_boards.total_thickness(cond, _bead_material(root),
                                              _typed_backer(root))
    return skin


def _flat(part):
    """Back to the plain driven board."""
    from . import types_face_frame as tff
    if not part.get(tff.TAG_STATIC_TEXTURED):
        return
    part.data.clear_geometry()
    mod = part.modifiers.get(getattr(part.home_builder, 'mod_name', '') or '')
    if mod is not None:
        mod.show_viewport = True
        mod.show_render = True
    del part[tff.TAG_STATIC_TEXTURED]


def _carve(root, part, face, cond, width, height, skin):
    from mathutils import Matrix
    from . import types_face_frame as tff
    from ...hb_types import GeoNodeCutpart
    spacing = float(root.get(V_GROOVE_KEY, 0.0) or 0.0)
    tff.FaceFrameCabinet._textured_panel_mesh(
        part, height, width, skin, cond, face == FRONT,
        shiplap_pitch=inch(_pick(root, SHIPLAP_WIDTH_KEY, _SHIPLAP_WIDTHS, 2)),
        shiplap_vertical=_pick(root, SHIPLAP_DIRECTION_KEY,
                               _SHIPLAP_DIRECTIONS, 0) == 'VERTICAL',
        v_groove_spacing=(spacing if spacing > 0.0
                          else tff.TEXTURED_V_GROOVE_SPACING),
        beadboard_spacing=tff.beadboard_spacing(
            _pick(root, BEAD_MATERIAL_KEY, _BEAD_MATERIALS, 0),
            _pick(root, BEAD_PATTERN_KEY, _BEAD_PATTERNS, 0)))
    # The carving runs up its X and across its -Y; a skin runs along the
    # wall on X and up on Y. Both have the face on z=0.
    part.data.transform(Matrix(((0.0, -1.0, 0.0, 0.0),
                                (1.0, 0.0, 0.0, 0.0),
                                (0.0, 0.0, 1.0, 0.0),
                                (0.0, 0.0, 0.0, 1.0))))
    part.data.update()
    # A carved mesh shows its own slot, not the board's surface inputs.
    try:
        surface = GeoNodeCutpart(part).get_input('Top Surface')
    except Exception:
        surface = None
    if surface is not None:
        if not part.data.materials:
            part.data.materials.append(surface)
        else:
            part.data.materials[0] = surface


def _surface(part):
    from ...hb_types import GeoNodeCutpart
    try:
        return GeoNodeCutpart(part).get_input('Top Surface')
    except Exception:
        return None


def _build_boards(root, part, face, cond, x, width, depth, height):
    """The boards of a face, with its skin as the backer behind them."""
    from ...hb_types import GeoNodeCutpart
    _cond, material, wide, shiplap_width, upright, backer_t = boards_of(
        root, face)
    front_t = applied_boards.face_thickness(cond, material)
    GeoNodeCutpart(part).set_input('Thickness', backer_t)
    part.location.y += front_t if face == FRONT else -front_t
    applied_boards.stamp(part, applied_boards.BACKER, "Plywood",
                         width, height, backer_t)

    def place(px, py, pz):
        if face == FRONT:
            return (x + px, py - depth, pz)
        return (x + width - px, -py, pz)

    applied_boards.build(
        root, face, cond, width, height, place, material=material,
        wide=wide, shiplap_width=shiplap_width, upright=upright,
        surface=_surface(part))


def build(root, face, part, x, width, depth, height, skin):
    """Build one face. ``part`` is its skin, already sized; ``x`` and
    ``width`` its place along the wall, ``depth`` and ``height`` the
    wall's."""
    if not has_conditions(root):
        return
    cond = condition(root, face)
    paneled = cond == 'PANELED'
    if applied_boards.is_built_up(cond):
        # The prompt reads what is built.
        typed = applied_boards.fit_typed(_typed_backer(root), [
            c for c in (condition(root, f) for f in FACES)
            if applied_boards.is_built_up(c)])
        if abs(typed - _typed_backer(root)) > 1e-6:
            root[BACKER_KEY] = typed
        _flat(part)
        _build_boards(root, part, face, cond, x, width, depth, height)
    else:
        applied_boards.remove(root, face)
        applied_boards.clear_stamp(part)
    if cond == 'V_GROOVE':
        _carve(root, part, face, cond, width, height, skin)
    elif not applied_boards.is_built_up(cond):
        _flat(part)
    part[loose_back.CONDITION_KEY] = cond
    part.hide_viewport = paneled
    part.hide_render = paneled
    if not paneled or width <= 0.0:
        loose_back.remove_paneled(root, face)
        return
    thick = thickness(root, face, skin)
    if face == FRONT:
        place, turn = (x, -depth + thick, 0.0), 0.0
    else:
        place, turn = (x + width, -thick, 0.0), math.pi
    loose_back.build_paneled(root, width, thick, height, face=face,
                             name="Half Wall Paneled " + face.title(),
                             location=place, turn=turn)
