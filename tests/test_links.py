"""Links between panel fields and the generated nodes, both ways: values and structure."""

import unittest

import bpy

from sourceio_ui import links
from sourceio_ui.build import build_tree, linear_to_srgb
from sourceio_ui.chains import ROLE_TAG, material_nodes
from sourceio_ui.tests import fixtures, test_build

#: (material, field, non-default value).
CASES = (
    ('body_female', 'phong_boost', 3.3),
    ('body_female', 'phong_tint', (0.3, 0.6, 0.9)),
    ('body_female', 'rimlight_exponent', 6.0),
    ('body_female', 'ambient_occlusion', 0.4),
    ('shirt_loona', 'base_color', (0.2, 0.4, 0.6, 1.0)),
    ('body_female', 'normal_color', (0.4, 0.5, 1.0)),
    ('body_female', 'roughness_offset', 0.1),
    ('body_female', 'phong_exponent', 12.0),
    ('body_female', 'phong_fresnel_ranges', (0.1, 0.6, 3.0)),
    ('body_female', 'rimlight', False),
    ('body_female', 'rimlight_boost', 2.5),
    ('body_female', 'metallic_offset', -0.3),
)


class LinksTest(unittest.TestCase):
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown
    material_row = test_build.BuildTest.material_row
    make_gold = test_build.BuildTest.make_gold

    def nodes(self, row):
        return material_nodes(self.settings.tree, row.mat)

    def link(self, field, kind='value'):
        (link,) = [link for link in links.links_for_fields({field}) if link.kind == kind]
        return link

    def structure(self, field):
        return self.link(field, 'structure')

    def assert_equal(self, got, want):
        if isinstance(want, tuple):
            for a, b in zip(got, want, strict=True):
                self.assertAlmostEqual(a, b, places=5)
        else:
            self.assertAlmostEqual(got, want, places=5)

    def prepare(self, material, field):
        """Build with the nodes ``field`` needs; the row."""
        if field in ('roughness_offset', 'metallic_offset'):
            self.make_gold()  # roughness and metalness values: the nodes' inputs hold them
        row = self.material_row(material)
        if field == 'base_color':
            row.base_image = None
        if field == 'normal_color':
            row.normal_image = None
        if field == 'ambient_occlusion':
            row.use_ambient_occlusion = True
        build_tree(self.scene)
        return row

    def test_value_links_round_trip(self):
        for material, field, value in CASES:
            with self.subTest(field=field):
                row = self.prepare(material, field)
                link, nodes = self.link(field), self.nodes(row)
                setattr(row, field, value)
                link.forward(row, nodes)
                row.property_unset(field)
                links.apply_inverse(row, link.inverse(row, nodes))
                self.assert_equal(tuple(getattr(row, field)) if isinstance(value, tuple)
                                  else getattr(row, field), value)

    def test_phong_warp_fresnel_round_trip(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        build_tree(self.scene)
        link, nodes = self.link('phong_warp_rows'), self.nodes(row)
        rows = links._warp_rows(row)
        self.assertTrue(rows)
        rows[0].fresnel = 0.37
        link.forward(row, nodes)
        rows[0].fresnel = 0.0
        links.apply_inverse(row, link.inverse(row, nodes))
        self.assertAlmostEqual(rows[0].fresnel, 0.37, places=5)

    def test_inverse_then_forward_leaves_nodes(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        link, nodes = self.link('phong_boost'), self.nodes(row)
        nodes['vmt'][0].phong_boost = 7.0
        links.apply_inverse(row, link.inverse(row, nodes))
        link.forward(row, nodes)
        self.assertAlmostEqual(nodes['vmt'][0].phong_boost, 7.0, places=5)

    def test_clamped_offset_keeps_the_row(self):
        self.make_gold()
        fixtures.principled(self.s['materials']['body_female']).inputs['Roughness'].default_value = 0.9
        row = self.material_row('body_female')
        row.roughness_offset = 0.3
        build_tree(self.scene)
        link, nodes = self.link('roughness_offset'), self.nodes(row)
        self.assertNotIn('roughness_image', nodes)
        self.assertAlmostEqual(nodes['pbr_to_phong'][0].inputs['Roughness'].default_value, 1.0, places=5)
        links.apply_inverse(row, link.inverse(row, nodes))
        self.assertAlmostEqual(row.roughness_offset, 0.3, places=5)

    def test_ao_off_reads_back_as_unticked(self):
        row = self.material_row('body_female')
        row.use_ambient_occlusion, row.ambient_occlusion = True, 0.6
        build_tree(self.scene)
        link, nodes = self.link('ambient_occlusion'), self.nodes(row)
        nodes['vmt'][0].ambient_occlusion = 0.0
        links.apply_inverse(row, link.inverse(row, nodes))
        self.assertFalse(row.use_ambient_occlusion)
        self.assertAlmostEqual(row.ambient_occlusion, 0.6, places=5)

    def test_links_for_roles(self):
        self.assertIn(self.link('normal_color'), links.links_for_roles({'flat_normal'}))
        self.assertEqual({l.fields for l in links.links_for_roles({'metal_combine'})},
                         {('metallic_offset',), ('base_image',)})  # its value, and the base chain

    def test_metallic_offset_through_the_exponent_input(self):
        self.make_gold()  # metal 1, $phongexponent 0: PBR to Phong takes the metalness
        row = self.material_row('body_female')
        build_tree(self.scene)
        link, nodes = self.link('metallic_offset'), self.nodes(row)
        self.assertIn('exponent_vtf', nodes)
        row.metallic_offset = -0.3
        link.forward(row, nodes)
        self.assertAlmostEqual(nodes['pbr_to_phong'][0].inputs['Metalness'].default_value, 0.7, places=5)
        del nodes['metal_combine']
        row.metallic_offset = 0.0
        links.apply_inverse(row, link.inverse(row, nodes))
        self.assertAlmostEqual(row.metallic_offset, -0.3, places=5)

    def test_inverses_without_their_nodes_return_nothing(self):
        row = self.material_row('body_female')  # has a base image: no base_solid
        build_tree(self.scene)
        nodes = self.nodes(row)
        self.assertNotIn('base_solid', nodes)
        self.assertEqual(self.link('base_color').inverse(row, nodes), {})
        row.normal_image = None
        build_tree(self.scene)
        nodes = self.nodes(row)
        self.settings.tree.nodes.remove(nodes['flat_normal'][0])
        self.assertEqual(self.link('normal_color').inverse(row, self.nodes(row)), {})

    def test_non_phong_row_keeps_its_phong_values(self):
        row = self.material_row('body_female')
        row.phong, row.phong_boost = False, 2.5
        build_tree(self.scene)
        links.apply_inverse(row, self.link('phong_boost').inverse(row, self.nodes(row)))
        self.assertAlmostEqual(row.phong_boost, 2.5, places=5)

    def test_unlit_reads_back_no_ao(self):
        row = self.material_row('body_female')
        row.shader = 'UNLIT'
        build_tree(self.scene)
        self.assertEqual(self.link('ambient_occlusion').inverse(row, self.nodes(row)), {})

    def test_unticked_warp_reads_back_no_fresnel(self):
        self.make_gold()  # $phongexponent 0: Build's default warp
        row = self.material_row('body_female')
        row.use_phong_warp = False
        build_tree(self.scene)
        nodes = self.nodes(row)
        self.assertIn('phongwarp', nodes)
        self.assertEqual(self.link('phong_warp_rows').inverse(row, nodes), {})

    # Structure links: the field decides which nodes exist.

    def test_tick_light_warp_adds_only_its_chain(self):
        row = self.material_row('body_female')
        row.use_lightwarp = False
        build_tree(self.scene)
        phong = self.nodes(row)['pbr_to_phong'][0]
        row.use_lightwarp = True
        self.structure('use_lightwarp').forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertTrue(nodes['vmt'][0].inputs['Light warp texture'].is_linked)
        self.assertEqual(nodes['pbr_to_phong'][0].as_pointer(), phong.as_pointer())
        self.assertEqual(self.structure('use_lightwarp').inverse(row, nodes), {'lightwarp': row.lightwarp})
        self.settings.tree.nodes.remove(nodes['lightwarp_ramp'][0])  # removed in the graph
        self.settings.tree.nodes.remove(nodes['lightwarp_vtf'][0])
        links.apply_inverse(row, self.structure('use_lightwarp').inverse(row, self.nodes(row)))
        self.assertFalse(row.use_lightwarp)

    def test_base_image_to_solid_and_back(self):
        row = self.material_row('head')
        build_tree(self.scene)
        image, link = row.base_image, self.structure('base_image')
        self.assertIsNotNone(image)
        row.base_image = None
        link.forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertNotIn('base_image', nodes)
        want = (*(linear_to_srgb(c) for c in row.base_color[:3]), row.base_color[3])
        self.assert_equal(tuple(nodes['base_solid'][0].color), want)
        self.assertTrue(nodes['vmt'][0].inputs['Base texture'].is_linked)
        self.assertEqual(link.inverse(row, nodes), {'base_image': None})
        row.base_image = image
        link.forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertNotIn('base_solid', nodes)
        other = bpy.data.images.new('other_base', 4, 4)
        nodes['base_image'][0].image = other  # picked in the graph
        links.apply_inverse(row, link.inverse(row, nodes))
        self.assertEqual(row.base_image, other)

    def select_vmt(self, row):
        """Make ``row``'s VMT node the Source Materials tab's active one."""
        editor, tree = self.scene.sio_material_editor, self.settings.tree
        editor.tree = tree
        editor.node_index = tree.nodes.find(self.nodes(row)['vmt'][0].name)

    def test_phong_warp_rows_follow_the_node(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        build_tree(self.scene)
        count, link = len(links._warp_rows(row)), self.structure('phong_warp_rows')
        self.select_vmt(row)
        bpy.ops.sio_material.phong_warp_add()
        nodes = self.nodes(row)
        warp = nodes['phongwarp'][0]
        self.assertEqual(warp.ramp_count, count + 1)
        new = warp.inputs[f'Ramp {count + 1}'].links[0].from_node
        self.assertEqual(new.get(ROLE_TAG), 'phongwarp_ramp')
        links.apply_inverse(row, link.inverse(row, nodes))
        rows = links._warp_rows(row)
        self.assertEqual(len(rows), count + 1)
        self.assertEqual(rows[-1].ramp, new.ramp)
        self.assertAlmostEqual(rows[-1].fresnel, warp.inputs[f'Fresnel {count + 1}'].default_value, places=5)
        bpy.ops.sio_material.phong_warp_remove(index=1)
        links.apply_inverse(row, link.inverse(row, self.nodes(row)))
        rows = links._warp_rows(row)
        self.assertEqual(len(rows), count)
        self.assertEqual(rows[-1].ramp, new.ramp)

    def test_tick_phong_warp_after_the_default_warp(self):
        self.make_gold()  # $phongexponent 0: Build's default warp
        row = self.material_row('body_female')
        row.use_phong_warp = False
        build_tree(self.scene)
        link = self.structure('use_phong_warp')
        self.assertEqual(link.inverse(row, self.nodes(row)), {})  # the default warp: not the rows
        row.use_phong_warp = True  # the rows start as the default warp
        link.forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertEqual([node.ramp for node in nodes['phongwarp_ramp']],
                         [r.ramp for r in links._warp_rows(row)])

    def test_phong_off_rebuilds_plain_chains(self):
        row = self.material_row('body_female')
        row.use_lightwarp = True
        build_tree(self.scene)
        row.phong = False
        self.structure('phong').forward(row, self.nodes(row))
        nodes = self.nodes(row)
        vmt = nodes['vmt'][0]
        self.assertNotIn('pbr_to_phong', nodes)
        self.assertNotIn('lightwarp_vtf', nodes)
        self.assertFalse(vmt.phong)
        self.assertTrue(vmt.inputs['Base texture'].is_linked)
        self.assertTrue(vmt.inputs['Normal texture'].is_linked)  # the normal map alone
        self.assertEqual(self.structure('phong').inverse(row, nodes), {'phong': False})
        row.phong = True
        self.structure('phong').forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertIn('pbr_to_phong', nodes)
        self.assertTrue(nodes['vmt'][0].phong)

    def test_phong_exponent_crossing_zero(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        link = self.structure('phong_exponent')
        phong = self.nodes(row)['pbr_to_phong'][0].as_pointer()
        row.phong_exponent = 3.0  # no crossing: nothing rebuilt
        link.forward(row, self.nodes(row))
        self.assertEqual(self.nodes(row)['pbr_to_phong'][0].as_pointer(), phong)
        row.phong_exponent = 0.0
        link.forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertIn('exponent_vtf', nodes)
        self.assertIn('phongwarp', nodes)  # the default warp
        row.phong_exponent = 2.0
        link.forward(row, self.nodes(row))
        nodes = self.nodes(row)
        self.assertNotIn('exponent_vtf', nodes)
        self.assertNotIn('phongwarp_vtf', nodes)

    def test_normal_image_and_flip_green(self):
        row = self.material_row('body_female')
        build_tree(self.scene)
        link, image = self.structure('normal_image'), row.normal_image
        nodes = self.nodes(row)
        self.assertEqual(link.inverse(row, nodes), {'normal_image': image, 'flip_green': True})
        nodes['flip_green'][0].flip_green = False
        self.assertEqual(link.inverse(row, nodes), {'normal_image': image, 'flip_green': False})
        row.normal_image = None
        link.forward(row, nodes)
        nodes = self.nodes(row)
        self.assertIn('flat_normal', nodes)
        self.assertEqual(link.inverse(row, nodes), {'normal_image': None})

    def test_source_materials_warps_are_linked_chains(self):
        row = self.material_row('body_female')
        row.use_lightwarp = row.use_phong_warp = False
        build_tree(self.scene)
        self.select_vmt(row)
        bpy.ops.sio_material.light_warp(enable=True)
        bpy.ops.sio_material.phong_warp(enable=True)
        nodes = self.nodes(row)
        for role, count in (('lightwarp_vtf', 1), ('lightwarp_ramp', 1), ('phongwarp_vtf', 1),
                            ('phongwarp', 1), ('phongwarp_ramp', 2)):
            self.assertEqual(len(nodes.get(role, ())), count, role)
        links.apply_inverse(row, self.structure('use_lightwarp').inverse(row, nodes))
        self.assertEqual(row.lightwarp, nodes['lightwarp_ramp'][0].ramp)
        links.apply_inverse(row, self.structure('use_phong_warp').inverse(row, nodes))
        self.assertTrue(row.use_phong_warp)
        self.assertEqual([r.ramp for r in links._warp_rows(row)], [n.ramp for n in nodes['phongwarp_ramp']])

    def test_no_orphans(self):
        """Every node value Build writes on a tagged node is owned by one link, derived or the
        material's identity."""
        # SourceIO computes it from phong and the normal link (a getter); Build never sets it.
        computed = {('vmt', 'normal_alpha_envmap_mask')}
        row = self.material_row('body_female')
        written = set()
        for step in range(3):
            if step == 1:
                row.use_phong_warp = row.use_lightwarp = row.use_ambient_occlusion = True
                row.ambient_occlusion, row.ambient_occlusion_tint = 0.5, (0.2, 0.1, 0.0)
            if step == 2:
                self.make_gold()
                row.use_phong_warp, row.phong_tint, row.normal_image = False, (1.0, 1.0, 1.0), None
            written |= self.written(build_tree(self.scene))
        self.assertIn(('vmt', 'phong_boost'), written)  # the check sees values
        self.assertIn(('normal_vtf', 'vtf_name'), written)
        linked = written - computed - links.DERIVED_ONLY - links.IDENTITY
        owned = {pair: len(links.owners(*pair)) for pair in linked}
        self.assertEqual({pair: count for pair, count in owned.items() if count != 1}, {})

    def written(self, tree):
        """(role, property) of the tagged nodes' class-defined values unlike a new node's."""
        found = set()
        for node in [n for n in tree.nodes if ROLE_TAG in n]:
            fresh = tree.nodes.new(node.bl_idname)
            for prop in node.bl_rna.properties:
                if not prop.is_runtime:
                    continue
                ours, new = getattr(node, prop.identifier), getattr(fresh, prop.identifier)
                if prop.type in ('FLOAT', 'INT', 'BOOLEAN') and prop.is_array:
                    ours, new = tuple(ours), tuple(new)
                if ours != new:
                    found.add((node[ROLE_TAG], prop.identifier))
            tree.nodes.remove(fresh)
        return found


if __name__ == '__main__':
    unittest.main()
