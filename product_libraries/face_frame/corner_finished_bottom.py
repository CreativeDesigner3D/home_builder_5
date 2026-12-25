"""Finished bottom of a corner upper (pie cut or diagonal).

One finish panel in the shape of the cabinet's own carcass bottom: it
takes the bottom's size and every cut the bottom carries, so it follows
the arms, the angled face, the scribes and a clipped back. The LED route
runs parallel to the front edge, turning the inside corner of a pie cut.
No render light is built in it.
"""
import math

import bpy

from ... import hb_utils
from ...units import inch
from ..frameless.types_frameless import CabinetPart
from . import types_face_frame as ff
from .solver_face_frame import FINISHED_BOTTOM_SPECS

KEY = 'CORNER'
_BOTTOM_ROLE = 'CORNER_BOTTOM'
_ROUTE_MOD = 'FB LED Route'
_NOTCH_MOD = 'Front Notch'
_ROLES = (ff.PART_ROLE_FINISHED_BOTTOM, ff.PART_ROLE_FB_LED_CUTTER)


def _child(root, role):
    return next((c for c in root.children
                 if c.get('hb_part_role') == role), None)


def _inputs(mod):
    """{name: identifier} of a node modifier's value inputs (materials
    belong to the finish pass)."""
    out = {}
    for item in mod.node_group.interface.items_tree:
        if (getattr(item, 'in_out', '') == 'INPUT'
                and item.socket_type not in ('NodeSocketGeometry',
                                             'NodeSocketMaterial')):
            out[item.name] = item.identifier
    return out


def _read(mod, name):
    return hb_utils.get_gn_input(mod, _inputs(mod)[name])


def _copy_inputs(src, dst):
    names = _inputs(dst)
    for name, ident in _inputs(src).items():
        if name in names:
            hb_utils.set_gn_input(dst, names[name],
                                  hb_utils.get_gn_input(src, ident))


def _new_panel(root, bottom):
    part = CabinetPart()
    part.create('Finished Bottom')
    panel = part.obj
    panel.parent = root
    panel['hb_part_role'] = ff.PART_ROLE_FINISHED_BOTTOM
    panel['hb_fb_key'] = KEY
    panel['CABINET_PART'] = True
    if bottom.modifiers.get(_NOTCH_MOD) is not None:
        part.add_part_modifier('CPM_CORNERNOTCH', _NOTCH_MOD)
    return panel


def _copy_cuts(bottom, panel):
    """The panel's size and cuts, off the carcass bottom."""
    for src in bottom.modifiers:
        dst = panel.modifiers.get(src.name)
        if src.type == 'BOOLEAN':
            if dst is None:
                dst = panel.modifiers.new(name=src.name, type='BOOLEAN')
                dst.operation = src.operation
                dst.solver = src.solver
            if dst.object is not src.object:
                dst.object = src.object
        elif src.type == 'NODES' and src.node_group:
            if src.name == bottom.home_builder.mod_name:
                dst = panel.modifiers.get(panel.home_builder.mod_name)
            if dst is None:
                continue
            _copy_inputs(src, dst)
        else:
            continue
        dst.show_viewport = src.show_viewport
        dst.show_render = src.show_render


def _route_outline(cab, bottom, inset, width):
    """The route's outline in cabinet XY, run past both ends."""
    over = inch(1.0)
    reach_x, reach_y = cab.width + over, cab.depth + over
    if cab.corner_type == 'DIAGONAL':
        ax, ay = cab.left_depth, -cab.depth
        bx, by = cab.width, -cab.right_depth
        run = math.hypot(bx - ax, by - ay)
        ux, uy = (bx - ax) / run, (by - ay) / run
        nx, ny = -uy, ux                    # toward the wall corner
        # The line runs along the frame's front; the panel's own front
        # edge, which the inset is measured from, is at its back.
        near = cab.face_frame_thickness + inset
        long = cab.width + cab.depth

        def at(along, back):
            return (ax + ux * along + nx * back, ay + uy * along + ny * back)
        return [at(-long, near), at(run + long, near),
                at(run + long, near + width), at(-long, near + width)]
    notch = bottom.modifiers[_NOTCH_MOD]
    main = bottom.modifiers[bottom.home_builder.mod_name]
    # Length runs along -Y, Width along +X; the notch eats the front.
    x = _read(main, 'Width') - _read(notch, 'Y') - inset
    y = -(_read(main, 'Length') - _read(notch, 'X')) + inset
    return [(x, -reach_y), (x, y), (reach_x, y), (reach_x, y + width),
            (x - width, y + width), (x - width, -reach_y)]


def _sync_route(root, cab, bottom, panel, z0, t_fin):
    mod = panel.modifiers.get(_ROUTE_MOD)
    cutter = _child(root, ff.PART_ROLE_FB_LED_CUTTER)
    if not cab.finished_bottom_led_route:
        if mod is not None:
            panel.modifiers.remove(mod)
        if cutter is not None:
            bpy.data.objects.remove(cutter, do_unlink=True)
        return
    if cutter is None:
        cutter = hb_utils.new_object(
            'FB LED Route Cutter', bpy.data.meshes.new('FB LED Route Cutter'))
        for coll in root.users_collection:
            coll.objects.link(cutter)
        cutter.parent = root
        cutter['hb_part_role'] = ff.PART_ROLE_FB_LED_CUTTER
        cutter['hb_fb_key'] = KEY
        cutter['IS_CUTTING_OBJ'] = True
        cutter.hide_viewport = True
        cutter.hide_render = True
    # At least 1/16" of the panel stays above the route.
    depth = min(cab.finished_bottom_route_depth,
                max(t_fin - inch(0.0625), inch(0.03125)))
    outline = _route_outline(cab, bottom, cab.finished_bottom_route_inset,
                             cab.finished_bottom_route_width)
    n = len(outline)
    low, high = z0 - 0.003, z0 + depth
    verts = ([(x, y, low) for x, y in outline]
             + [(x, y, high) for x, y in outline])
    area = sum(outline[i][0] * outline[(i + 1) % n][1]
               - outline[(i + 1) % n][0] * outline[i][1] for i in range(n))
    ring = list(range(n))
    faces = [tuple(reversed(ring)), tuple(i + n for i in ring)] + [
        (i, (i + 1) % n, (i + 1) % n + n, i + n) for i in ring]
    if area < 0.0:
        faces = [tuple(reversed(f)) for f in faces]
    mesh = cutter.data
    mesh.clear_geometry()
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    if mod is None:
        mod = panel.modifiers.new(name=_ROUTE_MOD, type='BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.solver = 'EXACT'
    # Route walls show the finish carried on the cutter.
    mod.material_mode = 'TRANSFER'
    if mod.object is not cutter:
        mod.object = cutter


def reconcile(root, cabinet_type):
    """Build, size or remove the finish panel under a corner upper."""
    cab = root.face_frame_cabinet
    spec = FINISHED_BOTTOM_SPECS.get(cab.finished_bottom_type)
    bottom = _child(root, _BOTTOM_ROLE)
    if (spec is None or cabinet_type != 'UPPER' or bottom is None
            or cab.corner_remove_bottom):
        for role in _ROLES:
            old = _child(root, role)
            if old is not None:
                bpy.data.objects.remove(old, do_unlink=True)
        return
    t_fin, flush = spec
    panel = _child(root, ff.PART_ROLE_FINISHED_BOTTOM)
    if panel is None:
        panel = _new_panel(root, bottom)
    if cab.finished_bottom_loose:
        panel[ff.TOE_KICK_VALANCE_LOOSE_KEY] = True
    elif ff.TOE_KICK_VALANCE_LOOSE_KEY in panel:
        del panel[ff.TOE_KICK_VALANCE_LOOSE_KEY]
    if panel.get('IS_MANUAL_PART'):
        return
    # Flush sits at the bottom of the rail, which is the cabinet's own
    # bottom; otherwise the panel hangs from the carcass bottom.
    z0 = 0.0 if flush else bottom.location.z - t_fin
    _copy_cuts(bottom, panel)
    main = panel.modifiers[panel.home_builder.mod_name]
    hb_utils.set_gn_input(main, _inputs(main)['Thickness'], t_fin)
    panel.rotation_euler = bottom.rotation_euler
    panel.location = (bottom.location.x, bottom.location.y, z0)
    _sync_route(root, cab, bottom, panel, z0, t_fin)
