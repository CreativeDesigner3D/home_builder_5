"""Drawings made straight from the model.

A drawing set is data (sheets.py): sheets of placed views. Each view
kind (views.py) reads the model into a Drawing (drawing.py), a record
of drawing calls. One record serves the PDF (hb_pdf) and the viewport
(gpu_painter.py, preview.py), so no scene, instance, dimension or text
object is made for a sheet, and what is previewed is what prints.

What one part of the set is drawn from is a source (scope.py): a room
scene, or a room on one level of a house.

Another add-on can build on the set through these, and only these:

    views.register_view_kind(kind, resolver)      a kind of view
    sheets.register_sheet_furniture(fn)           border and title block
    sheets.register_set_extension(fn)             sheets added to a room's set
    scope.register_source_provider(fn)            sources of its own: sheets
                                                  for a level, or the house
    scope.Source, scope.active, scope.objects,    reading one source alone
    scope.room_walls
    sheets.project_sources, sheets.compose_project, sheets.write_pdf,
    sheets.set_index
    iso.draw_view(context, C, span, names, ...)    any objects seen square
                                                  on, hidden lines hidden;
                                                  near= cuts it as a section

A sheet may carry a 'name' for the page list, a 'paper' size (width,
height in points) and a 'label' (A1.1) its views' bubbles show in place
of its page number; sheets.set_index() lists the whole set while it is
composed, for a cover sheet. A view drawing whose info has a 'title' (and
'scale', 'mark') is titled on its sheet. Sheet furniture may return None
to leave a sheet to the furniture registered before it.

API_VERSION says which of them are here: the first number changes when
one of them changes in a way that breaks a caller, the second when one
is added.
"""

from . import preview, views

API_VERSION = (1, 6)


def register():
    views.register()
    preview.register()


def unregister():
    preview.unregister()
    views.unregister()
