"""Jiggle Bones panel: chain walk, the recipes a chain row makes, presets."""

import unittest

import bpy

from sourceio_ui import jiggle, jiggle_presets
from sourceio_ui.tests import fixtures

SCALE = 39.37

#: name → (head, tail, parent): a 3-bone strand, a chain splitting after 2 bones, a lone bone.
CHAIN_BONES = {
    'hair.1': ((0, 0.2, 1.0), (0, 0.2, 0.9), 'root'),
    'hair.2': ((0, 0.2, 0.9), (0, 0.2, 0.8), 'hair.1'),
    'hair.3': ((0, 0.2, 0.8), (0, 0.2, 0.7), 'hair.2'),
    'tail.1': ((0, -0.2, 0.5), (0, -0.3, 0.5), 'root'),
    'tail.2': ((0, -0.3, 0.5), (0, -0.4, 0.5), 'tail.1'),
    'tail.3a': ((0, -0.4, 0.5), (0.05, -0.5, 0.5), 'tail.2'),
    'tail.3b': ((0, -0.4, 0.5), (-0.05, -0.5, 0.5), 'tail.2'),
    'breast.L': ((0.1, 0.1, 0.6), (0.1, 0.15, 0.6), 'root'),
}


def add_chain_bones(rig):
    """Add :data:`CHAIN_BONES` to ``rig``."""
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    for name, (head, tail, parent) in CHAIN_BONES.items():
        bone = rig.data.edit_bones.new(name)
        bone.head, bone.tail, bone.parent = head, tail, rig.data.edit_bones[parent]
    bpy.ops.object.mode_set(mode='OBJECT')


class JiggleTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_scene()
        self.scene = bpy.context.scene
        self.settings = self.scene.sio_character
        self.rig = self.s['rig']
        add_chain_bones(self.rig)

    def add(self, start):
        row = self.settings.jiggle_chains.add()
        row.uid, row.start_bone = jiggle.new_uid(), start
        return row

    def recipes(self, row):
        return jiggle.chain_recipes(row, self.rig, SCALE)

    def test_chain_walk(self):
        self.assertEqual(jiggle.chain_bones(self.rig, 'hair.1'), (['hair.1', 'hair.2', 'hair.3'], None))

    def test_chain_stops_at_split(self):
        bones, note = jiggle.chain_bones(self.rig, 'tail.1')
        self.assertEqual(bones, ['tail.1', 'tail.2'])
        self.assertEqual(note, 'stops at tail.2: 2 children')

    def test_missing_start_bone(self):
        row = self.add('nope')
        self.assertIn('nope', jiggle.chain_problem(row, self.rig))
        with self.assertRaises(ValueError):
            self.recipes(row)

    def test_length_is_source_units(self):
        self.assertAlmostEqual(self.recipes(self.add('hair.1'))[0].length, 0.1 * SCALE, places=4)

    def test_looser_tip(self):
        row = self.add('hair.1')
        row.side_stiffness = row.updown_stiffness = 100
        row.looser_tip = 0.5
        self.assertEqual([round(r.yaw_stiffness, 4) for r in self.recipes(row)], [100, 75, 50])

    def test_motion_sections(self):
        row = self.add('hair.1')
        row.motion = 'SWING'
        row.side_stiffness = 10
        first = self.recipes(row)[0]
        self.assertTrue(first.rigid)
        self.assertFalse(first.flexible)
        self.assertEqual(first.yaw_stiffness, 100)  # a Spring setting: not written while swinging

    def test_bounce_on_start_bone_only(self):
        row = self.add('hair.1')
        row.bounce = True
        self.assertEqual([r.base_spring for r in self.recipes(row)], [True, False, False])

    def test_off_without_bounce_invalid(self):
        row = self.add('breast.L')
        row.motion = 'OFF'
        self.assertIsNotNone(jiggle.chain_problem(row, self.rig))
        row.bounce = True
        self.assertEqual(len(self.recipes(row)), 1)

    def test_every_preset_makes_valid_recipes(self):
        for key in jiggle_presets.PRESETS:
            row = self.add('hair.1')
            jiggle_presets.apply_preset(row, key)
            self.assertTrue(self.recipes(row), key)
            self.assertEqual(row.preset, key)

    def test_preset_resets_unlisted_fields(self):
        row = self.add('hair.1')
        row.allow_stretch = True
        jiggle_presets.apply_preset(row, 'hair')
        self.assertFalse(row.allow_stretch)


if __name__ == '__main__':
    unittest.main()
