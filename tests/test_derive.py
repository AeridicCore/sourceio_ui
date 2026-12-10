"""Derived node values: gathered from Blender on the main thread, computed with numpy alone
(on the sync worker), applied to the generated nodes."""

import threading
import unittest
from concurrent.futures import wait

import bpy

from sourceio_ui import derive, links
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.chains import material_nodes
from sourceio_ui.tests import fixtures, test_build
from SourceIO.blender_bindings.source1.export_graph.plan import plan_model


def snapshot(nodes):
    """Every editable value of ``nodes`` (``{role: [node]}``): RNA properties, input defaults
    and color ramp stops."""
    state = {}
    for role, role_nodes in nodes.items():
        for index, node in enumerate(role_nodes):
            values = {}
            for prop in node.bl_rna.properties:
                if prop.type in {'BOOLEAN', 'INT', 'FLOAT', 'STRING', 'ENUM'} and not prop.is_readonly:
                    value = getattr(node, prop.identifier)
                    values[prop.identifier] = value if isinstance(value, (str, bool, int, float)) else tuple(value)
            for socket in node.inputs:
                if hasattr(socket, 'default_value'):
                    value = socket.default_value
                    values['input ' + socket.identifier] = (value if isinstance(value, (str, bool, int, float))
                                                            else tuple(value))
            ramp = getattr(getattr(node, 'ramp', None), 'color_ramp', None)
            if ramp is not None:
                values['ramp'] = (ramp.interpolation, [(e.position, tuple(e.color)) for e in ramp.elements])
            state[role, index] = values
    return state


class DeriveTest(unittest.TestCase):
    # test_build.BuildTest's scene and helpers (its tests run in test_build).
    setUp = test_build.BuildTest.setUp
    material_row, roughness_texture = test_build.BuildTest.material_row, test_build.BuildTest.roughness_texture
    asset, make_gold = test_build.BuildTest.asset, test_build.BuildTest.make_gold

    def tearDown(self):
        derive.unregister()
        test_build.BuildTest.tearDown(self)

    def partial_metal(self):
        """body_female at Metallic 0.9 over a roughness texture, ``$phongexponent`` 0, the default
        warp: the fitted lobe (not the reference gold's)."""
        self.make_gold()
        fixtures.principled(self.s['materials']['body_female']).inputs['Metallic'].default_value = 0.9
        self.roughness_texture()
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.material_row('body_female').use_phong_warp = False

    def test_compute_matches_build(self):
        variants = (('non-metal', lambda: None),
                    ('gold', lambda: (self.make_gold(), setattr(self.material_row('body_female'),
                                                                'use_phong_warp', False))),
                    ('partial metal', self.partial_metal))
        for label, setup in variants:
            with self.subTest(label):
                setup()
                tree = build_tree(self.scene)
                row = self.material_row('body_female')
                nodes = material_nodes(tree, row.mat)
                before = snapshot(nodes)
                derive.apply(row, nodes, derive.compute(derive.gather(row)))
                self.assertEqual(snapshot(nodes), before)

    def test_apply_writes_every_derived_value(self):
        # links.DERIVED_ONLY: what apply writes (the ramp stops through default_warp_rows).
        values = derive.compute(derive.gather(self.material_row('body_female')))
        self.assertEqual(set(derive.node_values(values)) | {('phongwarp_ramp', 'color_ramp')},
                         links.DERIVED_ONLY)

    def test_apply_resets_values_of_a_metal_that_stopped(self):
        # Gold's nodes, then the material turns non-metal with one exponent: no value of the
        # metal case stays.
        self.make_gold()
        tree = build_tree(self.scene)
        row = self.material_row('body_female')
        fixtures.principled(row.mat).inputs['Metallic'].default_value = 0.0
        row.phong_exponent = 1.0
        nodes = material_nodes(tree, row.mat)
        derive.apply(row, nodes, derive.compute(derive.gather(row)))
        vmt, phong = nodes['vmt'][0], nodes['pbr_to_phong'][0]
        self.assertEqual((tuple(vmt.color), vmt.blend_tint_by_base_alpha, vmt.phong_albedo_tint),
                         ((1.0, 1.0, 1.0), False, False))
        self.assertEqual((phong.dielectric_mask, phong.energy_peak, phong.exponent_scale), (1.0, 0.0, 1.0))
        self.assertAlmostEqual(phong.mask_gloss_power, derive.MASK_POWER, places=5)
        self.assertAlmostEqual(phong.mask_gloss_reference, 1.0 - derive.MASK_FULL_ROUGHNESS, places=5)
        text = self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female.vmt').decode()
        for key in ('$color2', '$blendtintbybasealpha', '$phongalbedotint'):
            self.assertNotIn(key, text)

    def test_compute_imports_no_bpy(self):
        self.partial_metal()
        inputs = derive.gather(self.material_row('body_female'))
        result = []
        worker = threading.Thread(target=lambda: result.append(derive.compute(inputs)))
        worker.start()
        worker.join()
        self.assertIsInstance(result[0], derive.Values)
        self.assertNotIn('bpy', derive.compute.__globals__)
        self.assertNotIn('build', derive.compute.__globals__)

    def test_stale_result_dropped(self):
        row = self.material_row('body_female')
        a = derive.gather(row)
        row.phong_exponent = 0.0
        b = derive.gather(row)
        derive.submit('m', a)
        derive.submit('m', b)
        wait([future for _, _, future in derive._jobs])
        done = derive.ready()
        self.assertEqual([(name, generation) for name, generation, _ in done], [('m', derive._generations['m'])])
        self.assertEqual(done[0][2], derive.compute(b))
        self.assertEqual(derive.ready(), [])

    def test_image_edit_recomputes(self):
        rough = self.roughness_texture()
        row = self.material_row('body_female')
        row.phong_exponent = 0.0  # the exponent texture: the roughness sets the derived values
        before = derive.gather(row)
        self.assertEqual(derive.gather(row), before)
        pixels = list(rough.pixels)
        pixels[12:15] = (0.7, 0.7, 0.7)  # the roughest texel 0.5 → 0.7
        rough.pixels.foreach_set(pixels)
        self.assertNotEqual(derive.gather(row), before)
