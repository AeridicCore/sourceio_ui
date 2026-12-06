"""Procedural Bones panel: VRD import, constraint muting, live preview, trigger capture, Build."""

import re
import tempfile
import unittest
from math import radians
from pathlib import Path

import bpy
import numpy as np
from mathutils import Euler, Matrix

from SourceIO.blender_bindings.source1.model_export.procedural_bones import (
    HelperBoneRecipe, HelperTriggerRecipe, euler_matrix, parse_vrd, render_vrd)
from SourceIO.blender_bindings.ui.export_nodes.build_graph import plan_model
from SourceIO.blender_bindings.ui.export_nodes.nodes.procedural_bone_nodes import armature_rest_bones
from sourceio_ui import procedural
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.flex_plan import PlanError
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures

SCALE = 39.37
#: Trigger 1 (rest) only reaches 60 degrees, so with the hand twisted 80 degrees trigger 2 alone applies.
FOREARM = HelperBoneRecipe('DEF-forearm.R.001', 'DEF-hand.R', (
    HelperTriggerRecipe(60.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
    HelperTriggerRecipe(90.0, (0.0, radians(80), 0.0), (0.0, radians(40), 0.0), (0.0, 0.01, 0.0)),
))
UPPER_ARM = HelperBoneRecipe('DEF-upper_arm.R.001', 'DEF-forearm.R', (
    HelperTriggerRecipe(90.0, (radians(30), 0.0, 0.0), (radians(15), 0.0, 0.0), (0.0, 0.0, 0.0)),
))
#: A helper of the other ReVAmped naming scheme, as in helperbones_loona.vrd.
UNKNOWN = ('<helper> DEF-RightHam.001 DEF-RightHam DEF-RightHam DEF-RightFoot\n'
           '<basepos> 0.0 5.510927 0.0\n'
           '<trigger> 90 -40.023464 5.676542 7.897972 4e-06 -2e-06 0.0 0 0 0\n')


def close(a, b, places=4):
    return np.allclose(tuple(a), tuple(b), atol=10 ** -places)


class ProceduralTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_helper_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        self.settings = self.scene.sio_character
        self.settings.bone_table = self.s['bone_table']
        self.rig = self.s['rig']
        self.renames = dict(fixtures.ARM_RENAMES)

    def vrd(self, helpers=(FOREARM,), renames=True):
        """VRD text in Source units, written by SourceIO the way studiomdl reads it; with
        ``renames`` off it names the Blender bones, like helperbones_loona.vrd."""
        text = render_vrd(helpers, armature_rest_bones(self.rig), self.renames, SCALE)
        for source, target in () if renames else self.renames.items():
            text = text.replace(f' {target}', f' {source}')
        return text + '\n' + UNKNOWN

    def helper_constraints(self):
        return {c.type: c.mute for c in self.rig.pose.bones['DEF-forearm.R.001'].constraints}

    def local(self, name):
        bone = self.rig.pose.bones[name]
        return bone.parent.matrix.inverted() @ bone.matrix

    def rest_local(self, name):
        bone = self.rig.data.bones[name]
        return bone.parent.matrix_local.inverted() @ bone.matrix_local


class ImportTest(ProceduralTest):
    def test_import_stores_the_pose_change_from_rest_in_blender_units(self):
        imported, skipped = procedural.import_vrd(self.settings, self.vrd())
        self.assertEqual(imported, ['DEF-forearm.R.001'])
        self.assertEqual(skipped, ['DEF-RightHam.001'])
        (row,) = self.settings.helpers
        self.assertEqual((row.bone, row.control_bone), ('DEF-forearm.R.001', 'DEF-hand.R'))
        self.assertEqual(len(row.triggers), 2)
        for trigger, want in zip(row.triggers, FOREARM.triggers):
            self.assertAlmostEqual(trigger.tolerance, want.tolerance, places=4)
            self.assertTrue(close(trigger.control_rotation, want.control_rotation))
            self.assertTrue(close(trigger.helper_rotation, want.helper_rotation))
            self.assertTrue(close(trigger.helper_location, want.helper_location, places=5))

    def test_vrd_values_are_what_the_triggers_write_for_sfm(self):
        text = self.vrd()
        procedural.import_vrd(self.settings, text)
        values = procedural.vrd_values(self.settings.helpers[0], self.rig, SCALE)
        for (control, target, position), source in zip(values, parse_vrd(text)[0].triggers):
            self.assertTrue(close(np.ravel(euler_matrix(np.radians(control))),
                                  np.ravel(euler_matrix(np.radians(source.trigger)))))
            self.assertTrue(close(np.ravel(euler_matrix(np.radians(target))), np.ravel(source.rotation)))
            self.assertTrue(close(position, np.array(source.position) - source.basepos, places=3))

    def test_vrd_line_reads_like_the_file(self):
        text = self.vrd()
        procedural.import_vrd(self.settings, text)
        line = procedural.vrd_line(self.settings.helpers[0].triggers[1])
        self.assertRegex(line, r'^<trigger> 90( -?\d+(\.\d+)?){9}$')
        self.assertNotRegex(line, r' -0( |$)')
        (parsed,) = parse_vrd(f'<helper> a b c d\n<basepos> 0 0 0\n{line}\n')
        got, want = parsed.triggers[0], parse_vrd(text)[0].triggers[1]
        self.assertTrue(close(np.ravel(euler_matrix(np.radians(got.trigger))),
                              np.ravel(euler_matrix(np.radians(want.trigger)))))
        self.assertTrue(close(np.ravel(got.rotation), np.ravel(want.rotation)))
        self.assertTrue(close(got.position, np.array(want.position) - want.basepos, places=3))

    def test_vrd_line_has_no_float_noise(self):
        procedural.import_vrd(self.settings, self.vrd())
        # Trigger 1 leaves the helper at rest, which is unrotated in its parent: exact zeros.
        self.assertTrue(procedural.vrd_line(self.settings.helpers[0].triggers[0]).endswith(' 0 0 0 0 0 0'))
        # Trigger 2 turns it 40 degrees about Y and moves it 0.01 m (0.3937 Source units) along Y.
        self.assertTrue(procedural.vrd_line(self.settings.helpers[0].triggers[1]).endswith(' 0 40 0 0 0.3937 0'))

    def test_import_keeps_helpers_on_their_rest_bones_when_basepos_differs(self):
        # A VRD written for slightly other proportions: offsets count from <basepos>, not the rig.
        text = re.sub(r'<basepos> (\S+) (\S+) (\S+)',
                      lambda m: f'<basepos> {m[1]} {float(m[2]) + 0.2} {m[3]}', self.vrd(), count=1)
        procedural.import_vrd(self.settings, text)
        self.assertTrue(close(self.settings.helpers[0].triggers[0].helper_location, (0, 0, 0), places=6))

    def test_import_reads_blender_bone_names(self):
        imported, _ = procedural.import_vrd(self.settings, self.vrd(renames=False))
        self.assertEqual(imported, ['DEF-forearm.R.001'])

    def test_import_replaces_a_helper_of_the_same_bone_in_place(self):
        procedural.import_vrd(self.settings, self.vrd((UPPER_ARM, FOREARM)))
        self.settings.helpers[1].triggers.clear()
        procedural.import_vrd(self.settings, self.vrd())
        self.assertEqual([row.bone for row in self.settings.helpers], ['DEF-upper_arm.R.001', 'DEF-forearm.R.001'])
        self.assertEqual(len(self.settings.helpers[1].triggers), 2)

    def test_import_in_the_wrong_scale_is_refused_unchanged(self):
        self.settings.model_scale = 1.0
        with self.assertRaisesRegex(ValueError, 'scale'):
            procedural.import_vrd(self.settings, self.vrd())
        self.assertEqual(len(self.settings.helpers), 0)

    def test_import_with_no_known_helper_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'DEF-RightHam.001'):
            procedural.import_vrd(self.settings, UNKNOWN)


S = Matrix.Diagonal((-1, 1, 1, 1))  # mirror across the armature's X


class HelperRowsTest(ProceduralTest):
    """Both right-arm helpers imported, the forearm one selected."""

    def setUp(self):
        super().setUp()
        procedural.import_vrd(self.settings, self.vrd((UPPER_ARM, FOREARM)))
        self.settings.helper_index = 1

    @property
    def row(self):
        """DEF-forearm.R.001's row, looked up afresh: mirroring can add rows and move it."""
        return self.settings.helpers[1]

    def pose(self, name, rotation, location=(0, 0, 0)):
        bone = self.rig.pose.bones[name]
        bone.matrix_basis = Matrix.LocRotScale(location, Euler(rotation), None)
        bpy.context.view_layer.update()

    def twist_hand(self, degrees):
        self.pose('DEF-hand.R', (0, radians(degrees), 0))

    def edit_helper(self, name='DEF-forearm.R.001'):
        """Pose Mode on the rig with ``name`` active, the way you pose a bone by hand."""
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='POSE')
        self.rig.data.bones.active = self.rig.data.bones[name]


class PreviewTest(HelperRowsTest):
    def test_live_preview_mutes_only_enabled_constraints_and_restores_them(self):
        self.settings.helper_preview = True
        self.assertEqual(self.helper_constraints(), {'COPY_ROTATION': True, 'LIMIT_LOCATION': True})
        self.settings.helper_preview = False
        self.assertEqual(self.helper_constraints(), {'COPY_ROTATION': False, 'LIMIT_LOCATION': True})
        self.assertEqual(self.row.muted, '')

    def test_live_preview_poses_every_helper_of_the_rig(self):
        self.settings.helper_preview = True
        self.twist_hand(80)
        procedural.update_previews(self.scene)
        bpy.context.view_layer.update()
        want = self.rest_local('DEF-forearm.R.001') @ Matrix.LocRotScale(
            (0, 0.01, 0), Euler((0, radians(40), 0)), None)
        self.assertTrue(close(np.ravel(self.local('DEF-forearm.R.001')), np.ravel(want)))
        # UPPER_ARM's only trigger applies whatever the forearm does.
        want = self.rest_local('DEF-upper_arm.R.001') @ Euler((radians(15), 0, 0)).to_matrix().to_4x4()
        self.assertTrue(close(np.ravel(self.local('DEF-upper_arm.R.001')), np.ravel(want)))
        shares, error = procedural.preview_shares(self.row)
        self.assertIsNone(error)
        self.assertTrue(close(shares, (0.0, 1.0)))

    def test_live_preview_leaves_the_active_helper_to_the_user(self):
        self.settings.helper_preview = True
        self.twist_hand(80)
        self.edit_helper()
        self.pose('DEF-forearm.R.001', (0.3, 0, 0))
        procedural.update_previews(self.scene)
        self.assertTrue(close(self.rig.pose.bones['DEF-forearm.R.001'].matrix_basis.to_euler(), (0.3, 0, 0)))
        self.rig.data.bones.active = self.rig.data.bones['DEF-hand.R']
        procedural.update_previews(self.scene)
        self.assertTrue(close(self.rig.pose.bones['DEF-forearm.R.001'].matrix_basis.to_euler(),
                              (0, radians(40), 0)))

    def test_live_preview_reports_a_missing_bone(self):
        self.row.bone = 'DEF-gone'
        self.settings.helper_preview = True
        _, error = procedural.preview_shares(self.row)
        self.assertIn('helper and control bones', error)

    def test_record_stores_both_bones_in_the_selected_trigger(self):
        self.settings.helper_preview = True
        self.twist_hand(80)
        self.edit_helper()
        self.pose('DEF-forearm.R.001', (0, radians(25), 0), (0, 0.002, 0))
        self.row.trigger_index = 1
        self.assertEqual(bpy.ops.sio_character.helper_trigger(action='RECORD'), {'FINISHED'})
        self.assertEqual(len(self.row.triggers), 2)
        trigger = self.row.triggers[1]
        self.assertTrue(close(trigger.control_rotation, (0, radians(80), 0)))
        self.assertTrue(close(trigger.helper_rotation, (0, radians(25), 0)))
        self.assertTrue(close(trigger.helper_location, (0, 0.002, 0), places=6))

    def test_record_without_preview_stores_the_constraint_driven_pose(self):
        self.twist_hand(80)
        self.row.trigger_index = 0
        self.assertEqual(bpy.ops.sio_character.helper_trigger(action='RECORD'), {'FINISHED'})
        self.assertTrue(close(self.row.triggers[0].helper_rotation, (0, radians(40), 0)))

    def test_record_leaves_the_axes_you_did_not_turn_at_exactly_zero(self):
        self.twist_hand(80)
        self.row.trigger_index = 0
        bpy.ops.sio_character.helper_trigger(action='RECORD')
        trigger = self.row.triggers[0]
        self.assertEqual((trigger.control_rotation[0], trigger.control_rotation[2]), (0.0, 0.0))
        self.assertEqual((trigger.helper_rotation[0], trigger.helper_rotation[2]), (0.0, 0.0))
        self.assertEqual(tuple(trigger.helper_location), (0.0, 0.0, 0.0))

    def test_record_is_refused_while_the_preview_drives_the_helper(self):
        self.settings.helper_preview = True
        before = tuple(self.row.triggers[1].helper_rotation)
        with self.assertRaisesRegex(RuntimeError, 'Live preview is posing'):
            bpy.ops.sio_character.helper_trigger(action='RECORD')
        self.assertEqual(tuple(self.row.triggers[1].helper_rotation), before)

    def click(self, index):
        """A click in the trigger list: it sets the list's active index."""
        self.row.trigger_index = index

    def test_clicking_a_trigger_selects_it_without_posing(self):
        self.row.trigger_index = 0
        self.click(1)
        self.assertEqual(self.row.trigger_index, 1)
        self.assertEqual(self.rig.pose.bones['DEF-hand.R'].matrix_basis, Matrix.Identity(4))

    def test_double_clicking_a_trigger_poses_its_bones(self):
        self.rig.pose.bones['DEF-hand.R'].constraints.new('COPY_LOCATION')
        self.click(1)
        self.click(1)
        trigger = self.row.triggers[1]
        hand, helper = self.rig.pose.bones['DEF-hand.R'], self.rig.pose.bones['DEF-forearm.R.001']
        self.assertTrue(close(hand.matrix_basis.to_euler(), trigger.control_rotation))
        self.assertTrue(close(helper.matrix_basis.to_euler(), trigger.helper_rotation))
        self.assertTrue(close(helper.matrix_basis.translation, trigger.helper_location, places=6))
        # Their constraints would override the pose; Restore gives them back.
        self.assertTrue(hand.constraints[0].mute)
        self.assertTrue(self.helper_constraints()['COPY_ROTATION'])
        bpy.ops.sio_character.helper_edit(action='RESTORE')
        self.assertFalse(hand.constraints[0].mute)
        self.assertFalse(self.helper_constraints()['COPY_ROTATION'])

    def test_clicking_two_triggers_poses_neither(self):
        self.click(0)
        self.click(1)
        self.assertEqual(self.rig.pose.bones['DEF-hand.R'].matrix_basis, Matrix.Identity(4))

    def test_add_copies_the_selected_trigger(self):
        self.row.trigger_index = 1
        self.assertEqual(bpy.ops.sio_character.helper_trigger(action='ADD'), {'FINISHED'})
        self.assertEqual(self.row.trigger_index, 2)
        new, source = self.row.triggers[2], self.row.triggers[1]
        for name in ('tolerance', 'control_rotation', 'helper_rotation', 'helper_location'):
            self.assertTrue(close(np.ravel(getattr(new, name)), np.ravel(getattr(source, name))))

    def test_trigger_shares_follow_the_pose_without_live_preview(self):
        self.twist_hand(80)
        self.assertTrue(close(procedural.trigger_shares(self.row, self.rig), (0.0, 1.0)))

    def test_selecting_a_helper_or_control_bone_selects_its_row(self):
        bpy.context.view_layer.objects.active = self.rig
        self.settings.helper_index = 0
        self.rig.data.bones.active = self.rig.data.bones['DEF-hand.R']  # the forearm helper's control
        procedural.sync_active_helper(self.scene)
        self.assertEqual(self.settings.helper_index, 1)
        self.rig.data.bones.active = self.rig.data.bones['DEF-upper_arm.R.001']
        procedural.sync_active_helper(self.scene)
        self.assertEqual(self.settings.helper_index, 0)
        # A row picked in the list stays picked while the active bone doesn't change.
        self.settings.helper_index = 1
        procedural.sync_active_helper(self.scene)
        self.assertEqual(self.settings.helper_index, 1)

    def test_removing_a_previewed_helper_restores_its_constraints(self):
        self.settings.helper_preview = True
        self.assertEqual(bpy.ops.sio_character.helper_edit(action='REMOVE'), {'FINISHED'})
        self.assertEqual([row.bone for row in self.settings.helpers], ['DEF-upper_arm.R.001'])
        self.assertFalse(self.helper_constraints()['COPY_ROTATION'])

    def test_restore_uses_the_rig_the_constraints_were_muted_on(self):
        self.settings.helper_preview = True
        self.settings.rig = None
        self.assertEqual(bpy.ops.sio_character.helper_edit(action='RESTORE'), {'FINISHED'})
        self.assertFalse(self.settings.helper_preview)
        self.assertFalse(self.helper_constraints()['COPY_ROTATION'])
        self.assertEqual(self.row.muted, '')

    def test_restore_keeps_the_records_it_cannot_resolve(self):
        self.settings.helper_preview = True
        twist = self.rig.pose.bones['DEF-forearm.R.001'].constraints['Copy Rotation']
        twist.name = 'Twist'
        self.settings.helper_preview = False
        self.assertEqual(self.row.muted, 'DEF-forearm.R.001\tCopy Rotation')
        twist.name = 'Copy Rotation'
        self.assertEqual(bpy.ops.sio_character.helper_edit(action='RESTORE'), {'FINISHED'})
        self.assertFalse(twist.mute)
        self.assertEqual(self.row.muted, '')

    def test_switching_rig_during_preview_restores_the_old_rig_only(self):
        other = self.rig.copy()
        other.data = self.rig.data.copy()
        self.scene.collection.objects.link(other)
        other.pose.bones['DEF-forearm.R.001'].constraints['Copy Rotation'].mute = True  # the user's
        self.settings.helper_preview = True
        self.settings.rig = other
        procedural.update_previews(self.scene)
        self.assertFalse(self.helper_constraints()['COPY_ROTATION'])
        self.settings.helper_preview = False
        self.assertTrue(other.pose.bones['DEF-forearm.R.001'].constraints['Copy Rotation'].mute)


class MirrorTest(HelperRowsTest):
    def left(self):
        return next((row for row in self.settings.helpers if row.bone == 'DEF-forearm.L.001'), None)

    def test_import_keeps_the_file_as_it_is(self):
        self.assertIsNone(self.left())

    def test_editing_a_trigger_mirrors_the_helper_onto_the_opposite_side(self):
        self.row.triggers[1].helper_location = (0.003, 0.01, 0.004)
        right, left = self.settings.helpers[1], self.left()
        self.assertEqual(left.control_bone, 'DEF-hand.L')
        self.assertEqual(len(left.triggers), 2)
        for got, want in zip(left.triggers, right.triggers):
            self.assertAlmostEqual(got.tolerance, want.tolerance)
            x, y, z = want.control_rotation
            self.assertTrue(close(got.control_rotation, (x, -y, -z)))
            x, y, z = want.helper_rotation
            self.assertTrue(close(got.helper_rotation, (x, -y, -z)))
            x, y, z = want.helper_location
            self.assertTrue(close(got.helper_location, (-x, y, z), places=6))

    def test_editing_the_opposite_side_copies_back(self):
        self.row.triggers[0].tolerance = 50.0
        self.left().triggers[0].helper_rotation = (0.1, 0.2, 0.3)
        self.assertTrue(close(self.settings.helpers[1].triggers[0].helper_rotation, (0.1, -0.2, -0.3)))

    def test_adding_a_trigger_adds_it_on_the_opposite_side(self):
        self.assertEqual(bpy.ops.sio_character.helper_trigger(action='ADD'), {'FINISHED'})
        self.assertEqual(len(self.left().triggers), 3)

    def test_mirrored_helper_moves_as_a_mirror_image(self):
        self.row.triggers[0].tolerance = 60.0
        self.settings.helper_preview = True
        self.pose('DEF-hand.R', (0.2, radians(70), -0.1))
        self.pose('DEF-hand.L', (0.2, -radians(70), 0.1))
        procedural.update_previews(self.scene)
        bpy.context.view_layer.update()
        right, left = self.local('DEF-forearm.R.001'), self.local('DEF-forearm.L.001')
        self.assertTrue(close(np.ravel(left), np.ravel(S @ right @ S)))

    def test_mirroring_again_updates_the_same_opposite_helper(self):
        self.row.triggers[0].tolerance = 50.0
        self.settings.helpers[1].triggers[0].tolerance = 55.0
        self.assertEqual([row.bone for row in self.settings.helpers],
                         ['DEF-upper_arm.R.001', 'DEF-forearm.R.001', 'DEF-forearm.L.001'])
        self.assertAlmostEqual(self.left().triggers[0].tolerance, 55.0)


class AutoHelpersTest(ProceduralTest):
    def test_hlp_bones_get_twist_helpers_following_their_sibling(self):
        added, kept, skipped = procedural.auto_helpers(self.settings)
        self.assertEqual((sorted(added), kept, skipped),
                         (sorted(['DEF-upper_arm.R.001', 'DEF-forearm.R.001',
                                  'DEF-upper_arm.L.001', 'DEF-forearm.L.001']), [], []))
        rows = {row.bone: row for row in self.settings.helpers}
        self.assertEqual(rows['DEF-upper_arm.R.001'].control_bone, 'DEF-forearm.R')
        self.assertEqual(rows['DEF-forearm.L.001'].control_bone, 'DEF-hand.L')
        # The hand twisted 90 degrees either way turns the forearm's twist 45 the same way.
        for twist in (90, -90):
            self.rig.pose.bones['DEF-hand.R'].matrix_basis = Euler((0, radians(twist), 0)).to_matrix().to_4x4()
            bpy.context.view_layer.update()
            procedural.preview_helper(rows['DEF-forearm.R.001'], self.rig)
            basis = self.rig.pose.bones['DEF-forearm.R.001'].matrix_basis
            self.assertTrue(close(basis.to_euler(), (0, radians(twist / 2), 0)))

    def test_listed_helpers_are_kept(self):
        procedural.import_vrd(self.settings, self.vrd())
        added, kept, _ = procedural.auto_helpers(self.settings)
        self.assertEqual(kept, ['DEF-forearm.R.001'])
        self.assertNotIn('DEF-forearm.R.001', added)
        row = next(row for row in self.settings.helpers if row.bone == 'DEF-forearm.R.001')
        self.assertEqual(len(row.triggers), len(FOREARM.triggers))


class BuildHelperTest(ProceduralTest):
    def setUp(self):
        super().setUp()
        next(r for r in self.settings.meshes if r.obj == self.s['eye']).role = 'SKIP'
        procedural.import_vrd(self.settings, self.vrd((UPPER_ARM, FOREARM)))
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'game').mkdir()
        (root / 'game' / 'gameinfo.txt').write_text('')
        self.settings.content_root = str(root / 'content')
        self.settings.game_root = str(root / 'game')

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_writes_the_helpers_in_list_order(self):
        tree = build_tree(self.scene)
        output = tree.nodes[OUTPUT_NODE_NAME]
        nodes = [link.from_node for link in output.inputs['Procedural bones'].links]
        self.assertEqual([node.bone for node in nodes], ['DEF-upper_arm.R.001', 'DEF-forearm.R.001'])
        plan = plan_model(output)
        self.assertIn('$proceduralbones', plan.qc_text)
        vrd = next(data for path, data in plan.assets if path.suffix == '.vrd').decode()
        # The imported helpers come back out as the VRD they were read from.
        source = parse_vrd(self.vrd((UPPER_ARM, FOREARM)))[:2]
        for built, original in zip(parse_vrd(vrd), source):
            for got, want in zip(built.triggers, original.triggers):
                self.assertTrue(close(np.ravel(euler_matrix(np.radians(got.trigger))),
                                      np.ravel(euler_matrix(np.radians(want.trigger)))))
                self.assertTrue(close(np.ravel(got.rotation), np.ravel(want.rotation)))
                self.assertTrue(close(got.position, want.position, places=3))
        self.assertIn('<helper> hlp_forearm_R bip_lowerArm_R bip_lowerArm_R bip_hand_R', vrd)

    def test_build_refuses_dotted_exported_names_before_writing(self):
        self.settings.bone_table = None
        with self.assertRaisesRegex(PlanError, r"contains '\.'"):
            build_tree(self.scene)
        self.assertIsNone(self.settings.tree)

    def test_build_refuses_a_helper_bone_missing_from_the_rig(self):
        self.settings.helpers[0].bone = 'DEF-gone'
        with self.assertRaisesRegex(PlanError, 'DEF-gone'):
            build_tree(self.scene)
