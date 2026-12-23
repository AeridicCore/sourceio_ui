"""SourceIO UI.

Scans a rigged character scene into editable lists (meshes, materials,
flexes, procedural bones) and builds a SourceIO "model definition" node tree
from them, so a character can be compiled for Source Filmmaker without wiring
nodes by hand. Requires SourceIO (REDxEYE) to be installed and enabled.
"""

import bpy

from . import (bake, build, derive, eyes, jiggle_sim, live_preview, material_editor, procedural, properties, scan,
               selection, sync, ui, weights)

classes = (*properties.classes, *scan.classes, *weights.classes, *eyes.classes, *bake.classes, *procedural.classes,
           *build.classes, *live_preview.classes, *ui.classes, *material_editor.classes)


def register():
    """Register all add-on classes, the ``Scene.sio_character`` settings and the
    procedural, sync, material editor and selection handlers and timers."""
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sio_character = bpy.props.PointerProperty(
        type=properties.SCB_Settings)
    procedural.register()
    sync.register()
    material_editor.register()
    jiggle_sim.register()
    selection.register()


def unregister():
    """Unregister everything ``register`` added, in reverse order, and stop the sync worker."""
    selection.unregister()
    jiggle_sim.unregister()
    derive.unregister()
    material_editor.unregister()
    sync.unregister()
    procedural.unregister()
    ui.unregister()
    del bpy.types.Scene.sio_character
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
