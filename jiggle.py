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

import re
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


# QC import: $jigglebone blocks back into chain rows, the inverse of chain_recipes.

_QC_TOKEN = re.compile(r'"([^"]*)"|([{}])|([^\s{}"]+)')
#: QC tokens inside ``has_base_spring`` that are recipe fields with ``base_`` in front.
_BASE_TOKENS = {'stiffness', 'damping', 'left_constraint', 'left_friction', 'up_constraint', 'up_friction',
                'forward_constraint', 'forward_friction'}
_SECTIONS = {'is_flexible': 'flexible', 'is_rigid': 'rigid', 'has_base_spring': 'base_spring'}


def _qc_tokens(text) -> list[str]:
    text = re.sub(r'//[^\n]*', '', text)
    return [match.group(1) if match.group(1) is not None else match.group(2) or match.group(3)
            for match in _QC_TOKEN.finditer(text)]


def _number(token) -> float | None:
    try:
        return float(token)
    except ValueError:
        return None


def parse_qc_jiggles(text) -> dict[str, dict]:
    """``{QC bone name: settings}`` of the ``$jigglebone`` blocks in QC ``text``: the recipe
    fields as SourceIO names them (``flexible``, ``rigid``, ``base_spring``, ``allow_length_flex``,
    ``yaw_stiffness``, ``base_left_constraint`` …), ranges as pairs. Other commands, comments and
    ``is_boing`` (SourceIO doesn't write it) are left out."""
    tokens, jiggles, index = _qc_tokens(text), {}, 0
    while index < len(tokens):
        if tokens[index].lower() != '$jigglebone' or index + 2 >= len(tokens) or tokens[index + 2] != '{':
            index += 1
            continue
        bone, settings, depth, section = tokens[index + 1], {}, 0, None
        index += 2
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if token == '{':
                depth += 1
            elif token == '}':
                depth -= 1
                section = None if depth == 1 else section
                if depth == 0:
                    break
            elif depth == 1:
                section = token.lower()
                if section in _SECTIONS:
                    settings[_SECTIONS[section]] = True
            elif depth == 2 and section in _SECTIONS:
                key = token.lower()
                values = []
                while index < len(tokens) and _number(tokens[index]) is not None:
                    values.append(_number(tokens[index]))
                    index += 1
                if key == 'allow_length_flex':
                    settings[key] = True
                elif values:
                    key = f'base_{key}' if section == 'has_base_spring' and key in _BASE_TOKENS else key
                    settings[key] = tuple(values[:2]) if len(values) > 1 else values[0]
        jiggles[bone] = settings
    return jiggles


def _row_values(start, last, last_index, count) -> dict:
    """Chain row values from the start bone's settings (and the last jiggled bone's, at
    ``last_index`` of the chain's ``count`` bones, for Looser Tip): :func:`_bone_settings` reversed."""
    defaults = _bones_math().JIGGLE_DEFAULTS
    base_range = _bones_math().JIGGLE_BASE_RANGE

    def get(name, settings=start):
        return settings.get(name, defaults.get(name, base_range))

    motion = 'SPRING' if start.get('flexible') else 'SWING' if start.get('rigid') else 'OFF'
    values = {'motion': motion, 'bounce': bool(start.get('base_spring'))}
    if motion != 'OFF':
        values.update(side_friction=get('yaw_friction'), updown_friction=get('pitch_friction'),
                      side_bounciness=get('yaw_bounce'), updown_bounciness=get('pitch_bounce'),
                      use_bend_limit='angle_constraint' in start, use_side_limit='yaw_constraint' in start,
                      use_updown_limit='pitch_constraint' in start)
        if 'angle_constraint' in start:
            values['bend_limit'] = start['angle_constraint']
        if 'yaw_constraint' in start:
            values['side_limit'] = _turned_range(start['yaw_constraint'])
        if 'pitch_constraint' in start:
            values['updown_limit'] = _turned_range(start['pitch_constraint'])
    if motion == 'SPRING':
        stiffness = get('yaw_stiffness')
        values.update(weight=get('tip_mass'), side_stiffness=stiffness, updown_stiffness=get('pitch_stiffness'),
                      side_damping=get('yaw_damping'), updown_damping=get('pitch_damping'),
                      allow_stretch=bool(start.get('allow_length_flex')))
        if start.get('allow_length_flex'):
            values.update(stretch_stiffness=get('along_stiffness'), stretch_damping=get('along_damping'))
        if last_index and stiffness:  # Looser Tip: the last bone's stiffness 1 - tip × index / (count - 1)
            fade = 1.0 - get('yaw_stiffness', last) / stiffness
            values['looser_tip'] = min(max(fade * (count - 1) / last_index, 0.0), 1.0)
    if values['bounce']:
        values.update(bounce_stiffness=get('base_stiffness'), bounce_damping=get('base_damping'),
                      bounce_mass=get('base_mass'), bounce_friction_left=get('base_left_friction'),
                      bounce_friction_up=get('base_up_friction'),
                      bounce_friction_forward=get('base_forward_friction'),
                      bounce_range_left=tuple(get('base_left_constraint')),
                      bounce_range_up=_turned_range(get('base_up_constraint')),
                      bounce_range_forward=tuple(get('base_forward_constraint')))
    return values


def import_qc(settings, text, renames) -> tuple[list[str], list[str]]:
    """Set chain rows from the ``$jigglebone`` blocks of QC ``text``, as Build writes them (along the
    bone, Source units). ``renames``: ``{Blender name: exported name}`` (the bone rename table);
    a QC name not in it is taken as the Blender name. A chain starts at each jiggled bone whose
    parent isn't a jiggled bone it continues; its values come from its start bone (Looser Tip from
    its last jiggled bone). A row with the same start bone is replaced in place. Returns
    ``(start bones imported, QC names not in the rig)``; raises ``ValueError`` (nothing changed)
    when the QC has no ``$jigglebone`` of the rig."""
    rig = settings.rig
    if rig is None:
        raise ValueError('Pick the rig in Model Setup first')
    jiggles = parse_qc_jiggles(text)
    if not jiggles:
        raise ValueError('No $jigglebone in this file')
    to_blender = {exported: blender for blender, exported in renames.items()}
    bones = rig.data.bones
    found = {}
    for name, block in jiggles.items():
        blender = to_blender.get(name, name)
        if blender in bones:
            found[blender] = block
    skipped = [name for name in jiggles if to_blender.get(name, name) not in bones]
    if not found:
        raise ValueError(f'No $jigglebone of this file is in {rig.name}: {", ".join(skipped)}')
    starts = [name for name in found if not (bones[name].parent is not None and bones[name].parent.name in found
                                             and len(bones[name].parent.children) == 1)]
    chains = settings.jiggle_chains
    with no_mirroring():  # the file has both sides as it wants them
        for start in starts:
            names = chain_bones(rig, start)[0]
            jiggled = [index for index, name in enumerate(names) if name in found]
            values = _row_values(found[start], found[names[jiggled[-1]]], jiggled[-1], len(names))
            index = next((i for i, row in enumerate(chains) if row.start_bone == start), None)
            if index is None:
                chains.add()
                index = len(chains) - 1
            row = chains[index]
            for prop in row.bl_rna.properties:
                if prop.identifier not in {'rna_type', 'name', 'uid', 'start_bone'} and not prop.is_readonly:
                    row.property_unset(prop.identifier)
            row.uid, row.start_bone = row.uid or new_uid(), start
            for name, value in values.items():
                setattr(row, name, value)
    return starts, skipped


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
