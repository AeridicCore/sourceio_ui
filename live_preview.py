"""Preview Source Materials: SourceIO's compiled model in the 3D view (its *Show compiled model*,
rendered by SFM's shaders through HLMV), with the materials following the Materials panel live.

A timer compares each material's settings with the last ones it saw. Once an edit has settled
(unchanged for one tick) the material's nodes in the generated tree are rebuilt from the panel
(:func:`build.rebuild_material`); SourceIO's graph sync then updates the compiled model's material,
with the textures the compiled files don't match made in memory. Meshes, bones, flexes and new
materials need a compile.

shortcut: finds the preview in SourceIO's ``compiled_preview._previews``; ask REDxEYE for a public
lookup when SourceIO changes it."""

from pathlib import Path

import bpy

from .build import OUTPUT_NODE_NAME, apply_output_settings, rebuild_material
from .scan import phong_sources
from .sourceio_api import sourceio_module

#: Seconds between looks at the panel while the preview is on.
POLL = 0.3

_state = {}


def _compiled():
    return sourceio_module('ui.export_nodes.compiled_preview')


def model_file(settings):
    """The compiled model the preview shows: the model path under the game root."""
    return Path(bpy.path.abspath(settings.game_root)) / settings.model_path


def unavailable(settings):
    """Why Preview Source Materials can't start, or ``''`` when it can."""
    if settings.tree is None or OUTPUT_NODE_NAME not in settings.tree.nodes:
        return 'Build the nodes and compile the model first'
    compiled = _compiled()
    if compiled is None or not hasattr(compiled, 'show_compiled_preview'):
        return 'Update SourceIO: it has no compiled model preview'
    if not settings.game_root or not model_file(settings).is_file():
        return f'Compile the model first: no {settings.model_path} in the game root yet'
    return ''


def preview(settings):
    """SourceIO's compiled preview of the generated tree, or ``None`` when it isn't on."""
    compiled = _compiled()
    if compiled is None or settings.tree is None:
        return None
    return getattr(compiled, '_previews', {}).get((settings.tree.name, OUTPUT_NODE_NAME))


def _value(value):
    """A property value as something hashable that changes when what it shows does."""
    if isinstance(value, bpy.types.Image):
        return ('image', value.name, tuple(value.size), value.filepath, value.is_dirty)
    if isinstance(value, bpy.types.Texture):
        ramp = getattr(value, 'color_ramp', None)
        return ('ramp', value.name, None if ramp is None else
                (ramp.interpolation, tuple((e.position, tuple(e.color)) for e in ramp.elements)))
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, (tuple, list)):
        return tuple(_value(item) for item in value)
    if hasattr(value, '__len__') and not isinstance(value, str):
        return tuple(value)
    return value


def _rna_values(item):
    """Every RNA property of ``item`` (collections item by item) through :func:`_value`."""
    values = []
    for prop in item.bl_rna.properties:
        if prop.identifier == 'rna_type':
            continue
        value = getattr(item, prop.identifier)
        values.append(tuple(_rna_values(entry) for entry in value) if prop.type == 'COLLECTION'
                      else _value(value))
    return tuple(values)


def _row_signature(row):
    """What the material's export is made from: the row's settings and where its roughness and
    metalness come from (the Blender material)."""
    return _rna_values(row), _value(tuple(phong_sources(row).values()))


def tick():
    """One look at the panel (see the module docstring); returns the seconds to the next."""
    scene = getattr(bpy.context, 'scene', None)
    settings = getattr(scene, 'sio_character', None)
    current = preview(settings) if settings is not None else None
    if current is None:
        _state.clear()
        return POLL * 2
    rows = [row for row in settings.materials if row.mat is not None]
    if _state.get('preview') is not current:  # just turned on: SourceIO synced the tree as it is
        _state.clear()
        _state.update(preview=current, seen={row.mat.name: _row_signature(row) for row in rows}, pending={})
        return POLL
    for row in rows:
        name, signature = row.mat.name, _row_signature(row)
        if signature == _state['seen'].get(name):
            _state['pending'].pop(name, None)
        elif _state['pending'].get(name) != signature:
            _state['pending'][name] = signature  # still changing: wait for it to settle
        else:
            _state['seen'][name] = signature
            del _state['pending'][name]
            rebuild_material(settings, row)
    return POLL


def _timer():
    try:
        return tick()
    except Exception as exc:  # the preview must not stop for good on one bad state
        print(f'SourceIO UI: live material preview: {exc}')
        _state.clear()
        return POLL * 2


class SCB_OT_PreviewMaterials(bpy.types.Operator):
    """Show the compiled model in the 3D view with SFM's own shaders (SourceIO's Show compiled
    model): the material settings here update it live. Press again to turn it off"""
    bl_idname = 'sio_character.preview_materials'
    bl_label = 'Preview Source Materials'

    @classmethod
    def poll(cls, context):
        settings = context.scene.sio_character
        return preview(settings) is not None or not unavailable(settings)

    @classmethod
    def description(cls, context, properties):
        reason = unavailable(context.scene.sio_character)
        return reason or cls.__doc__

    def execute(self, context):
        settings = context.scene.sio_character
        output = settings.tree.nodes[OUTPUT_NODE_NAME]
        if output.show_compiled_preview:
            output.show_compiled_preview = False
            return {'FINISHED'}
        apply_output_settings(output, settings)  # edits made after Build apply
        output.show_compiled_preview = True
        if output.compiled_preview_error:
            self.report({'ERROR'}, output.compiled_preview_error)
            return {'CANCELLED'}
        return {'FINISHED'}


classes = (SCB_OT_PreviewMaterials,)


def register():
    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _state.clear()
