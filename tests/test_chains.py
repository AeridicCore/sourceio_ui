"""Build tags every material node with its material and role; one chain rebuilds alone."""

import unittest

from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from sourceio_ui import build
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.chains import MATERIAL_TAG, ROLE_TAG, ROLES, TREE_TAG, material_nodes, rebuild_chain
from sourceio_ui.tests import test_build

#: The VMTs Build wrote before materials were built in chains.
BODY_FEMALE_VMT = (
    '"vertexlitgeneric"\n{\n\t"$basetexture" "models/test/body_female"\n'
    '\t"$bumpmap" "models/test/body_female_n"\n\t"$model" "1"\n\t"$phong" "1"\n'
    '\t"$phongboost" "1"\n\t"$phongexponent" "1"\n\t"$phongfresnelranges" "[0 0.5 8]"\n'
    '\t"$rimlight" "1"\n\t"$rimlightboost" "1"\n\t"$rimlightexponent" "4"\n'
    '\t"$normalmapalphaenvmapmask" "1"\n}\n')
SHIRT_LOONA_VMT = (
    '"vertexlitgeneric"\n{\n\t"$basetexture" "models/test/shirt_loona"\n'
    '\t"$bumpmap" "models/test/shirt_loona_n"\n\t"$model" "1"\n\t"$phong" "1"\n'
    '\t"$phongboost" "1"\n\t"$phongexponent" "1"\n\t"$phongfresnelranges" "[0 0.5 8]"\n'
    '\t"$rimlight" "1"\n\t"$rimlightboost" "1"\n\t"$rimlightexponent" "4"\n'
    '\t"$normalmapalphaenvmapmask" "1"\n}\n')


class ChainsTest(unittest.TestCase):
    # test_build.BuildTest's scene and helpers (its tests run in test_build).
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown
    material_row, vmt = test_build.BuildTest.material_row, test_build.BuildTest.vmt
    asset, export = test_build.BuildTest.asset, test_build.BuildTest.export
    make_gold = test_build.BuildTest.make_gold

    def assert_tagged(self, tree):
        vmts = [n for n in tree.nodes if n.bl_idname in build.SHADER_NODE.values()]
        self.assertTrue(vmts)
        for vmt in vmts:
            for node in build._upstream(vmt) + [vmt]:
                self.assertEqual(node.get(MATERIAL_TAG), vmt.mat.name, node.name)
                self.assertIn(node.get(ROLE_TAG), ROLES, node.name)

    def test_every_material_node_is_tagged(self):
        tree = build_tree(self.scene)
        self.assertEqual(tree[TREE_TAG], 1)
        self.assert_tagged(tree)

    def test_metal_chains_are_tagged_and_rebuild_with_their_dependents(self):
        self.make_gold()  # $phongexponent 0: exponent texture and phong warp
        tree = build_tree(self.scene)
        self.assert_tagged(tree)
        row = self.material_row('body_female')
        self.assertLessEqual({'metal_combine', 'base_split', 'exponent_vtf', 'phongwarp_vtf', 'phongwarp',
                              'phongwarp_ramp'}, set(material_nodes(tree, row.mat)))
        before = self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt')
        rebuild_chain(self.settings, row, 'normal')  # the exponent chain links into its PBR to Phong
        self.assert_tagged(tree)
        vmt = self.vmt(tree, 'body_female')
        exponent = vmt.inputs['Phong exponent texture'].links[0].from_node
        self.assertEqual(exponent.inputs['Texture'].links[0].from_node,
                         material_nodes(tree, row.mat)['pbr_to_phong'][0])
        self.assertEqual(self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt'), before)

    def test_roles_of_body_female(self):
        tree = build_tree(self.scene)
        roles = set(material_nodes(tree, self.material_row('body_female').mat))
        self.assertLessEqual({'vmt', 'base_vtf', 'normal_vtf', 'pbr_to_phong', 'normal_image'}, roles)

    def test_untagged_tree_has_no_material_nodes(self):
        tree = build_tree(self.scene)
        for node in tree.nodes:
            node.pop(ROLE_TAG, None)
        self.assertEqual(material_nodes(tree, self.material_row('body_female').mat), {})

    def test_rebuild_chain_keeps_the_others(self):
        tree = build_tree(self.scene)
        row = self.material_row('body_female')
        unrelated = tree.nodes.new('SourceIOSolidColorNode')
        phong = material_nodes(tree, row.mat)['pbr_to_phong'][0]
        pointer = phong.as_pointer()
        phong.exponent_scale = 0.37
        row.use_lightwarp = True
        rebuild_chain(self.settings, row, 'lightwarp')
        nodes = material_nodes(tree, row.mat)
        self.assertEqual(nodes['pbr_to_phong'][0].as_pointer(), pointer)
        self.assertAlmostEqual(nodes['pbr_to_phong'][0].exponent_scale, 0.37, places=5)
        self.assertIn(unrelated, tree.nodes.values())
        vmt = self.vmt(tree, 'body_female')
        socket = vmt.inputs['Light warp texture']
        self.assertTrue(socket.is_linked)
        vtf = socket.links[0].from_node
        self.assertEqual(vtf.vtf_name, 'models/test/body_female_lightwarp.vtf')
        self.assertEqual(nodes['lightwarp_vtf'], [vtf])
        # Unticked again: the chain goes, nothing else does.
        row.use_lightwarp = False
        rebuild_chain(self.settings, row, 'lightwarp')
        self.assertFalse(socket.is_linked)
        self.assertNotIn('lightwarp_vtf', material_nodes(tree, row.mat))
        self.assertEqual(material_nodes(tree, row.mat)['pbr_to_phong'][0].as_pointer(), pointer)

    def test_rebuild_chain_without_a_linked_material_changes_nothing(self):
        row = self.material_row('body_female')
        self.assertIsNone(rebuild_chain(self.settings, row, 'base'))  # no tree
        tree = build_tree(self.scene)
        names = sorted(tree.nodes.keys())
        del tree[TREE_TAG]  # built before the tags
        self.assertIsNone(rebuild_chain(self.settings, row, 'base'))
        tree[TREE_TAG] = 1
        skipped = self.material_row('eyeball_l')  # its mesh is skipped: not in the tree
        self.assertIsNone(rebuild_chain(self.settings, skipped, 'iris'))
        self.assertEqual(sorted(tree.nodes.keys()), names)
        self.assertEqual(rebuild_chain(self.settings, row, 'base'), self.vmt(tree, 'body_female'))

    def test_rebuild_every_chain_exports_the_same(self):
        tree = build_tree(self.scene)
        before = self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt')
        row = self.material_row('body_female')
        for chain in ('base', 'normal', 'exponent', 'lightwarp', 'phongwarp', 'iris'):
            rebuild_chain(self.settings, row, chain)
        self.assertEqual(self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt'), before)
        vmt = self.vmt(tree, 'body_female')
        self.assertEqual(set(build._upstream(vmt)),
                         {n for nodes in material_nodes(tree, row.mat).values() for n in nodes} - {vmt})

    def test_export_unchanged_by_chains(self):
        plan, body = self.export()
        self.assertEqual(body, BODY_FEMALE_VMT)
        self.assertEqual(self.asset(plan, 'shirt_loona.vmt').decode(), SHIRT_LOONA_VMT)
