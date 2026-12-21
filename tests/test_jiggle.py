"""Jiggle Bones panel: chain walk, the recipes a chain row makes, presets."""

import contextlib
import io
import json
import tempfile
import unittest
from concurrent.futures import wait
from pathlib import Path
from types import SimpleNamespace

import bpy

from SourceIO.blender_bindings.source1.export_graph.plan import graph_jiggles
from sourceio_ui import derive, jiggle, jiggle_presets, procedural, stale, sync, ui
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree, feeding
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
    'ear.L': ((0.1, 0.0, 1.1), (0.15, 0.0, 1.2), 'root'),
    'ear.L.001': ((0.15, 0.0, 1.2), (0.2, 0.0, 1.3), 'ear.L'),
    'ear.R': ((-0.1, 0.0, 1.1), (-0.15, 0.0, 1.2), 'root'),
    'ear.R.001': ((-0.15, 0.0, 1.2), (-0.2, 0.0, 1.3), 'ear.R'),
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

    def test_reversed_limit_is_a_problem(self):
        row = self.add('hair.1')
        row.side_limit = (30.0, -30.0)
        self.assertIsNone(jiggle.chain_problem(row, self.rig))  # not ticked: not written
        row.use_side_limit = True
        self.assertIn('Around Z Limit', jiggle.chain_problem(row, self.rig))
        row.motion, row.bounce = 'OFF', True
        self.assertIsNone(jiggle.chain_problem(row, self.rig))  # limits aren't written without motion
        row.bounce_range_up = (2.0, -2.0)
        self.assertIn('Z Range', jiggle.chain_problem(row, self.rig))

    def test_swing_has_no_weight(self):
        """SFM ignores a Swing bone's tip_mass; SourceIO's simulation would let it pull the bone down."""
        row = self.add('hair.1')
        row.weight = 50.0
        self.assertTrue(all(recipe.tip_mass == 50.0 for recipe in self.recipes(row)))
        row.motion = 'SWING'
        self.assertTrue(all(recipe.tip_mass == 0.0 for recipe in self.recipes(row)))

    def test_recipes_are_along_the_bone(self):
        self.assertTrue(all(recipe.y_forward for recipe in self.recipes(self.add('hair.1'))))

    def test_limits_convert_to_engine_signs(self):
        """The panel's ranges are Blender bone rotations (about Z, about X) and offsets (X, Y, Z); along the bone
        the engine's yaw is minus the turn about Z, its pitch minus the turn about X, its up minus Z."""
        row = self.add('breast.L')
        row.use_side_limit, row.side_limit = True, (-10.0, 30.0)
        row.use_updown_limit, row.updown_limit = True, (-5.0, 20.0)
        row.bounce = True
        row.bounce_range_left, row.bounce_range_up, row.bounce_range_forward = (-1.0, 2.0), (-1.0, 3.0), (-4.0, 5.0)
        recipe = self.recipes(row)[0]
        self.assertEqual(recipe.yaw_constraint, (-30.0, 10.0))
        self.assertEqual(recipe.pitch_constraint, (-20.0, 5.0))
        self.assertEqual(recipe.base_left_constraint, (-1.0, 2.0))
        self.assertEqual(recipe.base_up_constraint, (-3.0, 1.0))
        self.assertEqual(recipe.base_forward_constraint, (-4.0, 5.0))

    def test_every_preset_makes_valid_recipes(self):
        for key in jiggle_presets.PRESETS:
            row = self.add('hair.1')
            jiggle_presets.apply_preset(row, key)
            self.assertTrue(self.recipes(row), key)
            self.assertEqual(row.preset, key)

    def test_bone_names_ask_for_presets_by_whole_word(self):
        cases = {'DEF-hair.L.001': 'hair', 'DEF-hairback': 'hair', 'LeftEarTip': 'ears', 'DEF-forearm.L': None,
                 'DEF-breast.Inn.R': 'breasts', 'DEF-butt.B.L': 'butt', 'DEF-buttcrack': None,
                 'ponytail.001': 'ponytail', 'DEF-tail.002': 'tail', 'DEF-dress.L.004': 'cloth',
                 'Earring_L': 'dangling', 'DEF-spine.003': None}
        self.assertEqual({name: jiggle_presets.preset_for(name) for name in cases}, cases)

    def test_preset_resets_unlisted_fields(self):
        row = self.add('hair.1')
        row.allow_stretch = True
        jiggle_presets.apply_preset(row, 'hair')
        self.assertFalse(row.allow_stretch)


class JiggleQcImportTest(unittest.TestCase):
    """$jigglebone blocks written by SourceIO from panel rows read back into the same rows."""

    def setUp(self):
        self.s = fixtures.make_scene()
        self.scene = bpy.context.scene
        self.settings = self.scene.sio_character
        self.rig = self.settings.rig = self.s['rig']
        add_chain_bones(self.rig)
        self.settings.jiggle_mirror = False
        table = self.settings.bone_table = bpy.data.texts.new('renames')
        table.from_string(''.join(f'{name} = {name.replace(".", "_")}_bip\n' for name in CHAIN_BONES))

    def row(self, start, **values):
        row = self.settings.jiggle_chains.add()
        row.uid, row.start_bone = jiggle.new_uid(), start
        for name, value in values.items():
            setattr(row, name, value)
        return row

    def qc(self):
        """The QC the rows make, under their exported names, as Build writes it."""
        bones_math = procedural._bones_math()
        renames = procedural.bone_names(self.settings)
        return '\n'.join(bones_math.render_jiggle(recipe, renames[recipe.bone])
                         for row in self.settings.jiggle_chains
                         for recipe in jiggle.chain_recipes(row, self.rig, SCALE))

    def assert_values(self, row, expected):
        for name, value in expected.items():
            got = getattr(row, name)
            if isinstance(value, float):
                self.assertAlmostEqual(got, value, places=3, msg=name)
            elif isinstance(value, tuple):
                for a, b in zip(got, value):
                    self.assertAlmostEqual(a, b, places=3, msg=name)
            else:
                self.assertEqual(got, value, name)

    def test_rows_come_back_from_their_qc(self):
        chains = {
            'hair.1': dict(motion='SPRING', side_stiffness=80.0, updown_stiffness=60.0, side_damping=6.0,
                           updown_damping=4.0, weight=20.0, looser_tip=0.5, use_bend_limit=True, bend_limit=40.0,
                           use_side_limit=True, side_limit=(-10.0, 30.0), use_updown_limit=True,
                           updown_limit=(-5.0, 20.0), side_friction=0.2, updown_bounciness=0.3,
                           allow_stretch=True, stretch_stiffness=50.0, stretch_damping=2.0),
            'tail.1': dict(motion='SWING', use_bend_limit=True, bend_limit=30.0, side_bounciness=0.1),
            'breast.L': dict(motion='OFF', bounce=True, bounce_stiffness=120.0, bounce_damping=8.0,
                             bounce_mass=3.0, bounce_range_left=(-1.0, 3.0), bounce_range_up=(-2.0, 4.0),
                             bounce_range_forward=(-0.5, 0.5), bounce_friction_up=0.4),
        }
        for start, values in chains.items():
            self.row(start, **values)
        qc = '// comments and other commands stay out\n$modelname "x.mdl"\n' + self.qc()
        self.settings.jiggle_chains.clear()
        self.row('hair.1', motion='SWING', side_stiffness=5.0)  # an existing row is replaced in place
        imported, skipped = jiggle.import_qc(self.settings, qc, procedural.bone_names(self.settings))
        self.assertEqual((sorted(imported), skipped), (sorted(chains), []))
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['hair.1', 'tail.1', 'breast.L'])
        for start, values in chains.items():
            row = next(r for r in self.settings.jiggle_chains if r.start_bone == start)
            self.assert_values(row, values)
            self.assertTrue(row.uid)

    def test_import_button_reads_a_qc_file(self):
        self.row('ear.L', motion='SWING', bend_limit=25.0, use_bend_limit=True)
        qc = self.qc()
        self.settings.jiggle_chains.clear()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'char.qc'
            path.write_text(qc)
            self.assertEqual(bpy.ops.sio_character.import_jiggle_qc(filepath=str(path)), {'FINISHED'})
        (row,) = self.settings.jiggle_chains
        self.assertEqual((row.start_bone, row.motion, row.bend_limit), ('ear.L', 'SWING', 25.0))

    def test_unknown_bones_are_skipped_and_none_is_an_error(self):
        qc = ('$jigglebone "hair_1_bip" { is_rigid { length 5 } }\n'
              '$JiggleBone nobody\n{\n is_flexible\n {\n  yaw_stiffness 10\n }\n}\n')
        imported, skipped = jiggle.import_qc(self.settings, qc, procedural.bone_names(self.settings))
        self.assertEqual((imported, skipped), (['hair.1'], ['nobody']))
        self.assertEqual(self.settings.jiggle_chains[0].motion, 'SWING')
        with self.assertRaisesRegex(ValueError, 'jigglebone'):
            jiggle.import_qc(self.settings, '$modelname "x.mdl"', {})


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
        linked = set(feeding(target))
        self.assertTrue(set(nodes) <= linked)
        self.assertEqual(sorted(node[jiggle.JIGGLE_TAG] for node in nodes),
                         sorted([self.hair.uid] * 3 + [self.breast.uid]))

        def key(recipe):
            return recipe.bone, recipe.flexible, recipe.rigid, recipe.base_spring, round(recipe.length, 3)

        expected = [*jiggle.chain_recipes(self.hair, self.rig, self.settings.model_scale),
                    *jiggle.chain_recipes(self.breast, self.rig, self.settings.model_scale)]
        self.assertEqual(sorted(map(key, graph_jiggles(tree.nodes[OUTPUT_NODE_NAME]))), sorted(map(key, expected)))

    def test_build_marks_nodes_along_the_bone(self):
        nodes = self.jiggle_nodes(build_tree(self.scene))
        self.assertTrue(nodes)
        self.assertTrue(all(node.y_forward for node in nodes))

    def test_build_refuses_off_without_bounce(self):
        self.breast.bounce = False
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: chain 2 \(breast\.L\): Motion Off needs Bounce'):
            build_tree(self.scene)

    def test_build_names_a_chain_without_start_bone(self):
        self.add('')
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: chain 3: pick its start bone'):
            build_tree(self.scene)

    def test_build_refuses_overlap(self):
        self.add('hair.2')
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: hair\.2 is in chain 1 \(hair\.1\) and chain 3 '
                                               r'\(hair\.2\)'):
            build_tree(self.scene)

    def test_build_refuses_two_chains_on_one_start_bone(self):
        self.add('hair.1')
        with self.assertRaisesRegex(PlanError, r'Jiggle Bones: hair\.1 is in chain 1 \(hair\.1\) and chain 3 '
                                               r'\(hair\.1\)'):
            build_tree(self.scene)

    def test_tree_built_before_jiggle_bones_has_no_warning(self):
        self.settings.jiggle_chains.clear()
        tree = build_tree(self.scene)
        built = json.loads(tree[stale.STALE_TAG])
        del built['Jiggle Bones']  # what a tree built before this panel existed stores
        tree[stale.STALE_TAG] = json.dumps(built)
        self.assertEqual(stale.changed_parts(self.settings), [])
        self.add('hair.1')
        self.assertEqual(stale.changed_parts(self.settings), ['Jiggle Bones'])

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

    def test_file_saved_before_along_the_bone_is_brought_along_on_load(self):
        """A file saved before chains were exported along the bone: its nodes lack the flag and hold the old
        signs. Loading (snapshot) writes unedited chains from the panel and turns edited ones' frames only."""
        self.hair.use_side_limit, self.hair.side_limit = True, (-10.0, 30.0)
        self.settle()
        hair_nodes = jiggle.chain_nodes(self.tree, self.hair.uid)
        breast_node = jiggle.chain_nodes(self.tree, self.breast.uid)[0]
        for node in (*hair_nodes, breast_node):
            node.y_forward = False
        hair_nodes[0].yaw_constraint = (-10.0, 30.0)  # the old, unconverted sign
        self.breast.node_edited, breast_node.base_mass = True, 7.0  # edited in the nodes: kept
        sync.snapshot(self.settings)
        self.assertTrue(all(node.y_forward for node in hair_nodes))
        self.assertEqual(tuple(hair_nodes[0].yaw_constraint), (-30.0, 10.0))
        self.assertTrue(breast_node.y_forward)
        self.assertEqual(breast_node.base_mass, 7.0)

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


class JiggleUiTest(unittest.TestCase):
    setUp, add = JiggleTest.setUp, JiggleTest.add

    def test_add_takes_active_bone(self):
        self.settings.rig = self.rig
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='POSE')
        self.rig.data.bones.active = self.rig.data.bones['tail.1']
        self.assertEqual(bpy.ops.sio_character.jiggle_edit(action='ADD'), {'FINISHED'})
        row = self.settings.jiggle_chains[self.settings.jiggle_index]
        self.assertEqual((row.start_bone, row.preset), ('tail.1', 'hair'))
        self.assertTrue(row.uid)

    def test_auto_adds_named_chains_and_leaves_existing_ones(self):
        self.settings.rig = self.rig
        uid = self.add('hair.2').uid  # inside the hair.1 strand: that strand is taken
        self.assertEqual(bpy.ops.sio_character.jiggle_auto(), {'FINISHED'})
        rows = list(self.settings.jiggle_chains)
        self.assertEqual((rows[0].uid, rows[0].start_bone), (uid, 'hair.2'))
        # tail.3a/b start their own chains: tail.2 branches; the ears' .001 bones continue them
        self.assertEqual(sorted((row.start_bone, row.preset) for row in rows[1:]),
                         [('breast.L', 'breasts'), ('ear.L', 'ears'), ('ear.R', 'ears'), ('tail.1', 'tail'),
                          ('tail.3a', 'tail'), ('tail.3b', 'tail')])
        self.assertTrue(all(row.uid for row in rows))
        self.assertEqual(bpy.ops.sio_character.jiggle_auto(), {'CANCELLED'})  # nothing new the second time

    def test_add_without_active_rig_leaves_start_empty(self):
        self.settings.rig = self.rig
        bpy.context.view_layer.objects.active = None
        bpy.ops.sio_character.jiggle_edit(action='ADD')
        self.assertEqual(self.settings.jiggle_chains[0].start_bone, '')

    def test_remove(self):
        self.add('hair.1')
        self.add('tail.1')
        self.settings.jiggle_index = 1
        bpy.ops.sio_character.jiggle_edit(action='REMOVE')
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['hair.1'])
        self.assertEqual(self.settings.jiggle_index, 0)

    def test_copy_paste_chain_values(self):
        ui._copied_chain = None
        self.assertFalse(bpy.ops.sio_character.jiggle_paste.poll())  # nothing copied yet
        source, target = self.add('hair.1'), self.add('tail.1')
        jiggle_presets.apply_preset(source, 'dangling')
        source.side_stiffness, source.use_side_limit, source.side_limit = 33.0, True, (-5.0, 7.0)
        jiggle_presets.apply_preset(target, 'ears')
        target.node_edited = True
        self.settings.jiggle_index = 0
        self.assertEqual(bpy.ops.sio_character.jiggle_copy(), {'FINISHED'})
        self.settings.jiggle_index = 1
        self.assertEqual(bpy.ops.sio_character.jiggle_paste(), {'FINISHED'})
        for prop in source.bl_rna.properties:
            name = prop.identifier
            if name in ('uid', 'start_bone', 'node_edited', 'rna_type', 'name'):
                continue
            value, pasted = getattr(source, name), getattr(target, name)
            self.assertEqual(tuple(pasted) if hasattr(pasted, '__len__') and not isinstance(pasted, str)
                             else pasted, tuple(value) if hasattr(value, '__len__') and not isinstance(value, str)
                             else value, name)
        self.assertEqual((target.start_bone, target.node_edited), ('tail.1', True))
        self.assertNotEqual(target.uid, source.uid)

    def test_paste_reaches_every_chain_with_a_selected_bone(self):
        self.settings.rig, self.settings.jiggle_mirror = self.rig, False
        source, hair, tail, ear = (self.add(name) for name in ('breast.L', 'hair.1', 'tail.1', 'ear.L'))
        source.side_stiffness = 33.0
        self.settings.jiggle_index = 0
        bpy.ops.sio_character.jiggle_copy()
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='POSE')
        for pose_bone in self.rig.pose.bones:
            pose_bone.select = pose_bone.name in ('hair.2', 'tail.1')  # one inside a chain, one its start
        self.settings.jiggle_index = 3  # ear.L: the selected row is pasted to as well
        self.assertEqual(bpy.ops.sio_character.jiggle_paste(), {'FINISHED'})
        self.assertEqual([row.side_stiffness for row in (hair, tail, ear)], [33.0] * 3)
        bpy.ops.object.mode_set(mode='OBJECT')  # outside Pose Mode only the selected row
        source.side_stiffness = 44.0
        self.settings.jiggle_index = 0
        bpy.ops.sio_character.jiggle_copy()
        self.settings.jiggle_index = 3
        bpy.ops.sio_character.jiggle_paste()
        self.assertEqual([row.side_stiffness for row in (hair, tail, ear)], [33.0, 33.0, 44.0])

    def chain(self, start):
        return next(row for row in self.settings.jiggle_chains if row.start_bone == start)

    def test_mirror_adds_the_opposite_chain(self):
        self.settings.rig = self.rig
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='POSE')
        self.rig.data.bones.active = self.rig.data.bones['ear.L']
        bpy.ops.sio_character.jiggle_edit(action='ADD')
        self.assertEqual(sorted(row.start_bone for row in self.settings.jiggle_chains), ['ear.L', 'ear.R'])
        self.assertEqual(self.settings.jiggle_chains[self.settings.jiggle_index].start_bone, 'ear.L')
        self.assertEqual(jiggle_presets.chain_values(self.chain('ear.R')),
                         jiggle_presets.chain_values(self.chain('ear.L')))
        self.assertNotEqual(self.chain('ear.R').uid, self.chain('ear.L').uid)

    def test_mirror_copies_edits_with_the_sides_flipped(self):
        self.settings.rig = self.rig
        row = self.add('ear.L')
        row.side_stiffness = 12.0
        row.use_side_limit, row.side_limit = True, (-10.0, 30.0)
        row.use_updown_limit, row.updown_limit = True, (-5.0, 20.0)
        row.bounce, row.bounce_range_left, row.bounce_range_up = True, (-1.0, 3.0), (-2.0, 4.0)
        opposite = self.chain('ear.R')
        self.assertEqual(opposite.side_stiffness, 12.0)
        self.assertTrue(opposite.use_side_limit and opposite.bounce)
        self.assertEqual(tuple(opposite.side_limit), (-30.0, 10.0))  # sideways is mirrored
        self.assertEqual(tuple(opposite.bounce_range_left), (-3.0, 1.0))
        self.assertEqual(tuple(opposite.updown_limit), (-5.0, 20.0))  # up/down is not
        self.assertEqual(tuple(opposite.bounce_range_up), (-2.0, 4.0))
        opposite.side_stiffness = 70.0  # and back the other way
        self.assertEqual(self.chain('ear.L').side_stiffness, 70.0)

    def test_paste_and_preset_reach_the_opposite_chain(self):
        self.settings.rig = self.rig
        row = self.add('ear.L')
        self.settings.jiggle_index = 0
        bpy.ops.sio_character.jiggle_preset(preset='tail')
        self.assertEqual(self.chain('ear.R').preset, 'tail')

    def test_mirror_removes_the_opposite_chain_too(self):
        self.settings.rig = self.rig
        self.add('hair.1').side_stiffness = 12.0  # a centre chain stays
        self.add('ear.L').side_stiffness = 12.0  # adds ear.R
        self.settings.jiggle_index = next(i for i, row in enumerate(self.settings.jiggle_chains)
                                          if row.start_bone == 'ear.R')
        bpy.ops.sio_character.jiggle_edit(action='REMOVE')
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['hair.1'])
        self.assertEqual(self.settings.jiggle_index, 0)
        self.add('ear.L').side_stiffness = 12.0
        self.settings.jiggle_mirror = False
        self.settings.jiggle_index = 1
        bpy.ops.sio_character.jiggle_edit(action='REMOVE')
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['hair.1', 'ear.R'])

    def test_mirror_off_leaves_the_other_side(self):
        self.settings.rig = self.rig
        self.settings.jiggle_mirror = False
        row = self.add('ear.L')
        row.side_stiffness = 12.0
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['ear.L'])

    def test_centre_chain_has_no_mirror(self):
        self.settings.rig = self.rig
        self.add('hair.1').side_stiffness = 12.0
        self.assertEqual([row.start_bone for row in self.settings.jiggle_chains], ['hair.1'])

    def test_preset_operator(self):
        row = self.add('hair.1')
        bpy.ops.sio_character.jiggle_preset(preset='ears')
        self.assertEqual(row.preset, 'ears')

    def test_selecting_a_chain_bone_selects_its_row(self):
        self.settings.rig, self.settings.jiggle_mirror = self.rig, False
        self.add('hair.1')
        self.add('tail.1')
        bpy.context.view_layer.objects.active = self.rig
        self.settings.jiggle_index = 0
        self.rig.data.bones.active = self.rig.data.bones['tail.2']  # inside the tail chain
        procedural.sync_active_rows(self.scene)
        self.assertEqual(self.settings.jiggle_index, 1)
        self.rig.data.bones.active = self.rig.data.bones['hair.3']
        procedural.sync_active_rows(self.scene)
        self.assertEqual(self.settings.jiggle_index, 0)
        self.rig.data.bones.active = self.rig.data.bones['tail.3a']  # past the split: in no chain
        procedural.sync_active_rows(self.scene)
        self.assertEqual(self.settings.jiggle_index, 0)
        # A row picked in the list stays picked while the active bone doesn't change.
        self.settings.jiggle_index = 1
        procedural.sync_active_rows(self.scene)
        self.assertEqual(self.settings.jiggle_index, 1)

    def test_reset_to_preset(self):
        row = self.add('hair.1')
        bpy.ops.sio_character.jiggle_preset(preset='ears')
        row.side_stiffness, row.bend_limit, row.bounce = 5.0, 80.0, True
        bpy.ops.sio_character.jiggle_preset_reset()
        self.assertEqual(row.preset, 'ears')
        self.assertEqual((row.side_stiffness, row.bend_limit, row.bounce), (150.0, 20.0, False))

    def test_reset_to_preset_needs_a_preset(self):
        self.add('hair.1').preset = ''
        self.assertFalse(bpy.ops.sio_character.jiggle_preset_reset.poll())

    def test_bone_line(self):
        self.settings.rig = self.rig
        self.assertEqual(ui.jiggle_line(self.add('hair.1'), self.rig), ('hair.1 → hair.3 (3 bones)', 'BONE_DATA'))
        self.assertEqual(ui.jiggle_line(self.add('tail.1'), self.rig),
                         ('tail.1 → tail.2 (2 bones), stops at tail.2: 2 children', 'INFO'))
        off = self.add('breast.L')
        off.motion = 'OFF'
        self.assertEqual(ui.jiggle_line(off, self.rig)[1], 'ERROR')
        off.bounce = True
        self.assertEqual(ui.jiggle_line(off, self.rig), ('Bounce only: start bone', 'BONE_DATA'))
        off.bounce_range_left = (1.0, -1.0)
        self.assertEqual(ui.jiggle_line(off, self.rig)[1], 'ERROR')

    def test_panel_draws_every_section(self):
        """Draw the panel with every section open into a layout that checks each property exists."""
        drawn = []

        class Layout:
            def __getattr__(self, name):
                return lambda *args, **kwargs: self

            def __setattr__(self, name, value):
                pass

            def prop(self, data, name, **kwargs):
                assert name in data.bl_rna.properties, name
                drawn.append(name)

            def prop_search(self, data, name, *args, **kwargs):
                self.prop(data, name)

            def panel(self, idname, **kwargs):
                return self, self

        self.settings.rig = self.rig
        row = self.add('hair.1')
        row.node_edited = True
        row.motion, row.bounce = 'SPRING', True
        panel = SimpleNamespace(layout=Layout())
        ui.SCB_PT_jiggle.draw(panel, SimpleNamespace(scene=self.scene))
        self.assertTrue({'jiggle_simulate', 'jiggle_mirror', 'start_bone', 'motion', 'bounce', 'bend_limit',
                         'side_stiffness', 'weight', 'allow_stretch',
                         'bounce_range_forward', 'bounce_friction_up'} <= set(drawn))
        # Settings a motion doesn't use are hidden, not greyed.
        unused = {'side_stiffness', 'weight', 'looser_tip', 'allow_stretch', 'bounce_stiffness'}
        drawn.clear()
        row.motion, row.bounce = 'SWING', False
        ui.SCB_PT_jiggle.draw(panel, SimpleNamespace(scene=self.scene))
        self.assertIn('bend_limit', drawn)
        self.assertFalse(unused & set(drawn))
        drawn.clear()
        row.motion = 'OFF'
        ui.SCB_PT_jiggle.draw(panel, SimpleNamespace(scene=self.scene))
        self.assertFalse((unused | {'bend_limit', 'side_friction'}) & set(drawn))

    def test_rig_panels_hide_without_a_rig(self):
        context = SimpleNamespace(scene=self.scene)
        panels = (ui.SCB_PT_eyes, ui.SCB_PT_procedural, ui.SCB_PT_jiggle)
        self.settings.rig = None
        self.assertEqual([panel.poll(context) for panel in panels], [False] * 3)
        self.settings.rig = self.rig
        self.assertEqual([panel.poll(context) for panel in panels], [True] * 3)

    def test_panel_order(self):
        order = [cls.__name__ for cls in ui.classes]
        self.assertLess(order.index('SCB_PT_procedural'), order.index('SCB_PT_jiggle'))
        self.assertLess(order.index('SCB_PT_jiggle'), order.index('SCB_PT_build'))


if __name__ == '__main__':
    unittest.main()
