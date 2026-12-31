"""Face frame style management ops: add/remove for cabinet styles and door
styles. Assign / Update ops land in a follow-up alongside the per-part
material wiring.
"""
import re

import bpy
from bpy.types import Operator

from ..props_hb_face_frame import (get_style_props,
                                   _reapply_materials_for_door_style)
from .. import props_hb_face_frame
from .. import style_options


def _refresh_style_colors(context):
    """Repaint the viewport when style colours are showing.

    A cabinet's colour comes from its style's place in the pool, so
    adding, removing, reordering or reassigning a style changes what the
    scene should look like. No-op while the option is off.
    """
    try:
        if get_style_props(context).show_style_colors:
            props_hb_face_frame.apply_style_colors(context)
    except Exception:
        pass


def _next_unique_name(base, existing):
    """Return base, or base.001 / base.002 / ... if base is taken. A
    copy of a copy counts on from the original ('Slab.002', not
    'Slab.001.001')."""
    if base not in existing:
        return base
    base = re.sub(r"(\.\d{3})+$", "", base) or base
    if base not in existing:
        return base
    i = 1
    while f"{base}.{i:03d}" in existing:
        i += 1
    return f"{base}.{i:03d}"


def _copy_door_style(src, dst):
    """Copy a door / drawer-front style's settings from src to dst (everything
    except the name). The catalog cascade (series -> shape -> panel) is copied
    FIRST so its update callbacks settle, then the remaining fields are copied
    so any unlocked / overridden widths land last and aren't clobbered by the
    cascade's re-derive."""
    cascade = ('front_series', 'front_shape', 'front_panel')
    for pid in cascade:
        try:
            setattr(dst, pid, getattr(src, pid))
        except Exception:
            pass
    # rename_anchor is the style's OWN previous name (see the cabinet-style
    # copy above): copying it would make the copy's first rename re-tag
    # every front of the SOURCE style.
    for prop in src.bl_rna.properties:
        pid = prop.identifier
        if (pid in ('rna_type', 'name', 'rename_anchor') or pid in cascade
                or prop.is_readonly):
            continue
        try:
            setattr(dst, pid, getattr(src, pid))
        except Exception:
            pass
    dst.rename_anchor = dst.name


def _copy_collection(src_coll, dst_coll):
    """Replace dst_coll's entries with copies of src_coll's, lists inside
    them included."""
    dst_coll.clear()
    for src_item in src_coll:
        dst_item = dst_coll.add()
        for prop in src_item.bl_rna.properties:
            pid = prop.identifier
            if prop.type == 'COLLECTION':
                _copy_collection(getattr(src_item, pid),
                                 getattr(dst_item, pid))
                continue
            if pid == 'rna_type' or prop.is_readonly:
                continue
            try:
                setattr(dst_item, pid, getattr(src_item, pid))
            except Exception:
                pass


def _copy_cabinet_style(src, dst):
    """Copy a cabinet style's settings from src to dst (everything except the
    name). The finish / overlay cascade is copied FIRST so its update
    callbacks settle (they rewrite the ff_* widths from the overlay table),
    then the remaining fields are copied so any customized widths / unlocks
    land last and aren't clobbered. Collection props (e.g. millwork_items)
    are cleared and re-added entry by entry."""
    cascade = ('finish_color', 'finish_overlay', 'door_overlay_type')
    # Wood and color go through set_finish_pick so a pick the dropdown
    # no longer offers is still carried over.
    finish_picks = ('finish_wood', 'finish_color')
    for pid in cascade:
        try:
            if pid in finish_picks:
                props_hb_face_frame.set_finish_pick(
                    dst, pid, getattr(src, pid))
            else:
                setattr(dst, pid, getattr(src, pid))
        except Exception:
            pass
    # The per-style finish materials are lazily created and owned by each
    # style (get_finish_material names them "<style> Finish"). Copying the
    # pointer would make the new style share the source's material datablock,
    # so resolving the new style's finish recolors that shared material and
    # changes every cabinet using it. Leave these empty so the new style
    # builds its own; custom_material / custom_interior_material are the
    # user's explicit picks and stay shared.
    own_materials = ('material', 'material_rotated',
                     'interior_material', 'interior_material_rotated')
    # rename_anchor is the style's OWN previous name, used to re-tag
    # assigned cabinets when it is renamed. Copying it would point the
    # new style back at the source's name, so the first rename of the
    # copy would silently re-stamp every cabinet assigned to the SOURCE
    # style -- invisible until the next rebuild repainted them.
    for prop in src.bl_rna.properties:
        pid = prop.identifier
        if (pid in ('rna_type', 'name', 'rename_anchor') or pid in cascade
                or pid in own_materials):
            continue
        # Collections read as read-only in RNA, so test them first or
        # they are never copied (notes, effects, section lists).
        if prop.type == 'COLLECTION':
            _copy_collection(getattr(src, pid), getattr(dst, pid))
            continue
        if prop.is_readonly:
            continue
        try:
            if pid in finish_picks:
                props_hb_face_frame.set_finish_pick(
                    dst, pid, getattr(src, pid))
            else:
                setattr(dst, pid, getattr(src, pid))
        except Exception:
            pass
    # Writing the wood re-picks the first color (and that the first
    # varnish and glaze), so the source's own picks go back last. Both
    # styles are on the same wood by now, so their numbers line up.
    try:
        src_store = src.bl_system_properties_get()
        dst_store = dst.bl_system_properties_get(do_create=True)
        for pid in ('finish_color', 'finish_varnish', 'finish_glaze'):
            if getattr(dst, pid) != getattr(src, pid):
                dst_store[pid] = (src_store.get(pid, 0)
                                  if src_store is not None else 0)
    except Exception:
        pass


def _give_section_own_fronts(ff, cs_index):
    """Point a newly copied cabinet style at copies of the door and
    drawer front styles its section lists, so editing a door in one
    style section never changes the other's (a new section used to
    show the first one's doors, and editing them edited both). The
    copies keep the original name with a .NNN, which the style page
    drops."""
    from .. import props_hb_face_frame as props
    cs = ff.cabinet_styles[cs_index]
    for kind, (pool_attr, _idx, default_attr, extra_attr,
               _ovr) in _FRONT_POOLS.items():
        pool = getattr(ff, pool_attr)
        renamed = {}
        for name in props.section_listed_order(cs, kind):
            src_i = next((i for i, ds in enumerate(pool)
                          if ds.name == name), -1)
            if src_i < 0 or name in renamed:
                continue
            existing = [ds.name for ds in pool]
            dst = pool.add()
            dst.name = _next_unique_name(name, existing)
            # add() can move the pool's items; look the source up again.
            _copy_door_style(pool[src_i], dst)
            renamed[name] = dst.name
        cs = ff.cabinet_styles[cs_index]
        if not renamed:
            continue
        with props.suspend_propagate():
            default = getattr(cs, default_attr, '')
            if default in renamed:
                setattr(cs, default_attr, renamed[default])
            for row in getattr(cs, props._SECTION_LISTS[kind][0]):
                row.name = renamed.get(row.name, row.name)
            for row in getattr(cs, extra_attr):
                if row.style in renamed:
                    row.style = renamed[row.style]


class hb_face_frame_OT_add_cabinet_style(Operator):
    """Add a new face frame cabinet style"""
    bl_idname = "hb_face_frame.add_cabinet_style"
    bl_label = "Add Cabinet Style"
    bl_description = "Add a new face frame cabinet style"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ff = get_style_props(context)
        existing = [s.name for s in ff.cabinet_styles]
        # New style duplicates the currently-selected one so adding is
        # "copy + tweak" (matches the door / drawer-front style Add), which
        # is what users want for a second style in the same job.
        idx = ff.active_cabinet_style_index
        src = ff.cabinet_styles[idx] if 0 <= idx < len(ff.cabinet_styles) else None
        base = src.name if src is not None else "Style"
        new_style = ff.cabinet_styles.add()
        new_style.name = _next_unique_name(base, existing)
        if src is not None:
            # Adding can move the collection's storage, so the source
            # is looked up again rather than read through the old handle.
            src = ff.cabinet_styles[idx]
            _copy_cabinet_style(src, new_style)
        # Anchor the copy to its OWN name so its first rename only
        # re-tags cabinets assigned to IT, never the style it came from.
        new_style.rename_anchor = new_style.name
        if src is not None:
            _give_section_own_fronts(ff, len(ff.cabinet_styles) - 1)
        ff.active_cabinet_style_index = len(ff.cabinet_styles) - 1
        _refresh_style_colors(context)
        self.report({'INFO'}, f"Added cabinet style: {new_style.name}")
        return {'FINISHED'}


class hb_face_frame_OT_remove_cabinet_style(Operator):
    """Remove the active face frame cabinet style"""
    bl_idname = "hb_face_frame.remove_cabinet_style"
    bl_label = "Remove Cabinet Style"
    bl_description = "Remove the active cabinet style"
    bl_options = {'REGISTER', 'UNDO'}

    # Callers that show a style other than the active one (the settings
    # dialog opens on the row whose gear was clicked) pass the index they
    # are showing; -1 keeps the old behaviour of removing the active one.
    index: bpy.props.IntProperty(default=-1)  # type: ignore

    @classmethod
    def poll(cls, context):
        # Always keep at least one style around so placement / assign
        # paths have something to apply.
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 1

    def execute(self, context):
        ff = get_style_props(context)
        if len(ff.cabinet_styles) <= 1:
            self.report({'WARNING'}, "At least one cabinet style must remain")
            return {'CANCELLED'}
        idx = self.index if self.index >= 0 else ff.active_cabinet_style_index
        if idx < 0 or idx >= len(ff.cabinet_styles):
            return {'CANCELLED'}
        name = ff.cabinet_styles[idx].name
        ff.cabinet_styles.remove(idx)
        # Removing a row above the active one slides the rest up, so the
        # stored index would land on the wrong style.
        if idx < ff.active_cabinet_style_index:
            ff.active_cabinet_style_index -= 1
        if ff.active_cabinet_style_index >= len(ff.cabinet_styles):
            ff.active_cabinet_style_index = max(0, len(ff.cabinet_styles) - 1)
        # Cabinets still tagged with the removed style move to the first
        # remaining style, the same one a recalc falls back to, so the
        # tag, the 2D colours and the rebuilt fronts all agree.
        new_name = ff.cabinet_styles[0].name
        moved = 0
        for obj in bpy.data.objects:
            if obj.get('STYLE_NAME') == name:
                obj['STYLE_NAME'] = new_name
                moved += 1
        _refresh_style_colors(context)
        if moved:
            self.report({'INFO'}, f"Removed cabinet style: {name}. "
                        f"{moved} item(s) using it now use {new_name}")
        else:
            self.report({'INFO'}, f"Removed cabinet style: {name}")
        return {'FINISHED'}


class hb_face_frame_OT_move_cabinet_style(Operator):
    """Move the active cabinet style up or down in the list"""
    bl_idname = "hb_face_frame.move_cabinet_style"
    bl_label = "Move Cabinet Style"
    bl_description = ("Reorder the active cabinet style. 2D shop-drawing fill "
                      "colours follow list order -- the first style is white, "
                      "the rest take palette colours -- so moving a style "
                      "changes which one stays white")
    bl_options = {'REGISTER', 'UNDO'}

    direction: bpy.props.EnumProperty(
        name="Direction",
        items=[('UP', "Up", "Move the style up"),
               ('DOWN', "Down", "Move the style down")],
        default='UP',
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 1

    def execute(self, context):
        ff = get_style_props(context)
        count = len(ff.cabinet_styles)
        idx = ff.active_cabinet_style_index
        if idx < 0 or idx >= count:
            return {'CANCELLED'}
        new_idx = idx - 1 if self.direction == 'UP' else idx + 1
        if new_idx < 0 or new_idx >= count:
            return {'CANCELLED'}
        # Styles are referenced by name (STYLE_NAME on cabinets), so reordering
        # the pool is safe -- only the order-driven 2D colour assignment
        # (the host add-on's style colors, applied at page generation) changes.
        ff.cabinet_styles.move(idx, new_idx)
        ff.active_cabinet_style_index = new_idx
        _refresh_style_colors(context)
        return {'FINISHED'}


class hb_face_frame_OT_add_door_style(Operator):
    """Add a new face frame door style"""
    bl_idname = "hb_face_frame.add_door_style"
    bl_label = "Add Door Style"
    bl_description = "Add a new face frame door / drawer-front style"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ff = get_style_props(context)
        existing = [s.name for s in ff.door_styles]
        # New style duplicates the currently-selected one (its settings),
        # so adding is "copy + tweak"; the name gets a unique .NNN suffix.
        idx = ff.active_door_style_index
        src = ff.door_styles[idx] if 0 <= idx < len(ff.door_styles) else None
        base = src.name if src is not None else "Door Style"
        new_style = ff.door_styles.add()
        new_style.name = _next_unique_name(base, existing)
        if src is not None:
            _copy_door_style(src, new_style)
            # A code tells styles apart on the drawings: not copied.
            new_style.front_code = ""
        else:
            # No style to copy: match the door-style seed default --
            # rail callouts are a drawer-rail concern.
            new_style.show_rail_annotation = False
        ff.active_door_style_index = len(ff.door_styles) - 1
        _join_active_section(context, 'DOOR', new_style.name)
        self.report({'INFO'}, f"Added door style: {new_style.name}")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Front styles in use
# ---------------------------------------------------------------------------
# A cabinet style names its door and drawer front styles; a front can
# carry one of its own (painted on, kept on its opening or its appliance
# panel section). Removing a style that is still named anywhere asks for
# the one to use instead, so nothing is left pointing at a name that is
# gone.

_FRONT_POOLS = {
    'DOOR': ('door_styles', 'active_door_style_index', 'door_style',
             'extra_door_styles', 'hb_front_door_style'),
    'DRAWER': ('drawer_front_styles', 'active_drawer_front_style_index',
               'drawer_front_style', 'extra_drawer_front_styles',
               'hb_front_drawer_style'),
}


def _front_roles(kind):
    ds = props_hb_face_frame.Face_Frame_Door_Style
    return (ds._DOOR_FRONT_ROLES if kind == 'DOOR'
            else ds._DRAWER_FRONT_ROLES)


def front_style_usage(ff, kind, name, count_fronts=True):
    """(cabinet style names, count of fronts) using front style `name`.
    The front count walks every object in the file; pass
    count_fronts=False (count comes back 0) where only the cabinet styles
    are wanted, such as a tile redrawn on every mouse move."""
    _pool, _idx, prop, extras, _ovr = _FRONT_POOLS[kind]
    styles = [cs.name for cs in ff.cabinet_styles
              if getattr(cs, prop, None) == name
              or any(e.style == name for e in getattr(cs, extras, ()))]
    if not count_fronts:
        return styles, 0
    roles = _front_roles(kind)
    # users_scene scans every scene, so it goes last.
    fronts = sum(1 for obj in bpy.data.objects
                 if obj.get('DOOR_STYLE_NAME') == name
                 and obj.get('hb_part_role') in roles
                 and obj.users_scene)
    if kind == 'DOOR':
        # Inset panels assigned a door style of their own.
        for obj in bpy.data.objects:
            own = props_hb_face_frame.inset_panel_own_style(obj)
            if own is not None and own.name == name and obj.users_scene:
                fronts += 1
    return styles, fronts


def _replace_front_style(ff, kind, old, new):
    """Point everything that names front style `old` at `new`."""
    _pool, _idx, prop, extras, ovr = _FRONT_POOLS[kind]
    for cs in ff.cabinet_styles:
        for e in getattr(cs, extras, ()):
            if e.style == old:
                e.style = new
        if getattr(cs, prop, None) == old:
            setattr(cs, prop, new)      # restyles its cabinets
    props_hb_face_frame.rename_in_sections(ff, kind, old, new)
    new_style = next((ds for ds in getattr(ff, _pool) if ds.name == new),
                     None)
    roles = _front_roles(kind)
    if kind == 'DOOR' and new_style is not None:
        for obj in list(bpy.data.objects):
            own = props_hb_face_frame.inset_panel_own_style(obj)
            if own is not None and own.name == old and obj.users_scene:
                new_style.assign_style_to_front(obj, record_override=True)
    for obj in list(bpy.data.objects):
        if obj.get(ovr) == old:
            obj[ovr] = new              # an opening's own pick
        props = getattr(obj, 'appliance_panels', None)
        for sec in (getattr(props, 'sections', ()) or ()):
            if sec.get(ovr) == old:
                sec[ovr] = new          # an appliance panel's own pick
        if (new_style is not None and obj.users_scene
                and obj.get('DOOR_STYLE_NAME') == old
                and obj.get('hb_part_role') in roles):
            new_style.assign_style_to_front(obj)


def _fallback_front_style(pool, idx):
    """The style that takes over from the one at `idx`: the one before
    it in the list, or after it when it is the first."""
    if len(pool) < 2:
        return None
    return pool[idx - 1] if idx > 0 else pool[idx + 1]


def _slab_series(kind):
    """First catalog series that builds a plain slab front."""
    series = (style_options.DOOR_SERIES if kind == 'DOOR'
              else style_options.DRAWER_SERIES)
    return next((s for s in series if style_options.series_is_slab(s)),
                None)


class _RemoveFrontStyle:
    """Remove the active front style. Whatever still uses it switches to
    the style before it in the list. The last drawer front style can go
    too: a slab drawer front takes its place, so a job with no drawers
    isn't stuck with a drawer style it never picked."""
    bl_options = {'REGISTER', 'UNDO'}
    KIND = 'DOOR'

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        count = len(getattr(ff, _FRONT_POOLS[cls.KIND][0]))
        return count > 1 or (count == 1 and cls.KIND == 'DRAWER')

    def _doomed(self, context):
        ff = get_style_props(context)
        pool = getattr(ff, _FRONT_POOLS[self.KIND][0])
        idx = getattr(ff, _FRONT_POOLS[self.KIND][1])
        return ff, pool, idx, (pool[idx] if 0 <= idx < len(pool) else None)

    def invoke(self, context, event):
        ff, pool, idx, doomed = self._doomed(context)
        if doomed is None:
            return {'CANCELLED'}
        styles, fronts = front_style_usage(ff, self.KIND, doomed.name)
        fallback = _fallback_front_style(pool, idx)
        in_use = []
        if styles:
            in_use.append("%d cabinet style%s"
                          % (len(styles), "" if len(styles) == 1 else "s"))
        if fronts:
            in_use.append("%d front%s" % (fronts, "" if fronts == 1 else "s"))
        message = ""
        if fallback is None:
            message = "A slab drawer front takes its place."
        elif in_use:
            message = "Used by %s, which will use %s instead." % (
                " and ".join(in_use), fallback.name)
        return context.window_manager.invoke_confirm(
            self, event, title="Delete %s?" % doomed.name,
            message=message, confirm_text="Delete")

    def execute(self, context):
        ff, pool, idx, doomed = self._doomed(context)
        if doomed is None:
            return {'CANCELLED'}
        name = doomed.name
        fallback = _fallback_front_style(pool, idx)
        if fallback is None:
            series = _slab_series(self.KIND) if self.KIND == 'DRAWER' else None
            if series is None:
                self.report({'WARNING'}, "At least one style must remain")
                return {'CANCELLED'}
            new = new_front_style(context, self.KIND, series).name
        else:
            new = fallback.name
        styles, fronts = front_style_usage(ff, self.KIND, name)
        if styles or fronts:
            _replace_front_style(ff, self.KIND, name, new)
        # Adding or replacing may have shifted what idx points at.
        idx = next((i for i, ds in enumerate(pool) if ds.name == name), -1)
        if idx < 0:
            return {'CANCELLED'}
        # Cabinet styles hold their front style picks as list positions,
        # so removing one shifts every pick after it. Keep them by name.
        _p, _i, prop, extras, _o = _FRONT_POOLS[self.KIND]
        picks = []
        for cs in ff.cabinet_styles:
            picks.append((cs, prop, getattr(cs, prop, '')))
            picks.extend((e, 'style', e.style)
                         for e in getattr(cs, extras, ()))
        pool.remove(idx)
        props_hb_face_frame.rename_in_sections(ff, self.KIND, name, None)
        for owner, attr, pick in picks:
            if pick and getattr(owner, attr, '') != pick:
                try:
                    setattr(owner, attr, pick)
                except TypeError:
                    pass
        index_prop = _FRONT_POOLS[self.KIND][1]
        new_idx = next((i for i, ds in enumerate(pool) if ds.name == new), 0)
        setattr(ff, index_prop, new_idx)
        self.report({'INFO'}, "Removed %s" % name)
        return {'FINISHED'}


class hb_face_frame_OT_remove_door_style(_RemoveFrontStyle, Operator):
    """Remove the active door style. One still in use asks which style
    takes its place"""
    bl_idname = "hb_face_frame.remove_door_style"
    bl_label = "Remove Door Style"
    bl_description = "Remove the active door style"
    KIND = 'DOOR'


class hb_face_frame_OT_remove_drawer_front_style(_RemoveFrontStyle, Operator):
    """Remove the active drawer front style. One still in use asks which
    style takes its place"""
    bl_idname = "hb_face_frame.remove_drawer_front_style"
    bl_label = "Remove Drawer Front Style"
    bl_description = "Remove the active drawer front style"
    KIND = 'DRAWER'


# ---------------------------------------------------------------------------
# New from the catalog, and the matching drawer front
# ---------------------------------------------------------------------------

def _front_pick_name(kind, series, shape, panel):
    """What a style made from this pick is called: the catalog's name for
    it, as the pick's own renames use. A shape or panel left out names
    the style by what was given."""
    if not (series and shape and panel):
        return " ".join(x for x in (series, shape, panel) if x)
    from ..props_hb_face_frame import _auto_front_style_name
    return _auto_front_style_name(series, shape, panel, kind == 'DRAWER')


def new_front_style(context, kind, series, shape=None, panel=None):
    """Add a front style built from a catalog pick and make it the
    pick. Other settings (profiles, material) come from the style that
    was picked, as NEW does. Returns the new style."""
    ff = get_style_props(context)
    pool_name, index_prop = _FRONT_POOLS[kind][0], _FRONT_POOLS[kind][1]
    pool = getattr(ff, pool_name)
    src_idx = getattr(ff, index_prop)
    src = pool[src_idx] if 0 <= src_idx < len(pool) else None
    existing = [ds.name for ds in pool]
    style = pool.add()
    style.name = _next_unique_name(
        _front_pick_name(kind, series, shape, panel) or "Style", existing)
    if src is not None:
        _copy_door_style(src, style)
    # The cascade settles each level before the next is set.
    for prop, value in (('front_series', series), ('front_shape', shape),
                        ('front_panel', panel)):
        if value:
            try:
                setattr(style, prop, value)
            except Exception:
                pass
    setattr(ff, index_prop, len(pool) - 1)
    _join_active_section(context, kind, style.name)
    return style


def _join_active_section(context, kind, name):
    """A style made from a section's Doors / Drawers tab belongs to that
    section."""
    props_hb_face_frame.add_to_section(
        _active_cabinet_style(context, -1), kind, name)


class hb_face_frame_OT_new_front_style(Operator):
    """Make a front style from a catalog series, shape and panel"""
    bl_idname = "hb_face_frame.new_front_style"
    bl_label = "New Front Style"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")])  # type: ignore
    series: bpy.props.StringProperty()  # type: ignore
    shape: bpy.props.StringProperty()  # type: ignore
    panel: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        if not self.series:
            return {'CANCELLED'}
        style = new_front_style(context, self.kind, self.series,
                                self.shape or None, self.panel or None)
        self.report({'INFO'}, "Added %s" % style.name)
        return {'FINISHED'}


class hb_face_frame_OT_matching_drawer_front(Operator):
    """Make the drawer front style that goes with the picked door style:
    the same series, shape and panel from the drawer catalog, following
    the door's rail width where the front is tall enough"""
    bl_idname = "hb_face_frame.matching_drawer_front"
    bl_label = "Make Matching Drawer Front"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return 0 <= ff.active_door_style_index < len(ff.door_styles)

    def execute(self, context):
        ff = get_style_props(context)
        door = ff.door_styles[ff.active_door_style_index]
        from .. import style_options
        series = door.front_series
        if series not in style_options.DRAWER_SERIES:
            self.report({'WARNING'}, "%s has no drawer fronts in the catalog"
                        % series)
            return {'CANCELLED'}
        shapes = style_options.door_shapes(series, drawer=True)
        shape = door.front_shape if door.front_shape in shapes else (
            shapes[0] if shapes else None)
        panels = (style_options.door_panels(series, shape, drawer=True)
                  if shape else [])
        panel = door.front_panel if door.front_panel in panels else (
            panels[0] if panels else None)
        style = new_front_style(context, 'DRAWER', series, shape, panel)
        try:
            style.match_door_rail_width = True
        except Exception:
            pass
        self.report({'INFO'}, "Added drawer front %s" % style.name)
        return {'FINISHED'}


# The New from Catalog steps, kept here for the manager page to draw:
# {'kind': 'DOOR' | 'DRAWER', 'series': str | None, 'shape': str | None}
# while a pick is under way, else None.
front_wizard = None


class hb_face_frame_OT_front_style_wizard(Operator):
    """One step of making a front style from the catalog"""
    bl_idname = "hb_face_frame.front_style_wizard"
    bl_label = "New from Catalog"
    bl_options = {'INTERNAL'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")])  # type: ignore
    step: bpy.props.EnumProperty(items=[
        ('START', "Start", ""), ('SERIES', "Series", ""),
        ('SHAPE', "Shape", ""), ('PANEL', "Panel", ""),
        ('BACK', "Back", ""), ('CANCEL', "Cancel", "")])  # type: ignore
    value: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        global front_wizard
        from .. import style_options
        drawer = self.kind == 'DRAWER'
        w = front_wizard
        if self.step == 'START':
            front_wizard = {'kind': self.kind, 'series': None, 'shape': None}
        elif self.step == 'CANCEL' or w is None:
            front_wizard = None
        elif self.step == 'BACK':
            if w['shape'] is not None:
                w['shape'] = None
            elif w['series'] is not None:
                w['series'] = None
            else:
                front_wizard = None
        elif self.step == 'SERIES':
            w['series'] = self.value
            shapes = style_options.door_shapes(self.value, drawer=drawer)
            if len(shapes) <= 1:
                # One shape: nothing to choose.
                w['shape'] = shapes[0] if shapes else ""
        elif self.step == 'SHAPE':
            w['shape'] = self.value
        elif self.step == 'PANEL':
            new_front_style(context, self.kind, w['series'],
                            w['shape'] or None, self.value or None)
            front_wizard = None
        # One panel left to pick: take it.
        w = front_wizard
        if w is not None and w['series'] and w['shape'] is not None:
            panels = style_options.door_panels(w['series'], w['shape'],
                                               drawer=drawer)
            if len(panels) <= 1:
                new_front_style(context, self.kind, w['series'],
                                w['shape'] or None,
                                panels[0] if panels else None)
                front_wizard = None
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
        return {'FINISHED'}


class hb_face_frame_OT_add_drawer_front_style(Operator):
    """Add a new face frame drawer front style"""
    bl_idname = "hb_face_frame.add_drawer_front_style"
    bl_label = "Add Drawer Front Style"
    bl_description = "Add a new face frame drawer front style"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ff = get_style_props(context)
        existing = [s.name for s in ff.drawer_front_styles]
        # New style duplicates the currently-selected drawer front style.
        idx = ff.active_drawer_front_style_index
        src = ff.drawer_front_styles[idx] if 0 <= idx < len(ff.drawer_front_styles) else None
        base = src.name if src is not None else "Drawer Front Style"
        new_style = ff.drawer_front_styles.add()
        new_style.name = _next_unique_name(base, existing)
        if src is not None:
            _copy_door_style(src, new_style)
            # A code tells styles apart on the drawings: not copied.
            new_style.front_code = ""
        ff.active_drawer_front_style_index = len(ff.drawer_front_styles) - 1
        _join_active_section(context, 'DRAWER', new_style.name)
        self.report({'INFO'}, f"Added drawer front style: {new_style.name}")
        return {'FINISHED'}


def _bare_part_for(obj):
    """A cabinet bare part (Wood Top / Misc Part) with NO cabinet cage
    above it, or None. These live outside any cabinet's material walk,
    so style assignment has to finish them directly."""
    if obj is None or not obj.get('CABINET_PART'):
        return None
    from .. import types_face_frame
    if types_face_frame.find_cabinet_root(obj) is not None:
        return None
    return obj


def _apply_style_finish_to_bare_part(style, part_obj):
    """Push a style's exterior finish onto a bare part. Live cutparts
    take it on the GN surface inputs; a static carved mesh (nosed wood
    top) renders its mesh slots instead, so those are painted too --
    both are written so the finish survives the part flipping between
    the two display modes. The style is stamped even when it has no
    finish picked yet, so the part still wears the style's viewport
    colour like a cabinet would. Returns True when the style was
    assigned."""
    part_obj['STYLE_NAME'] = style.name
    fin, fin_rot = style.get_finish_material()
    if fin is None:
        return True
    style._set_part_surfaces(part_obj, fin, fin_rot)
    if part_obj.get('HB_STATIC_TEXTURED') or part_obj.get('IS_MANUAL_PART'):
        hb_face_frame_OT_paint_part_material._paint_manual_part_slots(
            part_obj, fin, fin_rot)
    return True


def _seated_wood_top_for(obj):
    """The wood top `obj` belongs to (the board or one of its edge
    bands) when that top sits on a cabinet, else None."""
    from .. import types_face_frame
    cur = obj
    while cur is not None and not cur.get(types_face_frame.TAG_CABINET_CAGE):
        if cur.get(types_face_frame.WOOD_TOP_TAG):
            if types_face_frame.find_cabinet_root(cur) is not None:
                return cur
            return None
        cur = cur.parent
    return None


def _apply_style_to_seated_wood_top(style, top):
    """Give a seated wood top a style of its own, apart from the cabinet
    under it. The finish is stored as the top's paint override, which
    the cabinet's material pass honours on every rebuild (its edge bands
    follow the board), so the top keeps it when the cabinet recalcs."""
    top['STYLE_NAME'] = style.name
    top['hb_part_material_override'] = 'FINISH'
    top['hb_part_material_style'] = style.name
    if not style.rename_anchor:
        style.rename_anchor = style.name
    fin, fin_rot = style.get_finish_material()
    if fin is None:
        return True
    for part in [top] + [c for c in top.children_recursive
                         if c.get('CABINET_PART')]:
        style._set_part_surfaces(part, fin, fin_rot)
        if part.get('HB_STATIC_TEXTURED') or part.get('IS_MANUAL_PART'):
            hb_face_frame_OT_paint_part_material._paint_manual_part_slots(
                part, fin, fin_rot)
    return True


def _standalone_panel_appliance(obj):
    """The appliance `obj` belongs to when it carries a built panel run
    and stands on its own (not housed in a cabinet, whose style its
    panels follow), else None."""
    from .. import appliance_panels
    app = appliance_panels.panel_appliance_for(obj)
    if (app is None or appliance_panels._is_housed(app)
            or appliance_panels.panel_library(app) != 'FACE_FRAME'):
        return None
    return app


def _assign_style_to_appliance(style, appliance_obj):
    """Stamp a cabinet style on a standalone appliance and restyle its
    panels (fronts, backers, rails) from it."""
    from .. import appliance_panels
    appliance_obj['STYLE_NAME'] = style.name
    if not style.rename_anchor:
        style.rename_anchor = style.name
    appliance_panels.repaint(appliance_obj)


class hb_face_frame_OT_assign_style_to_selected_cabinets(Operator):
    """Apply the active cabinet style to every selected face frame cabinet"""
    bl_idname = "hb_face_frame.assign_style_to_selected_cabinets"
    bl_label = "Assign Style"
    bl_description = "Apply the active cabinet style to every selected face frame cabinet"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 0 and len(context.selected_objects) > 0

    def execute(self, context):
        ff = get_style_props(context)
        idx = ff.active_cabinet_style_index
        if idx < 0 or idx >= len(ff.cabinet_styles):
            self.report({'WARNING'}, "No active cabinet style")
            return {'CANCELLED'}
        style = ff.cabinet_styles[idx]

        # Resolve every selected object up to what the style goes on (a
        # cabinet, product, wood hood, bare part or panelled appliance);
        # dedupe, so five parts of one cabinet assign it once.
        targets = {}
        for obj in context.selected_objects:
            target = props_hb_face_frame.style_target(obj)
            if target is not None:
                targets.setdefault(target[1].name, target[1])

        if not targets:
            self.report({'WARNING'}, "No face frame cabinets or wood hoods in selection")
            return {'CANCELLED'}

        for obj in targets.values():
            props_hb_face_frame.assign_style_to_object(style, obj)
        n = len(targets)
        _refresh_style_colors(context)
        self.report({'INFO'}, f"Applied '{style.name}' to {n} item(s)")
        return {'FINISHED'}


class hb_face_frame_OT_add_style_section(Operator):
    """Add a new style section and put it on what is picked"""
    bl_idname = "hb_face_frame.add_style_section"
    bl_label = "Add Style Section"
    bl_description = ("Add a new style section, copied from the picked "
                      "cabinet's style, and assign it to the picked cabinets")
    bl_options = {'REGISTER', 'UNDO'}

    # The style the copy starts from; empty uses the active one.
    source: bpy.props.StringProperty()  # type: ignore

    def _targets(self, context):
        targets = {}
        objs = list(context.selected_objects)
        if context.active_object is not None and not objs:
            objs = [context.active_object]
        for obj in objs:
            target = props_hb_face_frame.style_target(obj)
            if target is not None:
                targets.setdefault(target[1].name, target[1])
        return list(targets.values())

    def execute(self, context):
        ff = get_style_props(context)
        styles = ff.cabinet_styles
        src_i = _style_named(context, self.source)[0] if self.source else -1
        if src_i >= 0:
            ff.active_cabinet_style_index = src_i
        before = len(styles)
        bpy.ops.hb_face_frame.add_cabinet_style()
        if len(styles) == before:
            self.report({'WARNING'}, "No style section was added")
            return {'CANCELLED'}
        style = styles[len(styles) - 1]
        targets = self._targets(context)
        for obj in targets:
            props_hb_face_frame.assign_style_to_object(style, obj)
        _refresh_style_colors(context)
        self._added = style.name
        self.report({'INFO'}, "Added %s%s" % (
            style.name, " to %d item(s)" % len(targets) if targets else ""))
        return {'FINISHED'}

    def invoke(self, context, event):
        self._added = ""
        result = self.execute(context)
        # Straight into the new style's everyday settings: a copy is
        # only made to be changed.
        if 'FINISHED' in result and self._added:
            try:
                bpy.ops.hb_face_frame.style_quick_settings(
                    'INVOKE_DEFAULT', style_name=self._added)
            except Exception as ex:
                print('Home Builder: style settings failed:', ex)
        return result


def _style_named(context, name):
    for i, cs in enumerate(get_style_props(context).cabinet_styles):
        if cs.name == name:
            return i, cs
    return -1, None


class hb_face_frame_OT_style_quick_settings(Operator):
    """The settings of this style reached for most, without going to Options"""
    bl_idname = "hb_face_frame.style_quick_settings"
    bl_label = "Style Settings"
    bl_options = {'INTERNAL'}

    style_name: bpy.props.StringProperty()  # type: ignore
    # Where the style sits, so the popup keeps it after the name field
    # renames it.
    style_index: bpy.props.IntProperty(default=-1)  # type: ignore

    def _style(self, context):
        i, cs = _style_named(context, self.style_name)
        if cs is None:
            styles = get_style_props(context).cabinet_styles
            if 0 <= self.style_index < len(styles):
                i, cs = self.style_index, styles[self.style_index]
                self.style_name = cs.name
        return i, cs

    def invoke(self, context, event):
        i, cs = _style_named(context, self.style_name)
        if cs is None:
            self.report({'WARNING'}, "No style to edit")
            return {'CANCELLED'}
        self.style_index = i
        return context.window_manager.invoke_popup(self, width=320)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        from .. import style_options
        layout = self.layout
        _i, cs = self._style(context)
        if cs is None:
            layout.label(text="This style was removed", icon='ERROR')
            return
        layout.prop(cs, "name", text="", icon='MATERIAL')
        col = layout.column(align=True)
        cs._draw_toggle_field(col, "finish_wood", "Wood", "ss_wood")
        cs._draw_toggle_field(col, "finish_color", "Color", "ss_color")
        if style_options.is_fan_deck(cs):
            col.prop(cs, "ss_fan_deck_number", text="Fan Deck No.")
        if style_options.is_custom_finish(cs.finish_color):
            col.prop(cs, "custom_finish_color", text="Custom Color")
        cs._draw_toggle_field(col, "finish_varnish", "Varnish", "ss_varnish")
        cs._draw_toggle_field(col, "finish_glaze", "Glaze", "ss_glaze")
        col.separator()
        cs._draw_toggle_field(col, "interior_material_type", "Interior",
                              "ss_interior")
        cs._draw_toggle_field(col, "finish_overlay", "Overlay", "ss_overlay")
        col.separator()
        cs._draw_toggle_field(col, "door_style", "Door", "ss_door")
        cs._draw_toggle_field(col, "drawer_front_style", "Drawer Front",
                              "ss_drawer")
        # A style is shared: say so where an edit to it is made.
        layout.label(text="Changes reach everything using this style",
                     icon='INFO')
        layout.operator("hb_face_frame.style_open_full_settings",
                        text="All Style Settings...",
                        icon='PREFERENCES').style_name = cs.name


class hb_face_frame_OT_style_open_full_settings(Operator):
    """Open this style in the style editor, with every setting it has"""
    bl_idname = "hb_face_frame.style_open_full_settings"
    bl_label = "All Style Settings"
    bl_options = {'INTERNAL'}

    style_name: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        i, cs = _style_named(context, self.style_name)
        if cs is None:
            return {'CANCELLED'}
        # The editor edits the active style, so this style becomes it.
        get_style_props(context).active_cabinet_style_index = i
        bpy.ops.home_builder.style_editor_open(key='CABINET_STYLE')
        return {'FINISHED'}


class hb_face_frame_OT_update_cabinets_from_style(Operator):
    """Re-apply the active cabinet style to every cabinet already tagged with it"""
    bl_idname = "hb_face_frame.update_cabinets_from_style"
    bl_label = "Update Cabinets"
    bl_description = "Re-apply the active cabinet style to every cabinet already tagged with that style name"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 0

    def execute(self, context):
        ff = get_style_props(context)
        idx = ff.active_cabinet_style_index
        if idx < 0 or idx >= len(ff.cabinet_styles):
            self.report({'WARNING'}, "No active cabinet style")
            return {'CANCELLED'}
        style = ff.cabinet_styles[idx]
        target_name = style.name

        from ...common import wood_hoods
        # Walk the scene; match cabinets by cage marker and wood hoods by
        # APPLIANCE_TYPE, products by theirs, all gated on STYLE_NAME.
        from .. import types_face_frame
        cab_roots = []
        hood_roots = []
        products = []
        for obj in context.scene.objects:
            if obj.get('STYLE_NAME') != target_name:
                continue
            if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
                cab_roots.append(obj)
            elif obj.get('APPLIANCE_TYPE') == 'HOOD':
                hood_roots.append(obj)
            elif obj.get(types_face_frame.TAG_PRODUCT_CAGE):
                products.append(obj)
        if not cab_roots and not hood_roots and not products:
            self.report({'INFO'}, f"No cabinets or hoods tagged with '{target_name}'")
            return {'FINISHED'}

        for root in cab_roots:
            style.assign_style_to_cabinet(root)
        for hood in hood_roots:
            # Built wood hoods rebuild so their static doors pick up the
            # style's door construction (the rebuild re-pushes the
            # finish); unbuilt hoods just take the finish.
            if not wood_hoods.rebuild_built_hood(hood):
                style.assign_style_to_hood(hood)
        for product in products:
            types_face_frame.apply_style_finish_to_product(style, product)
        n = len(cab_roots) + len(hood_roots) + len(products)
        self.report({'INFO'}, f"Updated {n} item(s) tagged '{target_name}'")
        return {'FINISHED'}


class hb_face_frame_OT_paint_assign_cabinet_style(bpy.types.Operator):
    """Modal paint-assign: click cabinets in the viewport to apply the active
    cabinet style. Each click resolves the part under the cursor up to its
    cabinet root and assigns the style to that one cabinet. Mirrors the
    front-style paint tool. Stays active until Esc / right-click."""
    bl_idname = "hb_face_frame.paint_assign_cabinet_style"
    bl_label = "Assign by Painting"
    bl_description = "Click cabinets in the viewport to assign the active cabinet style"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 0

    def _active_style(self, ff):
        idx = ff.active_cabinet_style_index
        return ff.cabinet_styles[idx] if 0 <= idx < len(ff.cabinet_styles) else None

    def _region_under_mouse(self, context, event):
        """The VIEW_3D WINDOW region + rv3d under the cursor, with region-
        relative coords. Window-absolute mouse coords are used so painting
        works regardless of which region the modal was started in (the
        operator is launched from the N-panel)."""
        x, y = event.mouse_x, event.mouse_y
        for area in context.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for region in area.regions:
                if (region.type == 'WINDOW'
                        and region.x <= x < region.x + region.width
                        and region.y <= y < region.y + region.height):
                    rv3d = area.spaces.active.region_3d
                    return region, rv3d, (x - region.x, y - region.y)
        return None, None, None

    def _cabinet_under_cursor(self, context, event):
        from bpy_extras import view3d_utils
        region, rv3d, coord = self._region_under_mouse(context, event)
        if region is None:
            return None
        origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
        depsgraph = context.evaluated_depsgraph_get()
        hit, loc, nrm, fidx, obj, mat = context.scene.ray_cast(depsgraph, origin, direction)
        if not hit or obj is None:
            return None
        # A standalone appliance's panels resolve to the appliance, so the
        # whole run takes the style rather than the one part clicked.
        app = _standalone_panel_appliance(obj)
        if app is not None:
            return app
        # A wood top seated on a cabinet takes the style on its own (an
        # island top in another species), not the cabinet under it.
        top = _seated_wood_top_for(obj)
        if top is not None:
            return top
        # Anything else goes where Assign Style would put it: a cabinet, a
        # product (a Half Wall, a Support Frame), a hood or a bare part.
        target = props_hb_face_frame.style_target(obj)
        return target[1] if target is not None else None

    def _paint(self, context, event):
        ff = get_style_props(context)
        style = self._active_style(ff)
        if style is None:
            return
        root = self._cabinet_under_cursor(context, event)
        if root is None:
            return
        from .. import types_face_frame
        if root.get('IS_FACE_FRAME_CABINET_CAGE'):
            style.assign_style_to_cabinet(root)
            _refresh_style_colors(context)
        elif _seated_wood_top_for(root) is root:
            _apply_style_to_seated_wood_top(style, root)
            _refresh_style_colors(context)
        elif _standalone_panel_appliance(root) is root:
            _assign_style_to_appliance(style, root)
            _refresh_style_colors(context)
        elif root.get('APPLIANCE_TYPE') == 'HOOD':
            # Stamp the style, then rebuild a built wood hood so its
            # static doors pick up the new style's door construction.
            style.assign_style_to_hood(root)
            from ...common import wood_hoods
            wood_hoods.rebuild_built_hood(root)
        elif root.get(types_face_frame.TAG_PRODUCT_CAGE):
            types_face_frame.apply_style_finish_to_product(style, root)
            _refresh_style_colors(context)
        elif root.get('CABINET_PART'):
            # Bare part (Wood Top / Misc Part) with no cabinet above it.
            if not _apply_style_finish_to_bare_part(style, root):
                return
            _refresh_style_colors(context)
        else:
            return
        if root.name not in self._painted:
            self._painted.add(root.name)
            self._count += 1
        context.workspace.status_text_set(
            f"Applied '{style.name}' to {self._count} item(s)  |  Esc / RMB to finish")

    def _set_hover(self, context, root):
        """Highlight the cabinet under the cursor by selecting its root, so it's
        clear which cabinet a click will assign. Only ONE hovered cabinet is
        highlighted at a time; passing None clears it. Selection is restored
        when the tool finishes."""
        if root is self._hovered:
            return
        prev = self._hovered
        if prev is not None:
            try:
                prev.select_set(False)
            except Exception:
                pass
        if root is not None:
            try:
                root.select_set(True)
                context.view_layer.objects.active = root
            except Exception:
                pass
        self._hovered = root
        if context.area is not None:
            context.area.tag_redraw()

    def _hover(self, context, event):
        self._set_hover(context, self._cabinet_under_cursor(context, event))

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._finish(context)
        if event.type == 'MOUSEMOVE':
            self._hover(context, event)
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._paint(context, event)
            return {'RUNNING_MODAL'}
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def _restore_selection(self, context):
        """Restore the selection captured at invoke (the paint hover mutated it)."""
        for ob in list(context.selected_objects):
            try:
                ob.select_set(False)
            except Exception:
                pass
        for name in self._orig_sel:
            ob = bpy.data.objects.get(name)
            if ob is not None:
                try:
                    ob.select_set(True)
                except Exception:
                    pass
        context.view_layer.objects.active = (
            bpy.data.objects.get(self._orig_active) if self._orig_active else None)

    def _finish(self, context):
        self._set_hover(context, None)
        self._restore_selection(context)
        context.window.cursor_modal_restore()
        context.workspace.status_text_set(None)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, f"Assigned cabinet style to {self._count} cabinet(s)")
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Run from the 3D viewport")
            return {'CANCELLED'}
        if self._active_style(get_style_props(context)) is None:
            self.report({'WARNING'}, "No active cabinet style to assign")
            return {'CANCELLED'}
        self._count = 0
        self._painted = set()
        self._hovered = None
        # Capture selection so the hover highlight can be undone on finish.
        self._orig_sel = [o.name for o in context.selected_objects]
        active = context.view_layer.objects.active
        self._orig_active = active.name if active else None
        context.window.cursor_modal_set('PAINT_BRUSH')
        context.workspace.status_text_set(
            "Paint-assign: hover highlights a cabinet, click to assign  |  Esc / RMB to finish")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


class hb_face_frame_OT_assign_door_style_to_selected_fronts(Operator):
    """Apply the active door style to every selected face frame front"""
    bl_idname = "hb_face_frame.assign_door_style_to_selected_fronts"
    bl_label = "Assign Door Style"
    bl_description = "Apply the active door style to every selected face frame front"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.door_styles) > 0 and len(context.selected_objects) > 0

    def execute(self, context):
        ff = get_style_props(context)
        idx = ff.active_door_style_index
        if idx < 0 or idx >= len(ff.door_styles):
            self.report({'WARNING'}, "No active door style")
            return {'CANCELLED'}
        ds = ff.door_styles[idx]

        applied = 0
        errors = []
        for obj in context.selected_objects:
            result = ds.assign_style_to_front(obj, record_override=True)
            if result is True:
                applied += 1
            elif isinstance(result, str):
                errors.append(f"{obj.name}: {result}")
            # False = not a styleable front, skip silently

        if applied == 0 and not errors:
            self.report({'WARNING'}, "No face frame fronts in selection")
            return {'CANCELLED'}
        # assign_style_to_front only builds the modifier + tags; surfaces
        # (grain rotation, Prep-for-Glass panel) come from the cabinet
        # material walk -- re-run it so an already-configured glass style
        # renders glass on assignment, not on the next unrelated recalc.
        if applied:
            _reapply_materials_for_door_style(ds, context)
        for err in errors:
            self.report({'WARNING'}, err)
        self.report({'INFO'}, f"Applied '{ds.name}' to {applied} front(s)")
        return {'FINISHED'}


class hb_face_frame_OT_update_fronts_from_door_style(Operator):
    """Re-apply the active door style to every front tagged with it"""
    bl_idname = "hb_face_frame.update_fronts_from_door_style"
    bl_label = "Update Fronts"
    bl_description = "Re-apply the active door style to every front already tagged with that style name"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.door_styles) > 0

    def execute(self, context):
        ff = get_style_props(context)
        idx = ff.active_door_style_index
        if idx < 0 or idx >= len(ff.door_styles):
            self.report({'WARNING'}, "No active door style")
            return {'CANCELLED'}
        ds = ff.door_styles[idx]
        target = ds.name

        applied = 0
        errors = []
        for obj in context.scene.objects:
            if obj.get('DOOR_STYLE_NAME') != target:
                continue
            result = ds.assign_style_to_front(obj)
            if result is True:
                applied += 1
            elif isinstance(result, str):
                errors.append(f"{obj.name}: {result}")

        # Surfaces come from the cabinet material walk (see assign op).
        if applied:
            _reapply_materials_for_door_style(ds, context)
        for err in errors:
            self.report({'WARNING'}, err)
        self.report({'INFO'}, f"Updated {applied} front(s) tagged '{target}'")
        return {'FINISHED'}


def _front_kind(front, door_roles, drawer_roles):
    """'DOOR' / 'DRAWER' / None for a front object. Role-based, except that
    a false face frame end's fixed fronts stand in for door panels and so
    count as door fronts (types_face_frame.front_reads_door_pool)."""
    from .. import types_face_frame
    role = front.get('hb_part_role')
    if role in door_roles:
        return 'DOOR'
    if role in drawer_roles:
        return ('DOOR' if types_face_frame.front_reads_door_pool(front)
                else 'DRAWER')
    return None


class _paint_front_brush:
    """Shared machinery for the viewport paint brushes (front-style assign
    and per-door hardware callouts): region/ray resolution, hover
    highlight, the modal loop, and selection restore. Deliberately a
    plain mixin, NOT an Operator subclass -- registering an Operator
    that subclasses an already-registered Operator corrupts the parent's
    RNA callbacks (its invoke/execute silently stop being called), so
    both paint operators derive from this plus bpy.types.Operator."""

    _DOOR_ROLES = {'DOOR', 'PULLOUT_FRONT'}
    _DRAWER_ROLES = {'DRAWER_FRONT', 'FALSE_FRONT', 'TILT_OUT'}
    # When True, a drawer-/door-look carrier leaf is see-through for the
    # ray: its applied look fronts carry the visible style, the carrier
    # itself is never styled.
    _skip_look_carriers = False

    def _front_kind(self, front):
        """'DOOR' / 'DRAWER' / None for a front object. Role-based, except
        that a false face frame end's fixed fronts count as door fronts so
        they take the Door Style (types_face_frame.front_reads_door_pool)."""
        return _front_kind(front, self._DOOR_ROLES, self._DRAWER_ROLES)

    def _region_under_mouse(self, context, event):
        """The VIEW_3D WINDOW region + rv3d under the cursor, with region-
        relative coords. Window-absolute mouse coords are used so painting
        works regardless of which region the modal was started in (the
        operator is launched from the N-panel)."""
        x, y = event.mouse_x, event.mouse_y
        for area in context.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for region in area.regions:
                if (region.type == 'WINDOW'
                        and region.x <= x < region.x + region.width
                        and region.y <= y < region.y + region.height):
                    rv3d = area.spaces.active.region_3d
                    return region, rv3d, (x - region.x, y - region.y)
        return None, None, None

    def _front_under_cursor(self, context, event):
        from bpy_extras import view3d_utils
        region, rv3d, coord = self._region_under_mouse(context, event)
        if region is None:
            return None
        origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
        depsgraph = context.evaluated_depsgraph_get()
        # Anything that isn't a front (a wall cutter, a room boundary, a
        # glass panel...) is see-through for the brush: keep casting from
        # just past each hit until a front or nothing is reached.
        step = direction.normalized() * 1e-4
        for _ in range(64):
            hit, loc, nrm, fidx, obj, mat = context.scene.ray_cast(
                depsgraph, origin, direction)
            if not hit or obj is None:
                return None
            # The hit may be the front itself or a child (e.g. a pull) --
            # walk up to the nearest object carrying a front role.
            cur = obj.original if hasattr(obj, 'original') else obj
            while cur is not None:
                if self._skip_look_carriers and cur.get('HB_DRAWER_LOOK_CARRIER'):
                    break
                role = cur.get('hb_part_role')
                if role in self._DOOR_ROLES or role in self._DRAWER_ROLES:
                    return cur
                cur = cur.parent
            origin = loc + step
        return None

    def _set_hover(self, context, front):
        """Highlight the assignable front under the cursor by selecting it (and
        making it active), so it's clear which part a click will assign. Only
        ONE hovered front is highlighted at a time; passing None clears it.
        Selection is restored when the tool finishes."""
        if front is self._hovered:
            return
        prev = self._hovered
        if prev is not None:
            try:
                prev.select_set(False)
            except Exception:
                pass
        if front is not None:
            try:
                front.select_set(True)
                context.view_layer.objects.active = front
            except Exception:
                pass
        self._hovered = front
        if context.area is not None:
            context.area.tag_redraw()

    def _paints(self, front):
        """True when this brush would paint the given front. Role-based by
        default; the front-style brush overrides it to match on front KIND
        so a false face frame end's fronts take the door brush."""
        return front.get('hb_part_role') in self._allowed_roles()

    def _hover(self, context, event):
        """Resolve + highlight the matching front under the cursor."""
        front = self._front_under_cursor(context, event)
        if front is not None and not self._paints(front):
            front = None  # a front this brush skips -> don't highlight
        self._set_hover(context, front)

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._finish(context)
        if event.type == 'MOUSEMOVE':
            self._hover(context, event)
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._paint(context, event)
            return {'RUNNING_MODAL'}
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def _restore_selection(self, context):
        """Restore the selection captured at invoke (the paint hover mutated it)."""
        for ob in list(context.selected_objects):
            try:
                ob.select_set(False)
            except Exception:
                pass
        for name in self._orig_sel:
            ob = bpy.data.objects.get(name)
            if ob is not None:
                try:
                    ob.select_set(True)
                except Exception:
                    pass
        context.view_layer.objects.active = (
            bpy.data.objects.get(self._orig_active) if self._orig_active else None)


class hb_face_frame_OT_paint_assign_front_style(_paint_front_brush, bpy.types.Operator):
    """Modal paint-assign: click fronts in the viewport to apply the active
    door / drawer-front style. The brush only paints MATCHING fronts -- a
    DOOR brush paints door fronts, a DRAWER brush paints drawer fronts; a
    wrong-role click is skipped. Stays active until Esc / right-click."""
    bl_idname = "hb_face_frame.paint_assign_front_style"
    bl_label = "Assign by Painting"
    bl_description = "Click fronts in the viewport to assign the active style"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", "Paint door fronts with the active door style"),
               ('DRAWER', "Drawer", "Paint drawer fronts with the active drawer front style")],
        default='DOOR',
        options={'HIDDEN'},
    )  # type: ignore

    # The applied fronts on a drawer-/door-look leaf are what the user
    # sees and clicks; they read the drawer-front / door pool like real
    # fronts.
    # A paneled top rail builds like a door and takes the door brush; so
    # does the inset panel of a paneled end or back.
    _DOOR_ROLES = (_paint_front_brush._DOOR_ROLES
                   | {'DOOR_LOOK_FRONT', 'PANELED_TOP_RAIL', 'INSET_PANEL'})
    _DRAWER_ROLES = _paint_front_brush._DRAWER_ROLES | {'DRAWER_LOOK_FRONT'}
    _skip_look_carriers = True


    def _paints(self, front):
        if (front.get('hb_part_role') == 'INSET_PANEL'
                and props_hb_face_frame.inset_panel_opening(front) is None):
            return False
        return self._front_kind(front) == self.kind

    def _active_style(self, ff):
        if self.kind == 'DRAWER':
            pool, idx = ff.drawer_front_styles, ff.active_drawer_front_style_index
        else:
            pool, idx = ff.door_styles, ff.active_door_style_index
        return pool[idx] if 0 <= idx < len(pool) else None

    def _paint(self, context, event):
        ff = get_style_props(context)
        style = self._active_style(ff)
        if style is None:
            return
        front = self._front_under_cursor(context, event)
        if front is None:
            return
        if not self._paints(front):
            context.workspace.status_text_set(
                f"Skipped: not a {self.kind.lower()} front  |  Esc / RMB to finish")
            return
        result = style.assign_style_to_front(front, record_override=True)
        if result is True:
            self._count += 1
            # An inset panel is not a door: it adds none to the section.
            if front.get('hb_part_role') != 'INSET_PANEL':
                props_hb_face_frame.add_to_section(
                    style.get_parent_cabinet_style(front), self.kind,
                    style.name)
            # Surfaces come from the cabinet material walk (see assign
            # op) -- run it per click so a glass panel shows immediately.
            _reapply_materials_for_door_style(style, context)
            context.workspace.status_text_set(
                f"Applied '{style.name}' to {self._count} front(s)  |  Esc / RMB to finish")
        elif isinstance(result, str):
            context.workspace.status_text_set(result + "  |  Esc / RMB to finish")

    def _finish(self, context):
        self._set_hover(context, None)
        self._restore_selection(context)
        context.window.cursor_modal_restore()
        context.workspace.status_text_set(None)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, f"Assigned {self.kind.lower()} style to {self._count} front(s)")
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Run from the 3D viewport")
            return {'CANCELLED'}
        if self._active_style(get_style_props(context)) is None:
            self.report({'WARNING'}, "No active style to assign")
            return {'CANCELLED'}
        self._count = 0
        self._hovered = None
        # Capture selection so the hover highlight can be undone on finish.
        self._orig_sel = [o.name for o in context.selected_objects]
        active = context.view_layer.objects.active
        self._orig_active = active.name if active else None
        context.window.cursor_modal_set('PAINT_BRUSH')
        context.workspace.status_text_set(
            "Paint-assign: hover highlights a front, click to assign  |  Esc / RMB to finish")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


class hb_face_frame_OT_paint_door_hardware(_paint_front_brush, bpy.types.Operator):
    """Modal paint for hardware callouts: click DOOR fronts to add one
    callout (RC / TL / FR) to that door's opening, Ctrl+Click to remove
    it. The door style's checkboxes only DECLARE the callout for the
    job (the style-page legend line); which doors actually carry the
    letter mark on the drawings is painted here -- hardware lives on
    specific doors, not every door of a style. Esc / right-click
    finishes. Stamps persist on the opening cage (fronts are rebuilt
    every recalc) keyed per leaf, so clicking one door of a pair leaves
    its partner alone, and are read by downstream 2D consumers."""
    bl_idname = "hb_face_frame.paint_door_hardware"
    bl_label = "Assign Doors"
    bl_description = ("Click doors in the viewport to add this hardware "
                      "callout per door; Ctrl+Click removes it")
    bl_options = {'REGISTER', 'UNDO'}

    callout: bpy.props.EnumProperty(
        items=[('RC', "Restrictor Clips", ""),
               ('TL', "Touch Latches", ""),
               ('FR', "Finger Route", "")],
        default='TL', options={'HIDDEN'},
    )  # type: ignore

    def _allowed_roles(self):
        return {'DOOR'}

    def _paint(self, context, event):
        front = self._front_under_cursor(context, event)
        if front is None:
            return
        if front.get('hb_part_role') != 'DOOR':
            context.workspace.status_text_set(
                "Skipped: not a door  |  Esc / RMB to finish")
            return
        from . import ops_part_commands
        from .. import props_hb_face_frame as _props
        store = ops_part_commands._frame_store(front)
        # Click APPLIES, Ctrl+Click removes -- never a blind toggle, so
        # painting a run of doors that are already marked is a no-op
        # rather than a switch-off.
        state = not event.ctrl
        hw = _props.front_door_hw(front, store)
        if hw[self.callout] == state:
            context.workspace.status_text_set(
                f"{self.callout} already {'ON' if state else 'OFF'}: "
                f"{front.name}  |  Esc / RMB to finish")
            return
        hw[self.callout] = state
        _props.set_front_door_hw(front, hw, store)
        from .. import door_hardware_overlay
        door_hardware_overlay.invalidate()
        self._count += 1
        context.workspace.status_text_set(
            f"{self.callout} {'ON' if state else 'OFF'}: {front.name}  |  "
            f"{self._count} change(s)  |  Click = add, Ctrl+Click = "
            "remove, Esc / RMB to finish")

    def _finish(self, context):
        self._set_hover(context, None)
        self._restore_selection(context)
        context.window.cursor_modal_restore()
        context.workspace.status_text_set(None)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'},
                    f"Toggled {self.callout} on {self._count} door(s)")
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Run from the 3D viewport")
            return {'CANCELLED'}
        self._count = 0
        self._hovered = None
        self._orig_sel = [o.name for o in context.selected_objects]
        active = context.view_layer.objects.active
        self._orig_active = active.name if active else None
        context.window.cursor_modal_set('PAINT_BRUSH')
        context.workspace.status_text_set(
            f"Paint {self.callout} callouts: Click a door = add, "
            "Ctrl+Click = remove  |  Esc / RMB to finish")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


class hb_face_frame_OT_update_fronts_from_style(bpy.types.Operator):
    """Re-apply the active door OR drawer-front style (per kind) to every
    matching-role front already tagged with that style name. Pool-aware
    companion to the paint tool; role-scoped so a same-named style in the
    other pool is never touched."""
    bl_idname = "hb_face_frame.update_fronts_from_style"
    bl_label = "Update Fronts"
    bl_description = "Re-apply the active style to every front already tagged with that style name"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer", "")],
        default='DOOR', options={'HIDDEN'},
    )  # type: ignore

    _DOOR_ROLES = {'DOOR', 'PULLOUT_FRONT', 'DOOR_LOOK_FRONT'}
    _DRAWER_ROLES = {'DRAWER_FRONT', 'FALSE_FRONT', 'TILT_OUT',
                     'DRAWER_LOOK_FRONT'}

    def execute(self, context):
        ff = get_style_props(context)
        if self.kind == 'DRAWER':
            pool, idx = ff.drawer_front_styles, ff.active_drawer_front_style_index
        else:
            pool, idx = ff.door_styles, ff.active_door_style_index
        if idx < 0 or idx >= len(pool):
            self.report({'WARNING'}, "No active style")
            return {'CANCELLED'}
        ds = pool[idx]
        target = ds.name
        applied = 0
        for obj in context.scene.objects:
            if obj.get('DOOR_STYLE_NAME') != target:
                continue
            if _front_kind(obj, self._DOOR_ROLES,
                           self._DRAWER_ROLES) != self.kind:
                continue
            if ds.assign_style_to_front(obj) is True:
                applied += 1
        # Surfaces come from the cabinet material walk (see assign op).
        if applied:
            _reapply_materials_for_door_style(ds, context)
        self.report({'INFO'}, f"Updated {applied} front(s) tagged '{target}'")
        return {'FINISHED'}


class hb_face_frame_PG_temp_special_effect(bpy.types.PropertyGroup):
    """Scratch row for the Add Special Effects dialog checkboxes."""
    is_selected: bpy.props.BoolProperty(name="Is Selected")  # type: ignore


def _active_cabinet_style(context, style_index=-1):
    """The cabinet style the user is editing, or None.

    ``style_index`` names a row outright -- the per-style form is also
    drawn in a settings dialog opened on a row that is not the
    highlighted one, and its buttons pass the row they belong to. With
    no index (or one that no longer exists) this falls back to the
    highlighted row, which is what the sidebar form shows.
    """
    ff = get_style_props(context)
    if ff is None or not ff.cabinet_styles:
        return None
    if 0 <= style_index < len(ff.cabinet_styles):
        return ff.cabinet_styles[style_index]
    idx = ff.active_cabinet_style_index
    if idx < 0 or idx >= len(ff.cabinet_styles):
        return None
    return ff.cabinet_styles[idx]


def _style_index_prop():
    """Row this button belongs to; -1 means "the highlighted style"."""
    return bpy.props.IntProperty(name="Style Index", default=-1,
                                 options={'HIDDEN'})


class hb_face_frame_OT_add_special_effects(Operator):
    """Add finish special effects to the active cabinet style. The offered
    list is the set compatible with the style's wood + color."""
    bl_idname = "hb_face_frame.add_special_effects"
    bl_label = "Add Special Effects"
    bl_description = ("Add finish special effects compatible with this style's "
                      "wood and color")
    bl_options = {'REGISTER', 'UNDO'}

    candidates: bpy.props.CollectionProperty(
        type=hb_face_frame_PG_temp_special_effect)  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def invoke(self, context, event):
        self.candidates.clear()
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            self.report({'ERROR'}, "No active cabinet style.")
            return {'CANCELLED'}
        have = {e.name for e in style.special_effects}
        avail = [e for e in style_options.special_effects_for(
                    style.finish_wood, style.finish_color) if e not in have]
        if not avail:
            self.report({'INFO'},
                        "No more special effects available for this wood + color.")
            return {'CANCELLED'}
        for nm in avail:
            self.candidates.add().name = nm
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        col = self.layout.column(align=True)
        for c in self.candidates:
            col.prop(c, "is_selected", text=c.name)

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        added = 0
        for c in self.candidates:
            if c.is_selected:
                style.special_effects.add().name = c.name
                added += 1
        self.report({'INFO'}, f"Added {added} special effect(s).")
        return {'FINISHED'}


class hb_face_frame_OT_add_special_effect(Operator):
    """Add one finish special effect to the active cabinet style -- the
    viewport panel's menu lists the compatible ones and adds the one
    picked, where the sidebar's dialog ticks several at once."""
    bl_idname = "hb_face_frame.add_special_effect"
    bl_label = "Add Special Effect"
    bl_description = "Add this special effect to the cabinet style"
    bl_options = {'REGISTER', 'UNDO'}

    effect_name: bpy.props.StringProperty(name="Name")  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None or not self.effect_name:
            return {'CANCELLED'}
        if self.effect_name not in {e.name for e in style.special_effects}:
            style.special_effects.add().name = self.effect_name
        return {'FINISHED'}


class hb_face_frame_OT_remove_special_effect(Operator):
    """Remove a special effect from the active cabinet style."""
    bl_idname = "hb_face_frame.remove_special_effect"
    bl_label = "Remove Special Effect"
    bl_description = "Remove this special effect from the cabinet style"
    bl_options = {'REGISTER', 'UNDO'}

    effect_name: bpy.props.StringProperty(name="Name")  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        for i, item in enumerate(style.special_effects):
            if item.name == self.effect_name:
                style.special_effects.remove(i)
                break
        return {'FINISHED'}


def _repropagate_tall_drawer(context, style, kind):
    """The first extra drawer-front style is the tall-drawer style when the
    cabinet style's extra_drawer_front_height is set, so a row add / remove
    can restyle fronts. Door rows are documentation only."""
    if kind != 'DRAWER':
        return
    # A first drawer row is the new alternate style: start its height
    # at that style's minimum (the write re-propagates).
    if (len(style.extra_drawer_front_styles) == 1
            and style.extra_drawer_front_height <= 0.0
            and props_hb_face_frame.fill_alternate_drawer_height(
                style, context)):
        return
    if style.extra_drawer_front_height > 0.0:
        props_hb_face_frame._propagate_cabinet_style(style, context)


class hb_face_frame_OT_section_front_style(Operator):
    """Add the picked front style to the active cabinet style's section,
    or take it off"""
    bl_idname = "hb_face_frame.section_front_style"
    bl_label = "Section Front Style"
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")],
        default='DOOR')  # type: ignore
    action: bpy.props.EnumProperty(
        items=[('ADD', "Add to Section", ""),
               ('REMOVE', "Remove from Section", ""),
               ('EARLIER', "Move Earlier", ""),
               ('LATER', "Move Later", "")],
        default='ADD')  # type: ignore

    @classmethod
    def description(cls, context, props):
        return {
            'ADD': "List the picked style on this cabinet style's section",
            'REMOVE': "Take the picked style off this cabinet style's "
                      "section (it stays in the project)",
            'EARLIER': "Move the picked style earlier in this section; "
                       "the Style Section page lists them in this order",
            'LATER': "Move the picked style later in this section; "
                     "the Style Section page lists them in this order",
        }[props.action]

    def execute(self, context):
        cs = _active_cabinet_style(context, -1)
        style = hb_face_frame_OT_use_front_style._picked(
            get_style_props(context), self.kind)
        if cs is None or style is None:
            return {'CANCELLED'}
        if self.action in ('EARLIER', 'LATER'):
            step = -1 if self.action == 'EARLIER' else 1
            if style.name not in props_hb_face_frame.section_front_styles(
                    cs, self.kind):
                self.report({'WARNING'}, "Pick one of this section's "
                            "styles first")
                return {'CANCELLED'}
            if not props_hb_face_frame.move_in_section(
                    cs, self.kind, style.name, step):
                return {'CANCELLED'}
            return {'FINISHED'}
        if self.action == 'ADD':
            props_hb_face_frame.add_to_section(cs, self.kind, style.name)
            self.report({'INFO'}, "%s added to %s" % (style.name, cs.name))
            return {'FINISHED'}
        default = cs.door_style if self.kind == 'DOOR' \
            else cs.drawer_front_style
        if style.name == default:
            self.report({'WARNING'}, "%s is this section's default; pick "
                        "another default first" % style.name)
            return {'CANCELLED'}
        props_hb_face_frame.remove_from_section(cs, self.kind, style.name)
        if style.name in props_hb_face_frame.section_front_styles(
                cs, self.kind):
            self.report({'WARNING'}, "%s is still on this section's "
                        "cabinets; paint them with another style to take "
                        "it off" % style.name)
            return {'FINISHED'}
        self.report({'INFO'}, "%s removed from %s" % (style.name, cs.name))
        return {'FINISHED'}


class hb_face_frame_OT_use_front_style(Operator):
    """Make the picked door (or drawer front) style the one the active
    cabinet style builds its fronts with -- the door style manager's
    way of assigning without going back to the dropdown."""
    bl_idname = "hb_face_frame.use_front_style"
    bl_label = "Use for This Cabinet Style"
    bl_description = ("Build the active cabinet style's fronts with the "
                      "picked style")
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")],
        default='DOOR')  # type: ignore

    @staticmethod
    def _picked(sp, kind):
        pool, idx = ((sp.door_styles, sp.active_door_style_index)
                     if kind == 'DOOR'
                     else (sp.drawer_front_styles,
                           sp.active_drawer_front_style_index))
        return pool[idx] if 0 <= idx < len(pool) else None

    @classmethod
    def poll(cls, context):
        sp = get_style_props(context)
        return (sp is not None
                and 0 <= sp.active_cabinet_style_index < len(sp.cabinet_styles))

    def execute(self, context):
        sp = get_style_props(context)
        cs = sp.cabinet_styles[sp.active_cabinet_style_index]
        style = self._picked(sp, self.kind)
        if style is None:
            self.report({'WARNING'}, "Pick a style first")
            return {'CANCELLED'}
        prop = 'door_style' if self.kind == 'DOOR' else 'drawer_front_style'
        old = getattr(cs, prop)
        if old != style.name:
            # The old default stays in the section, as a listed style.
            props_hb_face_frame.add_to_section(cs, self.kind, old)
            setattr(cs, prop, style.name)
            props_hb_face_frame.remove_from_section(cs, self.kind,
                                                    style.name)
        self.report({'INFO'}, "%s now uses %s" % (cs.name, style.name))
        return {'FINISHED'}


class hb_face_frame_OT_face_frame_sizes(Operator):
    """Show the active cabinet style's face frame sizes as one grid:
    every rail and stile for base, tall and upper, the rails editable
    behind their padlocks. The Options panel lists the same numbers a
    row at a time, greyed while they follow the overlay, which is hard
    to read across."""
    bl_idname = "hb_face_frame.face_frame_sizes"
    bl_label = "Face Frame Sizes"
    bl_description = ("Show every rail and stile size for base, tall and "
                      "upper cabinets in one grid")
    bl_options = {'UNDO'}

    @staticmethod
    def _style(context):
        sp = get_style_props(context)
        if sp is None:
            return None
        i = sp.active_cabinet_style_index
        return sp.cabinet_styles[i] if 0 <= i < len(sp.cabinet_styles) else None

    @classmethod
    def poll(cls, context):
        return cls._style(context) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        style = self._style(context)
        if style is None:
            self.layout.label(text="No cabinet style", icon='INFO')
            return
        self.layout.label(text=style.name, icon='MATERIAL')
        style._draw_face_frame_sizes(self.layout, context)

    def execute(self, context):
        # The grid edits the style directly; OK just closes it.
        return {'FINISHED'}


class hb_face_frame_OT_add_cabinet_extra_front_style(Operator):
    """Add an extra door- or drawer-front style row to the active cabinet
    style. The row is shown on the Style Section page (DOORS / DRAWERS); it
    documents an additional front style assigned to this style's cabinets in
    3D and has no geometric effect."""
    bl_idname = "hb_face_frame.add_cabinet_extra_front_style"
    bl_label = "Add Front Style"
    bl_description = ("Add an additional front style shown on the "
                      "Style Section page")
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", "Door style"),
               ('DRAWER', "Drawer", "Drawer front style")],
        default='DOOR')  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            self.report({'ERROR'}, "No active cabinet style.")
            return {'CANCELLED'}
        coll = (style.extra_drawer_front_styles if self.kind == 'DRAWER'
                else style.extra_door_styles)
        coll.add()
        _repropagate_tall_drawer(context, style, self.kind)
        return {'FINISHED'}


class hb_face_frame_OT_remove_cabinet_extra_front_style(Operator):
    """Remove an extra front-style row from the active cabinet style."""
    bl_idname = "hb_face_frame.remove_cabinet_extra_front_style"
    bl_label = "Remove Front Style"
    bl_description = "Remove this front style from the Style Section page"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", "Door style"),
               ('DRAWER', "Drawer", "Drawer front style")],
        default='DOOR')  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore
    index: bpy.props.IntProperty(name="Index", default=-1)  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        coll = (style.extra_drawer_front_styles if self.kind == 'DRAWER'
                else style.extra_door_styles)
        if 0 <= self.index < len(coll):
            coll.remove(self.index)
            _repropagate_tall_drawer(context, style, self.kind)
        return {'FINISHED'}


class hb_face_frame_OT_set_tall_drawer_front_style(Operator):
    """Pick the drawer front style the active cabinet style switches its
    tall drawer fronts to (its first extra drawer front row), or none"""
    bl_idname = "hb_face_frame.set_tall_drawer_front_style"
    bl_label = "Tall Drawer Fronts"
    bl_description = ("Use another drawer front style on this cabinet "
                      "style's taller drawer fronts")
    bl_options = {'REGISTER', 'UNDO'}

    style: bpy.props.StringProperty(name="Style")  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, -1)
        if style is None:
            return {'CANCELLED'}
        coll = style.extra_drawer_front_styles
        if not self.style:
            # The rows past the first only ever listed styles for the
            # style page, which now reads the model: clear them all.
            if len(coll):
                coll.clear()
                _repropagate_tall_drawer(context, style, 'DRAWER')
            return {'FINISHED'}
        if not len(coll):
            coll.add()
        # The row's update fills the height and rebuilds the fronts.
        coll[0].style = self.style
        return {'FINISHED'}


def _style_note_list(style, section):
    """The note lines of one notes section: the style's own (-1), or those
    of an added section. None when that section is gone."""
    if section < 0:
        return style.ss_notes
    if section < len(style.ss_note_sections):
        return style.ss_note_sections[section].notes
    return None


class hb_face_frame_OT_add_style_note(Operator):
    """Add a free-text note row to the active cabinet style. Notes print
    in a NOTES section at the end of the style's Style Section block
    (e.g. 'TOUCH LATCH = TL'). No geometric effect."""
    bl_idname = "hb_face_frame.add_style_note"
    bl_label = "Add Note"
    bl_description = "Add a note line printed on the Style Section page"
    bl_options = {'REGISTER', 'UNDO'}

    section: bpy.props.IntProperty(
        name="Section", default=-1,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            self.report({'ERROR'}, "No active cabinet style.")
            return {'CANCELLED'}
        notes = _style_note_list(style, self.section)
        if notes is None:
            return {'CANCELLED'}
        notes.add()
        return {'FINISHED'}


class hb_face_frame_OT_remove_style_note(Operator):
    """Remove a note row from the active cabinet style."""
    bl_idname = "hb_face_frame.remove_style_note"
    bl_label = "Remove Note"
    bl_description = "Remove this note from the Style Section page"
    bl_options = {'REGISTER', 'UNDO'}

    section: bpy.props.IntProperty(
        name="Section", default=-1,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    index: bpy.props.IntProperty(name="Index", default=-1)  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        notes = _style_note_list(style, self.section)
        if notes is not None and 0 <= self.index < len(notes):
            notes.remove(self.index)
        return {'FINISHED'}


class hb_face_frame_OT_add_style_note_section(Operator):
    """Add another titled notes section to the active cabinet style. It
    prints as its own box after the style's other notes."""
    bl_idname = "hb_face_frame.add_style_note_section"
    bl_label = "Add Notes Section"
    bl_description = ("Add another box of notes, with a header of its own, "
                      "to this style on the Style Section page")
    bl_options = {'REGISTER', 'UNDO'}

    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            self.report({'ERROR'}, "No active cabinet style.")
            return {'CANCELLED'}
        # A line to type in comes with it.
        style.ss_note_sections.add().notes.add()
        return {'FINISHED'}


class hb_face_frame_OT_remove_style_note_section(Operator):
    """Remove an added notes section, with its lines, from the active
    cabinet style."""
    bl_idname = "hb_face_frame.remove_style_note_section"
    bl_label = "Remove Notes Section"
    bl_description = ("Remove this notes section and its lines from the "
                      "Style Section page")
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty(name="Index", default=-1)  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        if 0 <= self.index < len(style.ss_note_sections):
            style.ss_note_sections.remove(self.index)
        return {'FINISHED'}


_SS_ROW_ATTRS = {'DOOR': 'ss_door_rows', 'DRAWER': 'ss_drawer_rows'}


class hb_face_frame_OT_add_style_page_row(Operator):
    """Add a typed door / drawer front line for the Style Section page.
    The first one starts from what the page prints today."""
    bl_idname = "hb_face_frame.add_style_page_row"
    bl_label = "Add Line"
    bl_description = ("Add a door / drawer front line printed on the "
                      "Style Section page")
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")],
        default='DOOR')  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        rows = getattr(style, _SS_ROW_ATTRS[self.kind])
        if len(rows) == 0:
            # Start from the styles the section lists, so the user
            # edits the page's lines rather than retyping them.
            for name in props_hb_face_frame.section_front_styles(
                    style, self.kind, get_style_props(context)):
                rows.add().text = props_hb_face_frame.front_style_base_name(
                    name)
            if len(rows):
                return {'FINISHED'}
        rows.add()
        return {'FINISHED'}


class hb_face_frame_OT_remove_style_page_row(Operator):
    """Remove a typed door / drawer front line from the Style Section
    page."""
    bl_idname = "hb_face_frame.remove_style_page_row"
    bl_label = "Remove Line"
    bl_description = "Remove this line from the Style Section page"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(
        items=[('DOOR', "Door", ""), ('DRAWER', "Drawer Front", "")],
        default='DOOR')  # type: ignore
    index: bpy.props.IntProperty(name="Index", default=-1)  # type: ignore
    style_index: bpy.props.IntProperty(
        name="Style Index", default=-1, options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        style = _active_cabinet_style(context, self.style_index)
        if style is None:
            return {'CANCELLED'}
        rows = getattr(style, _SS_ROW_ATTRS[self.kind])
        if 0 <= self.index < len(rows):
            rows.remove(self.index)
        return {'FINISHED'}


class hb_face_frame_OT_paint_part_material(bpy.types.Operator):
    """Modal part-paint: click parts (or any object) to paint the active
    cabinet style's Finish or Interior material onto them, or Reset a
    cabinet part to its automatic by-role material. For a cabinet part the
    choice is stored as a per-part override (hb_part_material_override) so it
    survives recalc; for any other object the material is assigned to its
    slots directly. 1 / 2 / 3 switch brush; Esc / RMB finishes."""
    bl_idname = "hb_face_frame.paint_part_material"
    bl_label = "Paint Part Material"
    bl_description = ("Click parts to paint the cabinet style's finish / "
                      "interior material onto them")
    bl_options = {'REGISTER', 'UNDO'}

    brush: bpy.props.EnumProperty(
        name="Brush",
        items=[
            ('FINISH',   "Finish",   "Paint the style's finish (exterior) material"),
            ('INTERIOR', "Interior", "Paint the style's interior material"),
            ('RESET',    "Reset",    "Return a cabinet part to its automatic material"),
        ],
        default='FINISH',
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        ff = get_style_props(context)
        return len(ff.cabinet_styles) > 0

    def _active_style(self, ff):
        idx = ff.active_cabinet_style_index
        return ff.cabinet_styles[idx] if 0 <= idx < len(ff.cabinet_styles) else None

    def _region_under_mouse(self, context, event):
        x, y = event.mouse_x, event.mouse_y
        for area in context.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for region in area.regions:
                if (region.type == 'WINDOW'
                        and region.x <= x < region.x + region.width
                        and region.y <= y < region.y + region.height):
                    rv3d = area.spaces.active.region_3d
                    return region, rv3d, (x - region.x, y - region.y)
        return None, None, None

    def _object_under_cursor(self, context, event):
        from bpy_extras import view3d_utils
        region, rv3d, coord = self._region_under_mouse(context, event)
        if region is None:
            return None
        origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
        depsgraph = context.evaluated_depsgraph_get()
        # A selection mode's cage (cabinet, bay, opening) stands in front
        # of the parts it wraps. The brush paints parts, so a cage is
        # see-through: keep casting from just past it.
        step = direction.normalized() * 1e-4
        for _ in range(64):
            hit, loc, nrm, fidx, obj, mat = context.scene.ray_cast(
                depsgraph, origin, direction)
            if not hit or obj is None:
                return None
            # ray_cast returns the evaluated object; resolve to the original.
            obj = obj.original if hasattr(obj, 'original') else obj
            if not props_hb_face_frame._is_cage(obj):
                return obj
            origin = loc + step
        return None

    def _style_for(self, ff, obj):
        """A cabinet part follows its cabinet's STYLE_NAME so the immediate
        paint matches what recalc will re-apply; everything else uses the
        active style."""
        from .. import types_face_frame
        root = types_face_frame.find_cabinet_root(obj)
        if root is not None and root.get('STYLE_NAME'):
            name = root.get('STYLE_NAME')
            for cs in ff.cabinet_styles:
                if cs.name == name:
                    return cs
        return self._active_style(ff)

    @staticmethod
    def _assign_object_material(obj, mat):
        me = getattr(obj, 'data', None)
        if mat is None or me is None or not hasattr(me, 'materials'):
            return False
        if len(me.materials) == 0:
            me.materials.append(mat)
        else:
            for i in range(len(me.materials)):
                me.materials[i] = mat
        return True

    @staticmethod
    def _paint_manual_part_slots(obj, surface_mat, edge_mat):
        """Paint a part that was made editable (manual). Its GeoNode(s)
        were applied, so the cutpart surface inputs / Door Style modifier
        are gone and the materials live in the baked mesh's slots instead
        - writing GN inputs would silently no-op. Rewrite the slots: a
        slot holding a ROTATED (cross-grain) material takes the rotated
        edge material so grain direction is preserved, a glass panel slot
        is left alone, everything else takes the surface material."""
        me = getattr(obj, 'data', None)
        if surface_mat is None or me is None or not hasattr(me, 'materials'):
            return False
        if len(me.materials) == 0:
            me.materials.append(surface_mat)
            return True
        for i in range(len(me.materials)):
            cur = me.materials[i]
            name = cur.name if cur is not None else ''
            if name == 'Door Panel Glass':
                continue
            if edge_mat is not None and 'ROTATED' in name:
                me.materials[i] = edge_mat
            else:
                me.materials[i] = surface_mat
        return True

    _FRONT_ROLES = {'DOOR', 'DRAWER_FRONT', 'PULLOUT_FRONT',
                    'FALSE_FRONT', 'TILT_OUT'}
    # Shelf roles are wiped + rebuilt every recalc (like fronts), so
    # their paint stamp also lives on a stable cage, not the part.
    _SHELF_ROLES = {'ADJUSTABLE_SHELF', 'INTERIOR_FIXED_SHELF', 'BAY_SHELF',
                    'VANITY_SHELF', 'CORNER_SHELF', 'CORNER_FIXED_SHELF'}

    @staticmethod
    def _opening_for(obj):
        """Walk up to the front's stable opening cage (survives recalc)."""
        node = obj.parent
        while node is not None:
            if node.get('IS_FACE_FRAME_OPENING_CAGE'):
                return node
            node = node.parent
        return None

    def _paint_region_nosing(self, cage, mat):
        """Show a region's new shelf paint on its nosings right away;
        the material walk re-applies it from the cage stamp on recalc."""
        if cage is None:
            return
        for c in cage.children_recursive:
            if c.get('hb_part_role') == 'SHELF_NOSING':
                self._assign_object_material(c, mat)

    @staticmethod
    def _shelf_cage_for(obj):
        """Walk up to the stable cage a shelf stamp lives on: the opening
        cage when the shelf sits under one, else the bay cage. None for
        shelves outside both (the stamp then falls back to the part and
        lasts until the next recalc)."""
        node = obj.parent
        bay = None
        while node is not None:
            if node.get('IS_FACE_FRAME_OPENING_CAGE'):
                return node
            if bay is None and node.get('IS_FACE_FRAME_BAY_CAGE'):
                bay = node
            node = node.parent
        return bay

    def _paint(self, context, event):
        ff = get_style_props(context)
        obj = self._object_under_cursor(context, event)
        if obj is None:
            return
        from .. import types_face_frame
        # Always paint with the active (selected) style so a part picks up the
        # colour the user chose - consistent with painting a plain object.
        style = self._active_style(ff)
        if style is None:
            return
        is_part = bool(obj.get('CABINET_PART'))
        is_front = is_part and obj.get('hb_part_role') in self._FRONT_ROLES
        is_shelf = is_part and obj.get('hb_part_role') in self._SHELF_ROLES
        # Shelf nosing is a plain mesh (not a cutpart) rebuilt with its
        # shelf, so painting it stamps the same region cage as the shelf.
        is_nosing = obj.get('hb_part_role') == 'SHELF_NOSING'

        if self.brush == 'RESET':
            if is_front:
                opening = self._opening_for(obj)
                tgt = opening if opening is not None else obj
                for k in ('hb_front_material_override', 'hb_front_material_style'):
                    if k in tgt:
                        del tgt[k]
            elif is_shelf or is_nosing:
                tgt = self._shelf_cage_for(obj)
                for t in (tgt, obj):
                    if t is None:
                        continue
                    for k in ('hb_shelf_material_override',
                              'hb_shelf_material_style',
                              'hb_part_material_override',
                              'hb_part_material_style'):
                        if k in t:
                            del t[k]
            elif is_part:
                for k in ('hb_part_material_override', 'hb_part_material_style'):
                    if k in obj:
                        del obj[k]
            if is_part or is_nosing:
                root = types_face_frame.find_cabinet_root(obj)
                if root is not None:
                    host = self._style_for(ff, obj)
                    if host is not None:
                        host._apply_materials_to_cabinet(root)
                self._recolor_part(context, obj)
            # Non-cabinet objects have no automatic material; leave as-is,
            # but drop the paint stamps so a regenerated object stops
            # re-applying them, and it takes its cabinet's colour again.
            else:
                for k in ('hb_paint_material',
                          props_hb_face_frame.PAINT_STYLE_KEY):
                    if k in obj:
                        del obj[k]
                self._recolor(context, obj)
        else:
            if self.brush == 'FINISH':
                mat, edge = style.get_finish_material()
            else:
                mat, edge = style.get_interior_material()
            if is_front:
                # Fronts are rebuilt each recalc, so the override is stored on
                # the stable opening cage; the material walk re-applies it to
                # the new front (incl. the 5-piece door modifier slots).
                opening = self._opening_for(obj)
                tgt = opening if opening is not None else obj
                tgt['hb_front_material_override'] = self.brush
                tgt['hb_front_material_style'] = style.name
                if obj.get('IS_MANUAL_PART'):
                    # Manual front: GN applied, paint the baked slots.
                    self._paint_manual_part_slots(obj, mat, edge)
                else:
                    style._set_part_surfaces(obj, mat, edge)
                    style._set_door_modifier_materials(obj, mat, edge)
            elif is_shelf:
                # Shelves are wiped + rebuilt each recalc, so the stamp
                # lives on the stable opening / bay cage; the material
                # walk re-applies it to the respawned shelves.
                cage = self._shelf_cage_for(obj)
                tgt = cage if cage is not None else obj
                key = ('hb_shelf_material' if cage is not None
                       else 'hb_part_material')
                tgt[key + '_override'] = self.brush
                tgt[key + '_style'] = style.name
                style._set_part_surfaces(obj, mat, edge)
                self._paint_region_nosing(cage, mat)
            elif is_nosing:
                cage = self._shelf_cage_for(obj)
                if cage is not None:
                    cage['hb_shelf_material_override'] = self.brush
                    cage['hb_shelf_material_style'] = style.name
                    # The shelves in the region take the same paint, so
                    # shelf and nosing stay one piece on the next recalc.
                    for c in cage.children_recursive:
                        if (c.get('CABINET_PART')
                                and c.get('hb_part_role') in self._SHELF_ROLES):
                            style._set_part_surfaces(c, mat, edge)
                    self._paint_region_nosing(cage, mat)
                else:
                    self._assign_object_material(obj, mat)
            elif is_part:
                obj['hb_part_material_override'] = self.brush
                obj['hb_part_material_style'] = style.name
                if obj.get('IS_MANUAL_PART'):
                    # Manual part: GN applied, paint the baked slots.
                    self._paint_manual_part_slots(obj, mat, edge)
                elif obj.get('HB_STATIC_TEXTURED'):
                    # Static carved mesh (nosed wood top / textured
                    # panel): the mesh slots render, the GN inputs are
                    # inert -- write both so the paint survives the part
                    # flipping back to live cutpart display.
                    style._set_part_surfaces(obj, mat, edge)
                    self._paint_manual_part_slots(obj, mat, edge)
                else:
                    style._set_part_surfaces(obj, mat, edge)
            else:
                self._assign_object_material(obj, mat)
                # Record the paint so a tool that regenerates this object
                # (e.g. a molding sweep refit) can re-apply it.
                if mat is not None:
                    obj['hb_paint_material'] = mat.name
                # And the style, so the piece wears that style's colour
                # on screen and on the drawings, not its cabinet's.
                obj[props_hb_face_frame.PAINT_STYLE_KEY] = style.name
                self._recolor(context, obj)

            if is_part or is_nosing:
                self._recolor_part(context, obj)

        if context.area is not None:
            context.area.tag_redraw()
        self._painted.add(obj.name)
        self._status(context, count=True)

    @staticmethod
    def _recolor(context, obj):
        """Show a painted piece's style colour now, when style colours
        are on, rather than at the next full repaint."""
        try:
            if not get_style_props(context).show_style_colors:
                return
        except Exception:
            return
        colour = props_hb_face_frame.style_color_for_object(obj, context)
        if colour is None:
            # No stamp, no cabinet style: what an untinted part shows.
            colour = (1.0, 1.0, 1.0, 1.0)
        obj.color = colour

    def _recolor_part(self, context, obj):
        """Show a cabinet part's new paint under style colours. A shelf
        or nosing shares its stamp with the rest of its region, so the
        whole region is recoloured with it."""
        targets = [obj]
        if (obj.get('hb_part_role') in self._SHELF_ROLES
                or obj.get('hb_part_role') == 'SHELF_NOSING'):
            cage = self._shelf_cage_for(obj)
            if cage is not None:
                targets += [
                    c for c in cage.children_recursive
                    if c.get('hb_part_role') in self._SHELF_ROLES
                    or c.get('hb_part_role') == 'SHELF_NOSING']
        for target in targets:
            self._recolor(context, target)

    def _status(self, context, count=False):
        tail = (f" - {len(self._painted)} painted" if count else "")
        context.workspace.status_text_set(
            f"Paint Part [{self.brush.title()}]{tail}  |  "
            f"1 Finish  2 Interior  3 Reset  |  click parts  |  Esc / RMB to finish")

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._finish(context)
        if event.type in {'ONE', 'NUMPAD_1'} and event.value == 'PRESS':
            self.brush = 'FINISH'; self._status(context); return {'RUNNING_MODAL'}
        if event.type in {'TWO', 'NUMPAD_2'} and event.value == 'PRESS':
            self.brush = 'INTERIOR'; self._status(context); return {'RUNNING_MODAL'}
        if event.type in {'THREE', 'NUMPAD_3'} and event.value == 'PRESS':
            self.brush = 'RESET'; self._status(context); return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._paint(context, event)
            return {'RUNNING_MODAL'}
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        context.window.cursor_modal_restore()
        context.workspace.status_text_set(None)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, f"Painted {len(self._painted)} part(s)")
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Run from the 3D viewport")
            return {'CANCELLED'}
        if self._active_style(get_style_props(context)) is None:
            self.report({'WARNING'}, "No active cabinet style")
            return {'CANCELLED'}
        self._painted = set()
        context.window.cursor_modal_set('PAINT_BRUSH')
        self._status(context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


classes = (
    hb_face_frame_PG_temp_special_effect,
    hb_face_frame_OT_add_special_effects,
    hb_face_frame_OT_add_special_effect,
    hb_face_frame_OT_remove_special_effect,
    hb_face_frame_OT_face_frame_sizes,
    hb_face_frame_OT_section_front_style,
    hb_face_frame_OT_use_front_style,
    hb_face_frame_OT_set_tall_drawer_front_style,
    hb_face_frame_OT_add_cabinet_extra_front_style,
    hb_face_frame_OT_remove_cabinet_extra_front_style,
    hb_face_frame_OT_add_style_note,
    hb_face_frame_OT_remove_style_note,
    hb_face_frame_OT_add_style_note_section,
    hb_face_frame_OT_remove_style_note_section,
    hb_face_frame_OT_add_style_page_row,
    hb_face_frame_OT_remove_style_page_row,
    hb_face_frame_OT_add_cabinet_style,
    hb_face_frame_OT_remove_cabinet_style,
    hb_face_frame_OT_move_cabinet_style,
    hb_face_frame_OT_add_door_style,
    hb_face_frame_OT_remove_door_style,
    hb_face_frame_OT_add_drawer_front_style,
    hb_face_frame_OT_remove_drawer_front_style,
    hb_face_frame_OT_new_front_style,
    hb_face_frame_OT_matching_drawer_front,
    hb_face_frame_OT_front_style_wizard,
    hb_face_frame_OT_assign_style_to_selected_cabinets,
    hb_face_frame_OT_add_style_section,
    hb_face_frame_OT_style_quick_settings,
    hb_face_frame_OT_style_open_full_settings,
    hb_face_frame_OT_update_cabinets_from_style,
    hb_face_frame_OT_paint_assign_cabinet_style,
    hb_face_frame_OT_paint_part_material,
    hb_face_frame_OT_assign_door_style_to_selected_fronts,
    hb_face_frame_OT_update_fronts_from_door_style,
    hb_face_frame_OT_paint_assign_front_style,
    hb_face_frame_OT_paint_door_hardware,
    hb_face_frame_OT_update_fronts_from_style,
)


_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()


def unregister():
    _unregister_classes()
