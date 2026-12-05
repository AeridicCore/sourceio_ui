"""Layered material bake: base colour and normal as SFM should see them, nothing left behind."""

import unittest

import bpy
import numpy as np

from sourceio_ui.bake import bake_material, layered_rows
from sourceio_ui.build import linear_to_srgb
from sourceio_ui.eyes import fill_outside
from sourceio_ui.scan import normal_layered, scan_scene, trace_base
from sourceio_ui.tests import fixtures

RED, BLUE = (1.0, 0.0, 0.0, 1.0), (0.0, 0.0, 1.0, 1.0)
FLAT, TILTED = (0.5, 0.5, 1.0, 1.0), (0.75, 0.5, 0.933, 1.0)  # tangent-space normals (OpenGL)


def solid(name, rgba, size=16, non_color=False):
    image = bpy.data.images.new(name, size, size)
    if non_color:
        image.colorspace_settings.name = 'Non-Color'
    image.pixels.foreach_set(list(rgba) * size * size)
    return image


def mixed(tree, first, second):
    """Two images mixed half and half: the "several images" a layer stack makes."""
    mix = tree.nodes.new('ShaderNodeMix')
    mix.data_type, mix.inputs['Factor'].default_value = 'RGBA', 0.5
    for image, socket in ((first, mix.inputs['A']), (second, mix.inputs['B'])):
        tex = tree.nodes.new('ShaderNodeTexImage')
        tex.image = image
        tree.links.new(tex.outputs['Color'], socket)
    return mix.outputs['Result']


def layered_material(name, normal=True):
    """Base Color: red and blue mixed. Normal (optional): two tilted normal maps mixed (still tilted)."""
    material = bpy.data.materials.new(name)
    tree, principled = material.node_tree, fixtures.principled(material)
    tree.links.new(mixed(tree, solid(f'{name}_red', RED), solid(f'{name}_blue', BLUE, size=32)),
                   principled.inputs['Base Color'])
    if normal:
        normal_map = tree.nodes.new('ShaderNodeNormalMap')
        tree.links.new(mixed(tree, solid(f'{name}_tilt', TILTED, non_color=True),
                             solid(f'{name}_tilt2', TILTED, non_color=True)), normal_map.inputs['Color'])
        tree.links.new(normal_map.outputs['Normal'], principled.inputs['Normal'])
    return material


def quad(name, rig, material, uv=True):
    """Unit quad in the XY plane whose UVs fill the texture (U along X, V along Y)."""
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    if uv:
        layer = mesh.uv_layers.new(name='UVMap')
        for loop, co in zip(layer.data, ((0, 0), (1, 0), (1, 1), (0, 1))):
            loop.uv = co
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = rig
    obj.modifiers.new('Armature', 'ARMATURE').object = rig
    return obj


def texel(image, x, y):
    width = image.size[0]
    start = (y * width + x) * 4
    return tuple(image.pixels[start:start + 4])


class LayeredScanTest(unittest.TestCase):
    def setUp(self):
        fixtures.make_scene()

    def test_layered_normal_is_flagged_like_layered_colour(self):
        material = fixtures.image_material('plain_base')
        tree, principled = material.node_tree, fixtures.principled(material)
        normal_map = tree.nodes.new('ShaderNodeNormalMap')
        tree.links.new(mixed(tree, solid('a', FLAT), solid('b', FLAT)), normal_map.inputs['Color'])
        tree.links.new(normal_map.outputs['Normal'], principled.inputs['Normal'])
        self.assertFalse(trace_base(material)[2])
        self.assertTrue(normal_layered(material))

    def test_a_plain_normal_map_is_not_layered(self):
        material = fixtures.image_material('plain')
        fixtures.add_normal(material, 'plain_Normal.png')
        self.assertFalse(normal_layered(material))
        fixtures.add_normal(fixtures.image_material('dx'), 'dx_Normal.png', directx_nodes=True)
        self.assertFalse(normal_layered(bpy.data.materials['dx']))


class BakeMaterialTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_scene()
        self.material = layered_material('skin')
        self.obj = quad('ReVAmped_skin_x', self.s['rig'], self.material)
        # A rig widget carrying the material: not exported, and without UVs it can't be baked.
        quad('WGT-skin', self.s['rig'], self.material, uv=False)
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        self.settings = self.scene.sio_character
        next(r for r in self.settings.meshes if r.obj.name == 'WGT-skin').role = 'SKIP'
        self.row = next(r for r in self.settings.materials if r.mat == self.material)

    def test_layered_material_is_flagged(self):
        self.assertTrue(self.row.needs_check)

    def test_bakes_the_layered_colour_and_normal_onto_the_row(self):
        bake_material(self.scene, self.row)
        base, normal = self.row.base_image, self.row.normal_image
        self.assertEqual((base.name, normal.name), ('skin_baked', 'skin_baked_n'))
        self.assertEqual(tuple(base.size), (32, 32))  # the largest layer
        self.assertTrue(base.packed_file and normal.packed_file)
        self.assertEqual(normal.colorspace_settings.name, 'Non-Color')
        self.assertTrue(self.row.flip_green)  # Blender bakes OpenGL normals
        want = (linear_to_srgb(0.5), 0.0, linear_to_srgb(0.5))
        for got, expected in zip(texel(base, 16, 16), want):
            self.assertAlmostEqual(got, expected, delta=3 / 255)
        for got, expected in zip(texel(normal, 8, 8), TILTED[:3]):
            self.assertAlmostEqual(got, expected, delta=4 / 255)

    def test_bakes_only_the_layered_channels(self):
        material = layered_material('cloth', normal=False)
        fixtures.add_normal(material, 'cloth_Normal.png')
        quad('ReVAmped_cloth_x', self.s['rig'], material)
        scan_scene(self.scene)
        row = next(r for r in self.settings.materials if r.mat == material)
        plain_normal = row.normal_image
        bake_material(self.scene, row)
        self.assertEqual(row.base_image.name, 'cloth_baked')
        self.assertIs(row.normal_image, plain_normal)

    def test_leaves_the_users_data_untouched(self):
        rig = self.s['rig']
        rig.data.pose_position = 'POSE'
        tree = self.material.node_tree
        before = (len(tree.nodes), len(tree.links), len(bpy.data.objects), len(bpy.data.meshes),
                  len(bpy.data.materials), len(bpy.data.scenes), self.scene.render.engine,
                  [slot.material for slot in self.obj.material_slots])
        bpy.context.view_layer.objects.active = self.s['body']
        bake_material(self.scene, self.row)
        after = (len(tree.nodes), len(tree.links), len(bpy.data.objects), len(bpy.data.meshes),
                 len(bpy.data.materials), len(bpy.data.scenes), self.scene.render.engine,
                 [slot.material for slot in self.obj.material_slots])
        self.assertEqual(before, after)
        self.assertEqual(rig.data.pose_position, 'POSE')
        self.assertEqual(bpy.context.view_layer.objects.active, self.s['body'])

    def test_rebake_reuses_its_images(self):
        bake_material(self.scene, self.row)
        first = (self.row.base_image, self.row.normal_image)
        bake_material(self.scene, self.row)
        self.assertEqual((self.row.base_image, self.row.normal_image), first)

    def test_skips_meshes_that_only_have_the_material_in_an_unused_slot(self):
        other = quad('ReVAmped_other_x', self.s['rig'], fixtures.color_material('other', BLUE))
        other.data.materials.append(self.material)  # a slot no face uses, as on Sekhmet's hair
        scan_scene(self.scene)
        bake_material(self.scene, self.row)
        self.assertEqual(self.row.base_image.name, 'skin_baked')

    def test_never_overwrites_a_users_image(self):
        own = bpy.data.images.new('skin_baked', 8, 8)
        self.row.base_image = own
        bake_material(self.scene, self.row)
        self.assertIsNot(self.row.base_image, own)
        self.assertEqual(tuple(own.size), (8, 8))

    def test_refuses_an_exported_mesh_without_uvs(self):
        quad('ReVAmped_skin_nouv', self.s['rig'], self.material, uv=False)
        scan_scene(self.scene)
        with self.assertRaisesRegex(RuntimeError, 'ReVAmped_skin_nouv has no UV map'):
            bake_material(self.scene, self.row)
        self.assertNotIn('skin_baked', bpy.data.images)

    def test_space_outside_the_uvs_takes_the_baked_colour(self):
        # UVs on the left half only: the right half is filled like the eye bake, nothing black or clear.
        material = layered_material('half', normal=False)
        obj = quad('ReVAmped_half_x', self.s['rig'], material)
        for loop in obj.data.uv_layers['UVMap'].data:
            loop.uv = (loop.uv[0] / 2, loop.uv[1])
        scan_scene(self.scene)
        row = next(r for r in self.settings.materials if r.mat == material)
        bake_material(self.scene, row)
        image = row.base_image
        self.assertTrue(all(a == 1.0 for a in image.pixels[3::4]))
        want = (linear_to_srgb(0.5), 0.0, linear_to_srgb(0.5))
        for got, expected in zip(texel(image, 28, 16), want):
            self.assertAlmostEqual(got, expected, delta=3 / 255)

    def test_bake_all_bakes_every_used_layered_material(self):
        unused = layered_material('unused', normal=False)
        quad('WGT-unused', self.s['rig'], unused, uv=False)
        cloth = layered_material('cloth', normal=False)
        quad('ReVAmped_cloth_x', self.s['rig'], cloth)
        scan_scene(self.scene)
        next(r for r in self.settings.meshes if r.obj.name == 'WGT-unused').role = 'SKIP'
        self.assertEqual({r.mat.name for r in layered_rows(self.settings)}, {'skin', 'cloth', 'unused'})
        self.assertEqual(bpy.ops.sio_character.bake_all_materials(), {'FINISHED'})
        rows = {r.mat.name: r for r in self.settings.materials}
        self.assertEqual((rows['skin'].base_image.name, rows['cloth'].base_image.name),
                         ('skin_baked', 'cloth_baked'))
        self.assertNotIn('unused_baked', bpy.data.images)

    def test_bakes_layered_roughness_for_phong(self):
        # Only the roughness is layered (a Math node): only it is baked, into a Non-Color image.
        material = fixtures.color_material('glossy', BLUE)
        tree, principled = material.node_tree, fixtures.principled(material)
        math = tree.nodes.new('ShaderNodeMath')
        math.operation, math.inputs[0].default_value, math.inputs[1].default_value = 'MULTIPLY', 0.8, 0.5
        tree.links.new(math.outputs[0], principled.inputs['Roughness'])
        quad('ReVAmped_glossy_x', self.s['rig'], material)
        scan_scene(self.scene)
        row = next(r for r in self.settings.materials if r.mat == material)
        self.assertTrue(row.needs_check)
        bake_material(self.scene, row)
        image = row.roughness_image
        self.assertEqual(image.name, 'glossy_baked_rough')
        self.assertEqual(image.colorspace_settings.name, 'Non-Color')
        self.assertTrue(image.packed_file)
        self.assertAlmostEqual(texel(image, 8, 8)[0], 0.4, delta=2 / 255)
        self.assertIsNone(row.metallic_image)
        self.assertNotIn('glossy_baked', bpy.data.images)  # the base colour isn't layered

    def test_vector_roughness_bakes_as_the_grey_blender_renders(self):
        # A vector into Roughness (a Vector Curves through a group did this to body_female): the
        # Principled input reads the average, so the bake must be grey 0.4, not (0.2, 0.5, 0.5).
        material = fixtures.color_material('vector_rough', BLUE)
        tree, principled = material.node_tree, fixtures.principled(material)
        xyz = tree.nodes.new('ShaderNodeCombineXYZ')
        for socket, value in zip(xyz.inputs, (0.2, 0.5, 0.5)):
            socket.default_value = value
        tree.links.new(xyz.outputs[0], principled.inputs['Roughness'])
        quad('ReVAmped_vector_rough_x', self.s['rig'], material)
        scan_scene(self.scene)
        row = next(r for r in self.settings.materials if r.mat == material)
        bake_material(self.scene, row)
        for channel in texel(row.roughness_image, 8, 8)[:3]:
            self.assertAlmostEqual(channel, 0.4, delta=2 / 255)

    def test_meshes_with_differently_named_uv_maps_bake_together(self):
        # Base colour = world Y / 3: a quad at y 0..1 baked into the left half of the texture, one
        # at y 2..3 (its UV map named 'Other') into the right half. The bake joins them into one
        # object; each must keep its own UVs.
        material = bpy.data.materials.new('striped')
        tree, principled = material.node_tree, fixtures.principled(material)
        position, xyz = tree.nodes.new('ShaderNodeNewGeometry'), tree.nodes.new('ShaderNodeSeparateXYZ')
        third = tree.nodes.new('ShaderNodeMath')
        third.operation, third.inputs[1].default_value = 'DIVIDE', 3.0
        tree.links.new(position.outputs['Position'], xyz.inputs[0])
        tree.links.new(xyz.outputs['Y'], third.inputs[0])
        tree.links.new(third.outputs[0], principled.inputs['Base Color'])
        for name, y, u0, uv_name in (('ReVAmped_low_x', 0.0, 0.0, 'UVMap'), ('ReVAmped_high_x', 2.0, 0.5, 'Other')):
            obj = quad(name, self.s['rig'], material)
            obj.location.y = y
            layer = obj.data.uv_layers[0]
            layer.name = uv_name
            for loop, (u, v) in zip(layer.data, ((0, 0), (0.5, 0), (0.5, 1), (0, 1))):
                loop.uv = (u0 + u, v)
        scan_scene(self.scene)
        row = next(r for r in self.settings.materials if r.mat == material)
        bake_material(self.scene, row)
        width = row.base_image.size[0]  # sampled at v 0.5: local y 0.5 on both quads
        low = texel(row.base_image, width // 8, width // 2)[0]
        high = texel(row.base_image, width * 7 // 8, width // 2)[0]
        self.assertAlmostEqual(low, linear_to_srgb(0.5 / 3), delta=0.03)  # y 0.5
        self.assertAlmostEqual(high, linear_to_srgb(2.5 / 3), delta=0.03)  # y 2.5


class FillOutsideTest(unittest.TestCase):
    def test_empty_space_takes_the_nearest_island_colour(self):
        # A white island with a red core: everything outside it ends up white, at 2048 (filled on
        # a coarser grid) as at 256, never an average that mixes the red in.
        for size in (256, 2048):
            rgba = np.zeros((size, size, 4), np.float32)
            third = size // 3
            rgba[third:2 * third, third:2 * third] = (1.0, 1.0, 1.0, 1.0)
            middle = size // 2
            rgba[middle - 8:middle + 8, middle - 8:middle + 8] = (1.0, 0.0, 0.0, 1.0)
            out = fill_outside(rgba.ravel(), size).reshape(size, size, 4)
            np.testing.assert_array_equal(out[..., 3], 1.0)
            np.testing.assert_array_equal(out[:third, :, :3], 1.0)  # the empty band above it
            np.testing.assert_array_equal(out[middle - 8:middle + 8, middle - 8:middle + 8, 1], 0.0)


if __name__ == '__main__':
    unittest.main()
