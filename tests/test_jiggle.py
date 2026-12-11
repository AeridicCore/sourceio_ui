"""Jiggle Bones panel: chain walk, the recipes a chain row makes, presets."""

import contextlib
import io
import unittest
from concurrent.futures import wait
from types import SimpleNamespace

import bpy

from SourceIO.blender_bindings.source1.export_graph.plan import graph_jiggles
from sourceio_ui import derive, jiggle, jiggle_presets, stale, sync
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.flex_plan import PlanError
from sourceio_ui.tests import fixtures, test_build

SCALE = 39.37

#: name → (head, tail, parent): a 3-bone strand, a chain splitting after 2 bones, a lone bone.
CHAIN_BONES = {
    'hair.1': ((0, 0.2, 1.0), (0, 0.2, 0.9), 'root'),
    'hair.2': ((0, 0.2, 0.9), (0, 0.2, 0.8), 'hair.1'),
    'hair.3': ((0, 0.2, 0.8), (0, 0.2, 0.7), 'hair.2'),
    'tail.1': ((0, -0.2, 0.5), (0, -0.3, 0.5), 'root'),
    'tail.2': ((0, -0.3, 0.5), (0, -0.4, 0.5), 'tail.1'),
    'tail.3a': ((0, -0.4, 0.5), (0.05, -0.5, 0.5), 'tail.2'),
    'tail.3b': ((0, -0.4, 0.5), (-0.05, -0.5, 0.5), 'tail.2'),
    'breast.L': ((0.1, 0.1, 0.6), (0.1, 0.15, 0.6), 'root'),
}


def add_chain_bones(rig):
    """Add :data:`CHAIN_BONES` to ``rig``."""
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    for name, (head, tail, parent) in CHAIN_BONES.items():
        bone = rig.data.edit_bones.new(name)
        bone.head, bone.tail, bone.parent = head, tail, rig.data.edit_bones[parent]
    bpy.ops.object.mode_set(mode='OBJECT')


class JiggleTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_scene()
        self.scene = bpy.context.scene
        self.settings = self.scene.sio_character
        self.rig = self.s['rig']
        add_chain_bones(self.rig)

    def add(self, start):
        row = self.settings.jiggle_chains.add()
        row.uid, row.start_bone = jiggle.new_uid(), start
        return row

    def recipes(self, row):
        return jiggle.chain_recipes(row, self.rig, SCALE)

    def test_chain_walk(self):
        self.assertEqual(jiggle.chain_bones(self.rig, 'hair.1'), (['hair.1', 'hair.2', 'hair.3'], None))

    def test_chain_stops_at_split(self):
        bones, note = jiggle.chain_bones(self.rig, 'tail.1')
        self.assertEqual(bones, ['tail.1', 'tail.2'])
        self.assertEqual(note, 'stops at tail.2: 2 children')

    def test_missing_start_bone(self):
        row = self.add('nope')
        self.assertIn('nope', jiggle.chain_problem(row, self.rig))
        with self.assertRaises(ValueError):
            self.recipes(row)

    def test_length_is_source_units(self):
        self.assertAlmostEqual(self.recipes(self.add('hair.1'))[0].length, 0.1 * SCALE, places=4)

    def test_looser_tip(self):
        row = self.add('hair.1')
        row.side_stiffness = row.updown_stiffness = 100
        row.looser_tip = 0.5
        self.assertEqual([round(r.yaw_stiffness, 4) for r in self.recipes(row)], [100, 75, 50])

    def test_motion_sections(self):
        row = self.add('hair.1')
        row.motion = 'SWING'
        row.side_stiffness = 10
        first = self.recipes(row)[0]
        self.assertTrue(first.rigid)
        self.assertFalse(first.flexible)
        self.assertEqual(first.yaw_stiffness, 100)  # a Spring setting: not written while swinging

    def test_bounce_on_start_bone_only(self):
        row = self.add('hair.1')
        row.bounce = True
        self.assertEqual([r.base_spring for r in self.recipes(row)], [True, False, False])

    def test_off_without_bounce_invalid(self):
        row = self.add('breast.L')
        row.motion = 'OFF'
        self.assertIsNotNone(jiggle.chain_problem(row, self.rig))
        row.bounce = True
        self.assertEqual(len(self.recipes(row)), 1)

    def test_every_preset_makes_valid_recipes(self):
        for key in jiggle_presets.PRESETS:
            row = self.add('hair.1')
            jiggle_presets.apply_preset(row, key)
            self.assertTrue(self.recipes(row), key)
            self.assertEqual(row.preset, key)

    def test_preset_resets_unlisted_fields(self):
        row = self.add('hair.1')
        row.allow_stretch = True
        jiggle_presets.apply_preset(row, 'hair')
        self.assertFalse(row.allow_stretch)


class JiggleBuildTest(unittest.TestCase):
    """BuildTest's scene with the chain bones: a hair chain and a bouncing breast bone."""
    add = JiggleTest.add

    def setUp(self):
        test_build.BuildTest.setUp(self)
        self.rig = self.settings.rig
        add_chain_bones(self.rig)
        self.hair = self.add('hair.1')
        jiggle_presets.apply_preset(self.hair, 'hair')
        self.breast = self.add('breast.L')
        jiggle_presets.apply_preset(self.breast, 'breasts')

    def tearDown(self):
        test_build.BuildTest.tearDown(self)

    def jiggle_nodes(self, tree):
        return [node for node in tree.nodes if node.bl_idname == 'SourceIOJiggleBoneNode']

    def test_build_makes_linked_nodes(self):
        tree = build_tree(self.scene)
        nodes = self.jiggle_nodes(tree)
        self.assertEqual(len(nodes), 4)
        target = tree.nodes[OUTPUT_NODE_NAME].inputs['Procedural bones']
        linked = {link.from_node for link in tree.links if link.to_socket == target}
        self.assertTrue(set(nodes) <= linked)
        self.assertEqual(sorted(node[jiggle.JIGGLE_TAG] for node in nodes),
                         sorted([self.hair.uid] * 3 + [self.breast.uid]))

        def key(recipe):
            return recipe.bone, recipe.flexible, recipe.rigid, recipe.base_spring, round(recipe.length, 3)

        expected = [*jiggle.chain_recipes(self.hair, self.rig, self.settings.model_scale),
                    *jiggle.chain_recipes(self.breast, self.rig, self.settings.model_scale)]
        self.assertEqual(sorted(map(key, graph_jiggles(tree.nodes[OUTPUT_NODE_NAME]))), sorted(map(key, expected)))

    def test_build_refuses_off_without_bounce(self):
        self.breast.bounce = False
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: breast\.L: Motion Off needs Bounce'):
            build_tree(self.scene)

    def test_build_refuses_overlap(self):
        self.add('hair.2')
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: hair\.2 is in the chains of hair\.1 and hair\.2'):
            build_tree(self.scene)

    def test_build_refuses_helper_overlap(self):
        helper = self.settings.helpers.add()
        helper.bone, helper.control_bone = 'hair.2', 'tail.1'
        trigger = helper.triggers.add()
        trigger.tolerance = 90.0
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: hair\.2 is also a Procedural Bones helper'):
            build_tree(self.scene)

    def test_stale_after_start_bone_change(self):
        build_tree(self.scene)
        self.hair.side_stiffness = 10.0  # a value: the sync carries it
        self.assertNotIn('Jiggle Bones', stale.changed_parts(self.settings))
        self.hair.start_bone = 'tail.1'
        self.assertIn('Jiggle Bones', stale.changed_parts(self.settings))

    def test_build_clears_node_edited(self):
        build_tree(self.scene)
        self.hair.node_edited = True
        self.assertEqual(bpy.ops.sio_character.build('EXEC_DEFAULT'), {'FINISHED'})
        self.assertFalse(self.hair.node_edited)


class JiggleSyncTest(unittest.TestCase):
    """The built tree's jiggle nodes follow the panel; a node edit flags its chain."""
    add, jiggle_nodes = JiggleTest.add, JiggleBuildTest.jiggle_nodes

    def setUp(self):
        JiggleBuildTest.setUp(self)
        self.tree = build_tree(self.scene)
        sync.snapshot(self.settings)

    def tearDown(self):
        wait([future for _, _, future in derive._jobs])
        derive.ready()
        if bpy.app.timers.is_registered(sync.tick):
            bpy.app.timers.unregister(sync.tick)
        test_build.BuildTest.tearDown(self)

    def settle(self):
        """An edit: the depsgraph handler marks, the timer ticks twice; what it printed."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sync.mark(self.scene)
            sync.tick()
            sync.tick()
        return out.getvalue()

    def node(self, bone='hair.1'):
        return next(node for node in self.jiggle_nodes(self.tree) if node.bone == bone)

    def test_panel_edit_reaches_nodes(self):
        self.hair.side_stiffness = 30.0
        self.settle()
        self.assertAlmostEqual(self.node().yaw_stiffness, 30.0, places=4)

    def edit_node(self):
        self.node().yaw_damping = 9.0
        self.settle()

    def test_node_edit_flags_chain(self):
        self.edit_node()
        self.assertTrue(self.hair.node_edited)
        self.hair.side_damping = 1.0
        self.settle()
        self.assertAlmostEqual(self.node().yaw_damping, 9.0, places=4)  # the hand edit stays

    def test_reset_to_panel(self):
        self.edit_node()
        sync.reset_jiggle_chain(self.settings, self.hair)
        self.assertFalse(self.hair.node_edited)
        self.assertAlmostEqual(self.node().yaw_damping, self.hair.side_damping, places=4)
        self.settle()
        self.assertFalse(self.hair.node_edited)  # its own write isn't taken for a node edit

    def test_scale_change_updates_length(self):
        self.settings.model_scale = 1.0
        self.settle()
        self.assertAlmostEqual(self.node().length, 0.1, places=4)

    def test_missing_bone_skips_chain(self):
        before = self.node().yaw_stiffness
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='EDIT')
        self.rig.data.edit_bones['hair.1'].name = 'strand.1'
        bpy.ops.object.mode_set(mode='OBJECT')
        self.hair.side_stiffness = 5.0
        printed = self.settle()
        self.assertNotIn('Jiggle', printed)
        self.assertEqual(self.node().yaw_stiffness, before)

    def test_preset_on_edited_chain_keeps_nodes(self):
        self.edit_node()
        jiggle_presets.apply_preset(self.hair, 'ears')
        self.settle()
        self.assertAlmostEqual(self.node().yaw_damping, 9.0, places=4)
        self.assertTrue(self.hair.node_edited)

    def test_undo_snapshot_writes_unedited_chains(self):
        self.hair.side_stiffness = 33.0  # not settled: an undo step saved before the timer wrote it
        sync.snapshot(self.settings, reconcile=True)
        self.assertAlmostEqual(self.node().yaw_stiffness, 33.0, places=4)

    def test_rig_armature_update_marks_the_scene(self):
        sync._marked.clear()
        update = SimpleNamespace(id=SimpleNamespace(original=self.rig.data))
        sync.mark(self.scene, SimpleNamespace(updates=[update]))
        self.assertIn(self.scene.name, sync._marked)


if __name__ == '__main__':
    unittest.main()
