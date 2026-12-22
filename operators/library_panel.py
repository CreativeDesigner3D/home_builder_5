"""GPU-drawn library browser for the 3D viewport.

A scrolling thumbnail grid of the product library the scene is set to,
painted down the right of the viewport, so placing a cabinet does not
mean crossing to the sidebar and back. Clicking a tile asks that library
to place the product -- the same operator the sidebar's library buttons
fire -- so there is no per-product logic here and the sidebar keeps
working unchanged.

Which library is showing is the scene's own setting; the picker at the
top of the panel is another way to set it. The HUD's mode row already
follows that setting, so the browser had to as well, or the two would
disagree about what you are building. A library becomes browsable by
registering a catalog module (see register_catalog); one that has not
is still offered in the picker and says so, which beats quietly showing
another library's cabinets.

Products come from that catalog, the same data the sidebar renders, so
the two browsers cannot drift. Category and search are this
panel's own (the sidebar has neither); both are buttons that open a
native popup, because a GPU panel is the wrong place to reimplement a
text field.

Thumbnails
----------
Preview ``icon_id`` values (what the sidebar draws) cannot be blitted
from a draw handler, so this uploads the PNGs itself. Measured costs
drove three decisions:

* **Upload downscaled.** A native 540px thumbnail costs ~1 MB of VRAM;
  at THUMB_PX it is ~144 KB, which keeps a 1000-item library well under
  150 MB instead of near a gigabyte.
* **Free the image immediately.** A GPUTexture owns its data, so the
  bpy.data.images entry can go the moment the upload is done -- the
  CPU-side cost drops to zero and nothing dangles if the datablock is
  removed later.
* **Load off the draw path.** Decoding a PNG costs ~4.6 ms and creating
  an image is a write to bpy.data, which must never happen inside a
  draw callback. The draw handler only RECORDS which thumbnails it
  wanted; a timer loads a few per tick and asks for a redraw, so the
  grid fills in progressively instead of stalling the viewport.

Drawing cost is ~0.04 ms per visible tile and flat in library size, so
the grid only ever paints the rows inside its clip rect.

Pattern, as with the other viewport chrome: a permanent POST_PIXEL draw
handler plus addon keymap entries that hit-test and pass every other
event through. NEVER a persistent modal operator -- Blender skips
autosave for as long as one is running.
"""

import json
import os
import sys
import time
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from ..hb_gpu_draw import (
    get_visible_window_bounds,
    draw_rect,
    draw_rects,
    draw_round_rect,
    draw_round_rect_outline,
    draw_text,
    point_in_rect,
)
from ..hb_gpu_ui import draw_polyline
from ..hb_icons import draw_icon
from ..hb_gpu_ui import (
    Theme,
    ScrollList,
    begin_clip,
    end_clip,
    scale,
    text_width,
    fit_text,
    draw_centered_text,
    paint_button,
    paint_group_bar,
    paint_pill,
    semibold_font,
    FRAME_RADIUS,
    BUTTON_RADIUS,
    glyph_chevron,
)

_ADDON_PKG = __package__.rsplit(".", 1)[0]

# ---- Thumbnails ------------------------------------------------------------
THUMB_PX = 192          # upload size; see the module docstring
LOADS_PER_TICK = 3      # ~4.6 ms each -- keeps a tick well under a frame
TICK_INTERVAL = 0.05

# ---- Layout (unscaled px) --------------------------------------------------
MARGIN = 12
PANEL_W = 244
# Tiles are SIZED FROM the panel, not fixed: a constant tile left
# whatever did not divide evenly as dead space down the right,
# and changing the column count meant re-picking the constant.
# Set COLS and the grid fills the width.
TILE_GAP = 6
LABEL_H = 13
MIN_TILE = 44       # below this the panel is too short to bother drawing
COLS = 4
PAD_X = 10
PAD_Y = 8
HEADER_H = 22
HDR_BTN = 20        # the Auto Join pill and the sizes button
SIZES_LABEL = "Sizes"
# The draw-through-points mark in a tile's corner, for products that
# offer it. Sized like the palette's settings caret: big enough to hit,
# small enough that the thumbnail stays the picture.
BADGE = 16
BADGE_PAD = 3
# The mark on a product that comes in with settings already made: a
# letter and a bolt on a warm disc, the one colour in the grid, so it
# reads apart from the blue that means "on" and the grey draw mark.
PRESET_MARK = 18
PRESET_BG = (0.95, 0.66, 0.16, 1.0)
PRESET_FG = (0.10, 0.09, 0.07, 1.0)
PRESET_KEY = "Pre-configured: some settings are filled in"
FILTER_H = 20
LIB_H = 20          # the library picker row
SECTION_H = 21      # taller, to carry FONT_SECTION
# Grouped sections (a catalog that says GROUPED): the header is a solid
# bar, and each group of products sits in its own box with its name on a
# band across the top. The tiles keep their size; the room for the boxes
# comes out of the label line and the gap between rows.
GROUP_LABEL_H = 12
GROUP_ROW_GAP = 2
GROUP_BAND_H = 13
GROUP_GAP = 2       # between boxes, and under a section's header
SECTION_GAP = 4     # above every header but the first
# Solid, not a wash of white: the viewport blends one much lighter than
# it looks on paper, and the boxes then outshine the headers.
GROUP_BG = (0.125, 0.125, 0.135, 1.0)
GROUP_BAND_BG = (0.175, 0.175, 0.19, 1.0)
FOOTER_H = 18
FONT_TITLE = 11
FONT_LABEL = 9
FONT_SECTION = 11   # category headers: they organise the whole grid,
                    # so they should not be smaller than the tile labels
SCROLL_STEP_ROWS = 1

# ---- Module state ----------------------------------------------------------
_shutdown = False
# No scrollbar: the grid is a wall of thumbnails and a bar down its edge
# is one more line in a busy panel. A part-height row at the bottom edge
# already says there is more, and the wheel scrolls it either way.
_list = ScrollList(bar_width=4, bar_pad=4, min_rows=2, show_bar=False)

_textures = {}           # (library, product key) -> GPUTexture or None
_wanted = []             # names the draw pass asked for, most recent first
# A saved group's picture is next to its .blend, not in the catalog's
# folder, so the draw pass hands its path over with the request.
_thumb_files = {}        # cache key -> png path (or None)
_timer_running = False


# ---- Catalog filtering -----------------------------------------------------

# ---- Which library is being browsed ----------------------------------------
# The scene picks the library (scene.home_builder.product_tab) and a
# catalog registered for that tab is what the grid draws. The contract a
# catalog fulfils is written down on face_frame/library_catalog.py:
# SECTIONS, section_by_key, category_items, search_products,
# thumbnail_path, place(), PROPS_GROUP, and the optional AUTO_JOIN /
# SIZES_FORM / OPTION_FORMS
# header controls. Products are dicts carrying at least 'key', 'label'
# and 'section'. A library that can save and place cabinet groups also
# names USER_GROUPS and user_groups(), and gets the User section (see
# "Saved cabinet groups" below).
_CATALOGS = {}

# (tab, what the picker segment says, what the panel is called).
# The segment names the KIND of library, which is what you pick by; the
# title names the library itself, which is what you are looking at.
LIBRARY_TABS = (('FRAMELESS', "Frameless", "Pulito"),
                ('FACE FRAME', "Face Frame", "Custom Wood Products"),
                ('CLOSET', "Closets", "Pulito"))


def library_title(context=None):
    """What the panel calls the library the scene is set to."""
    tab = active_tab(context)
    for ident, _segment, title in LIBRARY_TABS:
        if ident == tab:
            return title
    return "Library"


def register_catalog(product_tab, module):
    """Make a product library browsable in the viewport."""
    _CATALOGS[product_tab] = module


def unregister_catalog(product_tab):
    _CATALOGS.pop(product_tab, None)


def active_tab(context=None):
    scene = (context or bpy.context).scene
    hb = getattr(scene, 'home_builder', None)
    return getattr(hb, 'product_tab', 'FRAMELESS')


def active_catalog(context=None):
    """The catalog for the library the scene is set to, or None when that
    library has not been made browsable yet."""
    return _CATALOGS.get(active_tab(context))


def _wm():
    return bpy.context.window_manager


def current_query():
    return getattr(_wm(), 'hb_library_search', '') or ''


def current_category():
    """The category being shown. One the library does not have -- picked
    in another library, or saved before its sections changed -- counts
    as All, rather than an empty panel."""
    key = getattr(_wm(), 'hb_library_category', 'ALL') or 'ALL'
    cat = active_catalog()
    if cat is not None and key not in {i[0] for i in category_items(cat)}:
        return 'ALL'
    return key


def library_props(context=None):
    """The scene property group the active library keeps its settings
    on, or None. Every form a catalog names is a method on it."""
    cat = active_catalog(context)
    group_name = getattr(cat, 'PROPS_GROUP', None) if cat else None
    if not group_name:
        return None
    scene = (context or bpy.context).scene
    return getattr(scene, group_name, None)


def library_form(name, context=None):
    """One of the active library's draw methods by name, or None -- the
    sidebar's own UI, which is what a dialog shows rather than a second
    copy of it."""
    props = library_props(context)
    fn = getattr(props, name, None) if props is not None else None
    return fn if callable(fn) else None


def _auto_join_prop(context):
    """(property group, property name) for the active library's Auto Join
    mode, or None where it has none."""
    cat = active_catalog(context)
    name = getattr(cat, 'AUTO_JOIN', None) if cat else None
    props = library_props(context)
    return (props, name) if (name and props is not None) else None


def _section_toggle(context, section):
    """(label, property group, property name) for the switch a section
    puts on its header row, or None where it has none. The group is a
    pointer on the scene, so a section can name a scene-wide setting as
    easily as one of the library's own."""
    spec = section.get('toggle') if section else None
    if not spec:
        return None
    label, group, name = spec
    props = getattr(context.scene, group, None)
    if props is None or not hasattr(props, name):
        return None
    return label, props, name


def _sizes_form(context):
    """The active library's default-sizes draw method, or None."""
    cat = active_catalog(context)
    name = getattr(cat, 'SIZES_FORM', None) if cat else None
    return library_form(name, context) if name else None


def auto_join_on(context):
    prop = _auto_join_prop(context)
    return bool(getattr(prop[0], prop[1], False)) if prop else False


# ---- Saved cabinet groups --------------------------------------------------
# A cabinet group saved to the user library is a .blend on disk, not a
# catalog product, so the User section is this panel's rather than each
# library's: a catalog opts in by naming the operator namespace its
# group operators live under (USER_GROUPS) and a user_groups() that
# lists what is saved. Creating, saving and placing a group fire those
# operators -- the ones the sidebar's User box fires. A library whose
# saved products are not cabinet groups names its own: USER_ACTIONS for
# the header's buttons, USER_LOAD for the operator that places one (it
# is handed the file as ``filepath``) and USER_EMPTY_NOTE for the line
# shown while nothing is saved.

USER_SECTION = 'user'
USER_CATEGORY = 'USER'
USER_LABEL = "User"
# The folder is read at most this often. Layout runs on every redraw,
# and a listdir per frame is a cost paid for nothing; a group saved a
# moment ago still shows within a couple of seconds.
USER_SCAN_SECONDS = 2.0
USER_EMPTY_NOTE = "Select cabinets, Create Group, then Save"

_user_cache = {}         # library tab -> (scanned at, [products])


def _user_ns(cat):
    return getattr(cat, 'USER_GROUPS', None) if cat else None


def _user_actions(cat):
    """The User header's buttons: (label, operator, tip, tip when the
    operator cannot run)."""
    own = getattr(cat, 'USER_ACTIONS', None)
    if own is not None:
        return tuple(own)
    ns = _user_ns(cat)
    return (
        ("Create Group", '%s.create_cabinet_group' % ns,
         "Group the selected cabinets", "Group the selected cabinets"),
        ("Save", '%s.save_cabinet_group_to_user_library' % ns,
         "Save the selected group to the library",
         "Select a cabinet group to save it"),
    )


def user_products(context=None):
    """The saved cabinet groups as products of the User section."""
    cat = active_catalog(context)
    if not _user_ns(cat):
        return []
    tab = active_tab(context)
    now = time.monotonic()
    cached = _user_cache.get(tab)
    if cached is not None and now - cached[0] < USER_SCAN_SECONDS:
        return cached[1]
    try:
        items = cat.user_groups()
    except Exception:
        items = []
    out = []
    for item in items:
        path = item['filepath']
        thumb = item.get('thumbnail')
        # The file's age is part of the key, so a group saved over an
        # older one of the same name shows its new picture.
        try:
            stamp = int(os.path.getmtime(thumb or path))
        except OSError:
            stamp = 0
        folder = os.path.basename(os.path.dirname(path))
        out.append({
            'key': 'USER:%s:%d' % (path, stamp),
            'label': item['name'],
            'title': item['name'],
            'section': USER_SECTION,
            'filepath': path,
            'thumbnail': thumb,
            'search': ' '.join((item['name'], folder, USER_LABEL,
                                'saved group')).lower(),
        })
    _user_cache[tab] = (now, out)
    return out


def forget_user_groups():
    """Read the folder again on the next layout."""
    _user_cache.clear()


def _section_by_key(cat, key):
    if key == USER_SECTION and _user_ns(cat):
        return {'key': USER_SECTION, 'label': USER_LABEL}
    return cat.section_by_key(key)


def category_items(cat):
    """The category menu: the catalog's own, then User where it has one."""
    items = list(cat.category_items()) if cat else []
    if _user_ns(cat):
        items.append((USER_CATEGORY, USER_LABEL, "Only saved cabinet groups"))
    return items


def visible_products():
    """Products passing the category + search filters. Empty when the
    scene's library has no catalog registered."""
    cat = active_catalog()
    if cat is None:
        return []
    query, category = current_query(), current_category()
    items = ([] if category == USER_CATEGORY
             else list(cat.search_products(query, category)))
    if category in ('ALL', USER_CATEGORY):
        terms = query.lower().split()
        items.extend(p for p in user_products()
                     if all(term in p['search'] for term in terms))
    return items


def category_label():
    cat = active_catalog()
    if cat is None:
        return "All Categories"
    key = current_category()
    for ident, label, _desc in category_items(cat):
        if ident == key:
            return label
    return "All Categories"


# ---- Folded sections -------------------------------------------------------
# Which sections are folded away, as (library tab, section key): two
# libraries both have an "appliance" section, and folding one is not
# folding the other. Kept in the user's folder for this extension, so the
# library comes back the way it was left in any file and after a restart.
# A key the library no longer has does nothing; a new section starts open.

_STATE_FILE = 'library_panel.json'
_collapsed = None        # loaded the first time it is asked for


def _state_path(create=False):
    from . import options_panel
    path = options_panel._state_path(create=create)
    return os.path.join(os.path.dirname(path), _STATE_FILE) if path else None


def _collapsed_sections():
    global _collapsed
    if _collapsed is None:
        _collapsed = set()
        try:
            with open(_state_path(), encoding='utf-8') as fh:
                saved = json.load(fh).get('collapsed')
            _collapsed = {(str(tab), str(key)) for tab, key in saved}
        except Exception:
            pass            # no file yet, or one that cannot be read
    return _collapsed


def _save_collapsed():
    try:
        with open(_state_path(create=True), 'w', encoding='utf-8') as fh:
            json.dump({'collapsed': sorted(_collapsed_sections())}, fh,
                      indent=1)
    except Exception as ex:
        print('Home Builder: could not save the library sections: %s' % ex)


def is_collapsed(key, context=None):
    """True when the section is folded in the library being browsed. A
    search opens every section: a match under a folded header would look
    like no match at all."""
    if current_query().strip():
        return False
    return (active_tab(context), key) in _collapsed_sections()


def toggle_collapsed(key, context=None):
    """Fold or unfold a section and remember it. Does nothing during a
    search, when every section is shown open."""
    if current_query().strip():
        return
    _collapsed_sections().symmetric_difference_update(
        {(active_tab(context), key)})
    _save_collapsed()


# ---- Texture cache ---------------------------------------------------------

def _cache_key(product, context=None):
    """Thumbnails cache per (library, product): two libraries may hold a
    product of the same name and must not show each other's picture."""
    return (active_tab(context), product['key'])


def _want(cache_key):
    """Note that a tile wanted this thumbnail. Called from draw, so it
    must not touch bpy.data -- the timer does the loading."""
    if cache_key in _textures or cache_key in _wanted:
        return
    _wanted.append(cache_key)


def _load_one(cache_key):
    """Decode a product thumbnail into a GPUTexture, or None."""
    tab, product_key = cache_key
    cat = _CATALOGS.get(tab)
    if cat is None:
        return None
    if cache_key in _thumb_files:
        path = _thumb_files[cache_key]
    else:
        path = cat.thumbnail_path(product_key)
    if not path:
        return None
    img = None
    try:
        img = bpy.data.images.load(path, check_existing=False)
        # These PNGs are already display-referred. Left as sRGB,
        # from_image returns an SRGB8_A8 texture, so sampling decodes
        # it to linear -- and a POST_PIXEL overlay draws that out
        # with no re-encode, which is why every thumbnail came out
        # muddy. Non-Color yields RGBA8 with byte-identical data and
        # no decode, at the same 4 bytes per pixel.
        try:
            img.colorspace_settings.name = 'Non-Color'
        except Exception:
            pass
        img.scale(THUMB_PX, THUMB_PX)
        return gpu.texture.from_image(img)
    except Exception:
        return None
    finally:
        # The texture owns its data, so the image can go straight away.
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass

def _tick():
    """Timer: drain a few thumbnail requests per tick."""
    global _timer_running
    if _shutdown:
        _timer_running = False
        return None
    if not _wanted:
        _timer_running = False
        return None
    for _ in range(LOADS_PER_TICK):
        if not _wanted:
            break
        name = _wanted.pop()
        if name not in _textures:
            _textures[name] = _load_one(name)
    tag_redraw()
    return TICK_INTERVAL


def _ensure_timer():
    global _timer_running
    if _timer_running or _shutdown or not _wanted:
        return
    _timer_running = True
    bpy.app.timers.register(_tick, first_interval=0.0)


def _drop_textures():
    _textures.clear()
    _wanted.clear()
    _thumb_files.clear()
    _labels.clear()
    forget_user_groups()


# ---- Layout ----------------------------------------------------------------

def _tile_metrics(panel_w, s):
    """(tile, gap, cell_height) for a panel `panel_w` px wide.

    Build and scroll both need this and must agree: a scroll step that
    is not exactly one row leaves the grid drifting out of alignment.
    """
    gap = TILE_GAP * s
    reserve = (_list.bar_width + _list.bar_pad) * s
    tile = ((panel_w - reserve) - gap * (COLS - 1)) / COLS
    if _grouped():
        return tile, gap, tile + (GROUP_LABEL_H + GROUP_ROW_GAP) * s
    return tile, gap, tile + LABEL_H * s + gap


def _grouped(cat=None):
    """True when the library's sections are drawn as boxed groups."""
    return bool(getattr(cat or active_catalog(), 'GROUPED', False))


def _group_lines(products):
    """A section's products as lines of groups: [[(label, first column,
    columns, [products]), ...], ...]. A group starts beside the one
    before it when both fit in a single row, so two short groups do not
    each take a row of their own."""
    groups = []
    for product in products:
        label = product.get('row_label', '')
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(product)
    lines = []
    used = COLS
    for label, items in groups:
        n = len(items)
        if lines and used + n <= COLS:
            lines[-1].append((label, used, n, items))
            used += n
        else:
            lines.append([(label, 0, COLS if n > COLS else n, items)])
            used = n if n <= COLS else COLS
    # The last box on a line runs to the edge.
    return [line[:-1] + [(line[-1][0], line[-1][1], COLS - line[-1][1],
                          line[-1][3])] for line in lines]


def compute_layout(context, rect):
    """(panel, header, filter_rects, clip, tiles, track, thumb, total).

    `tiles` is [(product, tile_rect, image_rect)] for the rows the clip
    rect can actually show -- everything else is skipped, which is what
    keeps the cost flat as the library grows.
    """
    s = scale()
    panel_x, bottom, panel_w, panel_h = rect
    top = bottom + panel_h
    if panel_h < (HEADER_H + LIB_H + FILTER_H + FOOTER_H
                  + MIN_TILE) * s:
        return None

    cat = active_catalog(context)
    items = visible_products()
    # The scrollbar is reserved unconditionally in _tile_metrics:
    # letting it come and go would re-size every tile as a filter
    # narrows the list, reflowing the grid while you type.
    tile, gap, cell_h = _tile_metrics(panel_w, s)
    sect_h = SECTION_H * s

    # Group into sections so the grid reads like the sidebar's boxes
    # instead of one undifferentiated wall of tiles. Collapsing folds a
    # section to its header; searching opens every section and leaves the
    # headers in place so it stays obvious WHERE the matches came from.
    # ('header', section) | ('row', [products]) | ('note', text)
    # | ('groups', [group]) | ('gap', height)
    blocks = []
    grouped = _grouped(cat)
    label_h = (GROUP_LABEL_H if grouped else LABEL_H) * s
    order = [sec['key'] for sec in cat.SECTIONS] if cat else []
    user_ns = _user_ns(cat)
    if user_ns:
        order.append(USER_SECTION)
    by_section = {}
    for product in items:
        by_section.setdefault(product['section'], []).append(product)
    for key in order:
        group = by_section.get(key)
        # The User header carries Create Group and Save, so it stays up
        # with nothing saved yet -- that is exactly when it is needed. A
        # search or another category still hides it like any other.
        keep = (key == USER_SECTION and not current_query()
                and current_category() in ('ALL', USER_CATEGORY))
        if not group and not keep:
            continue
        section = _section_by_key(cat, key)
        actions = _user_actions(cat) if key == USER_SECTION else ()
        if grouped and blocks:
            blocks.append(('gap', SECTION_GAP * s))
        blocks.append(('header', (key, section['label'],
                                  _section_toggle(context, section),
                                  actions)))
        if is_collapsed(key, context):
            continue
        if not group:
            blocks.append(('note', getattr(cat, 'USER_EMPTY_NOTE',
                                           USER_EMPTY_NOTE)))
            continue
        if grouped:
            blocks.append(('gap', GROUP_GAP * s))
            blocks.extend(('groups', line) for line in _group_lines(group))
            continue
        for i in range(0, len(group), COLS):
            blocks.append(('row', group[i:i + COLS]))

    def _band_h(line):
        return GROUP_BAND_H * s if any(g[0] for g in line) else 0.0

    def _block_h(block):
        if block[0] == 'gap':
            return block[1]
        if block[0] == 'groups':
            rows = max((len(g[3]) + COLS - 1) // COLS for g in block[1])
            return _band_h(block[1]) + rows * cell_h + GROUP_GAP * s
        return cell_h if block[0] == 'row' else sect_h

    content_h = sum(_block_h(b) for b in blocks)

    content_x = panel_x
    content_w = panel_w
    hdr_h = HEADER_H * s
    header_rect = (content_x, top - hdr_h, content_w, hdr_h)
    # Two controls live in the header, right-aligned: Auto Join, which
    # is a mode you want to SEE the state of rather than hunt for, and
    # the cabinet sizes, which are a form and so open as a popup.
    # Sizes carries its name: an icon alone went unnoticed.
    btn = HDR_BTN * s + text_width(0, FONT_LABEL * s, SIZES_LABEL) + 8 * s
    sizes_rect = (content_x + content_w - btn, top - hdr_h, btn, hdr_h)
    aj_w = 62 * s
    autojoin_rect = (sizes_rect[0] - 4 * s - aj_w, top - hdr_h, aj_w, hdr_h)
    # Filter bar: category on the left, search on the right. Both are
    # buttons that open a native popup -- a GPU panel is the wrong place
    # to reimplement a text field, and Blender's own popup already does
    # keyboard, undo and paste properly.
    # Library picker, above the filters because it scopes them: switching
    # library changes what the categories even are.
    ly = header_rect[1] - 2 * s - LIB_H * s
    seg_gap = 2 * s
    seg_w = (content_w - seg_gap * (len(LIBRARY_TABS) - 1)) / len(LIBRARY_TABS)
    lib_rects = [(ident, segment,
                  (content_x + i * (seg_w + seg_gap), ly, seg_w, LIB_H * s))
                 for i, (ident, segment, _title) in enumerate(LIBRARY_TABS)]

    fy = ly - 2 * s - FILTER_H * s
    cat_w = content_w * 0.56
    cat_rect = (content_x, fy, cat_w, FILTER_H * s)
    search_rect = (content_x + cat_w + 4 * s, fy,
                   content_w - cat_w - 4 * s, FILTER_H * s)

    list_top = fy - PAD_Y * s
    max_list_h = list_top - (bottom + FOOTER_H * s)
    list_h, _scrollable, _r = _list.measure(content_h, max_list_h, cell_h)
    _list.clamp(content_h, list_h)
    list_bottom = list_top - list_h
    clip_rect = (content_x, list_bottom, content_w, list_h)
    track, thumb = _list.bar_rects(content_x, content_w, list_top, list_h,
                                   content_h, cell_h)

    tiles = []
    # (key, label, rect, toggle_rect, toggle,
    #  [(label, operator, tip, off_tip, rect)])
    headers = []
    notes = []           # (text, rect)
    boxes = []           # (label, box rect, band rect or None)
    for block, block_top, _block_bottom in _list.visible(
            blocks, list_top, list_bottom, _block_h):
        kind, payload = block
        if kind == 'gap':
            continue
        if kind == 'groups':
            band = _band_h(payload)
            box_h = _block_h(block) - GROUP_GAP * s
            for label, first, n, group in payload:
                x0 = (content_x if first == 0 else
                      content_x + first * (tile + gap) - gap / 2.0
                      + GROUP_GAP * s / 2.0)
                x1 = (content_x + content_w if first + n == COLS else
                      content_x + (first + n) * (tile + gap) - gap / 2.0
                      - GROUP_GAP * s / 2.0)
                boxes.append((label, (x0, block_top - box_h, x1 - x0, box_h),
                              (x0, block_top - band, x1 - x0, band)
                              if band else None))
                for i, product in enumerate(group):
                    tx = content_x + (first + i % COLS) * (tile + gap)
                    ty = (block_top - band - tile
                          - (i // COLS) * cell_h)
                    if ty - label_h > list_top or ty + tile < list_bottom:
                        continue
                    tiles.append((product,
                                  (tx, ty - label_h, tile, tile + label_h),
                                  (tx, ty, tile, tile)))
            continue
        if kind == 'note':
            notes.append((payload, (content_x, block_top - sect_h,
                                    content_w, sect_h)))
            continue
        if kind == 'header':
            key, label, toggle, actions = payload
            hdr = (content_x, block_top - sect_h, content_w, sect_h)
            # The switch sits right-aligned on the header row, a pill
            # like Auto Join: a state you want to see, not hunt for.
            tog_rect = None
            if toggle is not None:
                tw = text_width(0, FONT_LABEL * s, toggle[0]) + 12 * s
                tog_rect = (content_x + content_w - 6 * s - tw,
                            hdr[1] + 2 * s, tw, sect_h - 4 * s)
            # Buttons line up from the right edge the same way, last
            # first, so the row reads left to right in workflow order.
            action_rects = []
            right = content_x + content_w - 6 * s
            for a_label, op, tip, off_tip in reversed(actions):
                aw = text_width(0, FONT_LABEL * s, a_label) + 12 * s
                right -= aw
                action_rects.insert(0, (a_label, op, tip, off_tip,
                                        (right, hdr[1] + 2 * s,
                                         aw, sect_h - 4 * s)))
                right -= 4 * s
            headers.append((key, label, hdr, tog_rect, toggle, action_rects))
            continue
        for col, product in enumerate(payload):
            tx = content_x + col * (tile + gap)
            ty = block_top - tile
            tiles.append((product, (tx, ty - LABEL_H * s, tile,
                                    tile + LABEL_H * s), (tx, ty, tile, tile)))
    panel_rect = rect
    return (panel_rect, header_rect,
            (cat_rect, search_rect, autojoin_rect, sizes_rect, lib_rects),
            clip_rect,
            tiles, track, thumb, len(items), headers, notes, boxes)

def _hit_section_toggle(mx, my, layout):
    """(section key, toggle) for the header switch under the cursor, or
    None. Asked before the header itself, so a click on the switch
    flips it rather than folding the section."""
    if layout is None:
        return None
    if not point_in_rect(mx, my, layout[3]):
        return None
    for key, _label, _rect, tog_rect, toggle, _actions in layout[8]:
        if tog_rect is not None and point_in_rect(mx, my, tog_rect):
            return key, toggle
    return None


def _hit_section_action(mx, my, layout):
    """(label, operator, tip, off_tip, rect) for the header button under
    the cursor, or None. Like the switch, asked before the header."""
    if layout is None:
        return None
    if not point_in_rect(mx, my, layout[3]):
        return None
    for header in layout[8]:
        for action in header[5]:
            if point_in_rect(mx, my, action[4]):
                return action
    return None


def _hit_section(mx, my, layout):
    """Section key whose header is under the cursor, or None."""
    if layout is None:
        return None
    if not point_in_rect(mx, my, layout[3]):
        return None
    if _hit_section_toggle(mx, my, layout) is not None:
        return None
    if _hit_section_action(mx, my, layout) is not None:
        return None
    for key, _label, rect, _tog_rect, _toggle, _actions in layout[8]:
        if point_in_rect(mx, my, rect):
            return key
    return None


def _operator(idname):
    """The bpy.ops callable for 'module.name', or None."""
    mod, _sep, name = idname.partition('.')
    try:
        return getattr(getattr(bpy.ops, mod), name)
    except AttributeError:
        return None


def _can_run(idname):
    op = _operator(idname)
    try:
        return bool(op and op.poll())
    except Exception:
        return False


def _run(idname, **props):
    """Invoke an operator the way a sidebar button would. True if it ran."""
    op = _operator(idname)
    if op is None or not _can_run(idname):
        return False
    try:
        op('INVOKE_DEFAULT', **props)
    except Exception as ex:
        print('Home Builder: %s failed: %s' % (idname, ex))
        return False
    return True


def _hit_tile(mx, my, layout):
    if layout is None:
        return None
    clip, tiles = layout[3], layout[4]
    if not point_in_rect(mx, my, clip):
        return None
    for product, tile_rect, _img in tiles:
        if point_in_rect(mx, my, tile_rect):
            return product
    return None


def _badge_rect(img_rect, s):
    """Where a tile's draw mark sits: the top-right corner of its picture,
    the corner a thumbnail's render leaves emptiest."""
    ix, iy, iw, ih = img_rect
    size = BADGE * s
    pad = BADGE_PAD * s
    return (ix + iw - size - pad, iy + ih - size - pad, size, size)


def _hit_badge(mx, my, layout):
    """The product whose draw mark is under the cursor, or None. Only
    products that can be drawn through points have one."""
    if layout is None:
        return None
    clip, tiles = layout[3], layout[4]
    if not point_in_rect(mx, my, clip):
        return None
    s = scale()
    for product, _tile_rect, img_rect in tiles:
        if not product.get('path_draw'):
            continue
        if point_in_rect(mx, my, _badge_rect(img_rect, s)):
            return product
    return None


def _hit_filter(mx, my, layout):
    """'CATEGORY' / 'SEARCH' / 'AUTOJOIN' / 'SIZES' / 'LIB:<tab>' / None."""
    if layout is None:
        return None
    (cat_rect, search_rect, autojoin_rect, sizes_rect,
     lib_rects) = layout[2]
    for ident, _label, rect in lib_rects:
        if point_in_rect(mx, my, rect):
            return 'LIB:%s' % ident
    if point_in_rect(mx, my, cat_rect):
        return 'CATEGORY'
    if point_in_rect(mx, my, search_rect):
        return 'SEARCH'
    if point_in_rect(mx, my, autojoin_rect):
        return 'AUTOJOIN'
    if point_in_rect(mx, my, sizes_rect):
        return 'SIZES'
    return None

# ---- Draw ------------------------------------------------------------------

_labels = {}        # (key, label, width, size) -> fitted text


def _label_for(product, font_id, size, max_w):
    """fit_text is a binary search over blf.dimensions; the answer is
    the same every frame, so it is worth remembering. Keyed on width
    and size too, so a resize or a UI-scale change re-fits."""
    key = (product['key'], product['label'],
           round(max_w, 1), round(size, 1))
    text = _labels.get(key)
    if text is None:
        text = fit_text(font_id, size, product['label'], max_w)
        _labels[key] = text
    return text


def _draw_thumb(tex, rect):
    shader = gpu.shader.from_builtin('IMAGE')
    x, y, w, h = rect
    batch = batch_for_shader(
        shader, 'TRI_FAN',
        {"pos": ((x, y), (x + w, y), (x + w, y + h), (x, y + h)),
         "texCoord": ((0, 0), (1, 0), (1, 1), (0, 1))})
    shader.bind()
    shader.uniform_sampler("image", tex)
    batch.draw(shader)


# ---- Tab provider -----------------------------------------------------------
# The scene-navigator shell owns the frame, the header and the tab strip
# and hands this module a rect. It used to be a panel in its own right
# down the right-hand side, which fought the navigation gizmo and split
# the interface across two corners.

PREFERRED_WIDTH = 268       # unscaled; three tiles plus the scrollbar


def build(rect, context):
    """Lay the grid out inside `rect`. One entry, carrying the layout."""
    layout = compute_layout(context, rect)
    return [('library', layout)] if layout else []


def content_bottom(entries):
    """How low the grid reaches, with the footer under it: the panel
    ends there. Never higher than the least the grid will draw in."""
    layout = _layout_of(entries)
    if layout is None:
        return None
    s = scale()
    px, py, _pw, ph = layout[0]
    least = (HEADER_H + LIB_H + FILTER_H + FOOTER_H + MIN_TILE) * s
    return max(py, min(layout[3][1] - FOOTER_H * s, py + ph - least))


def _layout_of(entries):
    for entry in entries or ():
        if entry[0] == 'library':
            return entry[1]
    return None


def paint(entries, mx, my):
    layout = _layout_of(entries)
    if layout is None:
        return
    _paint_grid(layout, mx, my)


def hit(context, mx, my, entries):
    """True when the click landed on something of ours."""
    layout = _layout_of(entries)
    if layout is None:
        return False
    which = _hit_filter(mx, my, layout)
    if which and which.startswith('LIB:'):
        # The SCENE owns which library is current -- the whole HUD reads
        # it, not just this panel -- so the picker sets that and lets
        # everything else follow.
        hb = getattr(context.scene, 'home_builder', None)
        want = which[4:]
        if hb is not None and hb.product_tab != want:
            hb.product_tab = want
        tag_redraw()
        return True
    if which == 'CATEGORY':
        bpy.ops.wm.call_menu(name=HB_MT_library_category.bl_idname)
        return True
    if which == 'SEARCH':
        bpy.ops.home_builder.library_search('INVOKE_DEFAULT')
        return True
    if which == 'AUTOJOIN':
        prop = _auto_join_prop(context)
        if prop is not None:
            setattr(prop[0], prop[1], not getattr(prop[0], prop[1]))
        tag_redraw()
        return True
    if which == 'SIZES':
        bpy.ops.home_builder.cabinet_sizes('INVOKE_DEFAULT')
        return True
    tog = _hit_section_toggle(mx, my, layout)
    if tog is not None:
        _label, props, name = tog[1]
        setattr(props, name, not getattr(props, name))
        tag_redraw()
        return True
    action = _hit_section_action(mx, my, layout)
    if action is not None:
        # A button whose operator cannot run is still ours: the footer
        # already says why, and the click must not fall through to the
        # viewport and deselect what was about to be grouped.
        _run(action[1])
        forget_user_groups()
        tag_redraw()
        return True
    key = _hit_section(mx, my, layout)
    if key is not None:
        toggle_collapsed(key, context)
        tag_redraw()
        return True
    cat = active_catalog(context)
    # The mark sits inside the tile, so it is asked first: a hit on it
    # starts the drawing tool rather than dropping one product.
    product = _hit_badge(mx, my, layout)
    if product is not None:
        draw_path = getattr(cat, 'draw_path', None) if cat else None
        if draw_path is not None:
            draw_path(context, product)
        return True
    product = _hit_tile(mx, my, layout)
    if product is not None:
        # The panel stays up: picking from it does not dismiss it, so a
        # second cabinet is one click away rather than a reopen.
        if product.get('filepath'):
            _run(getattr(cat, 'USER_LOAD', None)
                 or '%s.load_cabinet_group_from_library' % _user_ns(cat),
                 filepath=product['filepath'])
        elif cat is not None:
            cat.place(context, product)
        return True
    return False


def scroll(mx, my, entries, rows):
    layout = _layout_of(entries)
    if layout is None or not point_in_rect(mx, my, layout[3]):
        return False
    s = scale()
    _list.scroll_by(rows, _tile_metrics(layout[0][2], s)[2])
    tag_redraw()
    return True


def _glyph_path(shader, rect, s, color):
    """A path with its corners marked: two legs of a run and a dot at
    each point the user would click."""
    rx, ry, rw, rh = rect
    pad = 3.5 * s
    x0, x1 = rx + pad, rx + rw - pad
    y0, y1 = ry + pad, ry + rh - pad
    xm = rx + rw * 0.5
    pts = [(x0, y1), (xm, y1), (xm, y0), (x1, y0)]
    draw_polyline(shader, pts, color)
    dot = 2.4 * s
    for px, py in (pts[0], pts[1], pts[2], pts[3]):
        draw_rect(shader, px - dot / 2.0, py - dot / 2.0, dot, dot, color)


def _preset_mark_rect(product, img_rect, s):
    """Where the pre-configured mark sits: the tile's top-right corner,
    or the top-left when the draw mark already has that one."""
    ix, iy, iw, ih = img_rect
    size = PRESET_MARK * s
    x = ix if product.get('path_draw') else ix + iw - size
    return (x, iy + ih - size, size, size)


def _paint_preset_mark(shader, rect, s):
    """A letter P and a bolt on a round badge."""
    x, y, w, h = rect
    draw_round_rect(shader, x, y, w, h, w / 2.0, PRESET_BG)
    # The bolt: two triangles leaning into each other.
    bolt = ((0.74, 0.80), (0.54, 0.45), (0.70, 0.45),
            (0.64, 0.20), (0.86, 0.56), (0.70, 0.56))
    pts = [(x + u * w, y + v * h) for u, v in bolt]
    shader.uniform_float("color", PRESET_FG)
    batch_for_shader(shader, 'TRIS', {"pos": (
        pts[0], pts[1], pts[2], pts[0], pts[2], pts[5],
        pts[5], pts[2], pts[3], pts[5], pts[3], pts[4])}).draw(shader)
    draw_centered_text(semibold_font(), (x + 0.10 * w, y, 0.46 * w, h),
                       10 * s, PRESET_FG, "P")
    shader.bind()


def _paint_preset_tip(shader, tile_rect, panel_rect, clip_rect, text, s):
    """What a pre-configured product sets, over its tile. Wrapped to stay
    inside the panel: the tool palette beside it is drawn on top."""
    size = FONT_LABEL * s
    pad = 6 * s
    px, _py, pw, _ph = panel_rect
    lines = ['']
    for word in text.split():
        longer = (lines[-1] + ' ' + word).strip()
        if lines[-1] and text_width(0, size, longer) > pw - 2 * pad:
            lines.append(word)
        else:
            lines[-1] = longer
    line_h = size * 1.4
    w = max(text_width(0, size, line) for line in lines) + 2 * pad
    h = line_h * len(lines) + pad
    x = min(max(tile_rect[0], px), px + pw - w)
    y = tile_rect[1] + tile_rect[3] + 2 * s
    if y + h > clip_rect[1] + clip_rect[3]:
        y = tile_rect[1] - h - 2 * s
    shader.bind()
    draw_round_rect(shader, x, y, w, h, BUTTON_RADIUS * s,
                    Theme.PANEL_BG[:3] + (0.98,))
    draw_round_rect_outline(shader, x, y, w, h, BUTTON_RADIUS * s,
                            Theme.BTN_BORDER)
    for i, line in enumerate(lines):
        draw_text(0, x + pad, y + h - pad / 2.0 - line_h * (i + 1)
                  + size * 0.35, size, Theme.TEXT_PRIMARY, line)
    shader.bind()


def _paint_sizes_button(shader, sizes_rect, hovered, s):
    paint_button(shader, sizes_rect, hovered=hovered)
    # Three stacked bars with a mark against them -- a size chart --
    # then the word, so the button says what it opens.
    sx, sy, sw, sh = sizes_rect
    gw = HDR_BTN * s
    color = Theme.GLYPH_HOVER if hovered else Theme.GLYPH
    for i in range(3):
        by = sy + sh * (0.32 + i * 0.18)
        draw_rects(shader, [(sx + 5 * s, by, gw - 12 * s, 1.4 * s)], color)
    draw_rects(shader, [(sx + gw - 6 * s, sy + sh * 0.3, 1.4 * s, sh * 0.42)],
               color)
    draw_text(0, sx + gw, sy + (sh - FONT_LABEL * s) / 2.0 + 1 * s,
              FONT_LABEL * s,
              Theme.TEXT_PRIMARY if hovered else Theme.TEXT_NORMAL,
              SIZES_LABEL)


def _paint_grid(layout, mx, my):
    context = bpy.context
    (panel_rect, header_rect,
     (cat_rect, search_rect, autojoin_rect, sizes_rect, lib_rects),
     clip_rect,
     tiles, track, thumb, _total, headers, notes, boxes) = layout

    # Hover comes from the cursor the shell hands us, so this module
    # needs no listener of its own.
    _p = _hit_tile(mx, my, layout)
    hover = _p['key'] if _p else None
    hover_action = _hit_section_action(mx, my, layout)
    _b = _hit_badge(mx, my, layout)
    hover_badge = _b['key'] if _b else None
    hover_ui = _hit_filter(mx, my, layout)
    hover_section = _hit_section(mx, my, layout)
    _t = _hit_section_toggle(mx, my, layout)
    hover_toggle = _t[0] if _t else None

    s = scale()
    font_id = 0
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()

    tx, ty, _tw, th = header_rect
    # The title gives way to the header buttons on a narrow panel.
    title_w = autojoin_rect[0] - tx - 6 * s
    draw_text(font_id, tx + 2 * s, ty + (th - FONT_TITLE * s) / 2.0 + 1 * s,
              FONT_TITLE * s, Theme.TEXT_PRIMARY,
              fit_text(font_id, FONT_TITLE * s, library_title(context),
                       title_w))

    # A library switch is one click, and the picker says which one you
    # are looking at even when you are not switching.
    current = active_tab(context)
    # One bar for the switch: it is one choice of three, not three
    # buttons, and the one in use is the lit pill inside it.
    paint_group_bar(shader, [r for _i, _l, r in lib_rects], pad=1.0,
                    shadow=False, border=Theme.PANEL_BORDER)
    for ident, label, rect in lib_rects:
        on = ident == current
        paint_pill(shader, rect, hovered=hover_ui == 'LIB:%s' % ident,
                   active=on)
        draw_centered_text(font_id, rect, FONT_LABEL * s,
                           Theme.TEXT_PRIMARY if on else Theme.TEXT_DIM,
                           fit_text(font_id, FONT_LABEL * s, label,
                                    rect[2] - 4 * s))

    # The header controls belong to the library, not to this panel: a
    # library that has no Auto Join mode simply shows no button for one.
    if _auto_join_prop(context) is not None:
        aj = auto_join_on(context)
        paint_button(shader, autojoin_rect, hovered=hover_ui == 'AUTOJOIN',
                     active=aj)
        draw_centered_text(font_id, autojoin_rect, FONT_LABEL * s,
                           Theme.TEXT_PRIMARY if aj else Theme.TEXT_DIM,
                           'Auto Join')

    if _sizes_form(context):
        _paint_sizes_button(shader, sizes_rect, hover_ui == 'SIZES', s)
    # Filter bar. The search box shows the live query so it is obvious
    # when a filter is hiding things.
    query = current_query()
    paint_button(shader, cat_rect, hovered=hover_ui == 'CATEGORY')
    paint_button(shader, search_rect, hovered=hover_ui == 'SEARCH',
                 active=bool(query))
    draw_centered_text(font_id, cat_rect, FONT_LABEL * s,
                       Theme.TEXT_NORMAL,
                       fit_text(font_id, FONT_LABEL * s, category_label(),
                                cat_rect[2] - 6 * s))
    draw_centered_text(font_id, search_rect, FONT_LABEL * s,
                       Theme.TEXT_PRIMARY if query else Theme.TEXT_DIM,
                       fit_text(font_id, FONT_LABEL * s,
                                query or 'Search...',
                                search_rect[2] - 6 * s))

    if track is not None:
        draw_rect(shader, *track, Theme.SCROLLBAR_TRACK)
        draw_rect(shader, *thumb, Theme.SCROLLBAR_THUMB)

    if not tiles and not headers:
        draw_centered_text(
            font_id, clip_rect, FONT_LABEL * s, Theme.TEXT_DIM,
            'No products match' if active_catalog(context)
            else 'This library is not browsable here yet')
        gpu.state.blend_set('NONE')
        return

    # Scissor the grid so a partly scrolled row cuts off cleanly.
    prev = begin_clip(clip_rect)
    try:
        # The boxes behind grouped products, under everything else.
        grouped = _grouped()
        bold = semibold_font() if grouped else font_id
        for label, box, band in boxes:
            r = BUTTON_RADIUS * s
            draw_round_rect(shader, *box, r, GROUP_BG)
            if band is not None:
                draw_round_rect(shader, *band, r, GROUP_BAND_BG,
                                corners=(True, True, False, False))
                draw_text(font_id, band[0] + 6 * s,
                          band[1] + (band[3] - FONT_LABEL * s) / 2.0 + 1 * s,
                          FONT_LABEL * s, Theme.TEXT_NORMAL,
                          fit_text(font_id, FONT_LABEL * s, label,
                                   band[2] - 8 * s))
                shader.bind()
        # Section headers: a chevron and the name. Clicking one folds
        # the section away.
        for key, label, rect, tog_rect, toggle, actions in headers:
            hx, hy, hw, hh = rect
            if grouped:
                draw_round_rect(shader, hx, hy, hw, hh, BUTTON_RADIUS * s,
                                Theme.BTN_HOVER_BG)
            if key == hover_section:
                draw_round_rect(shader, hx, hy + 1 * s, hw, hh - 1 * s,
                                BUTTON_RADIUS * s, Theme.ROW_HOVER_BG)
            collapsed = is_collapsed(key, context)
            glyph_chevron(shader, hx + 6 * s, hy + hh / 2.0, 7 * s,
                          collapsed, Theme.GLYPH)
            draw_text(bold, hx + 16 * s,
                      hy + (hh - FONT_SECTION * s) / 2.0 + 1 * s,
                      FONT_SECTION * s, Theme.TEXT_PRIMARY, label)
            shader.bind()
            if not grouped:
                draw_rects(shader, [(hx, hy, hw, 1 * s)], Theme.SEPARATOR)
            if tog_rect is not None:
                on = bool(getattr(toggle[1], toggle[2], False))
                paint_button(shader, tog_rect, hovered=key == hover_toggle,
                             active=on)
                draw_centered_text(
                    font_id, tog_rect, FONT_LABEL * s,
                    Theme.TEXT_PRIMARY if on else Theme.TEXT_DIM, toggle[0])
            # A button that cannot run now (Save, with no group
            # selected) is drawn dim rather than hidden, so it is
            # still there to find.
            for a_label, op, _tip, _off_tip, a_rect in actions:
                ready = _can_run(op)
                hovered = (hover_action is not None
                           and hover_action[1] == op)
                paint_button(shader, a_rect, hovered=hovered and ready)
                draw_centered_text(
                    font_id, a_rect, FONT_LABEL * s,
                    Theme.TEXT_PRIMARY if ready and hovered
                    else Theme.TEXT_NORMAL if ready else Theme.TEXT_DIM,
                    a_label)

        for text, rect in notes:
            draw_centered_text(font_id, rect, FONT_LABEL * s, Theme.TEXT_DIM,
                               fit_text(font_id, FONT_LABEL * s, text,
                                        rect[2] - 8 * s))

        # Only the hovered tile gets a chip behind it. A fill under
        # every thumbnail tiled the panel with light grey boxes, and the
        # boxes read louder than the renders inside them -- the grid
        # looked like a grid of buttons rather than a shelf of products.
        # The thumbnails sit on the panel and separate themselves; the
        # chip becomes what it should have been, the hover state.
        # Still one batch rather than one draw per tile (see draw_rects),
        # which matters at 48 products and would matter more at 500.
        for r in (r for p, r, _i in tiles if p['key'] == hover):
            draw_round_rect(shader, *r, FRAME_RADIUS * s, Theme.BTN_HOVER_BG)
        for product, _tile_rect, img_rect in tiles:
            ck = _cache_key(product)
            tex = _textures.get(ck)
            if tex is None:
                if product.get('filepath'):
                    _thumb_files[ck] = product.get('thumbnail')
                _want(ck)
                continue
            gpu.state.blend_set('ALPHA')
            _draw_thumb(tex, img_rect)
        shader.bind()
        # The draw-through-points mark, on the products that offer it.
        # A chip behind it so it reads over a bright render; the glyph
        # is a path with its corners marked -- what the tool asks for.
        for product, _tile_rect, img_rect in tiles:
            if not product.get('path_draw'):
                continue
            on_mark = product['key'] == hover_badge
            rect = _badge_rect(img_rect, s)
            paint_button(shader, rect, hovered=on_mark)
            color = (Theme.GLYPH_HOVER if on_mark else (
                Theme.GLYPH if product['key'] == hover else Theme.TEXT_DIM))
            if not draw_icon('path', rect, color):
                _glyph_path(shader, rect, s, color)
        for product, _tile_rect, img_rect in tiles:
            if not product.get('preconfigured'):
                continue
            _paint_preset_mark(shader, _preset_mark_rect(product, img_rect, s),
                               s)
        for product, tile_rect, _img in tiles:
            lx, ly, lw, _lh = tile_rect
            label = _label_for(product, font_id, FONT_LABEL * s, lw - 2 * s)
            draw_centered_text(font_id, (lx, ly, lw, _lh - _img[3]),
                               FONT_LABEL * s,
                               Theme.TEXT_PRIMARY
                               if product['key'] == hover
                               else Theme.TEXT_NORMAL, label)
    finally:
        end_clip(prev)

    # Footer: the hovered product's full name, which the tile label
    # usually had to truncate -- or what the hovered header button does.
    footer = None
    if hover is not None:
        name = _p.get('title') or hover
        footer = ('Draw %s through points' % name
                  if hover_badge == hover else name)
    elif hover_action is not None:
        footer = (hover_action[2] if _can_run(hover_action[1])
                  else hover_action[3])
    elif any(p.get('preconfigured') for p, _r, _i in tiles):
        # Says what the mark means while there is one to be seen.
        footer = PRESET_KEY
    if footer is not None:
        px, py, pw, _ph = panel_rect
        # Under the grid, not over its last row: the list stops FOOTER_H
        # above the panel's bottom.
        frect = (px + PAD_X * s, py, pw - PAD_X * s * 2, FOOTER_H * s)
        shader.bind()
        draw_centered_text(font_id, frect, FONT_LABEL * s, Theme.TEXT_DIM,
                           fit_text(font_id, FONT_LABEL * s, footer,
                                    frect[2] - 4 * s))

    if _p is not None and _p.get('preconfigured'):
        rect = next(r for p, r, _i in tiles if p['key'] == hover)
        _paint_preset_tip(shader, rect, panel_rect, clip_rect,
                          "Pre-configured: %s" % _p['preconfigured'], s)
    gpu.state.blend_set('NONE')
    _ensure_timer()


class home_builder_OT_library_search(bpy.types.Operator):
    """Filter the viewport library by name"""
    bl_idname = "home_builder.library_search"
    bl_label = "Search Library"

    query: bpy.props.StringProperty(name="Search")  # type: ignore

    def invoke(self, context, event):
        self.query = current_query()
        return context.window_manager.invoke_props_dialog(self, width=280)

    def draw(self, context):
        self.layout.prop(self, 'query', text='')

    def execute(self, context):
        context.window_manager.hb_library_search = self.query
        _list.offset = 0.0
        tag_redraw()
        return {'FINISHED'}


class home_builder_OT_library_set_category(bpy.types.Operator):
    """Show only this part of the library"""
    bl_idname = "home_builder.library_set_category"
    bl_label = "Set Library Category"
    bl_options = {'INTERNAL'}

    category: bpy.props.StringProperty(default='ALL')  # type: ignore

    def execute(self, context):
        context.window_manager.hb_library_category = self.category
        _list.offset = 0.0
        tag_redraw()
        return {'FINISHED'}


class HB_MT_library_category(bpy.types.Menu):
    """Category picker for the viewport library."""
    bl_idname = "HB_MT_library_category"
    bl_label = "Library Category"

    def draw(self, context):
        layout = self.layout
        current = current_category()
        cat = active_catalog(context)
        for ident, label, _desc in category_items(cat):
            row = layout.row()
            op = row.operator('home_builder.library_set_category',
                              text=label,
                              icon='CHECKMARK' if ident == current else 'BLANK1')
            op.category = ident

class home_builder_OT_cabinet_sizes(bpy.types.Operator):
    """Default sizes used for newly placed cabinets"""
    bl_idname = "home_builder.cabinet_sizes"
    bl_label = "Cabinet Sizes"

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        layout = self.layout
        # Whichever library is active draws its own sizes form here --
        # the catalog names it, so this operator has no library in it.
        form = _sizes_form(context)
        if form is None:
            layout.label(text="Unavailable in this scene.", icon='ERROR')
            return
        # The sidebar's own sizes form, verbatim.
        form(layout, context)

    def execute(self, context):
        return {'FINISHED'}


classes = (
    home_builder_OT_cabinet_sizes,
    home_builder_OT_library_search,
    home_builder_OT_library_set_category,
    HB_MT_library_category,
)


# ---- Lifecycle -------------------------------------------------------------

def tag_redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def register():
    global _shutdown
    _shutdown = False
    for cls in classes:
        bpy.utils.register_class(cls)
    # Filter state on the WindowManager, not the Scene: it is a way of
    # looking at the library, not part of the job.
    bpy.types.WindowManager.hb_library_search = bpy.props.StringProperty(
        name='Search', default='')
    bpy.types.WindowManager.hb_library_category = bpy.props.StringProperty(
        name='Category', default='ALL')
    from . import scene_navigator
    scene_navigator.register_provider(scene_navigator.TAB_LIBRARY,
                                      sys.modules[__name__])
    from ..product_libraries.face_frame import library_catalog as ff_catalog
    from ..product_libraries.frameless import library_catalog as fl_catalog
    from ..product_libraries.closets import library_catalog as cl_catalog
    register_catalog('FACE FRAME', ff_catalog)
    register_catalog('FRAMELESS', fl_catalog)
    register_catalog('CLOSET', cl_catalog)


def unregister():
    global _shutdown, _timer_running
    _shutdown = True
    _timer_running = False
    _drop_textures()
    for tab in ('FACE FRAME', 'FRAMELESS', 'CLOSET'):
        unregister_catalog(tab)
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    for prop in ('hb_library_search', 'hb_library_category'):
        if hasattr(bpy.types.WindowManager, prop):
            delattr(bpy.types.WindowManager, prop)
