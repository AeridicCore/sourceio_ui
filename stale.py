"""Which parts the generated tree is out of date for. The sync carries materials and Model Setup
both ways; Models, Bodygroups, Flexes and Procedural Bones only reach the nodes through Build
Nodes, which stores a signature of what it built each from on the tree (:data:`STALE_TAG`). The
Build panel compares it with the signatures now (:func:`changed_parts`)."""

import hashlib
import json

from .flex_plan import PlanError
from .flex_rows import scene_flex_plan
from .jiggle import chain_bones

#: Tree custom property: JSON ``{part: signature}`` of what Build Nodes built the tree from.
STALE_TAG = 'sio_built_from'


def _models(settings) -> tuple:
    """The mesh rows (object, role, QC name, the eye settings Build writes into the eyeball nodes
    and no link syncs, a stored eyeball sphere's centre), the eye materials' shaders (only Build
    switches eye shaders), the Eyes Convergence Offset and the rig."""
    rows = [row for row in settings.meshes if row.obj is not None]
    shaders = {row.mat: row.shader for row in settings.materials if row.mat is not None}
    eye_shaders = tuple((slot.material.name, shaders.get(slot.material)) for row in rows if row.role == 'EYE'
                        for slot in row.obj.material_slots if slot.material is not None)
    # The centre only when placed: trees built before spheres existed keep their signature.
    return (tuple((row.obj.name, row.role, row.entry_name, row.eye_bone, row.eye_diameter, row.iris_angle,
                   *((tuple(row.eyeball_centre),) if row.eyeball_placed else ()))
                  for row in rows),
            eye_shaders, settings.pupil_angle, settings.rig.name if settings.rig is not None else None)


def _bodygroups(settings) -> tuple:
    # The flags only when ticked: trees built before they existed keep their signature.
    return tuple((group.name, tuple(choice.obj.name for choice in group.choices if choice.obj), group.blank)
                 + (('bonemerge',) if group.bonemerge else ())
                 + (('hidden',) if group.blank and group.hidden else ()) for group in settings.bodygroups)


def _flexes(settings):
    """The flex plan (what the Flexes panel shows), or why there is none."""
    try:
        plan = scene_flex_plan(settings)
    except PlanError as exc:
        return str(exc)
    return plan.controllers, plan.rules, plan.renamed, plan.to_mute


def _procedural_bones(settings) -> tuple:
    return tuple((helper.bone, helper.control_bone,
                  tuple((trigger.tolerance, tuple(trigger.control_rotation), tuple(trigger.helper_rotation),
                         tuple(trigger.helper_location)) for trigger in helper.triggers))
                 for helper in settings.helpers)


def _jiggle_bones(settings) -> tuple:
    """Which nodes each chain has: its bones and whether it is its start bone alone (Motion Off).
    Its values (bone lengths and Scale too) reach the nodes through the sync."""
    def bones(row):
        if settings.rig is None:
            return None
        try:
            return tuple(chain_bones(settings.rig, row.start_bone)[0])
        except ValueError as exc:
            return str(exc)

    return tuple((row.uid, row.start_bone, bones(row), row.motion == 'OFF') for row in settings.jiggle_chains)


#: Panel name → what of the settings Build makes its part of the tree from.
_PARTS = {'Models': _models, 'Bodygroups': _bodygroups, 'Flexes': _flexes,
          'Procedural Bones': _procedural_bones, 'Jiggle Bones': _jiggle_bones}


def _signature(values) -> str:
    return hashlib.blake2b(repr(values).encode(), digest_size=8).hexdigest()


def part_signatures(settings) -> dict[str, str]:
    """``{panel name: hash}`` of what each part of the tree is built from (no pixels read: the
    Build panel takes them as it draws)."""
    return {part: _signature(values(settings)) for part, values in _PARTS.items()}


def changed_parts(settings) -> list[str]:
    """The panels changed since Build Nodes, in panel order; none without a tree, or for a tree
    built before the signatures were stored."""
    tree = settings.tree
    built = tree.get(STALE_TAG) if tree is not None else None
    if built is None:
        return []
    built = json.loads(built)
    empty = _signature(())  # a part added after the tree was built (Jiggle Bones) was empty then
    return [part for part, signature in part_signatures(settings).items() if built.get(part, empty) != signature]
