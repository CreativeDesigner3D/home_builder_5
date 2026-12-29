"""Options ordered with a pull-out unit (a powered opener, a push-to-open
kit, a lid).

A product entry lists the codes of the options it can take in
``options``. Each option is an entry of its own, flagged ``option`` so it
stays out of the pick lists, and may carry:

    excludes      codes it cannot be combined with
    add_min_h     inches it adds to the unit's minimum opening height
    model_params  merged into the unit's own when its model is built
    tip           one line shown under the option while it is on

An opening keeps the codes picked for it in ``pullout_options``. Only the
ones its present unit takes count, so changing the unit never leaves an
option behind that the new one cannot have.
"""

import bpy

from ... import accessory_registry


def available(code):
    """Entries of the options the unit ``code`` can take, in order."""
    unit = accessory_registry.find(code) if code else None
    found = (accessory_registry.find(c)
             for c in (unit or {}).get('options') or ())
    return [entry for entry in found if entry is not None]


def _stored(props):
    text = getattr(props, 'pullout_options', '') or ''
    return [c for c in text.split(',') if c]


def chosen(props, code=None):
    """Entries of the options picked on an opening's props that its unit
    (or the unit ``code``) takes."""
    code = code or getattr(props, 'pullout_accessory_code', '')
    picked = _stored(props) if code else ()
    if not picked:
        return []
    return [e for e in available(code) if e.get('code') in picked]


def model_params(props):
    """What the picked options change about the unit's model."""
    out = {}
    for entry in chosen(props):
        out.update(entry.get('model_params') or {})
    return out


def toggle(props, option, code=None):
    """Turn ``option`` on or off for the unit; turning it on drops the
    ones it cannot be combined with. Returns True when it is now on."""
    entries = available(code or getattr(props, 'pullout_accessory_code', ''))
    entry = next((e for e in entries if e.get('code') == option), None)
    if entry is None:
        return False
    picked = [e.get('code') for e in chosen(props, code)]
    on = option not in picked
    if on:
        clash = set(entry.get('excludes') or ())
        clash.update(e.get('code') for e in entries
                     if option in (e.get('excludes') or ()))
        picked = [c for c in picked if c not in clash] + [option]
    else:
        picked.remove(option)
    props.pullout_options = ','.join(picked)
    return on


class home_builder_OT_toggle_pullout_option(bpy.types.Operator):
    bl_idname = "home_builder.toggle_pullout_option"
    bl_label = "Pull-out Option"
    bl_description = "Add this option to the pull-out, or take it off"
    bl_options = {'UNDO', 'INTERNAL'}

    target_name: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    option: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # The unit picked in a dialog that has not been applied yet.
    unit: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        target = bpy.data.objects.get(self.target_name)
        props = getattr(target, 'face_frame_opening', None)
        if props is None:
            return {'CANCELLED'}
        toggle(props, self.option, self.unit or None)
        if props.pullout_accessory_code:
            from ..face_frame import types_face_frame
            if target.get(types_face_frame.TAG_OPENING_CAGE):
                types_face_frame.recalculate_face_frame_cabinet(target)
            else:
                from ... import hb_utils
                hb_utils.run_calc_fix(context, target)
        return {'FINISHED'}


def _offered(entries, picked):
    """The options to list: one no longer available only while it is
    picked, so it can be taken off."""
    return [e for e in entries
            if not e.get('discontinued') or e.get('code') in picked]


def draw(layout, opening, code=None):
    """The unit's options as checkboxes, in a dialog. ``code`` is the unit
    a dialog has picked, when it may not be on the opening yet."""
    props = opening.face_frame_opening
    picked = {e.get('code') for e in chosen(props, code)}
    entries = _offered(available(code or props.pullout_accessory_code),
                       picked)
    if not entries:
        return
    col = layout.column(align=True)
    col.label(text="Options")
    for entry in entries:
        ident = entry.get('code')
        on = ident in picked
        op = col.operator(
            "home_builder.toggle_pullout_option", text=entry.get('name', ident),
            icon='CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT', depress=on)
        op.target_name = opening.name
        op.option = ident
        op.unit = code or ''
        if on and entry.get('tip'):
            col.label(text=entry['tip'], icon='INFO')


def blocks(opening):
    """The same checkboxes, for the inspector's pages."""
    props = opening.face_frame_opening
    name, picked = opening.name, {e.get('code') for e in chosen(props)}
    entries = _offered(available(props.pullout_accessory_code), picked)
    if not entries:
        return []

    def is_on(ident):
        def check(_context):
            obj = bpy.data.objects.get(name)
            return obj is not None and ident in {
                e.get('code') for e in chosen(obj.face_frame_opening)}
        return check

    out = [('label', "Pull-out Options")]
    for entry in entries:
        ident = entry.get('code')
        out.append(('check', (
            entry.get('name', ident), is_on(ident),
            'home_builder.toggle_pullout_option',
            {'target_name': name, 'option': ident})))
        if ident in picked and entry.get('tip'):
            out.append(('note', entry['tip']))
    return out


def register():
    bpy.utils.register_class(home_builder_OT_toggle_pullout_option)


def unregister():
    bpy.utils.unregister_class(home_builder_OT_toggle_pullout_option)
