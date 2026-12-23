"""Selection sync: the viewport's active mesh moves the Meshes and Bodygroups highlights, and a list click selects
the mesh in the viewport."""

import unittest

import bpy

from sourceio_ui import selection
from sourceio_ui.scan import scan_scene
from sourceio_ui.tests import test_build


class SelectionSyncTest(unittest.TestCase):
    """BuildTest's scene: the shirt is the only choice of bodygroup "shirt"."""
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown

    def row_index(self, obj):
        return [row.obj for row in self.settings.meshes].index(obj)

    def selected(self):
        return {obj.name for obj in bpy.context.view_layer.objects.selected}

    def pick_in_viewport(self, *objects):
        """Select ``objects`` in the viewport, the last one active, without the panel following (as a click does
        before the message bus notifies)."""
        with selection.quietly():
            for obj in bpy.context.view_layer.objects:
                obj.select_set(obj in objects)
            bpy.context.view_layer.objects.active = objects[-1] if objects else None

    def test_viewport_active_moves_the_list_highlights(self):
        body, shirt = self.s['body'], self.s['shirt']
        self.pick_in_viewport(body, shirt)
        selection.follow_active(self.scene)
        self.assertEqual(self.settings.mesh_index, self.row_index(shirt))
        group = self.settings.bodygroups[self.settings.bodygroup_index]
        self.assertEqual(group.name, 'shirt')
        self.assertEqual(group.choices[group.choice_index].obj, shirt)
        self.assertEqual(self.selected(), {body.name, shirt.name})  # a multi-selection stays

    def test_unscanned_active_changes_nothing(self):
        self.settings.mesh_index = before = self.row_index(self.s['body'])
        self.pick_in_viewport(self.s['rig'])
        selection.follow_active(self.scene)
        self.pick_in_viewport()
        selection.follow_active(self.scene)
        self.assertEqual(self.settings.mesh_index, before)

    def test_list_click_selects_only_that_mesh(self):
        self.pick_in_viewport(self.s['body'], self.s['head'])
        self.settings.mesh_index = self.row_index(self.s['shirt'])
        self.assertEqual(self.selected(), {self.s['shirt'].name})
        self.assertEqual(bpy.context.view_layer.objects.active, self.s['shirt'])

    def test_contents_click_selects_that_mesh(self):
        self.pick_in_viewport(self.s['body'])
        group = next(group for group in self.settings.bodygroups if group.name == 'shirt')
        group.choice_index = 0
        self.assertEqual(self.selected(), {self.s['shirt'].name})

    def test_bodygroup_click_leaves_the_viewport(self):
        self.pick_in_viewport(self.s['body'], self.s['head'])
        self.settings.bodygroup_index = 0  # picking the target of an Assign
        self.assertEqual(self.selected(), {self.s['body'].name, self.s['head'].name})

    def test_no_viewport_change_outside_object_mode(self):
        body = self.s['body']
        self.pick_in_viewport(body)
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            self.settings.mesh_index = self.row_index(self.s['shirt'])
            self.assertEqual(bpy.context.view_layer.objects.active, body)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')

    def test_hidden_mesh_is_skipped(self):
        self.pick_in_viewport(self.s['body'])
        self.s['shirt'].hide_set(True)
        self.settings.mesh_index = self.row_index(self.s['shirt'])
        self.assertEqual(self.selected(), {self.s['body'].name})

    def test_scan_keeps_the_viewport_selection(self):
        self.pick_in_viewport(self.s['body'], self.s['head'])
        self.settings.mesh_index = 99  # Scan clamps it back into the list
        self.pick_in_viewport(self.s['body'], self.s['head'])
        scan_scene(self.scene)
        self.assertLess(self.settings.mesh_index, len(self.settings.meshes))
        self.assertEqual(self.selected(), {self.s['body'].name, self.s['head'].name})
        self.assertEqual(bpy.context.view_layer.objects.active, self.s['head'])


if __name__ == '__main__':
    unittest.main()
