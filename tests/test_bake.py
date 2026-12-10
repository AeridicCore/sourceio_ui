"""Iris bake: the eye material's color as a front view, nothing left behind."""

import unittest

import bpy

from sourceio_ui.build import linear_to_srgb
from sourceio_ui.eyes import bake_iris
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures

RED = (0.8, 0.1, 0.1, 1.0)


class BakeIrisTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_eye_scene()
        eye = self.s['eye_l']
        # Off-centre eyes are covered by the iris size; keep this one centred so
        # the color can be checked at the image centre.
        eye.modifiers['Shift'].strength = 0.0
        eye.data.materials[0] = fixtures.color_material('eyeball_plain', RED)
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        settings = self.scene.sio_character
        self.row = next(r for r in settings.meshes if r.obj == eye)
        self.material_row = next(r for r in settings.materials if r.mat.name == 'eyeball_plain')

    def test_bakes_material_color_front_view(self):
        image = bake_iris(self.scene, self.row, resolution=64)
        self.assertEqual((image.name, tuple(image.size)), ('eyeball_plain_iris', (64, 64)))
        self.assertTrue(image.packed_file)
        self.assertEqual(self.material_row.iris_image, image)
        centre = (32 * 64 + 32) * 4
        for got, want in zip(image.pixels[centre:centre + 3], RED[:3]):
            self.assertAlmostEqual(got, linear_to_srgb(want), delta=2 / 255)

    def test_iris_is_the_view_straight_at_the_eye(self):
        # Parallax eyes (Loona) depend on the view direction: color = |view|.
        material = self.material_row.mat
        tree = material.node_tree
        geometry = tree.nodes.new('ShaderNodeNewGeometry')
        absolute = tree.nodes.new('ShaderNodeVectorMath')
        absolute.operation = 'ABSOLUTE'
        tree.links.new(geometry.outputs['Incoming'], absolute.inputs[0])
        tree.links.new(absolute.outputs['Vector'], fixtures.principled(material).inputs['Base Color'])
        image = bake_iris(self.scene, self.row, resolution=64)
        for x in (32, 20):  # centre, and off-centre where the sphere is turned away
            pixel = image.pixels[(32 * 64 + x) * 4:(32 * 64 + x) * 4 + 3]
            for got, want in zip(pixel, (0.0, 1.0, 0.0)):
                self.assertAlmostEqual(got, want, delta=3 / 255)

    def test_leaves_scene_untouched(self):
        eye, rig = self.s['eye_l'], self.s['rig']
        rig.data.pose_position = 'POSE'
        engine = self.scene.render.engine
        before = (len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.materials),
                  len(bpy.data.scenes), len(bpy.data.cameras), len(bpy.data.worlds),
                  [uv.name for uv in eye.data.uv_layers],
                  len(eye.data.materials[0].node_tree.nodes))
        bpy.context.view_layer.objects.active = self.s['body']
        bake_iris(self.scene, self.row, resolution=16)
        after = (len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.materials),
                 len(bpy.data.scenes), len(bpy.data.cameras), len(bpy.data.worlds),
                 [uv.name for uv in eye.data.uv_layers],
                 len(eye.data.materials[0].node_tree.nodes))
        self.assertEqual(before, after)
        self.assertEqual(rig.data.pose_position, 'POSE')
        self.assertEqual(self.scene.render.engine, engine)
        self.assertEqual(bpy.context.view_layer.objects.active, self.s['body'])

    def test_rebake_reuses_image(self):
        first = bake_iris(self.scene, self.row, resolution=16)
        second = bake_iris(self.scene, self.row, resolution=32)
        self.assertIs(first, second)
        self.assertEqual(tuple(second.size), (32, 32))

    def test_failed_render_leaves_nothing_behind(self):
        before = (len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.materials),
                  len(bpy.data.scenes), len(bpy.data.cameras))
        with self.assertRaises(TypeError):
            bake_iris(self.scene, self.row, resolution='bad')  # fails setting up the render
        after = (len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.materials),
                 len(bpy.data.scenes), len(bpy.data.cameras))
        self.assertEqual(before, after)

    def test_never_overwrites_a_users_image(self):
        own = bpy.data.images.new('eyeball_plain_iris', 8, 8)  # same name, not ours
        image = bake_iris(self.scene, self.row, resolution=16)
        self.assertIsNot(image, own)
        self.assertEqual(tuple(own.size), (8, 8))
        self.assertIs(bake_iris(self.scene, self.row, resolution=16), image)  # ours is reused

    def test_large_eye_is_rendered_from_outside(self):
        # A centimetre-scale rig: the eye is bigger than the camera distance used to be.
        material = self.material_row.mat
        geometry = material.node_tree.nodes.new('ShaderNodeNewGeometry')
        material.node_tree.links.new(geometry.outputs['Backfacing'],
                                     fixtures.principled(material).inputs['Base Color'])
        self.s['rig'].scale = (200, 200, 200)
        bpy.context.view_layer.update()
        self.row.iris_size = self.row.eye_diameter * 200 * 1.05
        image = bake_iris(self.scene, self.row, resolution=32)
        centre = (16 * 32 + 16) * 4
        self.assertEqual(tuple(round(c, 2) for c in image.pixels[centre:centre + 4]),
                         (0.0, 0.0, 0.0, 1.0))  # front faces, not the inside

    def test_renders_the_rest_pose(self):
        rig = self.s['rig']
        rig.data.pose_position = 'POSE'
        rig.pose.bones['DEF-eye.L'].location = (0.5, 0.0, 0.0)  # eye posed well away
        bpy.context.view_layer.update()
        image = bake_iris(self.scene, self.row, resolution=32)
        centre = (16 * 32 + 16) * 4
        self.assertAlmostEqual(image.pixels[centre + 3], 1.0, places=2)
        self.assertAlmostEqual(image.pixels[centre], linear_to_srgb(RED[0]), delta=2 / 255)

    def test_fills_outside_the_eye_with_its_edge_color(self):
        # Nothing transparent: the area round the eye takes the color at the eye's edge.
        image = bake_iris(self.scene, self.row, resolution=32)
        pixels = image.pixels[:]
        self.assertEqual(min(pixels[3::4]), 1.0)
        for corner in (0, 31 * 4, 32 * 31 * 4, (32 * 32 - 1) * 4):
            for got, want in zip(pixels[corner:corner + 3], RED[:3]):
                self.assertAlmostEqual(got, linear_to_srgb(want), delta=2 / 255)


if __name__ == '__main__':
    unittest.main()
