"""Node edits no panel field holds ("Set in Nodes") and chains rewired in the graph ("Built from
Nodes"): kept by forward sync, shown, reset from the panel."""

import unittest

import bpy

from sourceio_ui import derive, links
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree, rebuild_material
from sourceio_ui.chains import CHAINS, material_nodes
from sourceio_ui.tests import test_build
from SourceIO.blender_bindings.source1.export_graph.plan import plan_model


class OverridesTest(unittest.TestCase):
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown
    material_row, make_gold, asset = (test_build.BuildTest.material_row, test_build.BuildTest.make_gold,
                                      test_build.BuildTest.asset)
    roughness_texture = test_build.BuildTest.roughness_texture

    def nodes(self, row):
        return material_nodes(self.settings.tree, row.mat)

    def link(self, field, kind='value'):
        (link,) = [link for link in links.links_for_fields({field}) if link.kind == kind]
        return link

    def derived(self, row):
        return derive.compute(derive.gather(row))

    def override_exponent_scale(self):
        """body_female built, its PBR to Phong's exponent scale set to 0.5 in the nodes and read
        back; the row."""
        row = self.material_row('body_female')
        build_tree(self.scene)
        self.nodes(row)['pbr_to_phong'][0].exponent_scale = 0.5
        links.apply_inverse(row, links.read_back(row, self.nodes(row)))
        return row

    def test_edited_derived_value_survives(self):
        row = self.override_exponent_scale()
        self.assertTrue(links.is_overridden(row, 'pbr_to_phong', 'exponent_scale'))
        self.assertFalse(links.is_overridden(row, 'pbr_to_phong', 'dielectric_mask'))
        row.roughness_offset = 0.1
        nodes = self.nodes(row)
        self.link('roughness_offset').forward(row, nodes)
        derive.apply(row, nodes, self.derived(row))
        self.assertAlmostEqual(nodes['pbr_to_phong'][0].exponent_scale, 0.5, places=5)

    def test_reset_reapplies(self):
        row = self.override_exponent_scale()
        bpy.ops.sio_character.reset_node_override(material_name='body_female', role='pbr_to_phong')
        self.assertFalse(row.node_overrides)
        self.assertAlmostEqual(self.nodes(row)['pbr_to_phong'][0].exponent_scale,
                               self.derived(row).exponent_scale, places=5)

    def test_rebuilt_chain_keeps_the_override(self):
        row = self.override_exponent_scale()
        image, row.normal_image = row.normal_image, None
        self.link('normal_image', 'structure').forward(row, self.nodes(row))  # rebuilds the normal chain
        nodes = self.nodes(row)
        self.assertIn('flat_normal', nodes)
        self.assertAlmostEqual(nodes['pbr_to_phong'][0].exponent_scale, 0.5, places=5)
        self.assertTrue(links.is_overridden(row, 'pbr_to_phong', 'exponent_scale'))
        self.assertIsNotNone(image)

    def test_deleted_node_is_custom_and_harmless(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        tree = self.settings.tree
        self.assertEqual(links.chain_state(row, self.nodes(row), 'normal'), 'linked')
        image = row.normal_image
        tree.nodes.remove(self.nodes(row)['normal_image'][0])
        nodes = self.nodes(row)
        self.assertEqual(links.chain_state(row, nodes, 'normal'), 'custom')
        self.assertEqual(links.chain_state(row, nodes, 'base'), 'linked')
        count = len(tree.nodes)
        row.normal_color = (0.4, 0.5, 1.0)
        self.link('normal_color').forward(row, nodes)
        self.assertEqual(len(tree.nodes), count)
        values = links.read_back(row, nodes)
        self.assertNotIn('normal_image', values)  # not read as "no normal map"
        row.normal_image = None  # a structure forward leaves the chain too
        self.link('normal_image', 'structure').forward(row, self.nodes(row))
        self.assertNotIn('flat_normal', self.nodes(row))
        self.assertEqual(len(tree.nodes), count)
        self.assertIsNotNone(image)

    def test_rewired_chain_is_custom(self):
        self.roughness_texture()
        row = self.material_row('body_female')
        build_tree(self.scene)
        tree, nodes = self.settings.tree, self.nodes(row)
        self.assertIn('roughness_split', nodes)
        phong = nodes['pbr_to_phong'][0]
        socket = phong.inputs['Roughness']
        source = socket.links[0].from_socket
        math = tree.nodes.new('SourceIOTextureMathNode')
        tree.links.new(source, math.inputs['A'])
        tree.links.new(math.outputs['Result'], socket)
        self.assertEqual(links.chain_state(row, self.nodes(row), 'normal'), 'custom')
        self.assertEqual(links.chain_state(row, self.nodes(row), 'phongwarp'), 'linked')

    def test_fresh_build_is_linked_without_overrides(self):
        variants = (('non-metal', lambda row: None),
                    ('gold, default warp', lambda row: (self.make_gold(), setattr(row, 'use_phong_warp', False))),
                    ('no phong', lambda row: setattr(row, 'phong', False)))
        for label, setup in variants:
            with self.subTest(label):
                row = self.material_row('body_female')
                setup(row)
                row.use_lightwarp = True
                build_tree(self.scene)
                for each in self.settings.materials:
                    nodes = self.nodes(each)
                    if not nodes:
                        continue
                    values = links.read_back(each, nodes)
                    self.assertEqual([(o.role, o.prop) for o in each.node_overrides], [], each.mat.name)
                    self.assertEqual({chain: links.chain_state(each, nodes, chain) for chain in CHAINS},
                                     dict.fromkeys(CHAINS, 'linked'), each.mat.name)
                    self.assertNotIn('use_phong_warp', values if not each.use_phong_warp else {})

    def test_source_materials_tab_keeps_chains_linked(self):
        row = self.material_row('body_female')
        row.use_lightwarp = row.use_phong_warp = True
        build_tree(self.scene)
        editor, tree = self.scene.sio_material_editor, self.settings.tree
        editor.tree = tree
        editor.node_index = tree.nodes.find(self.nodes(row)['vmt'][0].name)
        bpy.ops.sio_material.phong_warp_add()
        bpy.ops.sio_material.phong_warp_remove(index=1)
        bpy.ops.sio_material.light_warp(enable=False)
        nodes = self.nodes(row)
        self.assertNotIn('lightwarp_vtf', nodes)
        self.assertEqual({chain: links.chain_state(row, nodes, chain) for chain in CHAINS},
                         dict.fromkeys(CHAINS, 'linked'))
        values = links.read_back(row, nodes)
        self.assertEqual(values['use_lightwarp'], False)

    def test_custom_chain_is_not_rebuilt(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        tree = self.settings.tree
        tree.nodes.remove(self.nodes(row)['normal_image'][0])
        phong = self.nodes(row)['pbr_to_phong'][0].as_pointer()
        row.flip_green = not row.flip_green
        self.link('flip_green', 'structure').forward(row, self.nodes(row))
        self.assertEqual(self.nodes(row)['pbr_to_phong'][0].as_pointer(), phong)

    def test_unowned_vmt_edit_is_set_in_nodes(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        vmt = self.nodes(row)['vmt'][0]
        vmt.halflambert = True
        vmt.show_phong = not vmt.show_phong  # the node's own panel: no edit
        links.read_back(row, self.nodes(row))
        self.assertEqual([(o.role, o.prop) for o in row.node_overrides], [('vmt', 'halflambert')])
        bpy.ops.sio_character.reset_node_override(material_name='body_female', role='vmt')
        self.assertFalse(vmt.halflambert)
        self.assertFalse(row.node_overrides)

    def test_empty_warp_rows_clear_the_linked_rows(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        build_tree(self.scene)
        self.assertTrue(links._warp_rows(row))
        tree = self.settings.tree
        for node in self.nodes(row)['phongwarp_ramp']:  # rewired by hand: no ramp feeds it
            tree.nodes.remove(node)
        values = links.read_back(row, self.nodes(row))
        self.assertEqual(values['phong_warp_rows'], ())
        links.apply_inverse(row, values)
        self.assertEqual(links._warp_rows(row), [])

    def default_warp(self):
        """Gold at ``$phongexponent`` 0, Phong Warp unticked: Build's default warp; the row."""
        self.make_gold()
        row = self.material_row('body_female')
        row.use_phong_warp = False
        build_tree(self.scene)
        self.assertIn('phongwarp_ramp', self.nodes(row))
        return row

    def test_unchanged_default_warp_is_not_adopted(self):
        row = self.default_warp()
        values = links.read_back(row, self.nodes(row))
        self.assertNotIn('use_phong_warp', values)
        self.assertNotIn('phong_warp_rows', values)
        self.assertFalse(row.node_overrides)

    def test_edited_default_warp_is_adopted(self):
        row = self.default_warp()
        nodes = self.nodes(row)
        nodes['phongwarp_ramp'][0].ramp.color_ramp.elements[0].color = (0.2, 0.0, 0.5, 1.0)
        links.apply_inverse(row, links.read_back(row, nodes))
        self.assertTrue(row.use_phong_warp)
        warp = nodes['phongwarp'][0]
        want = [warp.inputs[f'Ramp {i}'].links[0].from_node.ramp for i in range(1, warp.ramp_count + 1)]
        self.assertEqual([r.ramp for r in links._warp_rows(row)], want)
        self.assertFalse(row.node_overrides)

    def test_phong_off_drops_color2(self):
        self.make_gold()
        row = self.material_row('body_female')
        tree = build_tree(self.scene)
        self.assertAlmostEqual(self.nodes(row)['vmt'][0].color[0], derive.METAL_DIFFUSE, places=5)
        row.phong = False
        self.link('phong', 'structure').forward(row, self.nodes(row))
        text = self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt').decode()
        for key in ('$color2', '$blendtintbybasealpha', '$phongalbedotint'):
            self.assertNotIn(key, text)

    def test_phong_off_with_a_custom_base_drops_color2(self):
        self.make_gold()
        row = self.material_row('body_female')
        tree = build_tree(self.scene)
        vtf = self.nodes(row)['base_vtf'][0]
        source = vtf.inputs['Texture'].links[0].from_socket
        math = tree.nodes.new('SourceIOTextureMathNode')  # the base chain rewired by hand
        tree.links.new(source, math.inputs['A'])
        tree.links.new(math.outputs['Result'], vtf.inputs['Texture'])
        self.assertEqual(links.chain_state(row, self.nodes(row), 'base'), 'custom')
        row.phong = False
        self.link('phong', 'structure').forward(row, self.nodes(row))
        self.assertIn(math, list(tree.nodes))  # the custom chain stays
        text = self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt').decode()
        for key in ('$color2', '$blendtintbybasealpha', '$phongalbedotint'):
            self.assertNotIn(key, text)

    def test_build_writes_derived_values_over_overrides(self):
        # Build Nodes and the whole-material rebuild make new nodes: an override must not leave
        # them at SourceIO's default.
        self.make_gold()  # $phongexponent 0: the exponent scale is derived
        row = self.material_row('body_female')
        build_tree(self.scene)
        self.nodes(row)['pbr_to_phong'][0].exponent_scale = 0.5
        links.read_back(row, self.nodes(row))
        self.assertTrue(links.is_overridden(row, 'pbr_to_phong', 'exponent_scale'))
        want = self.derived(row).exponent_scale
        default = self.nodes(row)['pbr_to_phong'][0].bl_rna.properties['exponent_scale'].default
        self.assertGreater(abs(want - default), 1e-3)
        for label, rebuild in (('build', lambda: build_tree(self.scene)),
                               ('rebuild_material', lambda: rebuild_material(self.settings, row))):
            with self.subTest(label):
                rebuild()
                self.assertAlmostEqual(self.nodes(row)['pbr_to_phong'][0].exponent_scale, want, places=5)


class EyeOverridesTest(test_build._EyeScene):
    def test_fresh_eye_build_has_no_overrides(self):
        self.material_row('eyeball_l').shader = 'EYEREFRACT'
        build_tree(self.scene)
        for row in self.settings.materials:
            nodes = material_nodes(self.settings.tree, row.mat)
            if nodes:
                links.read_back(row, nodes)
                self.assertEqual([(o.role, o.prop) for o in row.node_overrides], [], row.mat.name)
                self.assertNotIn('custom', {links.chain_state(row, nodes, chain) for chain in CHAINS})


if __name__ == '__main__':
    unittest.main()
