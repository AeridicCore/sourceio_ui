"""Jiggle Bones: chain rows (``SCB_JiggleChain``) as SourceIO ``$jigglebone`` recipes.

A chain is its start bone and every bone below it while each bone has exactly one child; it stops
at a split (the split bone is in, its children are not). Every bone of a chain jiggles alike, with
two exceptions: *Looser Tip* fades the stiffness toward the last bone, and *Bounce* (the base
spring) goes on the start bone only, so the chain's root bounces and the rest follows. With Motion
Off the other bones would have no section, so such a chain is its start bone alone.

The panel's names are plain (Side, Up/Down, Weight, Bounce); each maps to one QC field
(:func:`chain_recipes`). A setting whose section is off is not written: the recipe keeps
studiomdl's default, so a row can keep its Stretch values while it swings.
"""

import uuid
from contextlib import contextmanager

import bpy

from .jiggle_presets import chain_values, preset_for
from .sourceio_api import sourceio_module

#: Custom property of a generated Jiggle bone node: the ``uid`` of the chain row it belongs to.
JIGGLE_TAG = 'sio_jiggle'


def _bones_math():
    return sourceio_module('source1.model_export.procedural_bones')


def _bone_nodes():
    return sourceio_module('source1.export_graph.procedural_graph')


def new_uid() -> str:
    return uuid.uuid4().hex


def chain_bones(rig, start: str) -> tuple[list[str], str | None]:
    """The bone names of the chain from ``start``, and where it stopped early (``'stops at X:
    N children'``; ``None`` at a bone without children). Raises ``ValueError`` for a missing bone."""
    bone = rig.data.bones.get(start)
    if bone is None:
        raise ValueError(f'{start}: no such bone in {rig.name}')
    names = [bone.name]
    while len(bone.children) == 1:
        bone = bone.children[0]
        names.append(bone.name)
    return names, f'stops at {bone.name}: {len(bone.children)} children' if bone.children else None


def auto_chains(rig, taken: set) -> list[tuple[str, str]]:
    """``[(start bone, preset)]`` of the chains ``rig``'s bone names ask for. A bone whose name
    gives a preset starts a chain unless it continues its parent's (the parent's only child, same
    preset); on a rig with ``DEF-`` bones only those count. Chains with a bone in ``taken`` are
    left out, and the bones of each found chain are added to it."""
    deform = any(bone.name.startswith('DEF-') for bone in rig.data.bones)
    found = []
    for bone in rig.data.bones:
        key = None if deform and not bone.name.startswith('DEF-') else preset_for(bone.name)
        parent = bone.parent
        if key is None or (parent is not None and len(parent.children) == 1 and preset_for(parent.name) == key):
            continue
        names = chain_bones(rig, bone.name)[0]
        if taken.isdisjoint(names):
            found.append((bone.name, key))
            taken.update(names)
    return found


def chain_problem(row, rig) -> str | None:
    """Why ``row`` makes no recipes, or ``None``."""
    if rig is None:
        return 'pick the rig in Model Setup'
    if not row.start_bone:
        return 'pick its start bone'
    if rig.data.bones.get(row.start_bone) is None:
        return f'{row.start_bone}: no such bone in {rig.name}'
    if row.motion == 'OFF' and not row.bounce:
        return 'Motion Off needs Bounce, or nothing jiggles'
    ranges = []  # the ones written: the limits need motion, the bounce ranges Bounce
    if row.motion != 'OFF':
        ranges += [('Around Z Limit', row.use_side_limit, row.side_limit),
                   ('Around X Limit', row.use_updown_limit, row.updown_limit)]
    if row.bounce:
        ranges += [(f'{axis} Range', True, getattr(row, f'bounce_range_{side}'))
                   for axis, side in (('X', 'left'), ('Y', 'forward'), ('Z', 'up'))]
    for label, used, (low, high) in ranges:
        if used and low > high:
            return f'{label}: its minimum is above its maximum'
    return None


def _turned_range(values) -> tuple:
    """A Blender-axis range ``(a, b)`` whose engine axis is the opposite one: ``(-b, -a)``."""
    low, high = values
    return -high, -low


def _bone_settings(row, index: int, count: int) -> dict:
    """The recipe fields of bone ``index`` of ``count`` (start bone: 0), besides the bone and length.
    The chain is exported along the bone (SourceIO's JIGGLE_Y_FORWARD: engine left = bone +X, up = bone -Z,
    forward = bone +Y), and the panel's ranges are in the Blender bone's axes: a turn about Z (Side) toward +X is
    the engine's yaw toward -X, a turn about X (Up/Down) toward +Z its pitch toward -Z, a Z offset minus its up."""
    fields = {}
    if row.motion != 'OFF':
        fields.update(flexible=row.motion == 'SPRING', rigid=row.motion == 'SWING',
                      yaw_friction=row.side_friction, pitch_friction=row.updown_friction,
                      yaw_bounce=row.side_bounciness, pitch_bounce=row.updown_bounciness)
        if row.use_bend_limit:
            fields['angle_constraint'] = row.bend_limit
        if row.use_side_limit:
            fields['yaw_constraint'] = _turned_range(row.side_limit)
        if row.use_updown_limit:
            fields['pitch_constraint'] = _turned_range(row.updown_limit)
    if row.motion == 'SPRING':
        falloff = 1.0 - row.looser_tip * index / (count - 1) if count > 1 else 1.0
        # Spring only: SFM never pulls a Swing (is_rigid) tip, though SourceIO's simulation (54ed1bca) does.
        fields['tip_mass'] = row.weight
        fields.update(yaw_stiffness=row.side_stiffness * falloff, pitch_stiffness=row.updown_stiffness * falloff,
                      yaw_damping=row.side_damping, pitch_damping=row.updown_damping)
        if row.allow_stretch:
            fields.update(allow_length_flex=True, along_stiffness=row.stretch_stiffness * falloff,
                          along_damping=row.stretch_damping)
    if row.bounce and index == 0:
        fields.update(base_spring=True, base_stiffness=row.bounce_stiffness, base_damping=row.bounce_damping,
                      base_mass=row.bounce_mass, base_left_friction=row.bounce_friction_left,
                      base_up_friction=row.bounce_friction_up, base_forward_friction=row.bounce_friction_forward,
                      base_left_constraint=tuple(row.bounce_range_left),
                      base_up_constraint=_turned_range(row.bounce_range_up),
                      base_forward_constraint=tuple(row.bounce_range_forward))
    return fields


def chain_recipes(row, rig, scale: float) -> tuple:
    """SourceIO ``JiggleBoneRecipe``s of the chain (Blender bone names), lengths in Source units
    (the bone's rest length in armature units × ``scale``); raises ``ValueError`` when the row
    makes none (:func:`chain_problem`) or SourceIO rejects a value."""
    problem = chain_problem(row, rig)
    if problem is not None:
        raise ValueError(problem)
    names, _ = chain_bones(rig, row.start_bone)
    if row.motion == 'OFF':
        names = names[:1]
    recipe = _bones_math().JiggleBoneRecipe
    return tuple(recipe(name, length=rig.data.bones[name].length * scale, y_forward=True,
                        **_bone_settings(row, index, len(names)))
                 for index, name in enumerate(names))


# Mirror: the rig is taken as symmetric across X, as for the helper bones (procedural.mirror_helper):
# the opposite bone's frame is the mirror image with its X axis flipped, so turns about the bone's Z
# (Side) and X offsets (the bounce's X range) turn over; turns about X, Y and Z offsets stay.

#: Fields mirrored as a ``(min, max)`` range turned over: ``(-max, -min)``.
_MIRRORED_RANGES = ('side_limit', 'bounce_range_left')
_mirroring = False


@contextmanager
def no_mirroring():
    """Edits inside are not copied onto the opposite side."""
    global _mirroring
    before, _mirroring = _mirroring, True
    try:
        yield
    finally:
        _mirroring = before


def mirror_chain(settings, row) -> str | None:
    """Copy ``row``'s values onto the chain of the opposite side's start bone (``.L`` / ``.R``
    and the other names Blender flips), adding that chain when there is none. Returns the opposite
    start bone, or ``None`` for a centre bone or a side the rig lacks."""
    rig, start = settings.rig, row.start_bone
    opposite = bpy.utils.flip_name(start)
    if rig is None or not start or opposite == start or opposite not in rig.data.bones:
        return None
    values = chain_values(row)  # read before adding: adding to the collection can move ``row``
    for name in _MIRRORED_RANGES:
        low, high = values[name]
        values[name] = (-high, -low)
    chains = settings.jiggle_chains
    with no_mirroring():
        index = next((i for i, other in enumerate(chains) if other.start_bone == opposite), None)
        if index is None:
            target = chains.add()
            target.uid, target.start_bone = new_uid(), opposite
            index = len(chains) - 1
        target = chains[index]
        for name, value in values.items():
            setattr(target, name, value)
    return opposite


def auto_mirror(row) -> None:
    """Mirror an edited chain row, when Auto-Mirror is on and not inside :func:`no_mirroring`."""
    settings = row.id_data.sio_character
    if settings.jiggle_mirror and not _mirroring:
        mirror_chain(settings, row)


def chain_nodes(tree, uid: str) -> list:
    """The Jiggle bone nodes tagged with chain ``uid``, in tree order (Build makes them in chain order)."""
    return [node for node in tree.nodes if node.get(JIGGLE_TAG) == uid]


def fill_nodes(nodes, recipes, rig) -> None:
    """Write each recipe into the node of its bone among ``nodes`` (all of a node's values: the
    sections, limits and settings it doesn't use go back to their defaults); a recipe without a
    node, or a node without a recipe, is skipped (Build makes and removes nodes)."""
    by_bone = {recipe.bone: recipe for recipe in recipes}
    # shortcut: SourceIO's private node filler (what its MDL rebuild uses); ask REDxEYE for a public one if it changes
    fill = _bone_nodes()._fill_jiggle_node
    for node in nodes:
        recipe = by_bone.get(node.bone)
        if recipe is not None:
            fill(node, rig, recipe)
