"""Model Setup's SFM IK rig option: Build adds SourceIO's IK rig node with its bones detected."""

import tempfile
import unittest
from pathlib import Path

import bpy

from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree, sfm_rig_name
from sourceio_ui.flex_plan import PlanError
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures


class SfmRigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'game').mkdir()
        (root / 'game' / 'gameinfo.txt').write_text('')
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def scene(self, make=fixtures.make_biped_scene):
        s = make()
        scene = bpy.context.scene
        scan_scene(scene)
        settings = scene.sio_character
        next(r for r in settings.meshes if r.obj == s['eye']).role = 'SKIP'  # no iris texture here
        settings.content_root = str(self.root / 'content')
        settings.game_root = str(self.root / 'game')
        settings.model_path = 'models/revamped/Loona.mdl'
        settings.sfm_rig = True
        return scene, settings

    def test_build_adds_the_detected_rig_named_after_the_model(self):
        scene, settings = self.scene()
        output = build_tree(scene).nodes[OUTPUT_NODE_NAME]
        (link,) = output.inputs['SFM rig'].links
        rig = link.from_node
        self.assertEqual(rig.bl_idname, 'SourceIOSfmIkRigNode')
        self.assertEqual(rig.script_name, 'Loona_rig')
        self.assertEqual(rig.armature, settings.rig)
        self.assertEqual((rig.pelvis, rig.chest, rig.head), ('DEF-spine', 'DEF-spine.003', 'DEF-head'))
        chains = {(chain.kind, chain.chain_name, chain.start_bone, chain.end_bone, chain.collar_bone,
                   chain.toe_bone) for chain in (link.from_node for link in rig.inputs['IK chains'].links)}
        self.assertEqual(chains, {
            ('ARM', side, f'DEF-upper_arm.{side}', f'DEF-hand.{side}', f'DEF-shoulder.{side}', '')
            for side in 'LR'} | {
            ('LEG', side, f'DEF-thigh.{side}', f'DEF-foot.{side}', '', f'DEF-toe.{side}')
            for side in 'LR'})
        scripts = [path for path, _ in plan_model(output).assets if path.suffix == '.py']
        self.assertEqual([path.stem for path in scripts], ['Loona_rig'])

    def test_rig_name_keeps_only_letters_digits_and_underscores(self):
        self.assertEqual(sfm_rig_name('models/reVAmped v5/Loona-SFM v2.mdl'), 'Loona_SFM_v2_rig')
        self.assertEqual(sfm_rig_name('models\\chars\\character.mdl'), 'character_rig')

    def test_build_refuses_a_rig_without_a_pelvis_before_writing(self):
        scene, settings = self.scene(fixtures.make_scene)
        with self.assertRaisesRegex(PlanError, 'pelvis'):
            build_tree(scene)
        self.assertIsNone(settings.tree)
