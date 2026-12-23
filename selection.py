"""Selection sync between the viewport and the Meshes and Bodygroups lists.

The viewport's active object, when it's a scanned mesh, becomes the highlighted Meshes row, bodygroup and
bodygroup-contents row (:func:`follow_active`, on Blender's message bus). Clicking a Meshes or contents row selects
that mesh alone in the viewport and makes it active (:func:`select_only`, from the list indices' ``update``), in
Object Mode only. A bodygroup row click leaves the viewport alone: Assign acts on the viewport selection made before
picking the target bodygroup.

Code that sets the indices itself (Scan, deleted-object cleanup, the bodygroup buttons) runs :func:`quietly`, so it
never changes the viewport selection; so does the follower, so a viewport multi-selection survives it.
"""

from contextlib import contextmanager

import bpy
from bpy.app.handlers import persistent

#: Nesting depth of :func:`quietly`; above 0 the index updates don't touch the viewport.
_quiet = 0
#: Owner of the message bus subscription.
_OWNER = object()


@contextmanager
def quietly():
    """Index changes inside don't select anything in the viewport (also usable as a decorator)."""
    global _quiet
    _quiet += 1
    try:
        yield
    finally:
        _quiet -= 1


def select_only(context, obj) -> None:
    """Select ``obj`` alone and make it active, unless quiet, outside Object Mode, or the object is hidden or not in
    the view layer."""
    if _quiet or obj is None or context.mode != 'OBJECT':
        return
    layer = context.view_layer
    if obj.name not in layer.objects or not obj.visible_get(view_layer=layer):
        return
    with quietly():
        for other in layer.objects.selected:
            other.select_set(False)
        obj.select_set(True)
        layer.objects.active = obj


def follow_active(scene) -> None:
    """Point the Meshes, Bodygroups and contents highlights at the active object, when it's a scanned mesh."""
    settings = getattr(scene, 'sio_character', None)
    obj = bpy.context.view_layer.objects.active
    if settings is None or obj is None:
        return
    index = next((i for i, row in enumerate(settings.meshes) if row.obj == obj), None)
    if index is None:
        return
    with quietly():
        if settings.mesh_index != index:
            settings.mesh_index = index
        for group_index, group in enumerate(settings.bodygroups):
            choice = next((i for i, choice in enumerate(group.choices) if choice.obj == obj), None)
            if choice is not None:
                if settings.bodygroup_index != group_index:
                    settings.bodygroup_index = group_index
                if group.choice_index != choice:
                    group.choice_index = choice
                return


def _active_changed():
    follow_active(bpy.context.scene)


def _subscribe():
    bpy.msgbus.clear_by_owner(_OWNER)
    bpy.msgbus.subscribe_rna(key=(bpy.types.LayerObjects, 'active'), owner=_OWNER, args=(), notify=_active_changed)


@persistent
def _loaded(*_args):
    _subscribe()  # a file load clears every subscription


def register():
    _subscribe()
    if _loaded not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_loaded)


def unregister():
    if _loaded in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_loaded)
    bpy.msgbus.clear_by_owner(_OWNER)
