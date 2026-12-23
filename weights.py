"""Unweighted vertices: find the ones SourceIO's export refuses, and weight them from the nearest bones.

SourceIO (``geometry_capture._sample``) needs every vertex of a rigged mesh to have a weight above 0 in a
vertex group named after a bone of the rig, unless the whole mesh is rigidly parented to a bone.
"""

import bpy
import numpy as np


def missing_weights(obj, rig) -> list:
    """Indices of ``obj``'s vertices with no weight above 0 for a bone of ``rig``, as SourceIO's
    export checks them (a mesh parented to a bone of the rig needs none)."""
    if rig is None:
        return []
    bones = rig.data.bones
    if obj.parent == rig and obj.parent_type == 'BONE' and obj.parent_bone in bones:
        return []
    bone_groups = {group.index for group in obj.vertex_groups if group.name in bones}
    return [vertex.index for vertex in obj.data.vertices
            if not any(item.weight > 0 and item.group in bone_groups for item in vertex.groups)]


def weighted_bones(obj) -> set:
    """Names of ``obj``'s vertex groups with a weight above 0 on some vertex, plus its parent bone
    when it is bone-parented (every vertex follows that bone)."""
    used = {item.group for vertex in obj.data.vertices for item in vertex.groups if item.weight > 0}
    names = {group.name for group in obj.vertex_groups if group.index in used}
    if obj.parent_type == 'BONE' and obj.parent_bone:
        names.add(obj.parent_bone)
    return names


def _segment_distances(points, heads, tails):
    """``(len(points), len(heads))`` distances from each point to each bone segment."""
    axis = tails - heads
    length2 = np.maximum((axis * axis).sum(axis=1), 1e-12)
    offset = points[:, None, :] - heads[None, :, :]
    t = np.clip((offset * axis[None]).sum(axis=2) / length2, 0.0, 1.0)
    return np.linalg.norm(offset - t[..., None] * axis[None], axis=2)


def fix_missing_weights(obj, rig) -> int:
    """Weight ``obj``'s unweighted vertices (:func:`missing_weights`) from their two nearest bones,
    blended by distance, in the rest pose. Candidates are the bones the mesh already has weights for;
    a mesh with none uses every deform bone. Returns how many vertices were weighted."""
    missing = missing_weights(obj, rig)
    if not missing:
        return 0
    bones = rig.data.bones
    used = {item.group for vertex in obj.data.vertices for item in vertex.groups if item.weight > 0}
    names = [group.name for group in obj.vertex_groups if group.index in used and group.name in bones]
    if not names:
        names = [bone.name for bone in bones if bone.use_deform]
    if not names:
        raise ValueError(f'{rig.name} has no deform bones to weight {obj.name} to')
    to_world = np.array(rig.matrix_world)
    heads = np.array([bones[name].head_local for name in names]) @ to_world[:3, :3].T + to_world[:3, 3]
    tails = np.array([bones[name].tail_local for name in names]) @ to_world[:3, :3].T + to_world[:3, 3]
    mesh_world = np.array(obj.matrix_world)
    coordinates = np.empty(len(obj.data.vertices) * 3)
    obj.data.vertices.foreach_get('co', coordinates)
    points = coordinates.reshape(-1, 3)[missing] @ mesh_world[:3, :3].T + mesh_world[:3, 3]

    distances = _segment_distances(points, heads, tails)
    nearest = np.argsort(distances, axis=1)[:, :2]
    near = np.take_along_axis(distances, nearest, axis=1)
    if near.shape[1] == 1:
        weights = np.ones_like(near)
    else:  # inverse distance: each bone gets the other's share of the pair's distance
        total = near.sum(axis=1, keepdims=True)
        weights = np.where(total > 0, near[:, ::-1] / np.where(total > 0, total, 1.0), [1.0, 0.0])
    groups = [obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name) for name in names]
    for vertex, picks, values in zip(missing, nearest, weights):
        for pick, value in zip(picks, values):
            if value > 0:
                groups[pick].add([vertex], float(value), 'REPLACE')
    return len(missing)


class SCB_OT_FixMissingWeights(bpy.types.Operator):
    """Weight the selected model's unweighted vertices from the nearest bones it already uses
    (every deform bone if it uses none), blended by distance; SourceIO can't export them otherwise"""
    bl_idname = 'sio_character.fix_missing_weights'
    bl_label = 'Fix Missing Weights'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        settings = context.scene.sio_character
        return (settings.rig is not None and 0 <= settings.mesh_index < len(settings.meshes)
                and settings.meshes[settings.mesh_index].obj is not None)

    def execute(self, context):
        settings = context.scene.sio_character
        row = settings.meshes[settings.mesh_index]
        if row.obj.mode == 'EDIT':  # vertex groups can't be written in Edit Mode
            self.report({'ERROR'}, f'{row.obj.name}: leave Edit Mode first')
            return {'CANCELLED'}
        try:
            count = fix_missing_weights(row.obj, settings.rig)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        row.missing_weights = len(missing_weights(row.obj, settings.rig))
        self.report({'INFO'}, f'{row.obj.name}: weighted {count} vertices')
        return {'FINISHED'}


classes = (SCB_OT_FixMissingWeights,)
