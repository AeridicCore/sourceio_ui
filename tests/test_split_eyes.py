"""Split Eye Mesh: Scan marks an Eye mesh holding both eyes, and the split gives each eye its own mesh."""

import unittest

import bmesh
import bpy
from mathutils import Vector

from sourceio_ui import eyes
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import fixtures
from sourceio_ui.tests.test_build import EYEBALL, SCALE, _EyeScene


class SplitEyeMeshTest(_EyeScene):
    def joined_eyes(self):
        """Both eyes in one mesh, a material each, the two shells joined by an edge at the midline, the left eye's
        vertices left selected (Blaze's eyes)."""
        left, right = (self.s[key].data.materials[0] for key in ('eye_l', 'eye_r'))
        both = fixtures.add_eye('L', self.s['rig'], left, 'Eyes')
        both.data.materials.append(right)
        bm = bmesh.new()
        bm.from_mesh(both.data)
        own = bm.verts[:]
        geom = bmesh.ops.duplicate(bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:])['geom']
        mirrored = [item for item in geom if isinstance(item, bmesh.types.BMVert)]
        for vert in mirrored:
            vert.co.x = -vert.co.x
        for face in (item for item in geom if isinstance(item, bmesh.types.BMFace)):
            face.material_index = 1
        bm.edges.new((own[0], mirrored[0]))  # joined: one loose part
        for vert in bm.verts:
            vert.select = vert in own
        bm.to_mesh(both.data)
        bm.free()
        scan_scene(self.scene)
        for obj in (self.s['eye_l'], self.s['eye_r']):
            self.row(obj).role = 'SKIP'
        return both

    def pick(self, obj):
        self.settings.mesh_index = [row.obj for row in self.settings.meshes].index(obj)

    def test_scan_marks_a_mesh_holding_both_eyes(self):
        both = self.joined_eyes()
        self.assertTrue(self.row(both).both_eyes)
        self.assertFalse(self.row(self.s['eye_l']).both_eyes)
        self.pick(self.s['eye_l'])
        self.assertFalse(bpy.ops.sio_character.split_eye_mesh.poll())  # only for a row holding both
        self.pick(both)
        self.assertTrue(bpy.ops.sio_character.split_eye_mesh.poll())

    def test_eyeball_spheres_wait_for_the_split(self):
        # One sphere on a mesh holding both eyes has no mirror: the eye position would default to one eye.
        both = self.joined_eyes()
        self.row(both).both_eyes = False  # scanned before both-eyes detection knew joined eyes
        with self.assertRaisesRegex(RuntimeError, 'Eyes holds both eyes: .*Split Eye Mesh first'):
            bpy.ops.sio_character.place_eyeballs()
        self.assertTrue(self.row(both).both_eyes)  # the ⚠ and Split Eye Mesh show up
        self.assertIsNone(self.row(both).eyeball_sphere)
        self.assertFalse([obj for obj in bpy.data.objects if eyes.SPHERE_TAG in obj])

    def test_split_removes_a_sphere_left_on_the_original(self):
        both = self.joined_eyes()
        row = self.row(both)
        row.eyeball_sphere = eyes._new_sphere(self.scene, 'eyeball sphere Eyes')  # placed before the check
        row.eyeball_placed = True
        self.pick(both)
        bpy.ops.sio_character.split_eye_mesh()
        self.assertIsNone(row.eyeball_sphere)
        self.assertFalse(row.eyeball_placed)
        self.assertFalse([obj for obj in bpy.data.objects if eyes.SPHERE_TAG in obj])
        for side in ('L', 'R'):
            self.assertFalse(self.row(bpy.data.objects[f'Eyes.{side}']).eyeball_placed)

    def test_split_gives_each_eye_its_own_mesh_and_both_build(self):
        both = self.joined_eyes()
        self.row(both).iris_angle = 3.0
        self.pick(both)
        self.assertEqual(bpy.ops.sio_character.split_eye_mesh(), {'FINISHED'})
        self.assertEqual(self.row(both).role, 'SKIP')
        self.assertTrue(both.hide_get())
        left, right = bpy.data.objects['Eyes.L'], bpy.data.objects['Eyes.R']
        for obj, key in ((left, 'eye_l'), (right, 'eye_r')):
            row = self.row(obj)
            self.assertEqual((row.role, row.both_eyes, row.iris_angle), ('EYE', False, 3.0))
            self.assertEqual(list(obj.data.materials), list(self.s[key].data.materials))
            self.assertEqual(len(obj.data.vertices), len(both.data.vertices) // 2)
            self.assertFalse(any(vertex.select for vertex in obj.data.vertices))  # all of it is the eye
            self.assertEqual(obj.parent, both.parent)
            self.assertEqual([m.type for m in obj.modifiers], [m.type for m in both.modifiers])
            self.assertEqual(obj.vertex_groups.keys(), both.vertex_groups.keys())
        eyes = {match[0]: match for match in EYEBALL.findall(self.qc())}
        self.assertEqual(set(eyes), {'lefteye', 'righteye'})
        centre = fixtures.EYE_CENTRES['L']
        self.assert_close(eyes['lefteye'][2:5], centre * SCALE)
        self.assert_close(eyes['righteye'][2:5], Vector((-centre.x, centre.y, centre.z)) * SCALE)
        self.assertIn('eyeball_l', eyes['lefteye'][5])
        self.assertIn('eyeball_r', eyes['righteye'][5])


if __name__ == '__main__':
    unittest.main()
