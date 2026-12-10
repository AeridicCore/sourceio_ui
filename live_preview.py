"""Preview Source Materials: SourceIO's compiled model in the 3D view (its *Show compiled model*,
rendered by SFM's shaders through HLMV), with the materials following the Materials panel live.

The sync engine (:mod:`sync`) keeps the generated tree's material nodes as the panel has them,
preview or not; SourceIO's graph sync then updates the compiled model's material, with the
textures the compiled files don't match made in memory. A timer keeps track of whether the
preview is on. Meshes, bones, flexes and new materials need a compile.

shortcut: finds the preview in SourceIO's ``compiled_preview._previews``; ask REDxEYE for a public
lookup when SourceIO changes it."""

from pathlib import Path

import bpy

from .build import OUTPUT_NODE_NAME, apply_output_settings
from .sourceio_api import sourceio_module

#: Seconds between looks at the preview while it is on.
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


def tick():
    """One look at the preview: is it on (see the module docstring); returns the seconds to the
    next."""
    scene = getattr(bpy.context, 'scene', None)
    settings = getattr(scene, 'sio_character', None)
    current = preview(settings) if settings is not None else None
    if current is None:
        _state.clear()
        return POLL * 2
    if _state.get('preview') is not current:  # just turned on: SourceIO synced the tree as it is
        _state.clear()
        _state['preview'] = current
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
