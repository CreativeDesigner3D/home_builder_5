"""The number a cabinet or product is known by on the drawings.

A numbering add-on stamps it on the unit (NUMBER_PROP) and owns the rules
for it. One that lets a number be typed registers here, and the inspector
and the unit's own dialog then show it as a field of its own, apart from
the unit's name; without one it is read only.
"""

NUMBER_PROP = 'UNIT_NUMBER'
SCHEMA = 'HB_UNIT_NUMBER'

_editor = None          # (applies(obj) -> bool, write(obj, text))


def register_editor(applies, write):
    """Let numbers be typed. ``applies`` says whether a unit takes a
    number; ``write`` gives it the one typed, '' to go back to the number
    it would have by itself."""
    global _editor
    from ...operators import prop_proxy
    _editor = (applies, write)
    prop_proxy.register(SCHEMA, {
        'number': prop_proxy.computed(read, set_number, type='STRING',
                                      solve=False)})


def unregister_editor():
    global _editor
    _editor = None


def read(obj):
    return str(obj.get(NUMBER_PROP, "") or "") if obj is not None else ""


def editable(obj):
    if _editor is None or obj is None:
        return False
    try:
        return bool(_editor[0](obj))
    except Exception:
        return False


def set_number(obj, text):
    text = str(text or "").strip()
    if text != read(obj) and editable(obj):
        _editor[1](obj, text)


def blocks(context, obj):
    """The number's row on an inspector page: a field where it can be
    typed, else the number to read, else nothing."""
    if editable(obj):
        from ...operators import options_panel, prop_proxy
        return options_panel.field_blocks(
            context, (('text', 'number', "Number"),),
            prop_proxy.owner(obj, SCHEMA))
    number = read(obj)
    return [('value', ("Number", number))] if number else []
