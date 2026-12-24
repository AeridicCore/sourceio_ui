"""Build the SourceIO model definition tree from the scan."""

import math
import re
import tempfile
import time
import unittest
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

from SourceIO.blender_bindings.ui.export_nodes import compiled_preview
from SourceIO.blender_bindings.source1.export_graph.compile import compile_plan
from SourceIO.blender_bindings.source1.export_graph.plan import plan_model
from SourceIO.blender_bindings.source1.export_graph.write import export_plan
from SourceIO.library.utils import datamodel_v2
from SourceIO.library.utils.pylib.vtf import TextureFlags, VTFFile, load_vtf_texture
from sourceio_ui import hlmv_preview, live_preview, phong_preview, sync, ui
from sourceio_ui.build import (OUTPUT_NODE_NAME, apply_output_settings, build_tree, flag_flex_limit,
                                              flex_controller_count,
                                              linear_to_srgb, other_armatures, phong_warp_texels, soft_tail,
                                              warp_at)
from sourceio_ui.eyes import centred_pupil_angle, eyes_centred_pupil_angle
from sourceio_ui.flex_plan import PlanError, plan_flex
from sourceio_ui.model_plan import vmt_path
from sourceio_ui.scan import mesh_shapes, phong_sources, scan_scene, trace_specular
from sourceio_ui.tests import fixtures


def nodes_of(tree, bl_idname):
    return [n for n in tree.nodes if n.bl_idname == bl_idname]


class StaticPropTest(unittest.TestCase):
    """A prop with no armature: Scan takes every mesh as $model and it compiles without a rig."""

    def setUp(self):
        bpy.ops.wm.read_homefile(use_empty=True)
        self.crate = fixtures.add_mesh('crate', None, [fixtures.color_material('wood', (0.5, 0.3, 0.1, 1.0))])
        self.lid = fixtures.add_mesh('lid', None, [fixtures.color_material('metal', (0.6, 0.6, 0.6, 1.0))])
        self.scene = bpy.context.scene
        settings = self.settings = self.scene.sio_character
        settings.model_path = 'models/test/crate.mdl'
        settings.material_dir = 'models/test'
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'game').mkdir()
        (root / 'game' / 'gameinfo.txt').write_text(  # studiomdl reads it
            '"GameInfo"\n{\n game "test"\n FileSystem\n {\n  SteamAppId 1840\n'
            '  SearchPaths\n  {\n   Game |gameinfo_path|.\n  }\n }\n}\n')
        settings.content_root = str(root / 'content')
        settings.game_root = str(root / 'game')
        scan_scene(self.scene)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_takes_every_mesh_as_a_model(self):
        self.assertIsNone(self.settings.rig)
        self.assertEqual({(row.obj, row.role) for row in self.settings.meshes},
                         {(self.crate, 'MODEL'), (self.lid, 'MODEL')})

    def test_compiles_without_a_rig_and_ignores_the_ik_rig_script(self):
        self.settings.sfm_rig = True
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        self.assertFalse(output.inputs['SFM rig'].links)
        compile_plan(plan_model(output))
        self.assertTrue((Path(self.settings.game_root) / 'models' / 'test' / 'crate.mdl').is_file())


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        settings = self.settings = self.scene.sio_character
        # Eyes have their own tests (EyeBuildTest); this fixture's eye has no iris.
        next(r for r in settings.meshes if r.obj == self.s['eye']).role = 'SKIP'
        settings.model_path = 'models/test/char.mdl'
        settings.material_dir = 'models/test'
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'game').mkdir()
        (root / 'game' / 'gameinfo.txt').write_text('')
        settings.content_root = str(root / 'content')
        settings.game_root = str(root / 'game')

    def tearDown(self):
        self.tmp.cleanup()

    def inner(self, tree):
        return nodes_of(tree, 'SourceIOFlexGroupNode')[0].node_tree

    def test_qc_structure(self):
        tree = build_tree(self.scene)
        output = tree.nodes[OUTPUT_NODE_NAME]
        self.assertAlmostEqual(output.model_scale, 39.37, places=4)
        qc = plan_model(output).qc_text
        models = re.findall(r'\$model "([^"]+)"', qc)
        self.assertEqual(models, ['body_x', 'head_x'])
        self.assertRegex(qc, r'\$bodygroup "shirt"\s*\{\s*studio "[^"]*shirt[^"]*"\s*blank\s*\}')
        self.assertNotIn('eye', qc.lower().replace('eyelashes', ''))

    def test_materials_bound(self):
        tree = build_tree(self.scene)
        vmts = {n.mat.name: n for n in tree.nodes if hasattr(n, 'vmt_path')}
        # Eye material belongs to a skipped mesh: no VMT.
        self.assertEqual(set(vmts), {'body_female', 'head', 'eyelashes', 'shirt_loona'})
        for name, node in vmts.items():
            self.assertEqual(node.vmt_path, vmt_path('models/test', name))
        plan_model(tree.nodes[OUTPUT_NODE_NAME])  # raises if a slot is unbound

    def test_dotted_material_exports_without_dots(self):
        # Source cuts 'shirt.loona' at the dot: the mesh slot would ask for 'shirt'.
        bpy.data.materials['shirt_loona'].name = 'shirt.loona'
        tree = build_tree(self.scene)
        vmt = next(n for n in tree.nodes if getattr(n, 'mat', None) and n.mat.name == 'shirt.loona')
        self.assertEqual(vmt.vmt_path, 'models/test/shirt_loona.vmt')
        vtf = vmt.inputs['Base texture'].links[0].from_node
        self.assertEqual(vtf.vtf_name, 'models/test/shirt_loona.vtf')
        plan = plan_model(tree.nodes[OUTPUT_NODE_NAME])
        self.assertEqual(dict(plan.material_names)['shirt.loona'], 'shirt_loona')

    def test_materials_clashing_without_dots(self):
        bpy.data.materials['head'].name = 'Body.female'
        with self.assertRaisesRegex(PlanError, 'body_female and Body.female|Body.female and body_female'):
            build_tree(self.scene)

    def test_output_previews_ambient_occlusion_and_fits_weights_on_128_poses(self):
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        self.assertTrue(output.compiled_preview_ambient_occlusion)  # SFM's SSAO in the HLMV/GPU previews
        self.assertEqual(output.fit_weight_poses, 128)

    def test_meshes_on_another_armature_export_with_the_rig_and_are_named_under_build(self):
        # Meshes reparented to a Rigify control rig while Model Setup names its game copy.
        control = bpy.data.objects.new('control', bpy.data.armatures.new('control'))
        self.scene.collection.objects.link(control)
        self.s['body'].parent = control
        self.s['shirt'].modifiers['Armature'].object = control
        self.s['widget'].parent = control  # Skip by default: never counted
        self.assertEqual(other_armatures(self.settings), {'control': ['ReVAmped_body_x', 'shirt']})
        self.assertEqual(ui.armature_notes(self.settings),
                         [("2 meshes are on 'control', not 'rig': they export with 'rig'", 'ERROR')])
        plan, _ = self.export()  # SourceIO exports them with the geometry node's rig
        self.assertTrue(plan.assets)
        self.s['shirt'].modifiers['Armature'].object = self.s['rig']
        self.s['body'].parent = self.s['rig']
        self.assertEqual(ui.armature_notes(self.settings), [])

    def test_solid_texture(self):
        tree = build_tree(self.scene)
        vmt = next(n for n in tree.nodes if getattr(n, 'mat', None)
                   and n.mat.name == 'shirt_loona')
        vtf = vmt.inputs['Base texture'].links[0].from_node
        self.assertEqual(vtf.vtf_name, 'models/test/shirt_loona.vtf')
        solid = vtf.inputs['Texture'].links[0].from_node
        self.assertEqual(solid.bl_idname, 'SourceIOSolidColorNode')  # generated by SourceIO, no image
        expected = [linear_to_srgb(c) for c in (0.2, 0.4, 0.6)]
        for got, want in zip(solid.color[:3], expected):
            self.assertAlmostEqual(got, want, places=5)
        self.assertFalse([i for i in bpy.data.images if i.name.endswith('_solid')])

    def test_normal_chain(self):
        self.material_row('body_female').phong = False
        tree = build_tree(self.scene)
        vmt = self.vmt(tree, 'body_female')
        vtf = vmt.inputs['Normal texture'].links[0].from_node
        self.assertEqual(vtf.vtf_name, 'models/test/body_female_n.vtf')
        self.assertTrue(vtf.is_normal)
        ops = vtf.inputs['Texture'].links[0].from_node
        self.assertEqual(ops.bl_idname, 'SourceIONormalOpsNode')
        self.assertTrue(ops.flip_green)
        self.assertFalse(vmt.phong)

    def material_row(self, name):
        return next(r for r in self.settings.materials if r.mat.name == name)

    def vmt(self, tree, name):
        return next(n for n in tree.nodes if getattr(n, 'mat', None) and n.mat.name == name)

    def asset(self, plan, suffix):
        return next(data for path, data in plan.assets if path.as_posix().endswith(suffix))

    def export(self):
        """``(plan, body_female.vmt text)`` of a fresh build."""
        plan = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME])
        return plan, self.asset(plan, 'body_female.vmt').decode()

    def make_gold(self):
        """The owner's gold, tuned in SFM: Principled #CE9352 at metal 1, roughness 0.25, Solid
        color #FFD67A for the export."""
        material = self.s['materials']['body_female']
        principled = fixtures.principled(material)
        for link in list(principled.inputs['Base Color'].links):
            material.node_tree.links.remove(link)
        principled.inputs['Base Color'].default_value = (0.6172, 0.2918, 0.0844, 1.0)
        principled.inputs['Metallic'].default_value = 1.0
        principled.inputs['Roughness'].default_value = 0.25
        row = self.material_row('body_female')
        row.base_image, row.base_color = None, (1.0, 0.6724, 0.1946, 1.0)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')

    def test_non_metal_starts_as_a_broad_sheen(self):
        # The owner's cloth, tuned in SFM: one exponent, no exponent or warp texture.
        tree = build_tree(self.scene)
        vmt = self.vmt(tree, 'body_female')
        self.assertFalse(vmt.blend_tint_by_base_alpha)
        normal_vtf = vmt.inputs['Normal texture'].links[0].from_node
        phong = normal_vtf.inputs['Texture'].links[0].from_node
        self.assertEqual((phong.bl_idname, normal_vtf.vtf_name),
                         ('SourceIOPBRToPhongNode', 'models/test/body_female_n.vtf'))
        ops = phong.inputs['Normal'].links[0].from_node  # the normal map, green flipped
        self.assertEqual((ops.bl_idname, ops.flip_green), ('SourceIONormalOpsNode', True))
        plan = plan_model(tree.nodes[OUTPUT_NODE_NAME])
        text = self.asset(plan, 'body_female.vmt').decode()
        for key, value in (('$phongexponent', '1'), ('$phongboost', '1'),
                           ('$phongfresnelranges', '[0 0.5 8]'), ('$rimlight', '1'),
                           ('$rimlightboost', '1'), ('$rimlightexponent', '4')):
            self.assertIn(f'"{key}" "{value}"', text)
        for key in ('$phongexponenttexture', '$phongwarptexture', '$phongalbedotint', '$rimmask',
                    '$blendtintbybasealpha'):
            self.assertNotIn(key, text)
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'body_female_n.vtf'))
        self.assertAlmostEqual(int(pixels[3]), 128, delta=1)  # roughness 0.5: mask 0.5

    def test_equal_roughness_gets_equal_mask_across_materials(self):
        # The head/hair seam: body_female has a roughness texture (0.2, 0.45, 0.5, 0.5), head a
        # single 0.5. Where both are 0.5 the masks must match, whatever else each one holds.
        material = self.s['materials']['body_female']
        rough = bpy.data.images.new('body_rough', 4, 4, float_buffer=True)
        rough.colorspace_settings.name = 'Non-Color'
        rough.pixels.foreach_set([v for _ in range(4) for r in (0.2, 0.45, 0.5, 0.5)
                                  for v in (r, r, r, 1.0)])
        tex = material.node_tree.nodes.new('ShaderNodeTexImage')
        tex.image = rough
        material.node_tree.links.new(tex.outputs['Color'], fixtures.principled(material).inputs['Roughness'])
        fixtures.principled(self.s['materials']['head']).inputs['Roughness'].default_value = 0.5
        scan_scene(self.scene)
        plan, text = self.export()
        self.assertIn('"$phongexponent" "1"', text)  # still one broad sheen; the mask varies
        body, width, _, _ = load_vtf_texture(self.asset(plan, 'body_female_n.vtf'))
        head, _, _, _ = load_vtf_texture(self.asset(plan, 'head_n.vtf'))
        alpha = [int(body[column * 4 + 3]) for column in range(0, width, width // 4)]
        # ((1 - r) / 0.7) ^ 2.06: 0.2 and smoother full, 0.45 → 0.61, 0.5 → 0.5.
        self.assertEqual(alpha[0], 255)
        self.assertAlmostEqual(alpha[1], 155, delta=1)
        self.assertAlmostEqual(alpha[3], 128, delta=1)
        self.assertEqual(alpha[3], int(head[3]))

    def roughness_texture(self):
        """body_female's Roughness from a texture whose columns are 0.2, 0.45, 0.5, 0.5."""
        material = self.s['materials']['body_female']
        rough = bpy.data.images.new('body_rough', 4, 4, float_buffer=True)
        rough.colorspace_settings.name = 'Non-Color'
        rough.pixels.foreach_set([v for _ in range(4) for r in (0.2, 0.45, 0.5, 0.5)
                                  for v in (r, r, r, 1.0)])
        tex = material.node_tree.nodes.new('ShaderNodeTexImage')
        tex.image = rough
        material.node_tree.links.new(tex.outputs['Color'], fixtures.principled(material).inputs['Roughness'])
        return rough

    def test_roughness_slider_moves_the_export_not_the_material(self):
        row = self.material_row('body_female')
        principled = fixtures.principled(row.mat)
        self.assertAlmostEqual(row.roughness, 0.5, places=4)  # the material's own value
        row.roughness = 0.2
        self.assertAlmostEqual(row.roughness_offset, -0.3, places=4)
        self.assertAlmostEqual(principled.inputs['Roughness'].default_value, 0.5, places=4)
        pixels, _, _, _ = load_vtf_texture(self.asset(self.export()[0], 'body_female_n.vtf'))
        self.assertEqual(int(pixels[3]), 255)  # roughness 0.2: full mask (0.5 gave 128)

    def test_roughness_slider_on_a_texture_shows_and_shifts_its_average(self):
        rough = self.roughness_texture()
        row = self.material_row('body_female')
        self.assertAlmostEqual(row.roughness, 0.4125, places=3)
        row.roughness = 0.5125  # every texel + 0.1
        self.assertAlmostEqual(row.roughness_offset, 0.1, places=3)
        self.assertAlmostEqual(row.roughness, 0.5125, places=3)
        self.assertAlmostEqual(rough.pixels[8], 0.5, places=4)  # the image itself is untouched
        body, width, _, _ = load_vtf_texture(self.asset(self.export()[0], 'body_female_n.vtf'))
        alpha = [int(body[column * 4 + 3]) for column in range(0, width, width // 4)]
        # 0.3 → full; 0.6 → ((1 - 0.6) / 0.7) ^ 2.06 = 0.315 → 80.
        self.assertEqual(alpha[0], 255)
        self.assertAlmostEqual(alpha[3], 80, delta=1)
        row.roughness = 0.0  # every texel down to 0: the average is clamped, not negative
        self.assertAlmostEqual(row.roughness, 0.0, places=3)

    def test_metallic_slider_sets_the_metal_mask_and_the_reset_defaults(self):
        self.make_gold()
        row = self.material_row('body_female')
        row.metallic = 0.6
        self.assertAlmostEqual(fixtures.principled(row.mat).inputs['Metallic'].default_value, 1.0)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertAlmostEqual(row.phong_boost, 1.0 + 14.0 * 0.6, places=4)  # read with the offset
        self.assertAlmostEqual(row.metallic, 0.6, places=4)  # the reset keeps the offset
        pixels, _, _, _ = load_vtf_texture(self.asset(self.export()[0], 'test/body_female.vtf'))
        self.assertAlmostEqual(int(pixels[3]), 153, delta=1)  # metalness 0.6 in the base alpha

    def test_reference_gold_reproduces_the_owner_tuned_vmt(self):
        self.make_gold()
        self.material_row('body_female').use_phong_warp = False  # the default warp
        plan, text = self.export()
        for key, value in (('$phongboost', '15'), ('$phongfresnelranges', '[0 0.5 8]'),
                           ('$color2', '[0.3 0.3 0.3]'), ('$blendtintbybasealpha', '1'),
                           ('$rimlightboost', '10'), ('$rimlightexponent', '4'),
                           ('$phongwarptexture', 'models/test/body_female_phongwarp')):
            self.assertIn(f'"{key}" "{value}"', text)
        self.assertRegex(text, r'"\$phongtint" "\[1 0\.62\d* 0\.14\d*\]"')
        for key in ('$phongalbedotint', '"$phongexponent"', '$rimmask'):
            self.assertNotIn(key, text)  # SFM ignores albedotint next to $phongtint
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'body_female_n.vtf'))
        self.assertGreaterEqual(int(pixels[3]), 253)  # roughness 0.25 is the reference: mask 1
        exponent = self.asset(plan, 'body_female_phong.vtf')
        vtf = VTFFile()
        vtf.load_bytes(exponent)
        self.assertEqual(vtf.format, 0)  # RGBA8888: DXT's 5-bit red can't hold R 5
        pixels, _, _, _ = load_vtf_texture(exponent)
        self.assertEqual(list(pixels[:4]), [5, 255, 0, 255])  # exponent 127.5 / 31.5 = 4.05
        warp = self.asset(plan, 'body_female_phongwarp.vtf')
        vtf = VTFFile()
        vtf.load_bytes(warp)
        self.assertTrue(vtf.get_flag(TextureFlags.CLAMPS) and vtf.get_flag(TextureFlags.CLAMPT))

    def warp_texel(self, plan, row, column):
        pixels, width, _, _ = load_vtf_texture(self.asset(plan, 'body_female_phongwarp.vtf'))
        return int(pixels[(row * width + column) * 4])

    def warp_node_ramps(self, tree, name):
        """``[(fresnel, interpolation, stop values)]`` of the Phong Warp node feeding ``name``."""
        warp = self.vmt(tree, name).inputs['Phong warp texture'].links[0].from_node \
            .inputs['Texture'].links[0].from_node
        self.assertEqual(warp.bl_idname, 'SourceIOPhongWarpNode')
        ramps = []
        for index in range(1, warp.ramp_count + 1):
            ramp = warp.inputs[f'Ramp {index}'].links[0].from_node.ramp.color_ramp
            ramps.append((round(warp.inputs[f'Fresnel {index}'].default_value, 4), ramp.interpolation,
                          [round(e.color[0], 4) for e in ramp.elements]))
        return ramps

    def assert_default_ramps(self, row):
        """The rows are the default warp: 4 B-spline stops at Fresnel 0, 0.5 and 1, and unticking
        exports the same texture from the same ramps as SourceIO nodes."""
        rows = [(round(r.fresnel, 4), r.ramp.color_ramp.interpolation,
                 [round(e.color[0], 4) for e in r.ramp.color_ramp.elements]) for r in row.phong_warp_rows]
        self.assertEqual([(fresnel, interpolation, len(stops)) for fresnel, interpolation, stops in rows],
                         [(0.0, 'B_SPLINE', 4), (0.5, 'B_SPLINE', 4), (1.0, 'B_SPLINE', 4)])
        ticked = self.asset(self.export()[0], 'body_female_phongwarp.vtf')
        row.use_phong_warp = False
        tree = build_tree(self.scene)
        self.assertEqual(self.warp_node_ramps(tree, 'body_female'), rows)
        self.assertFalse([i for i in bpy.data.images if i.get('sio_character')])  # no image
        self.assertEqual(self.asset(plan_model(tree.nodes[OUTPUT_NODE_NAME]), 'body_female_phongwarp.vtf'), ticked)
        row.use_phong_warp = True

    def test_metal_starts_with_the_gold_warp_in_its_ramps(self):
        self.make_gold()
        row = self.material_row('body_female')
        self.assertTrue(row.use_phong_warp)  # metal: the warp it exports, shown as ramps
        self.assert_default_ramps(row)
        centre = self.warp_texel(self.export()[0], 0, 255)
        for warp_row in row.phong_warp_rows:  # the ramps are the texture: halving them halves it
            for element in warp_row.ramp.color_ramp.elements:
                element.color = tuple(c * 0.5 for c in element.color[:3]) + (1.0,)
        self.assertAlmostEqual(self.warp_texel(self.export()[0], 0, 255), centre / 2, delta=1)

    def test_phong_warp_is_sourceio_phong_warp_and_color_ramp_nodes(self):
        self.make_gold()
        row = self.material_row('body_female')
        tree = build_tree(self.scene)
        warp = self.vmt(tree, 'body_female').inputs['Phong warp texture'].links[0].from_node \
            .inputs['Texture'].links[0].from_node
        self.assertEqual((warp.bl_idname, warp.ramp_count, warp.texture_width, warp.texture_height),
                         ('SourceIOPhongWarpNode', 3, 256, 32))
        ramps = [(warp.inputs[f'Fresnel {i}'].default_value, warp.inputs[f'Ramp {i}'].links[0].from_node.ramp)
                 for i in (1, 2, 3)]
        self.assertEqual(ramps, [(r.fresnel, r.ramp) for r in row.phong_warp_rows])  # the rows' own ramps
        # SourceIO bakes what Build used to: the rows blended, clipped, 8-bit
        pixels, width, height, _ = load_vtf_texture(self.asset(self.export()[0], 'body_female_phongwarp.vtf'))
        written = np.frombuffer(bytes(pixels), np.uint8).reshape(height, width, 4)[..., :3]
        expected = np.rint(phong_warp_texels(row, None, None, False) * 255)
        self.assertLessEqual(int(np.abs(written.astype(int) - expected).max()), 1)

    def test_every_full_metal_gets_the_reference_gold_warp(self):
        # Metallic 1 gets the owner's gold warp whatever the color or roughness.
        self.make_gold()
        gold = [tuple(e.color) for e in self.material_row('body_female').phong_warp_rows[0].ramp.color_ramp.elements]
        principled = fixtures.principled(self.s['materials']['body_female'])
        principled.inputs['Base Color'].default_value = (0.05, 0.05, 0.05, 1.0)
        principled.inputs['Roughness'].default_value = 0.5
        row = self.material_row('body_female')
        row.base_color = (0.05, 0.05, 0.05, 1.0)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertEqual([tuple(e.color) for e in row.phong_warp_rows[0].ramp.color_ramp.elements], gold)
        row.use_phong_warp = False
        plan, _ = self.export()
        # Its exponent texture uses the gold's K too: roughness 0.5 (7.5 / 31.5 < 1) clamps to 0.
        exponent, _, _, _ = load_vtf_texture(self.asset(plan, 'body_female_phong.vtf'))
        self.assertEqual(int(exponent[0]), 0)
        sources = phong_sources(row)
        self.assertEqual((soft_tail(sources), phong_preview.warp_tail(sources)), (3.5, 3.5))

    def test_partial_metal_still_fits_its_own_warp(self):
        self.make_gold()
        fixtures.principled(self.s['materials']['body_female']).inputs['Metallic'].default_value = 0.9
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        row = self.material_row('body_female')
        self.assert_default_ramps(row)
        gold = [tuple(e.color) for e in self.material_row('body_female').phong_warp_rows[0].ramp.color_ramp.elements]
        self.make_gold()  # Metallic 1 again: the gold's own ramps differ
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertNotEqual([tuple(e.color) for e in row.phong_warp_rows[0].ramp.color_ramp.elements], gold)

    def test_reset_from_material_puts_the_default_warp_back(self):
        self.make_gold()
        row = self.material_row('body_female')
        textures = len(bpy.data.textures)
        default = [tuple(e.color) for e in row.phong_warp_rows[0].ramp.color_ramp.elements]
        row.phong_warp_rows[0].ramp.color_ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertEqual((row.use_phong_warp, len(row.phong_warp_rows)), (True, 3))
        self.assertEqual(len(bpy.data.textures), textures)  # old ramps deleted, not left over
        self.assertEqual([tuple(e.color) for e in row.phong_warp_rows[0].ramp.color_ramp.elements], default)

    def test_non_metal_reset_unticks_the_warp(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertEqual((row.use_phong_warp, len(row.phong_warp_rows)), (False, 0))

    def test_starting_values_follow_the_metallic_value(self):
        fixtures.principled(self.s['materials']['body_female']).inputs['Metallic'].default_value = 0.5
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        row = self.material_row('body_female')
        self.assertEqual((row.phong_exponent, row.phong_boost, row.rimlight_boost), (0.0, 8.0, 5.5))
        self.assertEqual(tuple(row.phong_tint), (1.0, 1.0, 1.0))  # a textured base: albedo tint
        self.assertIn('"$phongalbedotint" "1"', self.export()[1])

    def test_values_are_set_once_and_kept_until_reset_from_the_material(self):
        row = self.material_row('body_female')
        row.phong_boost = 7.0
        scan_scene(self.scene)
        self.assertEqual(row.phong_boost, 7.0)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertEqual(row.phong_boost, 1.0)

    def test_rows_from_before_these_values_get_them_at_build(self):
        row = self.material_row('body_female')
        fixtures.principled(row.mat).inputs['Metallic'].default_value = 1.0
        row.phong_initialized = False
        self.assertIn('"$phongboost" "15"', self.export()[1])

    def test_non_metal_specular_tint_starts_the_tint(self):
        principled = fixtures.principled(self.s['materials']['body_female'])
        principled.inputs['IOR'].default_value = 1.5
        principled.inputs['Specular IOR Level'].default_value = 0.3
        principled.inputs['Specular Tint'].default_value = (0.43, 0.29, 0.35, 1.0)
        # F0 as Cycles: 0.04 at IOR 1.5, × 2 × level (the texture path's non-metal mask).
        self.assertAlmostEqual(trace_specular(self.s['materials']['body_female'])[0], 0.024, places=4)
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.assertIn('"$phongtint" "[0.43 0.29 0.35]"', self.export()[1])

    def test_phong_settings_reach_the_vmt_as_typed(self):
        row = self.material_row('body_female')
        row.phong_exponent, row.phong_boost = 12.5, 3.3
        row.phong_tint, row.phong_fresnel_ranges = (0.3, 0.6, 0.9), (1.0, 2.0, 3.0)
        row.rimlight_boost, row.rimlight_exponent = 2.2, 6.0
        _, text = self.export()
        for key, value in (('$phongexponent', '12.5'), ('$phongboost', '3.3'),
                           ('$phongtint', '[0.3 0.6 0.9]'), ('$phongfresnelranges', '[1 2 3]'),
                           ('$rimlightboost', '2.2'), ('$rimlightexponent', '6')):
            self.assertIn(f'"{key}" "{value}"', text)
        row.rimlight = False
        self.assertNotIn('$rimlight', self.export()[1])

    def test_ambient_occlusion_reaches_the_vmt_with_or_without_phong(self):
        self.assertNotIn('$ambientocclusion', self.export()[1])  # SFM's own unless changed
        row = self.material_row('body_female')
        row.ambient_occlusion, row.ambient_occlusion_tint = 0.4, (0.3, 0.1, 0.05)
        for phong in (True, False):
            row.phong = phong
            text = self.export()[1]
            self.assertIn('"$ambientocclusion" "0.4"', text)
            self.assertIn('"$ambientocclusiontint" "[0.3 0.1 0.05]"', text)
        row.use_ambient_occlusion = False  # off: none at all, whatever the strength
        text = self.export()[1]
        self.assertIn('"$ambientocclusion" "0"', text)
        self.assertNotIn('$ambientocclusiontint', text)

    def test_rough_texture_path_still_widens(self):
        # Roughness 0.5 needs exponent 7.5 / 9 < 1: the warp's tail K becomes 0.83, so at
        # R·L = 0.5 (column 127) the facing row holds F 1.13 × 1 / ((1 - 0.83 ln s)² s) = 0.80
        # over the gold's 2.81 → 83 of 255, within the default ramps' fit (K 3.5 would give 18).
        fixtures.principled(self.s['materials']['body_female']).inputs['IOR'].default_value = 1.5
        self.material_row('body_female').phong_exponent = 0.0
        plan, _ = self.export()
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'body_female_phong.vtf'))
        self.assertEqual(int(pixels[0]), 0)  # the roughest texel sits at exponent 1
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'body_female_phongwarp.vtf'))
        self.assertAlmostEqual(int(pixels[127 * 4]), 83, delta=5)

    def test_a_bake_left_from_before_the_input_was_flattened_is_ignored(self):
        row = self.material_row('body_female')
        row.metallic_image = bpy.data.images.new('body_female_baked_metal', 4, 4)  # Metallic is 0, unlinked
        self.assertNotIn('$blendtintbybasealpha', self.export()[1])

    def test_light_warp_ramp_becomes_a_clamped_lightwarp_texture(self):
        row = self.material_row('body_female')
        row.use_lightwarp = True
        ramp = row.lightwarp.color_ramp
        self.assertAlmostEqual(ramp.evaluate(0.75)[0], 0.625, places=3)  # starts as Source's falloff
        ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)  # light-facing side turns red
        textures = len(bpy.data.textures)
        tree = build_tree(self.scene)
        node = self.vmt(tree, 'body_female').inputs['Light warp texture'].links[0].from_node \
            .inputs['Texture'].links[0].from_node
        # SourceIO's Color Ramp node on the row's own ramp: edits show without a rebuild
        self.assertEqual((node.bl_idname, node.ramp, node.scale, node.color_space),
                         ('SourceIOColorRampNode', row.lightwarp, 0.5, 'LINEAR'))
        self.assertEqual(len(bpy.data.textures), textures)  # the node's own ramp isn't left over
        plan, text = self.export()
        self.assertIn('"$lightwarptexture" "models/test/body_female_lightwarp"', text)
        data = self.asset(plan, 'body_female_lightwarp.vtf')
        vtf = VTFFile()
        vtf.load_bytes(data)
        self.assertTrue(vtf.get_flag(TextureFlags.CLAMPS) and vtf.get_flag(TextureFlags.CLAMPT))
        pixels, width, height, _ = load_vtf_texture(data)
        self.assertEqual((width, height), (256, 16))
        last = pixels[(width - 1) * 4:(width - 1) * 4 + 3]  # red at half value: the shader doubles it
        for got, want in zip(last, (127, 0, 0)):
            self.assertAlmostEqual(int(got), want, delta=2)

    def test_unticking_light_warp_stops_exporting_it_and_keeps_the_ramp(self):
        row = self.material_row('body_female')
        row.use_lightwarp = True
        ramp = row.lightwarp
        ramp.color_ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)
        row.use_lightwarp = False
        self.assertNotIn('$lightwarptexture', self.export()[1])
        row.use_lightwarp = True  # the edited ramp comes back, not a fresh one
        self.assertEqual(row.lightwarp, ramp)
        self.assertEqual(tuple(row.lightwarp.color_ramp.elements[-1].color), (1.0, 0.0, 0.0, 1.0))

    def test_warp_at_blends_rows_by_fresnel(self):
        positions = np.array([0.0, 1.0])
        ramps = np.stack([np.zeros((4, 3)), np.ones((4, 3))])
        got = warp_at(positions, ramps, np.array([0.1, 0.9]), np.array([0.25, 2.0]))
        np.testing.assert_allclose(got, [[0.25] * 3, [1.0] * 3])  # blended; clamped past the end
        none = warp_at(np.array([]), np.zeros((0, 4, 3)), np.array([0.5]), np.array([0.5]))
        np.testing.assert_allclose(none, [[1.0] * 3])  # no rows: white
        same = warp_at(np.array([0.5, 0.5]), ramps, np.array([0.5]), np.array([0.6]))
        np.testing.assert_allclose(same, [[1.0] * 3])  # equal positions: the later row past them

    def test_phong_warp_on_a_one_exponent_material_carries_fresnel_and_ramps(self):
        row = self.material_row('body_female')  # exponent 1, ranges [0 0.5 8]
        row.use_phong_warp = True
        # Starts as Source's own Fresnel multiply, which a warp replaces: black at 0, white at 1.
        self.assertEqual([r.fresnel for r in row.phong_warp_rows], [0.0, 1.0])
        plan, _ = self.export()
        self.assertAlmostEqual(self.warp_texel(plan, 16, 100), 132, delta=1)  # v = 16.5 / 32
        row.phong_warp_rows[1].ramp.color_ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)
        plan, text = self.export()
        self.assertIn('"$phongwarptexture" "models/test/body_female_phongwarp"', text)
        self.assertIn('"$phongfresnelranges" "[0 0.5 8]"', text)
        pixels, width, height, _ = load_vtf_texture(self.asset(plan, 'body_female_phongwarp.vtf'))
        self.assertEqual((width, height), (256, 32))
        texel = lambda r, c: [int(p) for p in pixels[(r * width + c) * 4:(r * width + c) * 4 + 3]]  # noqa: E731
        # Row v = (r + 0.5) / 32: the blend of black (v 0) and red at the centre (v 1).
        for got, want in zip(texel(0, 255), (4, 0, 0)):
            self.assertAlmostEqual(got, want, delta=1)
        for got, want in zip(texel(31, 255), (251, 0, 0)):
            self.assertAlmostEqual(got, want, delta=2)

    def test_unticking_phong_warp_stops_exporting_it_and_keeps_the_rows(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        row.phong_warp_rows[0].fresnel = 0.3
        row.use_phong_warp = False
        self.assertNotIn('$phongwarptexture', self.export()[1])
        row.use_phong_warp = True
        self.assertEqual([round(r.fresnel, 4) for r in row.phong_warp_rows], [0.3, 1.0])

    #: The owner's SFM game root: the HLMV sphere needs its shaders.
    SFM_USERMOD = Path(r'C:/Steam/steamapps/common/SourceFilmmaker/game/usermod')

    def test_hlmv_sphere_follows_the_material(self):
        if not (self.SFM_USERMOD.parent / 'platform' / 'shaders' / 'fxc'
                / 'vertexlit_and_unlit_generic_vs30.vcs').is_file():
            self.skipTest('needs the SFM shaders')
        self.make_gold()
        row = self.material_row('body_female')
        self.assertIsNone(hlmv_preview.render(row))  # the test game root has no shaders
        self.settings.game_root = str(self.SFM_USERMOD)
        row.phong_boost = 5.0
        dull = hlmv_preview.render(row)
        self.assertEqual(dull.shape, (phong_preview.SIZE, phong_preview.SIZE, 4))
        self.assertEqual((dull[0, 0, 3], dull[128, 128, 3]), (0.0, 1.0))  # the sphere, cut out
        row.phong_boost = 40.0
        bright = hlmv_preview.render(row)
        self.assertGreater(bright[..., :3].max(axis=-1).mean(), dull[..., :3].max(axis=-1).mean() + 0.01)
        hlmv_preview.release()
        self.assertIsNone(hlmv_preview.icon(row))  # renders in the background: nothing yet
        hlmv_preview.flush()
        self.assertIsInstance(hlmv_preview.icon(row), int)

    def test_sphere_renders_in_the_background_and_keeps_the_last_one_meanwhile(self):
        phong_preview.unregister()  # no sphere shown yet
        row = self.material_row('body_female')
        row.phong_boost = 3.21
        self.assertIsNone(phong_preview.icon(row))  # the draw doesn't wait for it
        phong_preview.flush()
        self.assertIsNotNone(phong_preview.icon(row))
        row.phong_boost = 4.32
        new = str(hash(phong_preview.look(row)))
        self.assertIsNotNone(phong_preview.icon(row))  # the last one while the new one renders
        self.assertIsNone(phong_preview.ready(new))
        phong_preview.flush()
        self.assertIsNotNone(phong_preview.ready(new))

    def test_preview_source_materials_updates_the_compiled_model_live(self):
        platform = self.SFM_USERMOD.parent / 'platform'
        if not (platform / 'shaders' / 'fxc' / 'vertexlit_and_unlit_generic_vs30.vcs').is_file():
            self.skipTest('needs the SFM shaders')
        import _winapi
        import os
        import shutil
        game = Path(tempfile.mkdtemp(prefix='sio_live_'))
        (game / 'usermod').mkdir()
        (game / 'usermod' / 'gameinfo.txt').write_text(
            '"GameInfo"\n{\n game "test"\n FileSystem\n {\n  SteamAppId 1840\n'
            '  SearchPaths\n  {\n   Game |gameinfo_path|.\n  }\n }\n}\n')
        _winapi.CreateJunction(str(platform), str(game / 'platform'))  # the shaders, not a copy
        try:
            self.settings.game_root = str(game / 'usermod')
            self.assertFalse(bpy.ops.sio_character.preview_materials.poll())  # nothing built
            output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
            self.assertFalse(bpy.ops.sio_character.preview_materials.poll())  # not compiled yet
            self.assertIn('Compile', live_preview.unavailable(self.settings))
            compile_plan(plan_model(output))
            self.assertTrue(bpy.ops.sio_character.preview_materials.poll())
            bpy.ops.sio_character.preview_materials()
            self.assertEqual((output.show_compiled_preview, output.compiled_preview_error), (True, ''))
            sync.snapshot(self.settings)  # the panel as it is (Build Nodes takes it)
            row = self.material_row('body_female')
            row.phong_boost = 33.0
            row.use_lightwarp = True
            sync.mark(self.scene)  # the depsgraph handler
            sync.tick()
            sync.tick()  # the nodes follow once the edit has settled
            compiled_preview.poll_graph()  # SourceIO's sync timer, which background Blender doesn't run
            vmt = self.vmt(self.settings.tree, 'body_female')
            self.assertEqual(vmt.phong_boost, 33.0)  # the UI reaches the nodes
            viewer = live_preview.preview(self.settings).viewer
            state = next(s for s in viewer.materials()
                         if s['name'].replace('\\', '/').rsplit('/', 1)[-1].casefold() == 'body_female')
            self.assertEqual(float(state['material']['$phongboost']), 33.0)  # and the viewport
            self.assertIn(state['material']['$lightwarptexture'].kind, ('pixels', 'vtf'))  # in memory, not on disk
            bpy.ops.sio_character.preview_materials()
            self.assertFalse(output.show_compiled_preview)
        finally:
            os.rmdir(game / 'platform')  # the junction only, never what it points at
            shutil.rmtree(game)

    def test_phong_warp_shows_on_the_sphere(self):
        row = self.material_row('body_female')
        row.phong_fresnel_ranges = (0.2, 0.5, 1.0)  # at most 1: the default warp changes nothing
        plain = phong_preview.sphere(phong_preview.look(row))
        row.use_phong_warp = True
        np.testing.assert_allclose(phong_preview.sphere(phong_preview.look(row)), plain, atol=2e-3)
        for warp_row in row.phong_warp_rows:
            warp_row.ramp.color_ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)
        red = phong_preview.sphere(phong_preview.look(row))
        highlight = np.unravel_index(np.argmax(plain[..., 1]), plain.shape[:2])
        self.assertLess(red[highlight][1], plain[highlight][1] - 0.05)  # its green drops

    def test_sphere_reads_the_warp_at_the_exponent_build_writes(self):
        # A roughness texture whose roughest texel (0.5) lowers Build's tail K below its mean's:
        # the sphere must place the ramps where SFM will, with Build's K.
        material = self.s['materials']['body_female']
        rough = bpy.data.images.new('body_rough', 4, 4, float_buffer=True)
        rough.colorspace_settings.name = 'Non-Color'
        rough.pixels.foreach_set([v for _ in range(4) for r in (0.2, 0.2, 0.2, 0.5)
                                  for v in (r, r, r, 1.0)])
        tex = material.node_tree.nodes.new('ShaderNodeTexImage')
        tex.image = rough
        material.node_tree.links.new(tex.outputs['Color'], fixtures.principled(material).inputs['Roughness'])
        row = self.material_row('body_female')
        row.phong_exponent = 0.0
        expected = soft_tail(phong_sources(row))
        self.assertLess(expected, 3.0)  # the roughest texel sets it, not the mean (0.275 → 3.5)
        self.assertAlmostEqual(phong_preview.warp_tail(phong_sources(row)), expected, places=4)

    def test_phong_warp_rows_add_remove_and_paste(self):
        body, head = self.material_row('body_female'), self.material_row('head')
        body.use_phong_warp = True
        body.phong_warp_rows[1].ramp.color_ramp.elements[0].color = (0.0, 0.0, 1.0, 1.0)
        bpy.ops.sio_character.phong_warp_add(material_name='body_female')
        self.assertEqual(round(body.phong_warp_rows[-1].fresnel, 4), 0.5)  # the widest gap's middle
        bpy.ops.sio_character.phong_warp_remove(material_name='body_female', index=0)
        self.assertEqual([round(r.fresnel, 4) for r in body.phong_warp_rows], [1.0, 0.5])
        head.use_phong_warp = True
        textures = len(bpy.data.textures)
        bpy.ops.sio_character.copy_material_settings(material_name='body_female')
        bpy.ops.sio_character.paste_material_settings(material_name='head')
        self.assertTrue(head.use_phong_warp)
        self.assertEqual([round(r.fresnel, 4) for r in head.phong_warp_rows], [1.0, 0.5])
        self.assertEqual(tuple(head.phong_warp_rows[0].ramp.color_ramp.elements[0].color), (0.0, 0.0, 1.0, 1.0))
        self.assertNotEqual(head.phong_warp_rows[0].ramp, body.phong_warp_rows[0].ramp)  # its own
        self.assertEqual(len(bpy.data.textures), textures)  # head's two ramps replaced, not leaked

    def test_material_settings_copy_and_paste_with_their_own_ramp(self):
        body, head = self.material_row('body_female'), self.material_row('head')
        body.phong_exponent, body.phong_boost, body.phong_tint = 12.5, 3.3, (0.3, 0.6, 0.9)
        body.phong_fresnel_ranges, body.rimlight, body.rimlight_exponent = (1, 2, 3), False, 6.0
        body.use_lightwarp = True
        body.lightwarp.color_ramp.elements[-1].color = (1.0, 0.0, 0.0, 1.0)
        bpy.ops.sio_character.copy_material_settings(material_name='body_female')
        body.phong_boost = 9.0  # changes after the copy don't follow
        bpy.ops.sio_character.paste_material_settings(material_name='head')
        self.assertEqual((head.phong_exponent, round(head.phong_boost, 4), head.rimlight,
                          head.rimlight_exponent), (12.5, 3.3, False, 6.0))
        self.assertEqual(tuple(round(c, 4) for c in head.phong_tint), (0.3, 0.6, 0.9))
        self.assertEqual(tuple(head.phong_fresnel_ranges), (1.0, 2.0, 3.0))
        self.assertEqual([tuple(e.color) for e in head.lightwarp.color_ramp.elements],
                         [tuple(e.color) for e in body.lightwarp.color_ramp.elements])
        body.lightwarp.color_ramp.elements[-1].color = (0.0, 0.0, 1.0, 1.0)  # its own ramp:
        self.assertEqual(tuple(head.lightwarp.color_ramp.elements[-1].color), (1.0, 0.0, 0.0, 1.0))
        bpy.ops.sio_character.copy_material_settings(material_name='shirt_loona')  # no light warp
        bpy.ops.sio_character.paste_material_settings(material_name='head')
        self.assertIsNone(head.lightwarp)
        self.assertIsNotNone(head.lightwarp_off)  # head's ramp is kept for ticking again

    def test_metal_goes_into_the_base_alpha_and_darkens_only_its_diffuse(self):
        principled = fixtures.principled(self.s['materials']['body_female'])
        principled.inputs['Metallic'].default_value = 0.6
        principled.inputs['IOR'].default_value = 1.5  # non-metal F0 0.04
        bpy.ops.sio_character.phong_from_material(material_name='body_female')
        self.material_row('body_female').use_phong_warp = False  # the default warp
        plan, text = self.export()
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'test/body_female.vtf'))
        # The 8-bit base keeps its stored grey (0.5 → 128); the alpha is the metalness.
        for got, want in zip(pixels[:4], (128, 128, 128, 153)):
            self.assertAlmostEqual(int(got), want, delta=2)
        self.assertIn('"$blendtintbybasealpha" "1"', text)
        self.assertIn('"$color2" "[0.3 0.3 0.3]"', text)
        # F0 = 0.04 + (0.216 - 0.04) * 0.6 = 0.146 (stored grey 128/255 is 0.216 linear): Fresnel
        # [1 2.04 6.87], the material's own Schlick curve (not the gold's [1 1.334 2.89]) in its rows.
        (_, _, facing), _, (_, _, edge) = self.warp_node_ramps(build_tree(self.scene), 'body_female')
        self.assertAlmostEqual(edge[-1] / facing[-1], 6.87 / 1.0, delta=0.05)

    def test_metal_image_is_resized_into_the_base_alpha(self):
        material = self.s['materials']['body_female']
        metal = bpy.data.images.new('body_metal.png', 8, 8)  # the base is 4×4
        metal.pixels.foreach_set([0.8, 0.8, 0.8, 1.0] * 64)
        tex = material.node_tree.nodes.new('ShaderNodeTexImage')
        tex.image = metal
        material.node_tree.links.new(tex.outputs['Color'],
                                     fixtures.principled(material).inputs['Metallic'])
        scan_scene(self.scene)
        plan, _ = self.export()
        pixels, _, _, _ = load_vtf_texture(self.asset(plan, 'test/body_female.vtf'))
        self.assertAlmostEqual(int(pixels[3]), 204, delta=2)

    def test_phong_reads_a_roughness_channel_resized_to_the_normal_map(self):
        material = self.s['materials']['body_female']
        tree = material.node_tree
        packed = bpy.data.images.new('body_ORM.png', 8, 8)  # the normal map is 4×4
        tex = tree.nodes.new('ShaderNodeTexImage')
        tex.image = packed
        separate = tree.nodes.new('ShaderNodeSeparateColor')
        tree.links.new(tex.outputs['Color'], separate.inputs['Color'])
        tree.links.new(separate.outputs['Green'], fixtures.principled(material).inputs['Roughness'])
        self.material_row('body_female').phong_exponent = 0.0  # roughness through the texture
        built = build_tree(self.scene)
        phong = next(n for n in built.nodes if n.bl_idname == 'SourceIOPBRToPhongNode'
                     and n.outputs['Normal'].links[0].to_node.vtf_name.startswith('models/test/body'))
        resize = phong.inputs['Roughness'].links[0].from_node
        self.assertEqual(resize.bl_idname, 'SourceIOTextureResizeNode')
        self.assertEqual((resize.inputs['Width'].default_value, resize.inputs['Height'].default_value),
                         (4, 4))
        split = resize.inputs['Input'].links[0]
        self.assertEqual((split.from_node.bl_idname, split.from_socket.name),
                         ('SourceIOTextureSplitChannelsNode', 'G'))
        self.assertIs(split.from_node.inputs['texture'].links[0].from_node.image, packed)
        plan_model(built.nodes[OUTPUT_NODE_NAME])  # sizes line up: SourceIO raises otherwise

    def test_phong_without_a_normal_map_uses_a_flat_one(self):
        tree = build_tree(self.scene)
        vmt = self.vmt(tree, 'shirt_loona')
        phong = vmt.inputs['Normal texture'].links[0].from_node.inputs['Texture'].links[0].from_node
        source = phong.inputs['Normal'].links[0].from_node
        self.assertEqual((source.bl_idname, tuple(source.color)), ('SourceIOSolidColorNode', (0.5, 0.5, 1.0, 1.0)))
        plan_model(tree.nodes[OUTPUT_NODE_NAME])

    def test_flat_normal_color_is_the_users(self):
        self.material_row('shirt_loona').normal_color = (0.6, 0.5, 0.9)
        tree = build_tree(self.scene)
        vmt = self.vmt(tree, 'shirt_loona')
        phong = vmt.inputs['Normal texture'].links[0].from_node.inputs['Texture'].links[0].from_node
        color = tuple(phong.inputs['Normal'].links[0].from_node.color)
        for got, want in zip(color, (0.6, 0.5, 0.9, 1.0)):
            self.assertAlmostEqual(got, want, places=5)
        plan_model(tree.nodes[OUTPUT_NODE_NAME])

    def test_flex_graph(self):
        tree = build_tree(self.scene)
        inner = self.inner(tree)
        names = {n.control_name for n in nodes_of(inner, 'SourceIOFlexControllerNode')}
        self.assertEqual(names, {'BodyCurvy', 'Smile', 'JawOpen'})
        corrective = next(n for n in nodes_of(inner, 'SourceIOFlexShapeRuleNode')
                          if n.shape_name == 'Smile.L_JawOpen')
        expression = corrective.inputs['Value'].links[0].from_node
        self.assertEqual((expression.bl_idname, expression.expression),
                         ('SourceIOFlexRawExpressionNode', 'left_Smile * JawOpen'))
        curvy = [n for n in nodes_of(inner, 'SourceIOFlexShapeRuleNode')
                 if n.shape_name == 'BodyCurvy']
        self.assertEqual(len(curvy), 2)
        self.assertEqual(len({n.inputs['Value'].links[0].from_node for n in curvy}), 1)

    def test_exported_controllers_match_panel_count(self):
        # SourceIO splits every controller used in a Stereo rule; a mono part
        # of a one-sided corrective (JawOpen) must stay one controller.
        tree = build_tree(self.scene)
        export_plan(plan_model(tree.nodes[OUTPUT_NODE_NAME]))
        head = next(Path(self.settings.content_root).rglob('head_x.dmx'))
        controls = {c.name for c in datamodel_v2.load(head).root['combinationOperator']['controls']}
        self.assertEqual(controls, {'right_Smile', 'left_Smile', 'JawOpen'})
        self.assertEqual(plan_flex(mesh_shapes(self.settings.meshes)).mdl_count, 4)

    def test_muted_propagated(self):
        tree = build_tree(self.scene)
        self.assertTrue(self.s['shirt'].data.shape_keys.key_blocks['Belly'].mute)
        inner = self.inner(tree)
        self.assertFalse([n for n in inner.nodes if getattr(n, 'shape_name', '') == 'Belly'])

    def test_rebuild_idempotent(self):
        build_tree(self.scene)
        build_tree(self.scene)
        trees = [t.name for t in bpy.data.node_groups]
        self.assertEqual(len([t for t in trees if t.startswith('SFM character - ')]), 1)
        self.assertEqual(len([t for t in trees if t.startswith('Flex rules - ')]), 1)
        generated = [i.name for i in bpy.data.images if i.get('sio_character')]
        self.assertEqual(generated, [])  # solids, flat normals and warps are SourceIO nodes

    def test_bodygroup_without_blank(self):
        self.settings.bodygroups[0].blank = False
        qc = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text
        self.assertRegex(qc, r'\$bodygroup "shirt"\s*\{\s*studio "[^"]*shirt[^"]*"\s*\}')

    def test_hidden_bodygroup_starts_on_blank(self):
        group = self.settings.bodygroups[0]
        group.hidden = True
        qc = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text
        self.assertRegex(qc, r'\$bodygroup "shirt"\s*\{\s*blank\s*studio "[^"]*shirt[^"]*"\s*\}')
        group.blank = False  # Hidden only applies to a Blank choice
        qc = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text
        self.assertRegex(qc, r'\$bodygroup "shirt"\s*\{\s*studio "[^"]*shirt[^"]*"\s*\}')

    def test_bodygroup_choices_in_group_order(self):
        head = next(r for r in self.settings.meshes if r.obj == self.s['head'])
        head.role = 'BODYGROUP'
        self.settings.bodygroups[0].name = 'top'
        self.settings.bodygroup_index = 0
        for obj in bpy.context.view_layer.objects:
            obj.select_set(obj == self.s['head'])
        bpy.ops.sio_character.bodygroup_edit(action='ASSIGN')  # head after shirt
        qc = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text
        self.assertRegex(qc, r'\$bodygroup "top"\s*\{\s*studio "[^"]*shirt[^"]*"\s*'
                             r'studio "[^"]*head_x[^"]*"\s*blank\s*\}')

    def test_bodygroups_in_list_order(self):
        head = next(r for r in self.settings.meshes if r.obj == self.s['head'])
        head.role = 'BODYGROUP'  # shirt, head_x
        self.settings.bodygroup_index = 1
        bpy.ops.sio_character.bodygroup_edit(action='GROUP_UP')
        qc = plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text
        self.assertLess(qc.index('$bodygroup "head_x"'), qc.index('$bodygroup "shirt"'))

    def test_plan_error_writes_nothing(self):
        self.settings.bodygroups[0].name = 'my shirt'
        with self.assertRaises(PlanError):
            build_tree(self.scene)
        self.assertFalse(bpy.data.node_groups)
        self.assertFalse(self.s['shirt'].data.shape_keys.key_blocks['Belly'].mute)

    def test_external_compiler_settings_reach_output(self):
        self.settings.compiler = 'COMMAND'
        self.settings.compiler_command = 'studiomdl.exe -nop4 -game {game} {qc}'
        self.settings.bst_engine_root = 'C:/sfm/game/bin'
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        self.assertEqual(output.compiler_backend, 'COMMAND')
        self.assertEqual(output.compiler_command, 'studiomdl.exe -nop4 -game {game} {qc}')
        self.assertEqual(output.bst_engine_root, 'C:/sfm/game/bin')

    def test_many_shape_keys_build_quickly(self):
        # Was 127 s for 100 keys while SourceIO re-synced the flex graph on
        # every new node and link.
        for index in range(100):
            key = self.s['head'].shape_key_add(name=f'Extra{index}')
            key.data[0].co.z = 0.01 * (index + 1)  # each moves: Scan skips keys that don't
        scan_scene(self.scene)
        start = time.perf_counter()
        tree = build_tree(self.scene)
        self.assertLess(time.perf_counter() - start, 20)
        inner = self.inner(tree)
        # 101 head shapes, BodyCurvy on body and shirt, 2 one-sided correctives.
        self.assertEqual(len(nodes_of(inner, 'SourceIOFlexShapeRuleNode')), 105)
        plan_model(tree.nodes[OUTPUT_NODE_NAME])


NUMBER = r'(-?[\d.]+(?:e-?\d+)?)'
EYEBALL = re.compile(r'eyeball "(\w+)" "([^"]+)" ' + ' '.join([NUMBER] * 3)
                     + r' "([^"]+)" ' + NUMBER + ' ' + NUMBER + r' "iris_unused" ' + NUMBER)
SCALE = 39.37


class _EyeScene(unittest.TestCase):
    """Built eye scene and helpers; no tests of its own."""

    def setUp(self):
        self.s = fixtures.make_eye_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        settings = self.settings = self.scene.sio_character
        settings.model_path = 'models/test/char.mdl'
        settings.material_dir = 'models/test'
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'game').mkdir()
        (root / 'game' / 'gameinfo.txt').write_text('')
        settings.content_root = str(root / 'content')
        settings.game_root = str(root / 'game')

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, obj):
        return next(r for r in self.settings.meshes if r.obj == obj)

    def material_row(self, name):
        return next(r for r in self.settings.materials if r.mat.name == name)

    def qc(self):
        return plan_model(build_tree(self.scene).nodes[OUTPUT_NODE_NAME]).qc_text

    def assert_close(self, got, want, places=3):
        for a, b in zip(got, want):
            self.assertAlmostEqual(float(a), b, places=places)

    def _refuses(self, needle):
        with self.assertRaises(PlanError) as ctx:
            build_tree(self.scene)
        self.assertIn(needle, str(ctx.exception))
        self.assertFalse(bpy.data.node_groups)


class EyeBuildTest(_EyeScene):
    def test_eyeball_lines_are_scaled(self):
        for key in ('eye_l', 'eye_r'):
            self.row(self.s[key]).iris_angle = 3.0  # outward
        eyes = {m[0]: m for m in EYEBALL.findall(self.qc())}
        self.assertEqual(set(eyes), {'lefteye', 'righteye'})
        name, bone, x, y, z, material, diameter, angle, iris = eyes['lefteye']
        self.assertEqual(bone, 'DEF-head')
        self.assertIn('eyeball_l', material)
        self.assert_close((x, y, z), fixtures.EYE_CENTRES['L'] * SCALE)
        diameter_bu = 2 * fixtures.EYE_RADIUS
        iris_bu = self.row(self.s['eye_l']).iris_size
        # QC angles turn toward the model's right: outward is negative on the left eye.
        self.assert_close((diameter, angle, iris), (diameter_bu * SCALE, -3.0, iris_bu * SCALE))
        self.assertAlmostEqual(float(eyes['righteye'][7]), 3.0)

    def test_pupil_angle_moves_each_eyeball_toward_its_outer_corner(self):
        self.settings.pupil_angle = 20.0
        eyes = {m[0]: m for m in EYEBALL.findall(self.qc())}
        shift = fixtures.EYE_RADIUS * math.tan(math.radians(20.0))
        # Away from the head bone's middle along its X: +X for the left eye, -X for the right
        self.assert_close(eyes['lefteye'][2:5], (fixtures.EYE_CENTRES['L'] + Vector((shift, 0, 0))) * SCALE)
        self.assert_close(eyes['righteye'][2:5], (fixtures.EYE_CENTRES['R'] - Vector((shift, 0, 0))) * SCALE)
        self.settings.pupil_angle = -10.0  # toward the nose
        eyes = {m[0]: m for m in EYEBALL.findall(self.qc())}
        shift = fixtures.EYE_RADIUS * math.tan(math.radians(-10.0))
        self.assert_close(eyes['lefteye'][2:5], (fixtures.EYE_CENTRES['L'] + Vector((shift, 0, 0))) * SCALE)

    def test_centred_pupil_angle_is_measured_from_the_visible_eye(self):
        # The fixture's Shift modifier moves both visible eyes 0.1 along +X, as a lattice may:
        # outward for the left eye, toward the nose for the right one
        want = math.degrees(math.atan(0.1 / fixtures.EYE_RADIUS))
        self.assertAlmostEqual(centred_pupil_angle(self.row(self.s['eye_l']), self.s['rig']), want, places=2)
        self.assertAlmostEqual(centred_pupil_angle(self.row(self.s['eye_r']), self.s['rig']), -want, places=2)
        self.s['eye_l'].modifiers.remove(self.s['eye_l'].modifiers['Shift'])
        self.assertAlmostEqual(centred_pupil_angle(self.row(self.s['eye_l']), self.s['rig']), 0.0, places=2)

    def symmetric_lattice(self, push):
        """Replace the fixture's Shift with one moving each visible eye ``push`` outward."""
        for key, sign in (('eye_l', 1), ('eye_r', -1)):
            obj = self.s[key]
            obj.modifiers.remove(obj.modifiers['Shift'])
            shift = obj.modifiers.new('push', 'DISPLACE')
            shift.direction, shift.mid_level, shift.strength = 'X', 0.0, sign * push
        bpy.context.view_layer.update()

    def test_first_store_sets_pupil_angle_to_the_centred_angle(self):
        self.symmetric_lattice(0.004)
        centred = math.degrees(math.atan(0.004 / fixtures.EYE_RADIUS))
        self.assertAlmostEqual(eyes_centred_pupil_angle(self.settings), centred, places=2)
        bpy.ops.sio_character.place_eye_position()
        bpy.ops.sio_character.place_eye_position()  # store
        self.assertAlmostEqual(self.settings.pupil_angle, centred, places=2)
        self.settings.pupil_angle = 5.0  # the user's own value stays from then on
        bpy.ops.sio_character.place_eye_position()
        bpy.ops.sio_character.place_eye_position()
        self.assertEqual(self.settings.pupil_angle, 5.0)

    def test_reset_puts_the_empty_back_between_the_eyes(self):
        bpy.ops.sio_character.place_eye_position()
        empty = self.settings.eye_position_empty
        bpy.context.view_layer.update()
        start = empty.matrix_world.translation.copy()
        empty.matrix_world.translation += Vector((0.0, -0.1, 0.05))
        bpy.ops.sio_character.reset_eye_position()
        bpy.context.view_layer.update()
        self.assertLess((empty.matrix_world.translation - start).length, 1e-6)
        bpy.ops.sio_character.place_eye_position()  # store
        self.assertIsNone(self.settings.eye_position_empty)
        self.assertFalse(bpy.ops.sio_character.reset_eye_position.poll())  # only while placing

    def test_placing_measures_the_eyes_again(self):
        """Eyes are measured once at Scan; a mesh edited since then (here: scaled up) is measured
        again when the eye position is placed."""
        row = self.row(self.s['eye_l'])
        before = (row.eye_diameter, row.iris_size)
        self.s['eye_l'].data.transform(Matrix.Scale(2.0, 4))
        self.assertEqual((row.eye_diameter, row.iris_size), before)
        bpy.ops.sio_character.place_eye_position()
        self.assertGreater(row.eye_diameter, before[0] * 1.5)
        self.assertGreater(row.iris_size, before[1])

    def test_one_iris_angle_and_diameter_for_both_eyes(self):
        self.settings.eyes_iris_angle = 4.0
        self.settings.eyes_diameter = 0.03
        for key in ('eye_l', 'eye_r'):
            self.assertEqual((self.row(self.s[key]).iris_angle, round(self.row(self.s[key]).eye_diameter, 6)),
                             (4.0, 0.03))
        self.assertEqual((self.settings.eyes_iris_angle, round(self.settings.eyes_diameter, 6)), (4.0, 0.03))

    def test_iris_size_percentage_scales_the_measured_size(self):
        self.settings.iris_scale = 150.0
        tree = build_tree(self.scene)
        measured = self.row(self.s['eye_l']).iris_size
        eyes = {m[0]: m for m in EYEBALL.findall(plan_model(tree.nodes[OUTPUT_NODE_NAME]).qc_text)}
        self.assertAlmostEqual(float(eyes['lefteye'][8]), 1.5 * measured * SCALE, places=3)
        self.settings.iris_scale = 50.0  # changed after Build: Run applies it
        apply_output_settings(tree.nodes[OUTPUT_NODE_NAME], self.settings)
        eyes = {m[0]: m for m in EYEBALL.findall(plan_model(tree.nodes[OUTPUT_NODE_NAME]).qc_text)}
        self.assertAlmostEqual(float(eyes['lefteye'][8]), 0.5 * measured * SCALE, places=3)

    def test_viewtarget_controllers_and_default_eye_position(self):
        self.symmetric_lattice(0.004)
        centred = math.degrees(math.atan(0.004 / fixtures.EYE_RADIUS))
        qc = self.qc()
        first_model = re.search(r'\$model "[^"]+" "[^"]+" \{([^}]*)\}', qc).group(1)
        for name in ('eyes_updown', 'eyes_rightleft'):
            self.assertEqual(qc.count(f'flexcontroller eyes range -90 90 {name}'), 1, qc)
            self.assertIn(name, first_model)
        # Never placed: Build stores the default (between the eyes) as a first Store would.
        centres = list(fixtures.EYE_CENTRES.values())
        self.assertTrue(self.settings.use_eye_position)
        self.assert_close(self.settings.eye_position, sum(centres, centres[0] * 0) / 2)
        self.assertAlmostEqual(self.settings.pupil_angle, centred, places=2)
        self.assertEqual(len(re.findall(r'\$attachment "eyes" "DEF-head"', qc)), 1, qc)
        self.assertIn('$eyeposition', qc)
        self.settings.eye_range = 30
        self.assertIn('flexcontroller eyes range -30 30 eyes_updown', self.qc())

    def test_build_leaves_an_eye_position_being_placed(self):
        bpy.ops.sio_character.place_eye_position()
        build_tree(self.scene)
        self.assertFalse(self.settings.use_eye_position)
        self.assertIsNotNone(self.settings.eye_position_empty)

    def test_placed_eye_position_sets_the_attachment_and_eyeposition(self):
        centres = list(fixtures.EYE_CENTRES.values())
        target = sum(centres, centres[0] * 0) / 2 + Vector((0, -0.02, 0.01))  # bridge of the nose
        self.settings.eye_position, self.settings.use_eye_position = target, True
        qc = self.qc()
        for name in ('eyes', 'lefteye', 'righteye'):  # both eyes, and each eye
            self.assertEqual(len(re.findall(rf'\$attachment "{name}" "DEF-head"', qc)), 1, qc)
        match = re.search(r'\$eyeposition ' + ' '.join([NUMBER] * 3), qc)
        self.assertIsNotNone(match, qc)
        # Written as (y, -x, z): studiomdl swaps it back onto the point
        self.assert_close(match.groups(), Vector((target.y, -target.x, target.z)) * SCALE)

    def test_stored_eye_position_wins_over_a_leftover_node_empty(self):
        tree = build_tree(self.scene)
        output = tree.nodes[OUTPUT_NODE_NAME]
        leftover = bpy.data.objects.new('leftover', None)  # SourceIO's own Place, never stored
        self.scene.collection.objects.link(leftover)
        output.eye_position_empty = leftover
        self.settings.eye_position, self.settings.use_eye_position = (0.0, -0.1, 1.63), True
        apply_output_settings(output, self.settings)  # what Run does
        self.assertIsNone(output.eye_position_empty)
        self.assertIn(leftover.name, bpy.data.objects)  # not ours to delete

    def test_place_then_store_eye_position(self):
        centres = list(fixtures.EYE_CENTRES.values())
        between = sum(centres, centres[0] * 0) / 2
        self.assertEqual(bpy.ops.sio_character.place_eye_position(), {'FINISHED'})
        empty = self.settings.eye_position_empty
        name = empty.name
        bpy.context.view_layer.update()
        self.assert_close(empty.matrix_world.translation, between)
        self.assertEqual((empty.parent, empty.parent_bone), (self.s['rig'], 'DEF-head'))
        empty.matrix_world = Matrix.Translation(between + Vector((0, -0.02, 0.01)))  # the user moves it
        bpy.context.view_layer.update()
        self.assertEqual(bpy.ops.sio_character.place_eye_position(), {'FINISHED'})
        self.assertNotIn(name, bpy.data.objects)
        self.assertIsNone(self.settings.eye_position_empty)
        self.assertTrue(self.settings.use_eye_position)
        self.assert_close(self.settings.eye_position, between + Vector((0, -0.02, 0.01)))

    def test_one_eye_has_no_eyeposition(self):
        self.row(self.s['eye_r']).role = 'SKIP'
        qc = self.qc()
        self.assertEqual([m[0] for m in EYEBALL.findall(qc)], ['lefteye'])
        self.assertNotIn('$eyeposition', qc)

    def test_controller_count_includes_the_eye_controllers(self):
        # They count toward studiomdl's and HLMV's 128 limit like any other.
        plan = plan_flex(mesh_shapes(self.settings.meshes))
        output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]
        self.assertEqual(flex_controller_count(self.settings, plan), plan.mdl_count + 2)
        self.assertIn('eyes_updown', plan_model(output).qc_text)
        for key in ('eye_l', 'eye_r'):
            self.row(self.s[key]).role = 'SKIP'
        self.assertEqual(flex_controller_count(self.settings, plan), plan.mdl_count)

    def test_eyes_vmt_textures(self):
        tree = build_tree(self.scene)
        vmt = next(n for n in nodes_of(tree, 'SourceIOEyesVMTNode') if n.mat.name == 'eyeball_l')
        base = vmt.inputs['Base texture'].links[0].from_node
        self.assertEqual(base.vtf_name, 'models/test/eyeball_l.vtf')
        solid = base.inputs['Texture'].links[0].from_node
        self.assertEqual((solid.bl_idname, tuple(solid.color)), ('SourceIOSolidColorNode', (1.0, 1.0, 1.0, 1.0)))
        iris = vmt.inputs['Iris texture'].links[0].from_node
        self.assertEqual(iris.vtf_name, 'models/test/eyeball_l_iris.vtf')
        self.assertEqual(iris.inputs['Texture'].links[0].from_node.image.name, 'pupil_l.png')

    def test_eye_materials_export_as_eyeball_l_and_r(self):
        # Whatever the Blender materials are called (Eye Shell Bake makes 'eyeball.L_shell').
        bpy.data.materials['eyeball_l'].name = 'eyeball.L_shell'
        bpy.data.materials['eyeball_r'].name = 'Right Eye'
        tree = build_tree(self.scene)
        vmts = {n.mat.name: n for n in nodes_of(tree, 'SourceIOEyesVMTNode')}
        for material, file in (('eyeball.L_shell', 'eyeball_l'), ('Right Eye', 'eyeball_r')):
            vmt = vmts[material]
            self.assertEqual(vmt.vmt_path, f'models/test/{file}.vmt')
            self.assertEqual(vmt.inputs['Base texture'].links[0].from_node.vtf_name,
                             f'models/test/{file}.vtf')
            self.assertEqual(vmt.inputs['Iris texture'].links[0].from_node.vtf_name,
                             f'models/test/{file}_iris.vtf')
        plan = plan_model(tree.nodes[OUTPUT_NODE_NAME])
        names = dict(plan.material_names)
        self.assertEqual((names['eyeball.L_shell'], names['Right Eye']), ('eyeball_l', 'eyeball_r'))
        eyes = {m[0]: m[5] for m in EYEBALL.findall(plan.qc_text)}
        self.assertEqual(eyes, {'lefteye': 'eyeball_l', 'righteye': 'eyeball_r'})

    def test_refuses_one_material_for_both_eyes(self):
        self.s['eye_r'].material_slots[0].material = bpy.data.materials['eyeball_l']
        self._refuses('both eyes use it')

    def test_refuses_eye_without_iris(self):
        self.material_row('eyeball_l').iris_image = None
        self._refuses('Eye.L')

    def test_refuses_eye_material_not_eyes(self):
        self.material_row('eyeball_l').shader = 'VERTEXLIT'
        self._refuses('eyeball_l')

    def test_refuses_missing_bone(self):
        self.row(self.s['eye_l']).eye_bone = 'nope'
        self._refuses('nope')

    def test_refuses_two_eyes_on_one_side(self):
        self.s['eye_r'].name = 'Eye.L.001'
        self._refuses('lefteye')

    def test_refuses_eyes_material_without_iris_on_other_mesh(self):
        # e.g. a head mesh holding eye slots, exported as $model
        self.row(self.s['eye_l']).role = 'MODEL'
        self.material_row('eyeball_l').iris_image = None
        self._refuses('eyeball_l')

    def test_refuses_one_mesh_holding_both_eyes(self):
        both = fixtures.add_eye('L', self.s['rig'], self.s['eye_l'].data.materials[0], 'Eyes')
        mesh = both.data
        bm = bmesh.new()
        bm.from_mesh(mesh)
        mirrored = bmesh.ops.duplicate(bm, geom=bm.verts[:] + bm.faces[:])['geom']
        for vert in [g for g in mirrored if isinstance(g, bmesh.types.BMVert)]:
            vert.co.x = -vert.co.x
        bm.to_mesh(mesh)
        bm.free()
        scan_scene(self.scene)
        for obj in (self.s['eye_l'], self.s['eye_r']):
            self.row(obj).role = 'SKIP'
        self._refuses('both eyes')

    def test_single_eye_crossing_the_midline_builds(self):
        # Loona: the eyeball sphere before its lattice is wider than its offset
        # from the middle, so it crosses X = 0 while being one eye.
        for vertex in self.s['eye_l'].data.vertices:
            vertex.co = fixtures.EYE_CENTRES['L'] + (vertex.co - fixtures.EYE_CENTRES['L']) * 5
        self.row(self.s['eye_r']).role = 'SKIP'
        build_tree(self.scene)

    def test_refuses_zero_sizes(self):
        self.row(self.s['eye_l']).iris_size = 0.0
        self._refuses('Iris Size')
        self.row(self.s['eye_l']).iris_size = 0.02
        self.row(self.s['eye_l']).eye_diameter = 0.0
        self._refuses('Diameter')

    def test_scale_changed_after_build_updates_iris_size(self):
        tree = build_tree(self.scene)
        self.settings.model_scale = 100.0
        apply_output_settings(tree.nodes[OUTPUT_NODE_NAME], self.settings)  # what Run does
        eyes = {m[0]: m for m in EYEBALL.findall(plan_model(tree.nodes[OUTPUT_NODE_NAME]).qc_text)}
        self.assertAlmostEqual(float(eyes['lefteye'][8]),
                               self.row(self.s['eye_l']).iris_size * 100.0, places=3)

    def test_iris_size_edited_after_build_reaches_the_qc(self):
        tree = build_tree(self.scene)
        self.row(self.s['eye_l']).iris_size = 0.05
        apply_output_settings(tree.nodes[OUTPUT_NODE_NAME], self.settings)  # what Run does
        eyes = {m[0]: m for m in EYEBALL.findall(plan_model(tree.nodes[OUTPUT_NODE_NAME]).qc_text)}
        self.assertAlmostEqual(float(eyes['lefteye'][8]), 0.05 * SCALE, places=3)

    def test_eyerefract_textures_and_radius(self):
        self.material_row('eyeball_l').shader = 'EYEREFRACT'
        tree = build_tree(self.scene)
        vmt = next(n for n in nodes_of(tree, 'SourceIOEyeRefractVMTNode') if n.mat.name == 'eyeball_l')
        iris = vmt.inputs['Iris texture'].links[0].from_node
        self.assertEqual(iris.vtf_name, 'models/test/eyeball_l_iris.vtf')
        self.assertEqual(iris.inputs['Texture'].links[0].from_node.image.name, 'pupil_l.png')
        self.assertFalse([n for n in nodes_of(tree, 'SourceIOVTFOutputNode')
                          if n.vtf_name == 'models/test/eyeball_l.vtf'])  # no eyeball base
        self.assertAlmostEqual(vmt.eyeball_radius, self.row(self.s['eye_l']).eye_diameter * SCALE / 2,
                               places=4)

    def test_refuses_eyerefract_without_iris(self):
        self.material_row('eyeball_l').shader = 'EYEREFRACT'
        self.material_row('eyeball_l').iris_image = None
        self._refuses('Eye.L')


class BoneRenameTest(_EyeScene):
    """Bone rename table: the SourceIO node, fed from a Text."""

    def test_renames_reach_the_qc(self):
        table = bpy.data.texts.new('bones')
        table.write('# Blender bone name = exported bone name\nDEF-head = bip_head\n')
        self.settings.bone_table = table
        qc = self.qc()
        self.assertIn('$attachment "eyes" "bip_head"', qc)
        self.assertEqual({m[1] for m in EYEBALL.findall(qc)}, {'bip_head'})

    def test_refuses_a_broken_table(self):
        table = bpy.data.texts.new('bones')
        table.write('DEF-head bip_head\n')
        self.settings.bone_table = table
        self._refuses('line 1')

    def test_refuses_two_bones_renamed_alike(self):
        table = self.settings.bone_table = bpy.data.texts.new('bones')
        table.write('DEF-head = bip_head\nDEF-eye.L = bip_head\n')
        self._refuses("'DEF-head' and 'DEF-eye.L' both export as 'bip_head'")

    def test_auto_names_resolve_a_clash_in_the_table(self):
        table = self.settings.bone_table = bpy.data.texts.new('bones')
        table.write('DEF-head = bip_head\nDEF-eye.L = bip_head\n')
        bpy.ops.sio_character.auto_bone_table()
        lines = [line for line in table.as_string().splitlines() if line and not line.startswith('#')]
        self.assertEqual(lines, ['root = root', 'DEF-head = bip_head', 'DEF-eye.L = bip_eye_L',
                                 'DEF-eye.R = bip_eye_R'])

    def test_auto_names_keep_hand_renames(self):
        table = self.settings.bone_table = bpy.data.texts.new('bones')
        table.write('DEF-head = DEF-head\nDEF-eye.R = my_eye\n')
        bpy.ops.sio_character.auto_bone_table()
        lines = [line for line in table.as_string().splitlines() if line and not line.startswith('#')]
        self.assertEqual(lines, ['root = root', 'DEF-head = bip_head', 'DEF-eye.L = bip_eye_L',
                                 'DEF-eye.R = my_eye'])

    def test_import_qci_skips_bones_the_rig_lacks(self):
        qci = Path(self.tmp.name) / 'bip_ify.qci'
        qci.write_text('// renames\n$RenameBone DEF-head bip_head\n'
                       '$renamebone "DEF-eye.L" "bip_eye_L" // left eye\n'
                       '$RenameBone DEF-gone bip_gone\n')
        table = self.settings.bone_table = bpy.data.texts.new('bones')
        table.write('root = base\nDEF-head = old\n')
        bpy.ops.sio_character.import_qci(filepath=str(qci))
        lines = [line for line in table.as_string().splitlines() if line and not line.startswith('#')]
        self.assertEqual(lines, ['root = base', 'DEF-head = bip_head', 'DEF-eye.L = bip_eye_L'])
        self.assertIn('$attachment "eyes" "bip_head"', self.qc())

    def test_import_qci_saved_with_bom(self):
        qci = Path(self.tmp.name) / 'bom.qci'
        qci.write_text('$RenameBone DEF-head bip_head\n', encoding='utf-8-sig')
        bpy.ops.sio_character.import_qci(filepath=str(qci))
        self.assertIn('DEF-head = bip_head', self.settings.bone_table.as_string())

    def test_import_qci_matches_bone_names_in_any_case(self):
        # studiomdl matches $renamebone names in any case; Valve-style QCIs capitalise
        # (DEF-Head) while Rigify bones don't (DEF-head)
        qci = Path(self.tmp.name) / 'caps.qci'
        qci.write_text('$RenameBone DEF-Head bip_head\n$RenameBone "DEF-EYE.l" bip_eye_L\n'
                       '$RenameBone def-head wrong\n$RenameBone DEF-head bip_head_exact\n')
        bpy.ops.sio_character.import_qci(filepath=str(qci))
        lines = [line for line in self.settings.bone_table.as_string().splitlines()
                 if line and not line.startswith('#')]
        # The rig's own spelling on the left; an exact-case line wins over case-only ones
        self.assertEqual(lines, ['DEF-head = bip_head_exact', 'DEF-eye.L = bip_eye_L'])


class FlexLimitTest(unittest.TestCase):
    def test_qc_over_128_flex_controllers_starts_with_a_warning_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            qc = Path(tmp) / 'char.qc'
            source = b'$modelname "test/char.mdl"\n$model "body" "body.dmx"\n'
            qc.write_bytes(source)
            flag_flex_limit(qc, 128)
            self.assertEqual(qc.read_bytes(), source)  # stock studiomdl compiles 128
            flag_flex_limit(qc, 129)
            first, rest = qc.read_bytes().split(b'\n', 1)
            self.assertEqual(rest, source)
            self.assertTrue(first.startswith(b'// WARNING'))  # a comment: the QC compiles unedited
            self.assertIn(b'129 flex controllers', first)
            self.assertIn(b'https://github.com/REDxEYE/studiomdl_v2', first)


if __name__ == '__main__':
    unittest.main()
