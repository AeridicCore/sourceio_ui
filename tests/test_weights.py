"""Unweighted vertices: Scan flags them, Fix Missing Weights weights them from the nearest bones."""

import tempfile
import unittest
from pathlib import Path

import bpy

from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from SourceIO.blender_bindings.source1.export_graph.write import export_plan
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.scan import scan_scene
from sourceio_ui.weights import fix_missing_weights, missing_weights


def _rig():
    """Bones ``a`` at x=0 and ``b`` at x=4 along +Z, ``c`` far out at y=10, ``ctrl`` not deforming."""
    rig = bpy.data.objects.new('rig', bpy.data.armatures.new('rig'))
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    for name, head in (('a', (0, 0, 0)), ('b', (4, 0, 0)), ('c', (0, 10, 0)), ('ctrl', (1, 0, 0))):
        bone = rig.data.edit_bones.new(name)
        bone.head, bone.tail = head, (head[0], head[1], head[2] + 1)
        bone.use_deform = name != 'ctrl'
    bpy.ops.object.mode_set(mode='OBJECT')
    return rig


def _mesh(rig, points, groups, faces=()):
    """Mesh of vertices at ``points`` on ``rig``; ``groups`` = ``{group: {vertex: weight}}``."""
    mesh = bpy.data.meshes.new('hair')
    mesh.from_pydata(points, [], list(faces))
    obj = bpy.data.objects.new('hair', mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = rig
    obj.modifiers.new('Armature', 'ARMATURE').object = rig
    for name, weights in groups.items():
        group = obj.vertex_groups.new(name=name)
        for index, weight in weights.items():
            group.add([index], weight, 'REPLACE')
    return obj


def _weights(obj, index):
    return {obj.vertex_groups[g.group].name: round(g.weight, 4) for g in obj.data.vertices[index].groups
            if g.weight > 0}


class MissingWeightsTest(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_homefile(use_empty=True)
        self.rig = _rig()
        self.scene = bpy.context.scene
        self.settings = self.scene.sio_character

    def row(self, obj):
        return next(r for r in self.settings.meshes if r.obj == obj)

    def test_scan_counts_vertices_without_a_bone_weight(self):
        # 1: no group; 2: weight 0; 3: only a group that isn't a bone. All three fail SourceIO's export.
        obj = _mesh(self.rig, [(0, 0, 0), (0, 0, 1), (4, 0, 0), (4, 0, 1)],
                    {'a': {0: 1.0, 2: 0.0}, 'mask': {3: 1.0}})
        weighted = _mesh(self.rig, [(0, 0, 0)], {'a': {0: 1.0}})
        scan_scene(self.scene)
        self.assertEqual(self.row(obj).missing_weights, 3)
        self.assertEqual(self.row(weighted).missing_weights, 0)

    def test_rigid_bone_parenting_needs_no_weights(self):
        obj = _mesh(self.rig, [(0, 0, 0)], {})
        obj.parent_type, obj.parent_bone = 'BONE', 'a'
        scan_scene(self.scene)
        self.assertEqual(self.row(obj).missing_weights, 0)

    def test_fix_uses_only_the_bones_the_mesh_has_weights_for(self):
        # Vertex 2 sits on c, but the mesh only uses a and b: it goes to those, blended by distance.
        obj = _mesh(self.rig, [(0, 0, 0.5), (4, 0, 0.5), (0, 10, 0.5), (1, 0, 0.5), (0, 0, 0.2)],
                    {'a': {0: 1.0}, 'b': {1: 1.0}, 'c': {}})
        scan_scene(self.scene)
        self.assertEqual(fix_missing_weights(obj, self.rig), 3)
        self.assertEqual(_weights(obj, 2), {'a': 0.5185, 'b': 0.4815})  # distances 10 and sqrt(116)
        self.assertEqual(_weights(obj, 3), {'a': 0.75, 'b': 0.25})  # distances 1 and 3
        self.assertEqual(_weights(obj, 4), {'a': 1.0})  # on bone a
        self.assertEqual(_weights(obj, 0), {'a': 1.0})  # weighted vertices are left alone
        self.assertEqual(missing_weights(obj, self.rig), [])

    def test_fix_without_bone_weights_uses_the_nearest_deform_bones(self):
        obj = _mesh(self.rig, [(0, 9, 0.5), (1, 0, 0.5)], {})
        scan_scene(self.scene)
        self.assertEqual(fix_missing_weights(obj, self.rig), 2)
        self.assertEqual(_weights(obj, 0), {'c': 0.9, 'a': 0.1})
        self.assertEqual(_weights(obj, 1), {'a': 0.75, 'b': 0.25})  # ctrl is nearer but doesn't deform

    def test_fixed_mesh_exports(self):
        obj = _mesh(self.rig, [(0, 0, 0), (1, 0, 0), (0, 1, 0)], {'a': {0: 1.0}}, faces=[(0, 1, 2)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'game').mkdir()
            (root / 'game' / 'gameinfo.txt').write_text('')
            settings = self.settings
            settings.model_path, settings.material_dir = 'models/test/hair.mdl', 'models/test'
            settings.content_root, settings.game_root = str(root / 'content'), str(root / 'game')
            scan_scene(self.scene)
            self.row(obj).role = 'MODEL'
            with self.assertRaisesRegex(Exception, 'no weights'):
                export_plan(plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]))
            fix_missing_weights(obj, self.rig)
            export_plan(plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]))
