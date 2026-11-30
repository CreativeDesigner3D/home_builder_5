import bpy
import math
import os
from mathutils import Vector, Matrix, Euler
from . import hb_annotation_defaults
from . import hb_types
from . import units

# =============================================================================
# DETAIL VIEW CLASS
# =============================================================================

class DetailView:
    """Class for 2D detail drawings - CAD detail views."""
    
    scene: bpy.types.Scene = None
    
    def __init__(self, scene=None):
        if scene:
            self.scene = scene
    
    @staticmethod
    def get_all_detail_views():
        """Return all scenes tagged as detail views."""
        views = []
        for scene in bpy.data.scenes:
            if scene.get('IS_DETAIL_VIEW'):
                views.append(scene)
        return views
    
    def create(self, name: str = "Detail") -> bpy.types.Scene:
        """Create a new detail scene for 2D drawing."""
        # Store original scene's units and tool settings
        original_scene = bpy.context.scene
        
        # Store unit settings
        unit_system = original_scene.unit_settings.system
        unit_scale = original_scene.unit_settings.scale_length
        unit_length = original_scene.unit_settings.length_unit
        
        # Store tool settings (snapping)
        tool_settings = bpy.context.tool_settings
        snap_elements = set(tool_settings.snap_elements)
        use_snap = tool_settings.use_snap
        
        # Generate unique name
        base_name = name
        counter = 1
        while base_name in bpy.data.scenes:
            base_name = f"{name} {counter}"
            counter += 1
        
        from . import hb_utils
        
        # Save view state if currently in a room scene
        original_scene = bpy.context.scene
        if hb_utils.is_room_scene(original_scene):
            hb_utils.save_view_state(original_scene)
        
        # Create new scene
        self.scene = bpy.data.scenes.new(base_name)
        self.scene['IS_DETAIL_VIEW'] = True
        bpy.context.window.scene = self.scene
        
        # Copy unit settings to new scene
        self.scene.unit_settings.system = unit_system
        self.scene.unit_settings.scale_length = unit_scale
        self.scene.unit_settings.length_unit = unit_length

        # Inherit the active product library (Face Frame / Frameless /
        # Closet) from the source scene. 
        _src_hb = getattr(original_scene, "home_builder", None)
        _new_hb = getattr(self.scene, "home_builder", None)
        if _src_hb is not None and _new_hb is not None:
            _new_hb.product_tab = _src_hb.product_tab
        
        # Copy snap settings
        new_tool_settings = bpy.context.tool_settings
        new_tool_settings.snap_elements = snap_elements
        new_tool_settings.use_snap = use_snap
        
        # Set up 2D workspace view
        self._setup_2d_view()
        
        return self.scene
    
    
    def _setup_2d_view(self):
        """Configure viewport for 2D drawing."""
        from . import hb_utils
        
        # Set viewport to top-down orthographic
        hb_utils.set_top_down_view()
        
        # Set shading options
        for area in bpy.context.screen.areas:
            if area.type == 'VIEW_3D':
                for space in area.spaces:
                    if space.type == 'VIEW_3D':
                        space.shading.type = 'SOLID'
                        space.shading.color_type = 'OBJECT'
                        break


# =============================================================================
# LINE GEOMETRY TYPE
# =============================================================================

class GeoNodeLine(hb_types.GeoNodeObject):
    """Simple 2D line using a curve object."""
    
    def create(self, name: str = "Line"):
        """Create a line as a simple curve."""
        # Create curve data
        curve = bpy.data.curves.new(name, 'CURVE')
        curve.dimensions = '2D'
        
        # Create a spline
        spline = curve.splines.new('POLY')
        spline.points.add(1)  # Start with 2 points (0,0) to (1,0)
        spline.points[0].co = (0, 0, 0, 1)
        spline.points[1].co = (1, 0, 0, 1)
        
        # Create object
        self.obj = bpy.data.objects.new(name, curve)
        self.obj['IS_DETAIL_LINE'] = True
        self.obj['IS_2D_ANNOTATION'] = True
        self.obj.color = (0, 0, 0, 1)  # Black line
        
        # Link to scene
        bpy.context.scene.collection.objects.link(self.obj)
        
        # Create black material
        mat = bpy.data.materials.new(f"{name}_Mat")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0, 0, 0, 1)
        curve.materials.append(mat)

        # Set bevel for line thickness
        curve.bevel_depth = 0.002  # Small line thickness

        return self.obj
    
    def set_points(self, start: Vector, end: Vector):
        """Set the start and end points of the line."""
        if self.obj and self.obj.type == 'CURVE':
            spline = self.obj.data.splines[0]
            spline.points[0].co = (start.x, start.y, start.z, 1)
            spline.points[1].co = (end.x, end.y, end.z, 1)
    
    def get_length(self) -> float:
        """Get the length of the line."""
        if self.obj and self.obj.type == 'CURVE':
            spline = self.obj.data.splines[0]
            p0 = Vector(spline.points[0].co[:3])
            p1 = Vector(spline.points[1].co[:3])
            return (p1 - p0).length
        return 0.0


class GeoNodePolyline(hb_types.GeoNodeObject):
    """Multi-segment polyline for complex shapes."""
    
    def create(self, name: str = "Polyline"):
        """Create a polyline as a curve with multiple points."""

        # Get annotation settings from scene
        hb_scene = bpy.context.scene.home_builder
        line_thickness = hb_scene.annotation_line_thickness
        line_color = tuple(hb_scene.annotation_line_color) + (1.0,)

        curve = bpy.data.curves.new(name, 'CURVE')
        curve.dimensions = '2D'
        
        # Create initial spline with one point
        spline = curve.splines.new('POLY')
        spline.points[0].co = (0, 0, 0, 1)
        
        # Create object
        self.obj = bpy.data.objects.new(name, curve)
        self.obj['IS_DETAIL_POLYLINE'] = True
        self.obj['IS_2D_ANNOTATION'] = True
        self.obj.color = line_color
        
        bpy.context.scene.collection.objects.link(self.obj)
        
        # Create material
        mat = bpy.data.materials.new(f"{name}_Mat")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = line_color
        curve.materials.append(mat)
        
        curve.bevel_depth = line_thickness
        
        return self.obj
    
    def add_point(self, point: Vector):
        """Add a point to the polyline.
        
        Converts world coordinates to local coordinates based on object's matrix.
        """
        if self.obj and self.obj.type == 'CURVE':
            spline = self.obj.data.splines[0]
            spline.points.add(1)
            idx = len(spline.points) - 1
            # Convert world to local coordinates
            local_point = self.obj.matrix_world.inverted() @ point
            spline.points[idx].co = (local_point.x, local_point.y, local_point.z, 1)
    
    def set_point(self, index: int, point: Vector):
        """Set a specific point in the polyline.
        
        Converts world coordinates to local coordinates based on object's matrix.
        """
        if self.obj and self.obj.type == 'CURVE':
            spline = self.obj.data.splines[0]
            if 0 <= index < len(spline.points):
                # Convert world to local coordinates
                local_point = self.obj.matrix_world.inverted() @ point
                spline.points[index].co = (local_point.x, local_point.y, local_point.z, 1)
    
    def close(self):
        """Close the polyline to form a closed shape."""
        if self.obj and self.obj.type == 'CURVE':
            self.obj.data.splines[0].use_cyclic_u = True


class GeoNodeCircle(hb_types.GeoNodeObject):
    """Circle shape for 2D details."""
    
    SEGMENTS = 32  # Number of segments for smooth circle
    
    def create(self, name: str = "Circle", radius: float = 1.0):
        """Create a circle as a closed curve."""
        import math
        
        # Create curve data
        curve_data = bpy.data.curves.new(name, 'CURVE')
        curve_data.dimensions = '2D'
        
        # Create object
        self.obj = bpy.data.objects.new(name, curve_data)
        self.obj['IS_DETAIL_CIRCLE'] = True
        self.obj['IS_2D_ANNOTATION'] = True
        self.obj.color = (0, 0, 0, 1)
        
        bpy.context.scene.collection.objects.link(self.obj)
        
        # Create circular spline
        spline = curve_data.splines.new('POLY')
        spline.points.add(self.SEGMENTS - 1)  # Already has 1 point
        
        # Set points in a circle at the given radius
        for i in range(self.SEGMENTS):
            angle = 2 * math.pi * i / self.SEGMENTS
            x = radius * math.cos(angle)
            y = radius * math.sin(angle)
            spline.points[i].co = (x, y, 0, 1)
        
        # Close the circle
        spline.use_cyclic_u = True
        
        # Set up material (black line) - match GeoNodeLine approach
        mat = bpy.data.materials.new(f"{name}_Mat")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0, 0, 0, 1)
        curve_data.materials.append(mat)
        
        # Set bevel for line thickness
        curve_data.bevel_depth = 0.002
        
        # Store radius for later reference
        self._radius = radius
        
        return self.obj
    
    def set_radius(self, radius: float):
        """Set the circle radius by updating all points."""
        import math
        
        if self.obj and self.obj.type == 'CURVE':
            spline = self.obj.data.splines[0]
            for i in range(len(spline.points)):
                angle = 2 * math.pi * i / len(spline.points)
                x = radius * math.cos(angle)
                y = radius * math.sin(angle)
                spline.points[i].co = (x, y, 0, 1)
            self._radius = radius
    
    def set_center(self, center):
        """Set the circle center location (uses full 3D coordinates)."""
        if self.obj:
            self.obj.location = (center[0], center[1], center[2] if len(center) > 2 else 0)
    
    def get_radius(self) -> float:
        """Get the current radius."""
        return getattr(self, '_radius', 1.0)

# =============================================================================
# LABEL TEXT STYLING - shared font / color resolution
# =============================================================================

# Shared material for all annotation / label text. One datablock keeps a
# per-recalc label rebuild from accumulating orphaned materials, and a
# single color edit updates every label at once.
_LABEL_MAT_NAME = "HB Label Text"


def _find_calibri():
    """Locate calibri.ttf in the Windows font directories. Returns the
    first existing path, or None on non-Windows / if Calibri is gone.
    """
    candidates = []
    windir = os.environ.get('WINDIR')
    if windir:
        candidates.append(os.path.join(windir, 'Fonts', 'calibri.ttf'))
    local = os.environ.get('LOCALAPPDATA')
    if local:
        candidates.append(os.path.join(
            local, 'Microsoft', 'Windows', 'Fonts', 'calibri.ttf'))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def get_label_font(scene):
    """Resolve the font for annotation / label text.

    home_builder.annotation_font wins when the user has set one. With no
    font set, Calibri is loaded from the system font directory -
    load(check_existing=True) reuses an already-loaded datablock instead
    of duplicating it. When Calibri isn't available (non-Windows, or
    uninstalled) None is returned and the caller leaves the FONT curve's
    default Bfont in place.
    """
    hb = getattr(scene, 'home_builder', None)
    if hb is not None and hb.annotation_font is not None:
        return hb.annotation_font
    path = _find_calibri()
    if path is not None:
        try:
            return bpy.data.fonts.load(path, check_existing=True)
        except RuntimeError:
            pass
    return None


# How font files name their bold, italic and bold-italic cuts. Checked
# against the regular font's own folder, so styled annotation text stays
# in the same typeface the rest of the drawing is set in.
_BOLD_FILE_PATTERNS = ('{stem}b{ext}', '{stem}bd{ext}', '{stem}-Bold{ext}',
                       '{stem}Bold{ext}', '{stem}_Bold{ext}', '{stem}-bd{ext}')
_ITALIC_FILE_PATTERNS = ('{stem}i{ext}', '{stem}-Italic{ext}',
                         '{stem}Italic{ext}', '{stem}_Italic{ext}',
                         '{stem}-It{ext}')
_BOLD_ITALIC_FILE_PATTERNS = ('{stem}z{ext}', '{stem}bi{ext}',
                              '{stem}-BoldItalic{ext}',
                              '{stem}BoldItalic{ext}',
                              '{stem}_BoldItalic{ext}', '{stem}-BdIt{ext}')
_STYLE_FILE_PATTERNS = {
    'BOLD': _BOLD_FILE_PATTERNS,
    'ITALIC': _ITALIC_FILE_PATTERNS,
    'BOLD_ITALIC': _BOLD_ITALIC_FILE_PATTERNS,
}


def _find_style_sibling(path, style):
    """Locate the given cut ('BOLD', 'ITALIC', 'BOLD_ITALIC') of a font
    file next to the regular one."""
    if not path:
        return None
    folder, filename = os.path.split(path)
    stem, ext = os.path.splitext(filename)
    for pattern in _STYLE_FILE_PATTERNS[style]:
        candidate = os.path.join(folder, pattern.format(stem=stem, ext=ext))
        if os.path.exists(candidate):
            return candidate
    return None


def _find_bold_sibling(path):
    """Locate the bold cut of a font file next to the regular one."""
    return _find_style_sibling(path, 'BOLD')


def _find_calibri_bold():
    """calibrib.ttf in the Windows font directories, or None."""
    calibri = _find_calibri()
    return _find_bold_sibling(calibri) if calibri else None


def get_label_style_font(scene, style):
    """Resolve the bold / italic / bold-italic companion of the
    annotation font.

    Blender draws a styled character from the text data's font_bold,
    font_italic or font_bold_italic slot, which start out holding the
    built-in Bfont - so a style only reads once a real face is loaded
    into its slot. The annotation font's own cut is preferred; Calibri's
    is the fallback, which is what the default (Calibri) annotation text
    wants anyway. Returns None when the machine has no such face, and
    the caller leaves the text unstyled rather than swapping in the
    built-in font.
    """
    regular = get_label_font(scene)
    path = None
    if regular is not None and regular.filepath:
        path = _find_style_sibling(
            os.path.abspath(bpy.path.abspath(regular.filepath)), style)
    if path is None:
        calibri = _find_calibri()
        path = _find_style_sibling(calibri, style) if calibri else None
    if path is None:
        return None
    try:
        return bpy.data.fonts.load(path, check_existing=True)
    except RuntimeError:
        return None


def get_label_bold_font(scene):
    """Bold companion of the annotation font (see get_label_style_font)."""
    return get_label_style_font(scene, 'BOLD')


def get_label_italic_font(scene):
    """Italic companion of the annotation font."""
    return get_label_style_font(scene, 'ITALIC')


def get_label_bold_italic_font(scene):
    """Bold-italic companion of the annotation font."""
    return get_label_style_font(scene, 'BOLD_ITALIC')


def load_text_style_fonts(text_data, scene):
    """Fill a FONT curve's bold, italic and bold-italic slots with the
    annotation font's own cuts, so any character set bold and/or italic
    draws in the same typeface. Slots with no cut on this machine keep
    what they hold. Returns the set of styles that could not be found."""
    missing = set()
    for style, attr in (('BOLD', 'font_bold'), ('ITALIC', 'font_italic'),
                        ('BOLD_ITALIC', 'font_bold_italic')):
        font = get_label_style_font(scene, style)
        if font is None:
            missing.add(style)
        elif getattr(text_data, attr) is not font:
            setattr(text_data, attr, font)
    return missing


def _is_builtin_font(font):
    return font is None or font.filepath in ('', '<builtin>')


def fill_annotation_style_slots(scene=None):
    """Give every annotation text whose bold / italic slots still hold
    the built-in font the annotation font's own cuts. Slots holding a
    real face are left alone. For files saved before text styles loaded
    those cuts up front. Returns how many texts changed."""
    scene = scene or bpy.context.scene
    if scene is None:
        return 0
    attrs = ('font_bold', 'font_italic', 'font_bold_italic')
    styles = {}
    changed = 0
    curves = {o.data for o in bpy.data.objects
              if o.type == 'FONT'
              and (o.get('IS_2D_ANNOTATION') or o.get('IS_DETAIL_TEXT'))}
    for curve in curves:
        if curve.library is not None:
            continue
        if not any(_is_builtin_font(getattr(curve, a)) for a in attrs):
            continue
        done = False
        for style, attr in (('BOLD', 'font_bold'), ('ITALIC', 'font_italic'),
                            ('BOLD_ITALIC', 'font_bold_italic')):
            if not _is_builtin_font(getattr(curve, attr)):
                continue
            if style not in styles:
                styles[style] = get_label_style_font(scene, style)
            if styles[style] is not None:
                setattr(curve, attr, styles[style])
                done = True
        changed += done
    return changed


def apply_label_style(text_obj, scene):
    """Apply the resolved annotation font and color to a FONT object.

    Font comes from get_label_font (user preference -> Calibri ->
    Bfont). Color comes from home_builder.annotation_text_color, written
    to both the object color and a shared Principled material so the
    text reads correctly in every shading mode.
    """
    if text_obj is None or text_obj.type != 'FONT':
        return

    font = get_label_font(scene)
    if font is not None:
        text_obj.data.font = font
    # Bold / italic from any button (the text menu, Ctrl+B in edit mode,
    # the Font panel) only flags characters; the face comes from these
    # slots, which otherwise hold the larger built-in font.
    load_text_style_fonts(text_obj.data, scene)

    hb = getattr(scene, 'home_builder', None)
    if hb is not None:
        color = tuple(hb.annotation_text_color) + (1.0,)
    else:
        color = (0.0, 0.0, 0.0, 1.0)
    text_obj.color = color

    mat = bpy.data.materials.get(_LABEL_MAT_NAME)
    if mat is None:
        mat = bpy.data.materials.new(_LABEL_MAT_NAME)
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = color
    if mat.name not in (m.name for m in text_obj.data.materials if m):
        text_obj.data.materials.append(mat)


class GeoNodeText(hb_types.GeoNodeObject):
    """Text annotation for 2D details."""
    
    def create(self, name: str = "Text", text: str = "Text", size: float = 0.05):
        """Create a text object."""
        # Create font/text data
        text_data = bpy.data.curves.new(name, 'FONT')
        text_data.body = text
        text_data.size = size
        text_data.align_x = 'LEFT'
        text_data.align_y = 'BOTTOM'
        text_data.space_line = hb_annotation_defaults.text_line_spacing()
        
        # Create object
        self.obj = bpy.data.objects.new(name, text_data)
        self.obj['IS_DETAIL_TEXT'] = True
        self.obj['IS_2D_ANNOTATION'] = True

        bpy.context.scene.collection.objects.link(self.obj)

        # Resolved annotation font + color (Calibri by default).
        apply_label_style(self.obj, bpy.context.scene)

        # Set extrude for visibility (thin 3D text)
        text_data.extrude = 0.001
        
        return self.obj
    
    def set_text(self, text: str):
        """Set the text content."""
        if self.obj and self.obj.type == 'FONT':
            self.obj.data.body = text
    
    def get_text(self) -> str:
        """Get the current text content."""
        if self.obj and self.obj.type == 'FONT':
            return self.obj.data.body
        return ""
    
    def set_size(self, size: float):
        """Set the text size."""
        if self.obj and self.obj.type == 'FONT':
            self.obj.data.size = size
    
    def set_location(self, location):
        """Set the text location."""
        if self.obj:
            self.obj.location = (location[0], location[1], 0)
    
    def set_alignment(self, align_x: str = 'LEFT', align_y: str = 'BOTTOM'):
        """Set text alignment. 
        align_x: 'LEFT', 'CENTER', 'RIGHT', 'JUSTIFY', 'FLUSH'
        align_y: 'TOP', 'TOP_BASELINE', 'CENTER', 'BOTTOM_BASELINE', 'BOTTOM'
        """
        if self.obj and self.obj.type == 'FONT':
            self.obj.data.align_x = align_x
            self.obj.data.align_y = align_y
