"""Eyeball spheres: placed, mirrored spheres set the eyes' centre and diameter; the panel's QC readout."""

import unittest

import bpy
from mathutils import Vector

from sourceio_ui import build, eyes
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures
from sourceio_ui.tests.test_build import EYEBALL, SCALE, _EyeScene


def mirrored(point):
    return Vector((-point.x, point.y, point.z))


class EyeballSphereTest(_EyeScene):
    def setUp(self):
        super().setUp()
        self.settings.use_eye_position = True  # Build leaves the convergence offset (0) alone
        self.left, self.right = self.row(self.s['eye_l']), self.row(self.s['eye_r'])

    def place(self, centre, radius):
        """Place Eyeballs, then move and size the left sphere as a user would."""
        self.assertEqual(bpy.ops.sio_character.place_eyeballs(), {'FINISHED'})
        sphere = self.left.eyeball_sphere
        eyes._put_empty(sphere, self.s['rig'], self.left.eye_bone, centre)
        sphere.scale = (radius,) * 3  # a unit sphere: its scale is its radius
        bpy.context.view_layer.update()
        return sphere

    def test_place_mirrors_and_store_sets_both_eyes(self):
        centre = fixtures.EYE_CENTRES['L'] + Vector((0, 0.01, 0))  # behind the flat front
        sphere = self.place(centre, 0.02)
        self.assertEqual(bpy.context.view_layer.objects.active, sphere)
        other = self.right.eyeball_sphere
        for obj in (sphere, other):  # a wireframe sphere, not an empty's three circles
            self.assertEqual((obj.type, obj.display_type), ('MESH', 'WIRE'))
        self.assertTrue(other.hide_select)
        self.assertLess((other.matrix_world.translation - mirrored(centre)).length, 1e-5)
        self.assertLess((other.matrix_world.to_scale() - Vector((0.02,) * 3)).length, 1e-6)
        scan_scene(self.scene)  # the spheres sit on the rig, but aren't the model's meshes
        self.assertFalse([row for row in self.settings.meshes if row.obj in (sphere, other)])
        names = (sphere.name, other.name)
        self.assertEqual(bpy.ops.sio_character.place_eyeballs(), {'FINISHED'})  # Store
        self.assertIsNone(self.left.eyeball_sphere)
        self.assertFalse([name for name in names if name in bpy.data.objects])
        for row, want in ((self.left, centre), (self.right, mirrored(centre))):
            self.assertTrue(row.eyeball_placed)
            self.assertLess((Vector(row.eyeball_centre) - want).length, 1e-5)
            self.assertAlmostEqual(row.eye_diameter, 0.04, places=5)

    def test_stored_spheres_reach_the_qc(self):
        centre = fixtures.EYE_CENTRES['L'] + Vector((0, 0.01, 0))
        self.place(centre, 0.02)
        bpy.ops.sio_character.place_eyeballs()
        balls = {match[0]: match for match in EYEBALL.findall(self.qc())}
        self.assert_close(balls['lefteye'][2:5], centre * SCALE)
        self.assert_close(balls['righteye'][2:5], mirrored(centre) * SCALE)
        self.assertAlmostEqual(float(balls['lefteye'][6]), 0.04 * SCALE, places=3)

    def test_default_eye_position_uses_the_spheres(self):
        centre = fixtures.EYE_CENTRES['L'] + Vector((0, 0.01, 0))
        self.place(centre, 0.02)
        bpy.ops.sio_character.place_eyeballs()
        point = eyes.default_eye_position([self.left, self.right])
        self.assertLess((point - Vector((0, centre.y, centre.z))).length, 1e-5)

    def test_clear_goes_back_to_the_measured_eye(self):
        measured = self.left.eye_diameter
        self.place(fixtures.EYE_CENTRES['L'] + Vector((0, 0.01, 0)), 0.02)
        bpy.ops.sio_character.place_eyeballs()
        self.assertEqual(bpy.ops.sio_character.clear_eyeballs(), {'FINISHED'})
        self.assertFalse(self.left.eyeball_placed)
        self.assertAlmostEqual(self.left.eye_diameter, measured, places=5)
        self.assertLess((eyes.eyeball_centre(self.left) - fixtures.EYE_CENTRES['L']).length, 1e-3)

    def test_remeasure_keeps_a_placed_diameter(self):
        self.place(fixtures.EYE_CENTRES['L'] + Vector((0, 0.01, 0)), 0.02)
        bpy.ops.sio_character.place_eyeballs()
        self.settings.use_eye_position = False
        bpy.ops.sio_character.place_eye_position()  # measures the eyes again
        self.assertAlmostEqual(self.left.eye_diameter, 0.04, places=5)

    def test_single_eye_places_one_sphere(self):
        self.right.role = 'SKIP'
        self.place(fixtures.EYE_CENTRES['L'], 0.015)
        self.assertIsNone(self.right.eyeball_sphere)
        bpy.ops.sio_character.place_eyeballs()
        self.assertAlmostEqual(self.left.eye_diameter, 0.03, places=5)
        self.assertFalse(self.right.eyeball_placed)

    def test_readout_matches_the_qc(self):
        balls = {match[0]: match for match in EYEBALL.findall(self.qc())}
        _, _, x, y, z, _, diameter, angle, iris = balls['lefteye']
        self.assertEqual(build.eyeball_qc_lines(self.settings),
                         [f'X: ±{x} Y: {y} Z: {z} | {diameter} {angle}  {iris}'])
        self.right.iris_angle = 4.0  # no longer mirror images
        balls = {match[0]: match for match in EYEBALL.findall(self.qc())}
        self.assertEqual(build.eyeball_qc_lines(self.settings),
                         [f'{name} X: {b[2]} Y: {b[3]} Z: {b[4]} | {b[6]} {b[7]}  {b[8]}'
                          for name, b in sorted(balls.items())])


if __name__ == '__main__':
    unittest.main()
