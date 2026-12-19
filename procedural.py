"""Procedural Bones: ``$proceduralbones`` quaternion helpers kept on the scene.

Triggers are stored the way a VRD writes them (and srcprocbones shows them): the control's and
the helper's rotations relative to their parents, and the helper's offset from its rest position
in its parent's space, in Blender units. :func:`helper_recipe` converts a row into SourceIO's
rest-relative recipe for the preview and for Build, which writes Helper bone nodes.

Helper bones on a Rigify deform rig follow the control rig through constraints, which would
override a preview. Live preview (one switch for every helper of the rig) mutes the enabled
constraints of the helpers it poses and records them on their rows, so turning it off (or Restore
constraints) unmutes exactly those, also after the .blend is saved and reopened. It leaves the
active bone in Pose Mode alone, so a helper can be posed by hand and recorded into a trigger.
"""

from contextlib import contextmanager
from math import degrees, radians
from pathlib import Path
import time

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy_extras.io_utils import ImportHelper
from mathutils import Euler, Matrix

from .flex_rows import refresh_if_changed
from .jiggle import chain_bones
from .scan import drop_deleted
from .sourceio_api import sourceio_module


def _bones_math():
    return sourceio_module('source1.model_export.procedural_bones')


def _bone_nodes():
    return sourceio_module('source1.export_graph.procedural_graph')


def bone_names(settings):
    """``{Blender name: exported name}`` of the bone rename table; raises ``ValueError`` when
    SourceIO would reject the table."""
    if settings.bone_table is None:
        return {}
    prop_qc = sourceio_module('source1.model_export.prop_qc')
    return dict(prop_qc.parse_bone_table(settings.bone_table.as_string()))


def rest_bones(rig):
    """``bone → (parent, matrix_local)`` of a rig, as SourceIO's VRD functions take it."""
    return _bone_nodes().armature_rest_bones(rig)


def _rest_local(bone):
    """Parent-relative rest matrix of a Blender bone."""
    matrix = bone.matrix_local
    return np.array(bone.parent.matrix_local.inverted() @ matrix if bone.parent else matrix)


def _local(pose_bone):
    """Current parent-relative matrix of a pose bone, scale removed."""
    matrix = pose_bone.parent.matrix.inverted() @ pose_bone.matrix
    location, rotation, _ = matrix.decompose()
    return Matrix.LocRotScale(location, rotation, None)


def _helper_bones(row, rig):
    """The (helper, control) Blender bones of a row; raises ``ValueError`` like Build would."""
    bones = rig.data.bones
    helper, control = bones.get(row.bone.strip()), bones.get(row.control_bone.strip())
    if helper is None or control is None:
        raise ValueError(f'Set the helper and control bones of {rig.name} '
                         f'({row.bone or "no helper"}, {row.control_bone or "no control"})')
    if helper.parent is None or control.parent is None:
        raise ValueError(f'{row.bone}: helper and control bones need parent bones')
    ancestor = control
    while ancestor is not None:
        if ancestor == helper:
            raise ValueError(f'{row.bone}: the control bone is a child of the helper')
        ancestor = ancestor.parent
    return helper, control


def helper_recipe(row, rig):
    """SourceIO's ``HelperBoneRecipe`` of a row on ``rig`` (the rows store its rest-relative
    values); raises ``ValueError`` like Build would."""
    math = _bones_math()
    helper, control = _helper_bones(row, rig)
    try:
        return math.HelperBoneRecipe(helper.name, control.name, tuple(
            math.HelperTriggerRecipe(t.tolerance, tuple(t.control_rotation), tuple(t.helper_rotation),
                                     tuple(t.helper_location))
            for t in row.triggers))
    except ValueError as exc:
        raise ValueError(f'{row.bone}: {exc}') from exc


def vrd_values(row, rig, scale):
    """What each trigger writes to the VRD for SFM: ``(trigger angles, target angles, target
    position minus <basepos>)`` in degrees and Source units; raises ``ValueError``."""
    math = _bones_math()
    helper, control = _helper_bones(row, rig)
    helper_rest, control_rest = _rest_local(helper), _rest_local(control)
    values = []
    for trigger in row.triggers:
        control_rotation = control_rest[:3, :3] @ math.euler_matrix(tuple(trigger.control_rotation))
        offset = np.eye(4)
        offset[:3, :3] = math.euler_matrix(tuple(trigger.helper_rotation))
        offset[:3, 3] = trigger.helper_location
        target = helper_rest @ offset
        values.append((tuple(degrees(v) for v in math.matrix_euler(control_rotation)),
                       tuple(degrees(v) for v in math.matrix_euler(target[:3, :3])),
                       tuple(float(v) for v in (target[:3, 3] - helper_rest[:3, 3]) * scale)))
    return values


def _clean_rotation(values):
    """Float noise of matrix round trips removed: degrees to 4 decimals, no -0."""
    return tuple(radians(round(degrees(float(v)), 4)) + 0.0 for v in values)


def _clean_location(values):
    """Float noise removed: Blender units to 6 decimals (a micrometre), no -0."""
    return tuple(round(float(v), 6) + 0.0 for v in values)


def capture_trigger(row, trigger, rig):
    """Store the current pose of the control and helper bones in a trigger, as their change
    from rest."""
    math = _bones_math()
    helper, control = _helper_bones(row, rig)
    pose = rig.pose.bones
    control_rotation = math.pose_delta(_rest_local(control), np.array(_local(pose[control.name])))[0]
    helper_rotation, helper_location = math.pose_delta(_rest_local(helper), np.array(_local(pose[helper.name])))
    trigger.control_rotation = _clean_rotation(control_rotation)
    trigger.helper_rotation = _clean_rotation(helper_rotation)
    trigger.helper_location = _clean_location(helper_location)


def pose_trigger(row, trigger, rig):
    """Pose the control and helper bones like a trigger, through their pose channels."""
    helper, control = (rig.pose.bones[bone.name] for bone in _helper_bones(row, rig))
    control.matrix_basis = Matrix.LocRotScale(control.location, Euler(trigger.control_rotation), control.scale)
    helper.matrix_basis = Matrix.LocRotScale(trigger.helper_location, Euler(trigger.helper_rotation), helper.scale)


def _vrd_number(value):
    # 4 decimals: what Record keeps (0.0001 degrees); more digits are float noise.
    text = f'{value:.4f}'.rstrip('0').rstrip('.')
    return '0' if text == '-0' else text


def vrd_line(trigger):
    """A trigger's ``<trigger>`` line as Build writes it to the VRD, or '' when its helper
    can't be evaluated."""
    settings = trigger.id_data.sio_character
    row_index, index = _indices(trigger)
    try:
        values = vrd_values(settings.helpers[row_index], settings.rig, settings.model_scale) if settings.rig else ()
    except ValueError:
        values = ()
    if index >= len(values):
        return ''
    control, target, position = values[index]
    return ' '.join(('<trigger>', *map(_vrd_number, (trigger.tolerance, *control, *target, *position))))


def preview_helper(row, rig, pose=True):
    """Evaluate a row's helper from its control the way the game does and, with ``pose``, pose
    it so. Returns ``(pose changed, trigger shares)``."""
    recipe = helper_recipe(row, rig)
    helper, control = rig.pose.bones[recipe.bone], rig.pose.bones[recipe.control]
    helper_rest = _rest_local(helper.bone)
    result = _bones_math().evaluate_helper(recipe, helper_rest, _rest_local(control.bone), np.array(_local(control)))
    basis = np.linalg.inv(helper_rest) @ result.matrix
    if not pose or np.allclose(np.array(helper.matrix_basis), basis, atol=1e-6):
        return False, result.weights
    helper.matrix_basis = Matrix(basis.tolist())
    return True, result.weights


def import_vrd(settings, text):
    """Add a helper row per VRD helper whose bones the rig has; a row for the same helper bone
    is replaced in place.

    VRD names may be Blender names or exported names (through the bone rename table). Values
    become changes from the rig's rest pose; positions count from ``<basepos>`` (so helpers stay
    on their rest bones when the rig's proportions changed since) and are divided by the model scale.
    Returns ``(imported, skipped)``: the Blender names of the imported helpers and the VRD names
    of the helpers left out. Raises ``ValueError`` (nothing changed) for an unreadable VRD, parents
    that don't match the rig, a scale mismatch or no usable helper.
    """
    rig = settings.rig
    if rig is None:
        raise ValueError('Pick the rig in Model Setup first')
    renames = bone_names(settings)
    bones = rig.data.bones
    known = set(bones.keys()) | {target for source, target in renames.items() if source in bones}
    math = _bones_math()
    parsed = math.parse_vrd(text)
    usable = [helper for helper in parsed if helper.bone in known and helper.control in known]
    skipped = [helper.bone for helper in parsed if helper.bone not in known or helper.control not in known]
    if not usable:
        raise ValueError(f'No helper of the VRD is in {rig.name}: {", ".join(skipped)}')
    # SourceIO's conversion checks names, parents and scale and gives the rotations.
    recipes = math.helpers_from_vrd(usable, rest_bones(rig), renames, settings.model_scale)
    scale = settings.model_scale
    # Indices, not rows: adding to a collection can move its items in memory.
    existing = {row.bone: index for index, row in enumerate(settings.helpers)}
    with no_mirroring():  # the file has both sides as it wants them
        for recipe, helper in zip(recipes, usable):
            if recipe.bone not in existing:
                settings.helpers.add().bone = recipe.bone
                existing[recipe.bone] = len(settings.helpers) - 1
            row = settings.helpers[existing[recipe.bone]]
            row.control_bone = recipe.control
            row.triggers.clear()
            rest_rotation = _rest_local(bones[recipe.bone])[:3, :3]
            for item, converted in zip(helper.triggers, recipe.triggers):
                trigger = row.triggers.add()
                trigger.tolerance = item.tolerance
                trigger.control_rotation = _clean_rotation(converted.control_rotation)
                trigger.helper_rotation = _clean_rotation(converted.helper_rotation)
                # SourceIO counts positions from the rig's rest; here they count from <basepos>.
                trigger.helper_location = _clean_location(
                    rest_rotation.T @ ((np.array(item.position) - item.basepos) / scale))
            row['trigger_index'] = 0  # item access: not a pick (see trigger_picked)
    return [recipe.bone for recipe in recipes], skipped


#: The usual twist helper's triggers, (control, helper) Y rotation: rest, then the control
#: twisted 90° either way along its length with the helper following half of it.
TWIST_TRIGGERS = ((0.0, 0.0), (radians(90), radians(45)), (radians(-90), radians(-45)))


def auto_helpers(settings):
    """Add a twist helper row for every bone the bone rename table exports as ``hlp_…``. Its
    control is the other child of the helper's parent (``DEF-forearm.L.001``, the forearm's
    twist segment, follows ``DEF-hand.L``), its triggers :data:`TWIST_TRIGGERS`. Helpers
    already listed are left as they are.

    Returns ``(added, kept, skipped)`` Blender names, skipped being helpers without exactly one
    such bone to follow. Raises ``ValueError`` (nothing changed) without a rig or ``hlp_`` bones.
    """
    rig = settings.rig
    if rig is None:
        raise ValueError('Pick the rig in Model Setup first')
    bones = rig.data.bones
    helpers = [bone for bone, name in bone_names(settings).items()
               if name.startswith('hlp_') and bone in bones]
    if not helpers:
        raise ValueError('No bone is renamed to hlp_… in the bone rename table (Model Setup)')
    listed = {row.bone.strip() for row in settings.helpers}
    added, kept, skipped = [], [], []
    with no_mirroring():  # the triggers are symmetric: both sides get the same ones
        for name in helpers:
            bone = bones[name]
            controls = [child.name for child in bone.parent.children if child != bone] if bone.parent else []
            if name in listed:
                kept.append(name)
            elif len(controls) != 1:
                skipped.append(name)
            else:
                row = settings.helpers.add()
                row.bone, row.control_bone = name, controls[0]
                for control, helper in TWIST_TRIGGERS:
                    trigger = row.triggers.add()
                    trigger.control_rotation = (0.0, control, 0.0)
                    trigger.helper_rotation = (0.0, helper, 0.0)
                added.append(name)
    return added, kept, skipped


def _records(row):
    return [tuple(line.split('\t', 1)) for line in row.muted.splitlines() if '\t' in line]


def _write_records(row, records):
    text = '\n'.join(f'{bone}\t{constraint}' for bone, constraint in dict.fromkeys(records))
    if row.muted != text:  # writing unchanged data would trigger another depsgraph update
        row.muted = text


def mute_constraints(row, rig, bones):
    """Mute the enabled constraints of ``bones`` and record them on ``row`` with ``rig``.

    Records of another rig are restored first; raises ``ValueError`` (nothing muted) when some
    of them can't be, since a row records one rig.
    """
    if row.muted_rig not in (None, rig):
        left = restore_constraints(row)
        if left:
            raise ValueError(f'Restore the constraints muted on {row.muted_rig.name} first: '
                             + ', '.join(f'{bone}: {name}' for bone, name in left))
    records = _records(row)
    for name in bones:
        pose_bone = rig.pose.bones.get(name)
        for constraint in pose_bone.constraints if pose_bone else ():
            if not constraint.mute:
                constraint.mute = True
                records.append((name, constraint.name))
    if records and row.muted_rig != rig:
        row.muted_rig = rig
    _write_records(row, records)


def restore_constraints(row):
    """Unmute the constraints ``row`` muted, on the rig it muted them on, and clear the pose
    channels of their bones.

    Returns the ``(bone, constraint)`` records it couldn't find (bone or constraint renamed);
    they stay recorded. Records of a deleted rig are dropped with it.
    """
    rig = row.muted_rig
    left = []
    for bone, name in _records(row) if rig is not None else ():
        pose_bone = rig.pose.bones.get(bone)
        constraint = pose_bone.constraints.get(name) if pose_bone else None
        if constraint is None:
            left.append((bone, name))
            continue
        constraint.mute = False
        pose_bone.matrix_basis = Matrix.Identity(4)
    _write_records(row, left)
    if not left and row.muted_rig is not None:
        row.muted_rig = None
    return left


# Row pointer -> (trigger shares, error) of the last live preview.
_preview_state = {}
_previewing = False


def preview_shares(row):
    """``(shares, error)`` of a row's last live preview: each trigger's part of the blend (all
    zero when none is in range and the game uses trigger 1), or why it could not run."""
    return _preview_state.get(row.as_pointer(), ((), None))


def posed_by_hand(row, rig):
    """The row's helper is the active bone of ``rig`` in Pose Mode: Live preview leaves it to
    the user, so it can be posed and recorded."""
    active = rig.data.bones.active
    return rig.mode == 'POSE' and active is not None and active.name == row.bone.strip()


def update_previews(scene):
    """With Live preview on, pose every helper of ``scene`` from its control the way the game
    does (except one being posed by hand).

    Returns whether a pose or a displayed share changed.
    """
    global _previewing
    settings = getattr(scene, 'sio_character', None)
    if _previewing or settings is None or not settings.helper_preview:
        return False
    _previewing = True
    changed = False
    try:
        rig = settings.rig
        for row in settings.helpers:
            key = row.as_pointer()
            before = _preview_state.get(key)
            try:
                if rig is None:
                    raise ValueError('Pick the rig in Model Setup')
                mute_constraints(row, rig, (row.bone.strip(),))
                pose_changed, shares = preview_helper(row, rig, pose=not posed_by_hand(row, rig))
                changed |= pose_changed
                _preview_state[key] = (shares, None)
            except ValueError as exc:
                _preview_state[key] = ((), str(exc))
            changed |= _preview_state.get(key) != before
    finally:
        _previewing = False
    return changed


def release_helper(row, scene):
    """Give a row's helper back to its constraints: unmute what the preview muted and clear its
    pose. Returns the records that couldn't be restored (see :func:`restore_constraints`)."""
    _preview_state.pop(row.as_pointer(), None)
    rig = row.muted_rig or scene.sio_character.rig
    left = restore_constraints(row)
    helper = rig.pose.bones.get(row.bone.strip()) if rig else None
    if helper is not None:
        helper.matrix_basis = Matrix.Identity(4)
    return left


def preview_toggled(scene):
    """Live preview switched: start posing the helpers, or give them back to their constraints.

    Returns the ``(bone, constraint)`` records that couldn't be restored.
    """
    settings = scene.sio_character
    if settings.helper_preview:
        update_previews(scene)
        return []
    return [record for row in settings.helpers for record in release_helper(row, scene)]


def trigger_shares(row, rig):
    """Each trigger's part of the blend for the control's current pose (all zero when none is
    in range and the game uses trigger 1), or ``None`` when the row can't be evaluated."""
    try:
        return preview_helper(row, rig, pose=False)[1]
    except ValueError:
        return None


# Scene pointer -> name of the active bone seen last, so a row picked in the list stays picked.
_active_bones = {}


def sync_active_rows(scene):
    """When the active bone of the active armature changes, select its rows: the helper row (its
    helper or, failing that, its control) and the jiggle chain it belongs to. Returns whether a
    selection changed."""
    settings = getattr(scene, 'sio_character', None)
    view_layer = getattr(bpy.context, 'view_layer', None)
    obj = view_layer.objects.active if view_layer else None
    if settings is None or obj is None or obj.type != 'ARMATURE':
        return False
    active = obj.data.bones.active
    name = active.name if active else ''
    if _active_bones.get(scene.as_pointer()) == name:
        return False
    _active_bones[scene.as_pointer()] = name
    rows = [(row.bone.strip(), row.control_bone.strip()) for row in settings.helpers]
    helper = next((i for i, (bone, _) in enumerate(rows) if bone == name),
                  next((i for i, (_, control) in enumerate(rows) if control == name), None))
    chain = next((i for i, row in enumerate(settings.jiggle_chains)
                  if settings.rig is not None and settings.rig.data.bones.get(row.start_bone) is not None
                  and name in chain_bones(settings.rig, row.start_bone)[0]), None)
    changed = False
    for index, prop in ((helper, 'helper_index'), (chain, 'jiggle_index')):
        if index is not None and index != getattr(settings, prop):
            setattr(settings, prop, index)
            changed = True
    return changed


@persistent
def _on_update(scene, *_):
    if not (sync_active_rows(scene) | update_previews(scene) | drop_deleted(scene) | refresh_if_changed(scene)):
        return
    for window in getattr(bpy.context.window_manager, 'windows', ()):
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


_HANDLERS = (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.frame_change_post)


def register():
    for handlers in _HANDLERS:
        if _on_update not in handlers:
            handlers.append(_on_update)


def unregister():
    for handlers in _HANDLERS:
        if _on_update in handlers:
            handlers.remove(_on_update)


def active_helper(settings):
    """The helper row selected in the panel, or ``None``."""
    index = settings.helper_index
    return settings.helpers[index] if 0 <= index < len(settings.helpers) else None


_TRIGGER_FIELDS = ('tolerance', 'control_rotation', 'helper_rotation', 'helper_location')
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


def mirror_helper(settings, row):
    """Copy a row onto the opposite side's bones (``.L`` / ``.R``, ``Left`` / ``Right`` and so
    on), replacing or adding the row for that helper. Returns the mirrored helper's name, or
    ``None`` when the row has no opposite bones on the rig (a centre bone, a missing side).

    The rig is assumed symmetric across its X axis: a rotation (x, y, z) becomes (x, -y, -z)
    and a location (x, y, z) becomes (-x, y, z) in the opposite bones' frames.
    """
    rig = settings.rig
    source = row.bone.strip()
    bone, control = (bpy.utils.flip_name(name.strip()) for name in (row.bone, row.control_bone))
    if rig is None or bone == source or bone not in rig.data.bones or control not in rig.data.bones:
        return None
    triggers = [(t.tolerance, tuple(t.control_rotation), tuple(t.helper_rotation), tuple(t.helper_location))
                for t in row.triggers]
    selected = row.trigger_index
    # Read before adding: adding to the collection can move ``row`` in memory.
    with no_mirroring():
        index = next((i for i, other in enumerate(settings.helpers) if other.bone.strip() == bone), None)
        if index is None:
            settings.helpers.add()
            index = len(settings.helpers) - 1
        target = settings.helpers[index]
        target.bone, target.control_bone = bone, control
        target.triggers.clear()
        for tolerance, (cx, cy, cz), (hx, hy, hz), (lx, ly, lz) in triggers:
            trigger = target.triggers.add()
            trigger.tolerance = tolerance
            trigger.control_rotation = (cx, -cy, -cz)
            trigger.helper_rotation = (hx, -hy, -hz)
            trigger.helper_location = (-lx, ly, lz)
        target['trigger_index'] = selected
    return bone


def auto_mirror(settings, row):
    """Copy an edited row onto the opposite side, unless inside :func:`no_mirroring`."""
    if not _mirroring:
        mirror_helper(settings, row)


def _indices(trigger):
    """``(row index, trigger index)`` of a trigger, from its data path."""
    path = trigger.path_from_id()  # sio_character.helpers[3].triggers[1]
    return tuple(int(part.split(']', 1)[0]) for part in path.split('[')[1:3])


def row_of(trigger):
    """The helper row a trigger belongs to."""
    return trigger.id_data.sio_character.helpers[_indices(trigger)[0]]


def _unresolved(left):
    return ', '.join(f'{bone}: {name}' for bone, name in left)


class SCB_OT_HelperEdit(bpy.types.Operator):
    """Add or remove a procedural helper bone, or give the helpers back to their constraints"""
    bl_idname = 'sio_character.helper_edit'
    bl_label = 'Edit Helper Bones'
    bl_options = {'REGISTER', 'UNDO'}

    action: bpy.props.EnumProperty(items=(
        ('ADD', 'Add', 'Add a helper bone; pick its helper and control bones below'),
        ('REMOVE', 'Remove', 'Remove the selected helper bone (its constraints are restored)'),
        ('RESTORE', 'Restore Constraints',
         'Turn off Live Preview and unmute the constraints it muted'),
    ))

    @classmethod
    def description(cls, context, properties):
        return next(item.description for item in cls.bl_rna.properties['action'].enum_items
                    if item.identifier == properties.action)

    def execute(self, context):
        settings = context.scene.sio_character
        if self.action == 'ADD':
            settings.helpers.add()
            settings.helper_index = len(settings.helpers) - 1
            return {'FINISHED'}
        if self.action == 'RESTORE':
            settings.helper_preview = False  # its update restores what it can
            left = [record for row in settings.helpers for record in restore_constraints(row)]
            if left:
                self.report({'WARNING'}, f'Not found, so still muted (rename them back and '
                                         f'Restore again): {_unresolved(left)}')
            return {'FINISHED'}
        row = active_helper(settings)
        if row is None:
            self.report({'ERROR'}, 'Select a helper bone')
            return {'CANCELLED'}
        left = release_helper(row, context.scene)
        if left:
            self.report({'WARNING'}, f'Not found, so still muted (unmute them by hand): {_unresolved(left)}')
        settings.helpers.remove(settings.helper_index)
        settings.helper_index = min(settings.helper_index, len(settings.helpers) - 1)
        return {'FINISHED'}


class SCB_OT_HelperTrigger(bpy.types.Operator):
    """Add, remove or record a trigger of the selected helper bone (copied onto the opposite
    side's helper)"""
    bl_idname = 'sio_character.helper_trigger'
    bl_label = 'Edit Helper Triggers'
    bl_options = {'REGISTER', 'UNDO'}

    action: bpy.props.EnumProperty(items=(
        ('ADD', 'Add', 'Add a copy of the selected trigger; pose the bones and Record it'),
        ('REMOVE', 'Remove', 'Remove the selected trigger'),
        ('RECORD', 'Record', 'Store the current pose of the control and helper bones in the '
                             'selected trigger. With Live Preview on, select the helper in Pose '
                             'Mode first: the preview leaves the active helper to you'),
    ))

    @classmethod
    def description(cls, context, properties):
        return next(item.description for item in cls.bl_rna.properties['action'].enum_items
                    if item.identifier == properties.action)

    def execute(self, context):
        settings = context.scene.sio_character
        row = active_helper(settings)
        if row is None:
            self.report({'ERROR'}, 'Select a helper bone')
            return {'CANCELLED'}
        index = row.trigger_index
        has_trigger = 0 <= index < len(row.triggers)
        if self.action == 'ADD':
            limit = _bones_math().MAX_TRIGGERS
            if len(row.triggers) >= limit:
                self.report({'ERROR'}, f'Source allows at most {limit} triggers')
                return {'CANCELLED'}
            # Plain values: adding to the collection can move the selected trigger in memory.
            values = [value if isinstance(value, float) else tuple(value)
                      for value in (getattr(row.triggers[index], name) for name in _TRIGGER_FIELDS)
                      ] if has_trigger else ()
            with no_mirroring():
                trigger = row.triggers.add()
                for name, value in zip(_TRIGGER_FIELDS, values):
                    setattr(trigger, name, value)
            row['trigger_index'] = len(row.triggers) - 1
            auto_mirror(settings, row)
            return {'FINISHED'}
        if not has_trigger:
            self.report({'ERROR'}, f'{row.bone or "The helper"} has no trigger selected')
            return {'CANCELLED'}
        if self.action == 'REMOVE':
            row.triggers.remove(index)
            row['trigger_index'] = min(index, len(row.triggers) - 1)
            auto_mirror(settings, row)
            return {'FINISHED'}
        rig = settings.rig
        if rig is None:
            self.report({'ERROR'}, 'Pick the rig in Model Setup first')
            return {'CANCELLED'}
        try:
            _helper_bones(row, rig)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if settings.helper_preview and not posed_by_hand(row, rig):
            self.report({'ERROR'}, f'Live Preview is posing {row.bone}: select it in Pose Mode to '
                                   'pose it by hand, or turn Live Preview off')
            return {'CANCELLED'}
        context.view_layer.update()
        with no_mirroring():
            capture_trigger(row, row.triggers[index], rig)
        auto_mirror(settings, row)
        return {'FINISHED'}


# (row pointer, trigger index) and time of the last trigger pick, for double clicks.
_last_pick = (None, 0.0)


def trigger_picked(row, context):
    """``trigger_index`` update (a click in the trigger list): a second click on the same
    trigger within the double-click time poses its control and helper like it, muting their
    constraints until Restore. Code that selects a trigger itself writes ``row['trigger_index']``,
    which skips this."""
    global _last_pick
    key, now = (row.as_pointer(), row.trigger_index), time.monotonic()
    if _last_pick[0] != key or now - _last_pick[1] > context.preferences.inputs.mouse_double_click_time / 1000:
        _last_pick = (key, now)
        return
    _last_pick = (None, 0.0)
    rig = row.id_data.sio_character.rig
    if rig is None or not 0 <= row.trigger_index < len(row.triggers):
        return
    try:
        _helper_bones(row, rig)
        mute_constraints(row, rig, (row.control_bone.strip(), row.bone.strip()))
    except ValueError:
        return  # the panel shows what's wrong with the helper
    pose_trigger(row, row.triggers[row.trigger_index], rig)


class SCB_OT_ImportVrd(bpy.types.Operator, ImportHelper):
    """Add the helpers of a $proceduralbones .vrd whose bones the rig has (names through the bone
    rename table, positions in Source units divided by Scale); a helper already listed is replaced"""
    bl_idname = 'sio_character.import_vrd'
    bl_label = 'Import .vrd'
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = '.vrd'
    filter_glob: bpy.props.StringProperty(default='*.vrd', options={'HIDDEN'})

    def execute(self, context):
        settings = context.scene.sio_character
        try:
            text = Path(self.filepath).read_text(encoding='utf-8-sig', errors='replace')
            imported, skipped = import_vrd(settings, text)
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        message = f'{len(imported)} helper bones imported'
        if skipped:
            message += f'; skipped (not in {settings.rig.name}): {", ".join(skipped)}'
        self.report({'WARNING'} if skipped else {'INFO'}, message)
        return {'FINISHED'}


class SCB_OT_AutoHelpers(bpy.types.Operator):
    """Add a twist helper for every bone renamed to hlp_… in the bone rename table: it follows
    the other child of its parent (the hand for the forearm's twist), turning 45° when that one
    turns 90° along its length either way. Helpers already listed are kept"""
    bl_idname = 'sio_character.auto_helpers'
    bl_label = 'Auto Twist Helpers'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        settings = context.scene.sio_character
        try:
            added, kept, skipped = auto_helpers(settings)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        message = f'{len(added)} helper bones added'
        if kept:
            message += f', {len(kept)} already listed'
        if skipped:
            message += f'; no single bone to follow: {", ".join(skipped)}'
        self.report({'WARNING'} if skipped else {'INFO'}, message)
        return {'FINISHED'}


classes = (SCB_OT_HelperEdit, SCB_OT_HelperTrigger, SCB_OT_ImportVrd, SCB_OT_AutoHelpers)
