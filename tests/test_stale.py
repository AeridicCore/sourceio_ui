"""Build Nodes stores what it built the parts the sync doesn't carry from (Models, Bodygroups,
Flexes, Procedural Bones); the Build panel names those changed since. Build asks before
replacing edits made in the nodes, and forgets them."""

import unittest
from math import radians
from types import SimpleNamespace

import bpy

from sourceio_ui import links, procedural, stale, ui
from sourceio_ui.build import SCB_OT_Build, build_tree
from sourceio_ui.chains import material_nodes
from sourceio_ui.tests import test_build, test_procedural


class StaleTest(test_procedural.ProceduralTest):
    """BuildTest's scene with the forearm helper, ready to build."""
    material_row = test_build.BuildTest.material_row

    def setUp(self):
        super().setUp()
        self.row('eye').role = 'SKIP'  # this fixture's eye has no iris
        procedural.import_vrd(self.settings, self.vrd((test_procedural.FOREARM,)))

    def row(self, key):
        return next(r for r in self.settings.meshes if r.obj == self.s[key])

    def test_nothing_changed_after_build(self):
        build_tree(self.scene)  # mutes the shirt's Belly, as the body's is
        self.assertEqual(stale.changed_parts(self.settings), [])

    def test_each_part_is_named(self):
        def trigger():
            self.settings.helpers[0].triggers[1].helper_rotation = (0.0, radians(50), 0.0)

        def rig():  # another rig object of the same bones: the next build still works
            other = self.rig.copy()
            self.scene.collection.objects.link(other)
            self.settings.rig = other

        def keys(key):
            return self.s[key].data.shape_keys.key_blocks

        # Each edit after a fresh build; later builds see the earlier edits, so they still build.
        edits = (
            ('shared shape key', lambda: self.s['body'].shape_key_add(name='JawOpen'), ['Flexes']),  # a rule only
            ('unmuted', lambda: setattr(keys('shirt')['Belly'], 'mute', False), ['Flexes']),  # Build mutes it again
            ('muted', lambda: setattr(keys('head')['JawOpen'], 'mute', True), ['Flexes']),
            ('blank', lambda: setattr(self.settings.bodygroups[0], 'blank', False), ['Bodygroups']),
            ('trigger', trigger, ['Procedural Bones']),
            ('QC name', lambda: setattr(self.row('head'), 'entry_name', 'face'), ['Models']),
            ('rig', rig, ['Models']),
            ('two parts', lambda: setattr(self.row('body'), 'role', 'SKIP'), ['Models', 'Flexes']),
            ('role', lambda: setattr(self.row('eye'), 'role', 'MODEL'), ['Models']),
        )
        for name, edit, want in edits:
            with self.subTest(name):
                build_tree(self.scene)
                self.assertEqual(stale.changed_parts(self.settings), [])
                edit()
                self.assertEqual(stale.changed_parts(self.settings), want)

    def test_material_edit_is_not_stale(self):
        build_tree(self.scene)
        self.material_row('body_female').phong_boost = 3.3
        self.assertEqual(stale.changed_parts(self.settings), [])

    def test_old_tree_has_no_warning(self):
        tree = build_tree(self.scene)
        del tree[stale.STALE_TAG]
        self.row('eye').role = 'MODEL'
        self.assertEqual(stale.changed_parts(self.settings), [])

    def test_no_tree_has_no_warning(self):
        self.assertEqual(stale.changed_parts(self.settings), [])

    def test_unplannable_flexes_still_sign(self):
        build_tree(self.scene)
        # A single key named as the head's stereo pair Smile.L/.R: plan_flex refuses it.
        self.s['shirt'].data.shape_keys.key_blocks['BodyCurvy'].name = 'Smile'
        self.assertEqual(stale.changed_parts(self.settings), ['Flexes'])

    def test_build_clears_overrides(self):
        build_tree(self.scene)
        links.add_override(self.material_row('body_female'), 'pbr_to_phong', 'exponent_scale')
        self.assertEqual(bpy.ops.sio_character.build('EXEC_DEFAULT'), {'FINISHED'})
        self.assertEqual(len(self.material_row('body_female').node_overrides), 0)
        self.assertEqual(stale.changed_parts(self.settings), [])

    def invoke(self):
        """``(returned, confirms asked, executed)`` of Build's invoke, the dialog stubbed."""
        asked, executed = [], []
        window_manager = SimpleNamespace(
            invoke_confirm=lambda op, event, message: asked.append(message) or {'RUNNING_MODAL'})
        operator = SimpleNamespace(execute=lambda context: executed.append(True) or {'FINISHED'})
        context = SimpleNamespace(scene=self.scene, window_manager=window_manager)
        return SCB_OT_Build.invoke(operator, context, None), asked, executed

    def test_build_asks_before_replacing_node_edits(self):
        for name in ('body_female', 'head'):
            links.add_override(self.material_row(name), 'pbr_to_phong', 'exponent_scale')
        self.assertEqual(self.invoke(), ({'RUNNING_MODAL'},
                                         ['2 materials or jiggle chains have edits made in the nodes; '
                                          'Build Nodes replaces them'], []))

    def test_build_asks_before_replacing_a_rewired_chain(self):
        tree = build_tree(self.scene)
        row = self.material_row('body_female')
        phong = material_nodes(tree, row.mat)['pbr_to_phong'][0]
        math = tree.nodes.new('SourceIOTextureMathNode')  # made in the graph, feeding the chain
        tree.links.new(math.outputs['Result'], phong.inputs['Roughness'])
        self.assertEqual(row.node_overrides.values(), [])
        self.assertEqual(self.invoke(), ({'RUNNING_MODAL'},
                                         ['1 materials or jiggle chains have edits made in the nodes; '
                                          'Build Nodes replaces them'], []))

    def test_build_without_node_edits_asks_nothing(self):
        self.assertEqual(self.invoke(), ({'FINISHED'}, [], [True]))

    def test_build_line(self):
        self.assertEqual(ui.build_note(self.settings), ('Rebuilding replaces the generated node tree', 'INFO'))
        build_tree(self.scene)
        self.assertEqual(ui.build_note(self.settings), ('Rebuilding replaces the generated node tree', 'INFO'))
        self.row('body').role = 'SKIP'
        self.assertEqual(ui.build_note(self.settings),
                         ('Models, Flexes Changed since Build: Build Nodes Again', 'ERROR'))


class EyeStaleTest(test_build._EyeScene):
    """The eye settings Build writes into the eyeball nodes and no link syncs are Models'."""

    def test_eye_settings(self):
        def eye_material():
            self.material_row('eyeball_l').shader = 'EYEREFRACT'

        edits = (
            ('eye shader', eye_material, ['Models']),
            ('eye bone', lambda: setattr(self.row(self.s['eye_l']), 'eye_bone', 'root'), ['Models']),
            ('diameter', lambda: setattr(self.row(self.s['eye_l']), 'eye_diameter', 0.03), ['Models']),
            ('iris angle', lambda: setattr(self.row(self.s['eye_l']), 'iris_angle', 4.0), ['Models']),
            ('pupil angle', lambda: setattr(self.settings, 'pupil_angle', 7.0), ['Models']),
            ('iris size (synced)', lambda: setattr(self.row(self.s['eye_l']), 'iris_size', 0.02), []),
        )
        for name, edit, want in edits:
            with self.subTest(name):
                build_tree(self.scene)
                self.assertEqual(stale.changed_parts(self.settings), [])
                edit()
                self.assertEqual(stale.changed_parts(self.settings), want)


if __name__ == '__main__':
    unittest.main()
