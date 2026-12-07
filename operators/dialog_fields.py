"""A right-click dialog's options, as fields on the inspector.

Many settings live only in a properties dialog: the operator reads them
off the part when it opens, draws them, and writes them back. This puts
the same options on the page of what is picked. The dialog's own invoke
is run against a stand-in for the operator to read the values, its own
draw against a stand-in layout to learn which options apply and what
they are called, and a changed field runs the dialog's own update and
execute -- so the page and the dialog can never disagree.

Only a dialog registered here is ever read this way. One may be
registered when its invoke changes nothing in the file, its values say
what the part IS (not how far to move it from here), and running its
execute for a single change is safe. A dialog that adds, deletes or acts
on the whole room stays a command.
"""
import time

import bpy

from . import prop_proxy


SCHEMA_PREFIX = 'DIALOG:'
CACHE_SECONDS = 0.25


class Spec:
    """One dialog: how its changes are applied and which options show.

    `apply` is the method run after a change ('execute', or 'check' for
    a dialog that applies as it is edited). `only` / `skip` name the
    options shown / left out. `labels` renames an option; a callable
    gets the index of a vector's item. `when(obj)` is a further test for
    showing it at all. `before(dialog, prop)` runs after the value is
    set and before it is applied, for options that depend on each
    other. `ways` names the options that say how the next change is made
    rather than what the part is (both doors of a pair, or this one):
    the dialog forgets them as it closes, so they are kept here
    while that part is picked. `keeps` are kept the same way but applied
    as well: a switch that alone changes nothing (full width off, before
    a width is typed) and would read straight back."""

    def __init__(self, op_id, label, kwargs=None, apply='execute', only=None,
                 skip=(), labels=None, when=None, before=None,
                 ways=(), keeps=()):
        self.op_id = op_id
        self.label = label
        self.kwargs = dict(kwargs or {})
        self.apply = apply
        self.only = only
        self.skip = frozenset(skip)
        self.labels = dict(labels or {})
        self.when = when
        self.before = before
        self.ways = ('', {})    # part name, {option: value kept}
        self.way_names = frozenset(ways)
        self.keep_names = frozenset(keeps)


_specs = {}             # key -> Spec
_cache = {}             # key -> (object name, time, {option: value})


def register(key, op_id, label, **options):
    _specs[key] = Spec(op_id, label, **options)
    prop_proxy.unregister(SCHEMA_PREFIX + key)


def unregister(*keys):
    for key in keys:
        _specs.pop(key, None)
        _cache.pop(key, None)
        prop_proxy.unregister(SCHEMA_PREFIX + key)


# ---- Standing in for the operator -------------------------------------------

def _op_class(op_id):
    mod, name = op_id.split('.', 1)
    return getattr(bpy.types, "%s_OT_%s" % (mod.upper(), name), None)


def _declared(cls):
    """{option: (kind name, keywords)} the operator declares."""
    out = {}
    for base in reversed(cls.__mro__):
        for name, deferred in base.__dict__.get('__annotations__', {}).items():
            keywords = getattr(deferred, 'keywords', None)
            fn = getattr(deferred, 'function', None)
            if keywords is not None and fn is not None:
                out[name] = (fn.__name__, keywords)
    return out


_BLANK = {'FloatProperty': 0.0, 'IntProperty': 0, 'BoolProperty': False,
          'StringProperty': "", 'EnumProperty': ""}


def _default(kind, keywords):
    if kind.endswith('VectorProperty'):
        size = int(keywords.get('size', 3))
        blank = {'Float': 0.0, 'Int': 0, 'Bool': False}[
            kind[:-len('VectorProperty')]]
        return list(keywords.get('default', (blank,) * size))
    if 'default' in keywords:
        return keywords['default']
    if kind == 'EnumProperty' and not callable(keywords.get('items')):
        items = keywords.get('items') or ()
        return items[0][0] if items else ""
    return _BLANK.get(kind, None)


def _alive(obj):
    try:
        return bool(obj.name)
    except ReferenceError:
        return False


class _Windows:
    """context.window_manager while a dialog is read: opening it only
    says that it would have opened."""

    def invoke_props_dialog(self, *_args, **_kwargs):
        return {'RUNNING_MODAL'}

    invoke_props_popup = invoke_props_dialog

    def __getattr__(self, name):
        return getattr(bpy.context.window_manager, name)


class _Context:
    """The context, with the part the page is for as the active object."""

    def __init__(self, obj):
        self._obj = obj
        self.active_object = self.object = obj
        self.window_manager = _Windows()

    @property
    def selected_objects(self):
        picked = list(getattr(bpy.context, 'selected_objects', None) or ())
        if not _alive(self._obj):
            return picked       # rebuilt by the dialog, part way through
        if self._obj not in picked:
            # An edit can end in a region with no selection of its own.
            picked = [o for o in bpy.context.view_layer.objects.selected]
        return picked if self._obj in picked else [self._obj] + picked

    def __getattr__(self, name):
        return getattr(bpy.context, name)


class _Dialog:
    """`self` for the operator's methods: its options as plain values,
    its methods and class values as the class has them."""

    def __init__(self, cls, values):
        self.__dict__['_cls'] = cls
        self.__dict__['layout'] = None
        self.__dict__['bl_label'] = getattr(cls, 'bl_label', "")
        self.__dict__['reports'] = []
        self.__dict__.update(values)

    def report(self, _kinds, text):
        self.reports.append(text)

    def __getattr__(self, name):
        for base in self._cls.__mro__:
            if name in base.__dict__:
                attr = base.__dict__[name]
                return (attr.__get__(self, self._cls)
                        if hasattr(attr, '__get__') else attr)
        raise AttributeError(name)


def _open(spec, obj):
    """(dialog, context) as it would open on `obj`, or None when it
    would not open."""
    cls = _op_class(spec.op_id)
    if cls is None:
        return None
    context = _Context(obj)
    poll = getattr(cls, 'poll', None)
    if 'poll' in cls.__dict__ and not poll(context):
        return None
    values = {name: _default(kind, kw)
              for name, (kind, kw) in _declared(cls).items()}
    values.update(spec.kwargs)
    dialog = _Dialog(cls, values)
    _first_items(dialog, context)
    if 'CANCELLED' in (dialog.invoke(context, None) or ()):
        return None
    if spec.ways[0] == obj.name:
        for name, value in spec.ways[1].items():
            setattr(dialog, name, value)
    _first_items(dialog, context)
    return dialog, context


def _items(dialog, context, name):
    kind, keywords = _declared(dialog._cls)[name]
    items = keywords.get('items') or ()
    if callable(items):
        items = items(dialog, context) or ()
    return [(it[0], it[1]) for it in items if it]


def _first_items(dialog, context):
    """An unset drop-down reads as its first item, as Blender has it."""
    for name, (kind, _kw) in _declared(dialog._cls).items():
        if kind == 'EnumProperty' and not getattr(dialog, name):
            items = _items(dialog, context, name)
            if items and '' not in [i for i, _l in items]:
                setattr(dialog, name, items[0][0])


# ---- Reading and writing an option -------------------------------------------

def _values(key, obj):
    """The dialog's options as it would open now. Held briefly -- a page
    reads each field several times a redraw -- and only as plain values:
    nothing that points into the file is kept."""
    held = _cache.get(key)
    if (held is not None and held[0] == obj.name
            and time.monotonic() - held[1] < CACHE_SECONDS):
        return held[2]
    try:
        opened = _open(_specs[key], obj)
    except Exception as ex:
        print('Home Builder: reading %s failed: %s' % (key, ex))
        opened = None
    if opened is None:
        values = {}
    else:
        dialog = opened[0]
        values = {}
        for name in _declared(dialog._cls):
            value = getattr(dialog, name)
            values[name] = list(value) if isinstance(value, list) else value
    _cache[key] = (obj.name, time.monotonic(), values)
    return values


# A change can rebuild the very part it was made on. The new one is
# followed: it is picked again, so its page stays up, and a drag still
# under way on the old one carries on with it.
_followed = {}          # key -> name of the part that took the last one's place


def _now(key, obj):
    """`obj`, or the part rebuilt in its place, or None."""
    if _alive(obj):
        return obj
    return bpy.data.objects.get(_followed.get(key, ""))


def _note(obj):
    """What finds a part again after a rebuild."""
    return (obj.name, obj.get('hb_part_role'),
            obj.parent.name if obj.parent else "",
            tuple(obj.matrix_world.translation), bool(obj.select_get()),
            bpy.context.view_layer.objects.active == obj)


def _rebuilt(key, note, name, index, value):
    """The part now standing for the one noted: the one of its kind that
    reads what was just set, its own name and place first."""
    old_name, role, parent, place, _picked, _active = note
    if role is None:
        return bpy.data.objects.get(old_name)
    found = [o for o in bpy.context.view_layer.objects
             if o.get('hb_part_role') == role
             and (o.name == old_name
                  or (parent and o.parent and o.parent.name == parent))]
    found.sort(key=lambda o: (o.name != old_name, sum(
        (a - b) ** 2 for a, b in zip(o.matrix_world.translation, place))))
    read = _get(key, name, index)
    for o in found[:8]:
        _cache.clear()
        if not opens_on(key, o):
            continue
        got = read(o)
        if got == value or (isinstance(got, float)
                            and abs(got - value) < 1e-4):
            return o
    return found[0] if found else None


def _follow(key, obj, note, name, index, value):
    if not _alive(obj):
        obj = _rebuilt(key, note, name, index, value)
        _followed[key] = obj.name if obj is not None else ""
    _cache.clear()
    if obj is None or not note[4]:
        return
    try:
        obj.select_set(True)
        if note[5]:
            bpy.context.view_layer.objects.active = obj
    except RuntimeError:
        pass            # not in this view layer


def _get(key, name, index):
    kind, keywords = _declared(_op_class(_specs[key].op_id))[name]
    fallback = _default(kind, keywords)

    def get(obj):
        obj = _now(key, obj)
        value = (_values(key, obj) if obj is not None else {}).get(
            name, fallback)
        if index >= 0:
            try:
                return value[index]
            except (TypeError, IndexError):
                return fallback[index]
        return value
    return get


def _set(key, name, index):
    def set(obj, value):
        spec = _specs[key]
        obj = _now(key, obj)
        if obj is None:
            return
        if name in spec.way_names or name in spec.keep_names:
            kept = spec.ways[1] if spec.ways[0] == obj.name else {}
            spec.ways = (obj.name, {**kept, name: value})
            _cache.clear()
            if name in spec.way_names:
                return
        opened = _open(spec, obj)
        if opened is None:
            return
        note = _note(obj)
        dialog, context = opened
        _kind, keywords = _declared(dialog._cls)[name]
        for bound, pick in (('min', max), ('max', min)):
            if bound in keywords and isinstance(value, (int, float)) \
                    and not isinstance(value, bool):
                value = pick(value, keywords[bound])
        if index >= 0:
            getattr(dialog, name)[index] = value
        else:
            setattr(dialog, name, value)
        try:
            if spec.before is not None:
                spec.before(dialog, name)
            update = keywords.get('update')
            if update is not None:
                update(dialog, context)
            getattr(dialog, spec.apply)(context)
        finally:
            _follow(key, obj, note, name, index, value)
        for text in dialog.reports:
            print('Home Builder: %s: %s' % (spec.label, text))
    return set


class _OptionProp(prop_proxy.Prop):
    """A drop-down whose choices depend on the part: asked for as it is
    drawn, of the part last shown."""

    @property
    def enum_items(self):
        return self._ask() if self._ask is not None else self._fixed

    @enum_items.setter
    def enum_items(self, value):
        self._fixed = value
        self._ask = None


_shown_on = {}          # key -> name of the object last shown


def _ask_items(key, name):
    def ask():
        obj = bpy.data.objects.get(_shown_on.get(key, ""))
        if obj is None:
            return []
        cls = _op_class(_specs[key].op_id)
        try:
            dialog = _Dialog(cls, _values(key, obj))
            items = _items(dialog, _Context(obj), name)
        except Exception:
            return []
        return [prop_proxy._Item(i, label) for i, label in items]
    return ask


def _ident(name, index):
    return name if index < 0 else '%s_%d' % (name, index)


def _schema(key):
    schema = SCHEMA_PREFIX + key
    if schema in prop_proxy._schemas:
        return schema
    props = {}
    for name, (kind, kw) in _declared(_op_class(_specs[key].op_id)).items():
        base = kind.replace('Vector', '').replace('Property', '')
        type_ = {'Float': 'FLOAT', 'Int': 'INT', 'Bool': 'BOOLEAN',
                 'Enum': 'ENUM', 'String': 'STRING'}.get(base)
        if type_ is None:
            continue
        unit = kw.get('unit', 'NONE')
        if kw.get('subtype') == 'DISTANCE':
            unit = 'LENGTH'
        elif kw.get('subtype') == 'ANGLE':
            unit = 'ROTATION'
        indices = (range(int(kw.get('size', 3)))
                   if kind.endswith('VectorProperty') else (-1,))
        for index in indices:
            prop = _OptionProp(
                _get(key, name, index), _set(key, name, index), type=type_,
                unit=unit, precision=kw.get('precision', 3),
                hard_min=kw.get('min', -1e9), hard_max=kw.get('max', 1e9))
            if type_ == 'ENUM':
                prop._ask = _ask_items(key, name)
            props[_ident(name, index)] = prop
    prop_proxy.register(schema, props)
    return schema


# ---- Reading the dialog's draw -----------------------------------------------

class _Layout:
    """A stand-in UILayout: records the options and lines of text drawn,
    knowing which row they share and whether they are greyed out."""

    def __init__(self, out, parent=None, row=None):
        d = self.__dict__
        d['_out'] = out
        d['_parent'] = parent
        d['_row'] = row
        d['enabled'] = True

    def _live(self):
        node = self
        while node is not None:
            if not node.enabled:
                return False
            node = node._parent
        return True

    def row(self, *_a, **_k):
        # A row inside a row is still that line of the dialog.
        return _Layout(self._out, self, self._row or object())

    split = row

    def column(self, *_a, **_k):
        return _Layout(self._out, self, self._row)

    def box(self, *_a, **_k):
        return _Layout(self._out, self, None)

    def prop(self, data, name, text=None, index=-1, **_k):
        if self._live():
            self._out.append(('prop', self._row, data, name, text, index))

    def label(self, text="", icon='NONE', **_k):
        if text:
            self._out.append(('label', self._row, text, icon))

    def separator(self, *_a, **_k):
        pass

    def __setattr__(self, name, value):
        self.__dict__[name] = value

    def __getattr__(self, name):
        # A command, a template, a menu: not an option.
        return lambda *_a, **_k: _Sink()


class _Sink:
    """What a command's button returns: takes whatever is set on it."""


def _rna_kind(data, name):
    try:
        p = data.bl_rna.properties[name]
    except (AttributeError, KeyError):
        return None
    if p.type == 'FLOAT':
        return 'distance' if p.unit == 'LENGTH' else 'number'
    return {'INT': 'number', 'BOOLEAN': 'bool', 'ENUM': 'enum',
            'STRING': 'text'}.get(p.type)


def _own_kind(prop):
    if prop.type == 'FLOAT':
        return 'distance' if prop.unit == 'LENGTH' else 'number'
    return {'INT': 'number', 'BOOLEAN': 'bool', 'ENUM': 'enum',
            'STRING': 'text'}[prop.type]


def _drawn(key, obj):
    """[(field tuple or block, owner or None)] the dialog draws."""
    spec = _specs[key]
    if spec.ways[0] and spec.ways[0] != obj.name:
        spec.ways = ('', {})
    opened = _open(spec, obj)
    if opened is None:
        return []
    dialog, context = opened
    raw = []
    dialog.__dict__['layout'] = _Layout(raw)
    dialog.draw(context)
    declared = _declared(dialog._cls)
    props = prop_proxy._schemas[_schema(key)][0]
    owner = prop_proxy.owner(obj, SCHEMA_PREFIX + key)
    _shown_on[key] = obj.name
    out = []
    i = 0
    while i < len(raw):
        rec = raw[i]
        i += 1
        caption = None
        if rec[0] == 'label' and rec[1] is not None and i < len(raw) \
                and raw[i][1] is rec[1]:
            # "Width:" and what stands beside it on its row.
            after = raw[i]
            if after[0] == 'prop' and not after[4]:
                caption = rec[2].rstrip(' :')
                rec = after
                i += 1
            elif after[0] == 'label':
                i += 1
                if spec.only is None:
                    out.append((('value', (rec[2].rstrip(' :'), after[2])),
                                None))
                continue
        if rec[0] == 'label':
            if spec.only is None:
                kind = {'ERROR': 'note', 'INFO': 'hint'}.get(rec[3], 'label')
                out.append(((kind, rec[2].rstrip(' :')), None))
            continue
        _p, _row, data, name, text, index = rec
        if (spec.only is not None and name not in spec.only) \
                or name in spec.skip:
            continue
        if data is dialog:
            ident = _ident(name, index)
            if ident not in props:
                continue
            field_kind = _own_kind(props[ident])
            title = spec.labels.get(name)
            if callable(title):
                title = title(index)
            title = (title or caption or text
                     or declared[name][1].get('name') or name)
            out.append(((field_kind, ident, title), owner))
        else:
            field_kind = _rna_kind(data, name)
            if field_kind is None:
                continue
            title = (spec.labels.get(name) or caption or text
                     or data.bl_rna.properties[name].name)
            out.append(((field_kind, name, title), data))
    return out


# ---- On the page --------------------------------------------------------------

def opens_on(key, obj):
    """Whether the dialog applies to `obj`."""
    spec = _specs.get(key)
    if spec is None or obj is None:
        return False
    try:
        if spec.when is not None and not spec.when(obj):
            return False
        cls = _op_class(spec.op_id)
        if cls is None:
            return False
        return 'poll' not in cls.__dict__ or bool(cls.poll(_Context(obj)))
    except Exception:
        return False


def field_blocks(context, key, obj):
    """The dialog's options as page blocks, with no fold round them."""
    from . import options_panel
    if not opens_on(key, obj):
        return []
    try:
        drawn = _drawn(key, obj)
    except Exception as ex:
        print('Home Builder: showing %s failed: %s' % (key, ex))
        return []
    out = []
    for item, owner in drawn:
        if owner is None:
            out.append(item)
        else:
            out.extend(options_panel.field_blocks(context, (item,), owner))
    # Nothing to set is nothing to show.
    return out if any(b[0] == 'field' for b in out) else []


def blocks(context, key, obj, icon=None):
    """The dialog's options in a fold named for it, or [] where it does
    not apply. Folded, nothing of it is read."""
    from . import options_panel
    if not opens_on(key, obj):
        return []
    spec = _specs[key]
    method = 'group:dialog_' + key
    expanded = options_panel.section_expanded(context, method)
    inner = ()
    if expanded or spec.only is not None:
        inner = field_blocks(context, key, obj)
        if not inner:
            return []

    def toggle(m=method):
        options_panel.toggle_section(bpy.context, m)
    out = [('section', (spec.label, method, expanded, toggle, "", icon))]
    if expanded:
        out.extend(('indent', b) for b in inner)
        out.append(('gap', None))
    return out
