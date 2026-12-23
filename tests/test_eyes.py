"""Eye geometry: centre, diameter, bone, side, iris projection."""

import unittest

import bmesh
import bpy
import numpy as np
from mathutils import Color, Matrix, Vector

from sourceio_ui.eyes import (
    eye_bone, eye_centre, eye_diameter, eye_side, front_uv, iris_coverage, mirrored_name, separate_eyeball)
from sourceio_ui.build import PlanError, build_tree
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures

CENTRE_L = fixtures.EYE_CENTRES['L']


def assert_vector(test, got, want, places=5):
    for a, b in zip(got, want):
        test.assertAlmostEqual(a, b, places=places)


class EyeGeometryTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_eye_scene()
        self.eye = self.s['eye_l']

    def test_centre_ignores_modifiers(self):
        # The Displace modifier shifts the evaluated eye by 0.1 in X.
        assert_vector(self, eye_centre(self.eye), CENTRE_L)

    def test_centre_uses_selection(self):
        mesh = self.eye.data
        picked = [v for v in mesh.vertices if v.co.x > CENTRE_L.x]
        for vertex in mesh.vertices:
            vertex.select = vertex in picked
        want = sum((v.co for v in picked), Vector()) / len(picked)
        assert_vector(self, eye_centre(self.eye), want)

    def test_centre_all_when_none_selected(self):
        for vertex in self.eye.data.vertices:
            vertex.select = False
        assert_vector(self, eye_centre(self.eye), CENTRE_L)

    def test_centre_follows_edit_mode_selection(self):
        bpy.context.view_layer.objects.active = self.eye
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            bm = bmesh.from_edit_mesh(self.eye.data)
            for vertex in bm.verts:
                vertex.select = vertex.co.z > CENTRE_L.z
            picked = [v.co.copy() for v in bm.verts if v.select]
            want = sum(picked, Vector()) / len(picked)
            assert_vector(self, eye_centre(self.eye), want)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')

    def test_centre_follows_object_transform(self):
        self.eye.location = (0.0, 0.0, 0.5)
        bpy.context.view_layer.update()
        assert_vector(self, eye_centre(self.eye), CENTRE_L + Vector((0, 0, 0.5)))

    def test_centre_is_at_rest_when_bone_parent_is_posed(self):
        # SourceIO exports bone-parented meshes at rest, so the eye centre must ignore the pose.
        self.eye.parent_type, self.eye.parent_bone = 'BONE', 'DEF-head'
        bpy.context.view_layer.update()
        self.eye.matrix_world = Matrix()
        self.s['rig'].pose.bones['DEF-head'].location = (0.0, 0.3, 0.0)
        bpy.context.view_layer.update()
        assert_vector(self, eye_centre(self.eye), CENTRE_L)

    def test_diameter(self):
        self.assertAlmostEqual(eye_diameter(self.eye, eye_centre(self.eye)),
                               2 * fixtures.EYE_RADIUS, places=5)

    def test_iris_coverage_holds_the_exported_eye(self):
        # The exported eye (Displace: +0.1 X) must land inside the iris picture.
        centre = eye_centre(self.eye)
        size = iris_coverage(self.eye, centre, self.s['rig'])
        depsgraph = bpy.context.evaluated_depsgraph_get()
        mesh = self.eye.evaluated_get(depsgraph).to_mesh()
        uvs = [front_uv(self.eye.matrix_world @ v.co, centre, size) for v in mesh.vertices]
        self.eye.evaluated_get(depsgraph).to_mesh_clear()
        self.assertTrue(all(0.0 <= c <= 1.0 for uv in uvs for c in uv))
        self.assertAlmostEqual(size, 2 * 1.05 * (0.1 + fixtures.EYE_RADIUS), delta=0.002)

    def test_bone_is_eye_bone_parent(self):
        self.assertEqual(eye_bone(self.eye, self.s['rig']), 'DEF-head')

    def test_bone_without_eye_bone(self):
        self.eye.vertex_groups[0].name = 'root'
        self.assertEqual(eye_bone(self.eye, self.s['rig']), 'root')

    def test_bone_from_bone_parent_without_groups(self):
        self.eye.vertex_groups.clear()
        self.eye.modifiers.remove(self.eye.modifiers['Armature'])
        self.eye.parent_type, self.eye.parent_bone = 'BONE', 'DEF-eye.L'
        self.assertEqual(eye_bone(self.eye, self.s['rig']), 'DEF-head')

    def test_bone_falls_back_to_rig_root(self):
        self.eye.vertex_groups.clear()
        self.assertEqual(eye_bone(self.eye, self.s['rig']), 'root')

    def test_side(self):
        self.assertEqual(eye_side(self.eye, CENTRE_L), 'lefteye')
        self.assertEqual(eye_side(self.s['eye_r'], fixtures.EYE_CENTRES['R']), 'righteye')
        self.eye.name = 'Eyeball'  # no side in the name: +X is the character's left
        self.assertEqual(eye_side(self.eye, CENTRE_L), 'lefteye')
        self.assertEqual(eye_side(self.eye, Vector((-0.03, 0, 0))), 'righteye')

    def test_front_uv(self):
        size = 0.05
        self.assertEqual(front_uv(CENTRE_L, CENTRE_L, size), (0.5, 0.5))
        # mathutils vectors are 32-bit.
        assert_vector(self, front_uv(CENTRE_L + Vector((size / 2, -1.0, 0)), CENTRE_L, size),
                      (1.0, 0.5))
        assert_vector(self, front_uv(CENTRE_L + Vector((0, 0, -size / 2)), CENTRE_L, size),
                      (0.5, 0.0))


def _combined_eye(size=64, sclera=(0.9, 0.85, 0.8), iris=(0.7, 0.15, 0.15)):
    """An iris and eyeball in one opaque image: an anti-aliased iris disc (radius size / 4, 4×4
    supersampled) on a plain eyeball, with an eyeball-colored catchlight inside the iris.
    Returns (H×W×4 pixels, coverage of the disc per pixel)."""
    sub = (np.arange(size * 4) + 0.5) / 4
    y, x = np.meshgrid(sub, sub, indexing='ij')
    inside = (x - size / 2) ** 2 + (y - size / 2) ** 2 < (size / 4) ** 2
    coverage = inside.reshape(size, 4, size, 4).mean(axis=(1, 3))
    rgb = coverage[..., None] * np.array(iris) + (1 - coverage[..., None]) * np.array(sclera)
    c = size // 2 + size // 8
    rgb[c:c + 3, c:c + 3] = sclera  # catchlight: eyeball color, but part of the iris
    pixels = np.concatenate((rgb, np.ones((size, size, 1))), axis=2).astype(np.float32)
    return pixels, coverage


class IrisPairingTest(unittest.TestCase):
    """Picking one eye's iris texture gives the other eye one too (unless it has its own)."""

    def setUp(self):
        self.s = fixtures.make_eye_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        self.settings = self.scene.sio_character

    def row(self, name):
        return next(r for r in self.settings.materials if r.mat is not None and r.mat.name == name)

    def test_scan_pairs_nothing(self):
        self.assertEqual((self.row('eyeball_l').iris_image.name, self.row('eyeball_r').iris_image.name),
                         ('pupil_l.png', 'pupil_r.png'))

    def test_other_eye_with_its_own_texture_keeps_it(self):
        self.row('eyeball_l').iris_image = bpy.data.images['pupil_r.png']
        self.assertEqual(self.row('eyeball_r').iris_image.name, 'pupil_r.png')

    def test_other_eye_without_texture_gets_a_mirrored_copy(self):
        self.row('eyeball_r').iris_image = None
        picked = bpy.data.images.new('iris.L', 4, 4)
        self.row('eyeball_l').iris_image = picked
        mirror = self.row('eyeball_r').iris_image
        self.assertEqual(mirror.name, 'iris.R')
        self.assertIsNot(mirror, picked)
        self.assertEqual(self.row('eyeball_l').iris_image, picked)

    def test_existing_mirror_image_is_used(self):
        self.row('eyeball_r').iris_image = None
        count = len(bpy.data.images)
        self.row('eyeball_l').iris_image = bpy.data.images['pupil_l.png']
        self.assertEqual(self.row('eyeball_r').iris_image, bpy.data.images['pupil_r.png'])
        self.assertEqual(len(bpy.data.images), count)

    def test_existing_mirror_with_the_side_mid_name_is_used(self):
        for picked, existing in (('eyeball_L_color', 'eyeball_R_color'), ('iris_Left_blue', 'iris_Right_blue'),
                                 ('Eye_L_Iris.png', 'eye_r_iris.png')):  # any letter case
            with self.subTest(picked=picked):
                self.row('eyeball_r').iris_image = None
                mirror = bpy.data.images.new(existing, 4, 4)
                count = len(bpy.data.images)
                self.row('eyeball_l').iris_image = bpy.data.images.new(picked, 4, 4)
                self.assertEqual(self.row('eyeball_r').iris_image, mirror)
                self.assertEqual(len(bpy.data.images), count + 1)  # only the picked one is new

    def test_mirrored_copy_flips_the_side_mid_name(self):
        self.row('eyeball_r').iris_image = None
        self.row('eyeball_l').iris_image = bpy.data.images.new('eyeball_L_color', 4, 4)
        self.assertEqual(self.row('eyeball_r').iris_image.name, 'eyeball_R_color')

    def test_one_material_on_both_eyes_is_split_and_builds(self):
        shared = bpy.data.materials['eyeball_l']
        shared.name = 'eye'  # names no side: stays on the left eye, the copy is 'eye.R'
        self.s['eye_r'].material_slots[0].material = shared
        scan_scene(self.scene)
        with self.assertRaisesRegex(PlanError, 'both eyes use it'):
            build_tree(self.scene)
        self.row('eye').iris_image = bpy.data.images.new('iris', 4, 4)
        own = self.s['eye_r'].material_slots[0].material
        self.assertEqual((self.s['eye_l'].material_slots[0].material, own.name), (shared, 'eye.R'))
        right = self.row('eye.R')
        self.assertEqual((right.shader, right.iris_image.name), (self.row('eye').shader, 'iris.R'))
        tree = build_tree(self.scene)
        paths = {n.mat.name: n.vmt_path for n in tree.nodes if n.bl_idname == 'SourceIOEyesVMTNode'}
        self.assertEqual(paths, {'eye': 'models/character/eyeball_l.vmt', 'eye.R': 'models/character/eyeball_r.vmt'})

    def test_repicking_the_same_texture_splits_a_shared_material(self):
        """What Build's refusal asks for: pick the iris texture it already has again."""
        shared = bpy.data.materials['eyeball_l']
        shared.name = 'eye'
        self.s['eye_r'].material_slots[0].material = shared
        scan_scene(self.scene)
        row = self.row('eye')
        row.iris_image = row.iris_image
        self.assertEqual(self.s['eye_r'].material_slots[0].material.name, 'eye.R')

    def test_shared_material_takes_the_existing_mirror_material(self):
        self.s['eye_r'].material_slots[0].material = bpy.data.materials['eyeball_l']
        scan_scene(self.scene)
        self.row('eyeball_l').iris_image = bpy.data.images['pupil_l.png']
        self.assertEqual(self.s['eye_r'].material_slots[0].material, bpy.data.materials['eyeball_r'])
        self.assertEqual(self.row('eyeball_r').iris_image, bpy.data.images['pupil_r.png'])


class MirroredNameTest(unittest.TestCase):
    def test_flips_a_side_marker_anywhere(self):
        cases = {('iris.L', 'R'): 'iris.R', ('pupil_l.png', 'R'): 'pupil_r.png',
                 ('eyeball_L_color', 'R'): 'eyeball_R_color', ('eyeball_R_color', 'L'): 'eyeball_L_color',
                 ('iris_Left_blue', 'R'): 'iris_Right_blue', ('Eye_L_Iris.png', 'R'): 'Eye_R_Iris.png',
                 ('Lucy_iris', 'R'): 'Lucy_iris.R', ('eye', 'L'): 'eye.L'}
        for (name, side), expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(mirrored_name(name, side, image=name.endswith('.png')), expected)


class SeparateEyeballTest(unittest.TestCase):
    def test_finds_the_eyeball_color(self):
        pixels, _ = _combined_eye()
        _, sclera = separate_eyeball(pixels)
        np.testing.assert_allclose(sclera, (0.9, 0.85, 0.8), atol=1e-4)

    def test_iris_over_the_eyeball_looks_like_the_original(self):
        pixels, _ = _combined_eye()
        iris, sclera = separate_eyeball(pixels)
        alpha = iris[..., 3:]
        over = iris[..., :3] * alpha + sclera * (1 - alpha)
        np.testing.assert_allclose(over, pixels[..., :3], atol=0.01)

    def test_rim_keeps_no_eyeball_color(self):
        # Over another eyeball color the rim must not show the old one: over black, coverage × iris.
        # One rim pixel touches the catchlight, whose color isn't the iris's.
        pixels, coverage = _combined_eye()
        iris, _ = separate_eyeball(pixels)
        rim = (coverage > 0) & (coverage < 1)
        over_black = (iris[..., :3] * iris[..., 3:])[rim]
        np.testing.assert_allclose(over_black, coverage[rim, None] * np.array((0.7, 0.15, 0.15)), atol=0.02)

    def test_catchlight_inside_the_iris_stays(self):
        pixels, _ = _combined_eye()
        iris, _ = separate_eyeball(pixels)
        c = 64 // 2 + 64 // 8
        np.testing.assert_array_equal(iris[c:c + 3, c:c + 3, 3], 1.0)
        self.assertEqual(iris[0, 0, 3], 0.0)

    def test_refuses_an_image_already_separated(self):
        pixels, _ = _combined_eye()
        pixels[:4, :4, 3] = 0.0
        with self.assertRaisesRegex(ValueError, 'already'):
            separate_eyeball(pixels)

    def test_refuses_an_image_without_an_iris(self):
        with self.assertRaisesRegex(ValueError, 'no iris'):
            separate_eyeball(np.ones((32, 32, 4), np.float32))


class SeparateEyeballOperatorTest(unittest.TestCase):
    def setUp(self):
        fixtures.make_eye_scene()
        scan_scene(bpy.context.scene)
        self.row = next(r for r in bpy.context.scene.sio_character.materials if r.mat.name == 'eyeball_l')
        pixels, _ = _combined_eye()
        self.source = bpy.data.images.new('combined_eye', 64, 64, alpha=True)
        self.source.pixels.foreach_set(pixels.ravel())
        self.row.iris_image = self.source

    def test_row_gets_the_iris_and_the_eyeball_color(self):
        before = np.array(self.source.pixels[:])
        self.assertEqual(bpy.ops.sio_character.separate_eyeball(material_name='eyeball_l'), {'FINISHED'})
        iris = self.row.iris_image
        self.assertEqual((iris.name, tuple(iris.size)), ('eyeball_l_iris', (64, 64)))
        self.assertTrue(iris.packed_file)
        self.assertEqual(iris.pixels[3], 0.0)  # eyeball cut out
        np.testing.assert_array_equal(np.array(self.source.pixels[:]), before)  # the user's image untouched
        want = Color((0.9, 0.85, 0.8)).from_srgb_to_scene_linear()  # an 8-bit sRGB image's values
        np.testing.assert_allclose(self.row.base_color[:3], want, atol=0.01)  # within 8-bit rounding


if __name__ == '__main__':
    unittest.main()
