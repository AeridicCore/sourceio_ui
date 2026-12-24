"""Flexes panel rows: sliders mirrored across meshes, panel mutes kept out of Build and SourceIO's export."""

import unittest
from unittest.mock import patch

import bpy

from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from sourceio_ui import build, flex_rows, stale
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.flex_plan import plan_flex
from sourceio_ui.scan import mesh_shapes, scan_scene
from sourceio_ui.tests import test_build


def exported_controllers(output) -> set[str]:
    """Flex controller names SourceIO would export, its automatic ones included."""
    return {control.name for entry in plan_model(output).model.models if entry.flex_rule_set is not None
            for control in entry.flex_rule_set.controls}


class FlexRowsTest(unittest.TestCase):
    """BuildTest's scene: body BodyCurvy + Belly (muted), head Smile.L/R, JawOpen and their correctives,
    shirt BodyCurvy + Belly."""
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown

    def row(self, name):
        return next(row for row in self.settings.flexes if row.name == name)

    def key(self, obj, name):
        return self.s[obj].data.shape_keys.key_blocks[name]

    def test_scan_lists_one_row_per_sfm_slider(self):
        self.assertEqual([(row.name, row.stereo) for row in self.settings.flexes],
                         [('BodyCurvy', False), ('JawOpen', False), ('Smile', True)])

    def test_slider_sets_the_key_on_every_mesh(self):
        self.row('BodyCurvy').value = 0.7
        self.assertAlmostEqual(self.key('body', 'BodyCurvy').value, 0.7, places=5)
        self.assertAlmostEqual(self.key('shirt', 'BodyCurvy').value, 0.7, places=5)
        self.assertAlmostEqual(self.row('BodyCurvy').value, 0.7, places=5)

    def test_stereo_sliders_set_one_side_each(self):
        smile = self.row('Smile')
        smile.right = 0.2
        smile.left = 0.4
        self.assertAlmostEqual(self.key('head', 'Smile.L').value, 0.4, places=5)
        self.assertAlmostEqual(self.key('head', 'Smile.R').value, 0.2, places=5)
        self.assertAlmostEqual(smile.right, 0.2, places=5)

    def test_mute_survives_refresh_and_follows_the_name(self):
        self.row('JawOpen').mute = True
        self.row('BodyCurvy').mute = True
        for obj in ('body', 'shirt'):
            self.key(obj, 'BodyCurvy').name = 'Curvy'
        self.assertTrue(flex_rows.refresh(self.settings))
        self.assertEqual({row.name: row.mute for row in self.settings.flexes},
                         {'Curvy': False, 'JawOpen': True, 'Smile': False})

    def test_row_info_lists_meshes_and_correctives(self):
        unmuted = plan_flex(mesh_shapes(self.settings.meshes))
        meshes, correctives = flex_rows.row_info(self.settings, self.row('JawOpen'), unmuted)
        self.assertEqual(meshes, [self.s['head'].name])
        self.assertEqual(sorted(correctives), [f'Smile.L_JawOpen ({self.s["head"].name})',
                                               f'Smile.R_JawOpen ({self.s["head"].name})'])
        meshes, _ = flex_rows.row_info(self.settings, self.row('BodyCurvy'), unmuted)
        self.assertEqual(sorted(meshes), sorted([self.s['body'].name, self.s['shirt'].name]))

    def test_run_mutes_only_while_running_and_restores_on_error(self):
        self.row('JawOpen').mute = True
        names = ('JawOpen', 'Smile.L_JawOpen', 'Smile.R_JawOpen')
        with self.assertRaises(RuntimeError), flex_rows.muted_for_run(self.settings):
            self.assertTrue(all(self.key('head', name).mute for name in names))
            raise RuntimeError('SourceIO failed')
        self.assertFalse(any(self.key('head', name).mute for name in names))
        self.assertTrue(self.key('body', 'Belly').mute)  # the user's own mute stays

    def test_muted_flex_stays_out_of_build_and_export(self):
        self.row('JawOpen').mute = True
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        self.assertFalse(self.key('head', 'JawOpen').mute)  # Build leaves the meshes alone
        with flex_rows.muted_for_run(self.settings):
            exported = exported_controllers(output)
        self.assertNotIn('JawOpen', exported)
        self.assertIn('BodyCurvy', exported)
        # Without the run mutes SourceIO would give the unruled key a slider of its own.
        self.assertIn('JawOpen', exported_controllers(output))

    def test_panel_mute_marks_flexes_stale(self):
        build_tree(self.scene)
        self.assertEqual(stale.changed_parts(self.settings), [])
        self.row('Smile').mute = True
        self.assertEqual(stale.changed_parts(self.settings), ['Flexes'])

    def still(self, obj, name):
        """``name`` on ``obj`` made a copy of its basis: a key that moves nothing."""
        key = self.key(obj, name)
        key.data[0].co = key.relative_key.data[0].co

    def test_every_scan_skips_flexes_that_move_nothing(self):
        blank = self.s['head'].shape_key_add(name='Blank', from_mix=False)  # a copy of the basis
        self.still('head', 'JawOpen')  # but the correctives it drives move
        self.still('shirt', 'BodyCurvy')  # but the body's moves
        self.assertEqual(scan_scene(self.scene), ['Blank'])
        self.assertEqual([row.name for row in self.settings.flexes], ['BodyCurvy', 'JawOpen', 'Smile'])
        self.assertEqual(scan_scene(self.scene), ['Blank'])  # every scan, not only the first
        self.s['head'].shape_key_add(name='Pout').data[0].co.z += 0.01
        flex_rows.refresh_if_changed(self.scene)  # a new key's row; Blank stays out
        self.assertNotIn('Blank', [row.name for row in self.settings.flexes])
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        with flex_rows.muted_for_run(self.settings):  # muted for the run, not an automatic controller
            self.assertNotIn('Blank', exported_controllers(output))
        blank.data[0].co.z += 0.01  # now it moves: Build measures again
        build_tree(self.scene)
        self.assertIn('Blank', [row.name for row in self.settings.flexes])

    def test_compile_check_counts_the_flex_keys_the_built_in_compiler_gets(self):
        # Face keys copied onto an accessory: the shirt's JawOpen moves nothing
        self.s['shirt'].shape_key_add(name='JawOpen', from_mix=False)
        flex_rows.refresh(self.settings)
        keys = sum(len(flex_rows.rule_targets(rule)) for rule in flex_rows.scene_flex_plan(self.settings).rules)
        self.settings.compiler = 'DIRECT'
        with patch.object(build, 'FLEX_KEY_LIMIT', keys):
            self.assertEqual(build.flex_key_problem(self.settings), '')
        with patch.object(build, 'FLEX_KEY_LIMIT', keys - 1), \
                patch.object(build, 'sourceio_drops_static_keys', return_value=False):
            problem = build.flex_key_problem(self.settings)
            self.assertIn(f'{keys} flex keys', problem)
            self.assertIn(f'1 of them move nothing ({self.s["shirt"].name}: 1)', problem)
        with patch.object(build, 'FLEX_KEY_LIMIT', keys - 1), \
                patch.object(build, 'sourceio_drops_static_keys', return_value=True):
            self.assertEqual(build.flex_key_problem(self.settings), '')  # SourceIO leaves that one out
        self.settings.compiler = 'STUDIOMDL'  # SFM's studiomdl isn't held to 512
        with patch.object(build, 'FLEX_KEY_LIMIT', 1):
            self.assertEqual(build.flex_key_problem(self.settings), '')

    def test_unticked_flex_stays_unticked_through_a_run(self):
        self.row('JawOpen').mute = True
        flex_rows.refresh_if_changed(self.scene)  # the handler's baseline
        with flex_rows.muted_for_run(self.settings):
            flex_rows.refresh_if_changed(self.scene)  # SourceIO's capture updates the depsgraph mid-run
        flex_rows.refresh_if_changed(self.scene)
        self.assertTrue(self.row('JawOpen').mute)

    def test_depsgraph_refresh_follows_new_keys(self):
        self.s['head'].shape_key_add(name='Pout')
        bpy.context.view_layer.update()
        flex_rows.refresh_if_changed(self.scene)
        self.assertIn('Pout', [row.name for row in self.settings.flexes])


if __name__ == '__main__':
    unittest.main()
