"""Value links: panel fields ↔ the generated nodes' values, both ways."""

import unittest

from sourceio_ui import links
from sourceio_ui.build import build_tree
from sourceio_ui.chains import material_nodes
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

    def link(self, field):
        (link,) = links.links_for_fields({field})
        self.assertEqual(link.kind, 'value')
        return link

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
        self.assertEqual({l.fields for l in links.links_for_roles({'metal_combine'})}, {('metallic_offset',)})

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


if __name__ == '__main__':
    unittest.main()
