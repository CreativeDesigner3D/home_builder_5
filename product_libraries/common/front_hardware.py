"""What the hardware on a door or drawer front is: a pull, a knob, or
decorative hardware with a maker, SKU and drilling of its own.

A face frame opening keeps it as properties; a frameless front keeps it
on itself, under the keys here. It is read for counts, drawings and
hardware schedules and changes no geometry.
"""

KIND_ITEMS = [
    ('AUTO', "From Pull Model", "Pull or knob, read from the pull model on this front"),
    ('PULL', "Pull", "Count as a pull"),
    ('KNOB', "Knob", "Count as a knob"),
    ('DECORATIVE', "Decorative", "Decorative hardware with its own manufacturer, SKU and drilling"),
]

KIND_KEY = 'HARDWARE_KIND'
# A decorative front's spec: manufacturer, SKU, description, drilling.
SPEC_KEYS = ('HARDWARE_MANUFACTURER', 'HARDWARE_SKU',
             'HARDWARE_DESCRIPTION', 'HARDWARE_DRILLING')


def takes_hardware(front):
    """A frameless door, drawer or pullout front (a false front opens
    nothing)."""
    return bool(front is not None and front.get('IS_CABINET_FRONT')
                and not front.get('False Front'))


def kind(front):
    return str(front.get(KIND_KEY, '') or 'AUTO')


def spec(front):
    """``(manufacturer, sku, description, drilling)`` of a decorative
    front, else None."""
    if kind(front) != 'DECORATIVE':
        return None
    return tuple(str(front.get(key, '') or '').strip() for key in SPEC_KEYS)


def set_hardware(front, kind_id, values=("", "", "", "")):
    """Only a decorative front keeps a spec, so a stale SKU is never
    counted after it goes back to a pull or knob."""
    if kind_id == 'AUTO':
        front.pop(KIND_KEY, None)
    else:
        front[KIND_KEY] = kind_id
    for key, value in zip(SPEC_KEYS, values):
        value = str(value or '').strip()
        if kind_id == 'DECORATIVE' and value:
            front[key] = value
        else:
            front.pop(key, None)
