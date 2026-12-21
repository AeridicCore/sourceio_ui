"""Bonemergeable pieces: every mesh choice of a ticked bodygroup is also its own model output."""

import unittest
from pathlib import Path

from SourceIO.blender_bindings.source1.export_graph.compile import compile_plan
from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree, feeding, piece_outputs, rebuild_material
from sourceio_ui.flex_plan import PlanError
from sourceio_ui.scan import leave_bodygroup, scan_scene
from sourceio_ui.stale import changed_parts
from sourceio_ui.tests import fixtures
from sourceio_ui.tests.test_jiggle import JiggleBuildTest
from sourceio_ui.tests.test_procedural import BuildHelperTest

GAMEINFO = ('"GameInfo"\n{\n game "test"\n FileSystem\n {\n  SteamAppId 1840\n'
            '  SearchPaths\n  {\n   Game |gameinfo_path|.\n  }\n }\n}\n')


def _upstream(socket, bl_idname):
    return [node for node in feeding(socket) if node.bl_idname == bl_idname]


def _vmts(output):
    return sorted(path.name for path, _ in plan_model(output).assets if path.suffix == '.vmt')


class PieceTest(JiggleBuildTest):
    """The shirt bodygroup (BodyCurvy, Belly) with a second choice; the shirt weighted to breast.L."""

    def setUp(self):
        super().setUp()
        self.shirt = self.s['shirt']
        self.shirt.vertex_groups.new(name='breast.L').add([0], 1.0, 'REPLACE')
        self.long = fixtures.add_mesh('shirt_long', self.rig, [self.s['materials']['shirt_loona']])
        scan_scene(self.scene)
        leave_bodygroup(self.settings, self.long)
        self.group = next(g for g in self.settings.bodygroups if g.name == 'shirt')
        self.group.choices.add().obj = self.long
        self.group.bonemerge = True

    def piece(self, tree, file):
        return next(node for node in piece_outputs(tree) if node.model_path.endswith(f'/{file}.mdl'))

    def test_each_choice_of_a_ticked_bodygroup_gets_its_own_output(self):
        tree = build_tree(self.scene)
        pieces = piece_outputs(tree)
        self.assertEqual([node.model_path for node in pieces], ['models/test/shirt.mdl', 'models/test/shirt_long.mdl'])
        for node, obj in zip(pieces, (self.shirt, self.long)):
            (entry,) = _upstream(node.inputs['Models'], 'SourceIOModelEntryNode')
            (geometry,) = _upstream(entry.inputs['Geometry'], 'SourceIOPropGeometryNode')
            self.assertEqual(geometry.obj, obj)
            self.assertFalse(node.inputs['Bodygroups'].links)
            self.assertEqual((node.game_root, node.compiler_backend), (self.settings.game_root, 'DIRECT'))
        # The main model still has the bodygroup with both choices.
        main = tree.nodes[OUTPUT_NODE_NAME]
        (group,) = _upstream(main.inputs['Bodygroups'], 'SourceIOPropBodygroupNode')
        self.assertEqual(len(group.inputs['Choices'].links), 3)  # two meshes and Blank
        self.group.bonemerge = False
        self.assertEqual(piece_outputs(build_tree(self.scene)), [])

    def test_piece_has_only_its_own_materials_flexes_and_jiggle_chains(self):
        tree = build_tree(self.scene)
        piece = self.piece(tree, 'shirt')
        self.assertEqual(_vmts(piece), ['shirt_loona.vmt'])
        (flex,) = _upstream(piece.inputs['Flex Rules'], 'SourceIOFlexGroupNode')
        controllers = {node.control_name for node in flex.node_tree.nodes
                       if node.bl_idname == 'SourceIOFlexControllerNode'}
        self.assertEqual(controllers, {'BodyCurvy'})  # Belly is muted on the body: skipped here too
        bones = {node.bone for node in _upstream(piece.inputs['Procedural bones'], 'SourceIOJiggleBoneNode')}
        self.assertEqual(bones, {'breast.L'})
        long = self.piece(tree, 'shirt_long')
        self.assertFalse(long.inputs['Flex Rules'].links)  # no shape keys
        self.assertFalse(long.inputs['Procedural bones'].links)  # weighted to root only

    def test_rebuilt_material_stays_linked_to_its_pieces(self):
        tree = build_tree(self.scene)
        row = next(r for r in self.settings.materials if r.mat.name == 'shirt_loona')
        row.shader = 'UNLIT'
        rebuild_material(self.settings, row)
        self.assertEqual(_vmts(self.piece(tree, 'shirt')), ['shirt_loona.vmt'])  # plans: the slot is bound
        self.assertEqual(_vmts(self.piece(tree, 'shirt_long')), ['shirt_loona.vmt'])

    def test_piece_named_like_the_model_refuses_before_writing(self):
        self.settings.model_path = 'models/test/shirt.mdl'
        with self.assertRaisesRegex(PlanError, 'shirt'):
            build_tree(self.scene)
        self.assertIsNone(self.settings.tree)

    def test_ticking_shows_changed_since_build(self):
        self.group.bonemerge = False
        build_tree(self.scene)
        self.assertEqual(changed_parts(self.settings), [])
        self.group.bonemerge = True
        self.assertEqual(changed_parts(self.settings), ['Bodygroups'])

    def test_piece_compiles(self):
        (Path(self.settings.game_root) / 'gameinfo.txt').write_text(GAMEINFO)
        tree = build_tree(self.scene)
        compile_plan(plan_model(self.piece(tree, 'shirt')))
        self.assertTrue((Path(self.settings.game_root) / 'models' / 'test' / 'shirt.mdl').is_file())


class PieceHelperTest(BuildHelperTest):
    def test_piece_gets_only_the_helpers_on_its_bones(self):
        shirt = self.s['shirt']
        shirt.vertex_groups.new(name='DEF-forearm.R.001').add([0], 1.0, 'REPLACE')
        next(g for g in self.settings.bodygroups if g.name == 'shirt').bonemerge = True
        (piece,) = piece_outputs(build_tree(self.scene))
        helpers = _upstream(piece.inputs['Procedural bones'], 'SourceIOHelperBoneNode')
        self.assertEqual([node.bone for node in helpers], ['DEF-forearm.R.001'])


def load_tests(loader, tests, pattern):
    """Only the tests written here: the base classes' own tests run in their modules."""
    return unittest.TestSuite(cls(name) for cls in (PieceTest, PieceHelperTest)
                              for name in vars(cls) if name.startswith('test_'))
