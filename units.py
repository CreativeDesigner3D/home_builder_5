def inch(value):
    """ Converts inch to meter
    """
    return value * 0.0254

def feet(value):
    """ Converts feet to meter
    """
    return value * 0.3048

def millimeter(value):
    """ Converts millimeter to meter
    """
    return value * .001

def centimeter(value):
    """ Converts centimeter to meter
    """
    return value * .01

def meter_to_inch(value):
    """ Converts meter to inch
    """
    return round(value * 39.3701,6)

def meter_to_millimeter(meter):
    """ Converts meter to millimeter
    """
    return meter * 1000

def meter_to_feet(meter):
    """ Converts meter to feet
    """
    return round(meter * 3.28084,6)

def round_to_sixteenth(value):
    """Round a value to the nearest 1/16 (0.0625)."""
    return round(value * 16) / 16

def format_number(value):
    """Format a number, removing unnecessary trailing zeros."""
    # Round to 5 decimal places to clean up floating point noise (enough
    # to keep a 1/32" value whole: 0.03125)
    rounded = round(value, 5)
    # Format and strip trailing zeros
    if rounded == int(rounded):
        return str(int(rounded))
    else:
        return f"{rounded:.5f}".rstrip('0').rstrip('.')

def copy_unit_settings(source, target):
    """Give the scene ``target`` the units of the scene ``source``. Setting
    a scene's unit system makes Blender reset the length unit of the scene
    on screen, whichever scene was set, so that one gets its own back."""
    import bpy
    src, dst = source.unit_settings, target.unit_settings
    system, scale, length = src.system, src.scale_length, src.length_unit
    current = getattr(bpy.context, 'scene', None)
    keep = current.unit_settings.length_unit if current is not None else None
    dst.system = system
    if current is not None and current.unit_settings.length_unit != keep:
        current.unit_settings.length_unit = keep
    dst.scale_length = scale
    dst.length_unit = length

def unit_to_string(unit_settings, value, step=16, exact=False, places=4):
    """``step``: inch values round to the nearest 1/step". ``exact``: a
    value off that grid (an equal three-way split) keeps its real size,
    to ``places`` (the four the drawings show), instead of rounding."""
    if unit_settings.system == 'METRIC':
        if unit_settings.length_unit == 'METERS':
            return format_number(round(value, 3)) + "m"
        else:
            return format_number(round(meter_to_millimeter(value), 2)) + "mm"
    elif unit_settings.system == 'IMPERIAL':
        if unit_settings.length_unit == 'FEET':
            return format_number(round(meter_to_feet(value), 2)) + "'"
        else:
            # Round to nearest 1/16" for clean cabinet dimensions
            inches = meter_to_inch(value)
            if step == 16:
                rounded_inches = round_to_sixteenth(inches)
            else:
                rounded_inches = round(inches * step) / step
            if exact and abs(inches - rounded_inches) > 0.001:
                rounded_inches = round(value / 0.0254, places)
            return format_number(rounded_inches) + '"'
    else:
        return format_number(round(value, 4))    