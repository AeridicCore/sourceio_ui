"""The sync engine: panel and node edits settle for a tick, then flow the other way once; undo,
redo and loads sync nothing. Background Blender runs no timers or depsgraph handlers by itself:
the tests mark (what the depsgraph handler does) and tick (the timer) themselves."""

import contextlib
import dataclasses
import io
import threading
import time
import unittest
from concurrent.futures import wait
from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest import mock

import bpy
import numpy as np
from mathutils import Vector

from sourceio_ui import build, chains, derive, links, phong_preview, sync, ui
from sourceio_ui.build import build_tree, material_vmt
from sourceio_ui.chains import MATERIAL_TAG, TREE_TAG, material_nodes
from sourceio_ui.tests import fixtures, test_build


class SyncTest(unittest.TestCase):
    material_row, roughness_texture = test_build.BuildTest.material_row, test_build.BuildTest.roughness_texture

    def setUp(self):
        test_build.BuildTest.setUp(self)
        build_tree(self.scene)
        sync.snapshot(self.settings)

    def tearDown(self):
        wait([future for _, _, future in derive._jobs])
        derive.ready()
        if bpy.app.timers.is_registered(sync.tick):
            bpy.app.timers.unregister(sync.tick)
        test_build.BuildTest.tearDown(self)

    def nodes(self, name='body_female'):
        return material_nodes(self.settings.tree, self.material_row(name).mat)

    def vmt(self, name='body_female'):
        return self.nodes(name)['vmt'][0]

    def settle(self, ticks=2):
        """An edit: the depsgraph handler marks, then the timer ticks ``ticks`` times; what it
        printed."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sync.mark(self.scene)
            for _ in range(ticks):
                sync.tick()
        return out.getvalue()

    def finish_worker(self):
        wait([future for _, _, future in derive._jobs])

    def settle_with_worker(self):
        """:meth:`settle`, then the worker's results applied; what it printed."""
        printed = self.settle()
        self.finish_worker()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sync.tick()
        return printed + out.getvalue()

    def drain(self):
        """What is tagged so far reaches the depsgraph handler, and the timer runs out."""
        bpy.context.view_layer.update()
        for _ in range(5):
            if sync.tick() is None:
                break
        self.finish_worker()
        sync.tick()

    @contextlib.contextmanager
    def counting(self, field):
        """The values ``field``'s value link forwards, as a list filled while the block runs."""
        calls = []

        def counted(link):
            if field not in link.fields or link.kind != 'value':
                return link

            def forward(row, nodes):
                calls.append(getattr(row, field))
                link.forward(row, nodes)
            return dataclasses.replace(link, forward=forward)
        with mock.patch.object(links, 'MATERIAL_LINKS', tuple(counted(link) for link in links.MATERIAL_LINKS)):
            yield calls

    def handler(self, name):
        return next(h for h in getattr(bpy.app.handlers, name) if h.__module__ == sync.__name__)

    def test_handlers_are_registered_and_persistent(self):
        for name in ('depsgraph_update_post', 'undo_post', 'redo_post', 'load_post'):
            self.assertTrue(hasattr(self.handler(name), '_bpy_persistent'), name)

    def test_panel_edit_reaches_nodes_once(self):
        row = self.material_row('body_female')
        with self.counting('phong_boost') as calls:
            row.phong_boost = 3.3
            self.settle()
            self.assertAlmostEqual(self.vmt().phong_boost, 3.3, places=5)
            signature = sync.node_signature(self.nodes())
            self.settle()  # the write's own depsgraph update
            self.assertEqual(sync.node_signature(self.nodes()), signature)
        self.assertEqual(len(calls), 1)

    def test_timer_stops_once_settled(self):
        self.material_row('body_female').phong_boost = 3.3
        sync.mark(self.scene)
        self.assertTrue(bpy.app.timers.is_registered(sync.tick))
        self.assertEqual(sync.tick(), sync.POLL)  # waiting for the edit to settle
        sync.tick()
        self.assertIsNone(sync.tick())

    def test_node_edit_reaches_panel(self):
        self.vmt().rimlight_exponent = 6.0
        self.settle()
        self.assertAlmostEqual(self.material_row('body_female').rimlight_exponent, 6.0, places=5)

    def test_node_edit_reuses_the_applied_derived_values(self):
        row = self.material_row('body_female')
        row.phong_tint = (0.5, 0.4, 0.3)  # feeds the derived values
        self.settle_with_worker()
        self.vmt().rimlight_exponent = 6.0
        with mock.patch.object(derive, 'compute', wraps=derive.compute) as compute:
            self.settle()
        self.assertEqual(compute.call_count, 0)
        self.assertAlmostEqual(row.rimlight_exponent, 6.0, places=5)

    def test_depsgraph_marks_node_edits_not_object_moves(self):
        view_layer = bpy.context.view_layer
        view_layer.update()  # the first evaluation lists everything
        for _ in range(5):
            if sync.tick() is None:
                break
        self.s['body'].location.x += 1.0
        view_layer.update()
        self.assertIsNone(sync.tick())  # nothing marked
        self.vmt().rimlight_exponent = 6.0
        self.settings.tree.update_tag()  # what a field in the UI does (a Python set doesn't)
        view_layer.update()  # depsgraph_update_post lists the tree
        sync.tick()
        sync.tick()
        self.assertAlmostEqual(self.material_row('body_female').rimlight_exponent, 6.0, places=5)

    def test_both_changed_panel_wins(self):
        self.material_row('body_female').phong_boost = 2.0
        self.vmt().phong_boost = 9.0
        printed = self.settle()
        self.assertAlmostEqual(self.vmt().phong_boost, 2.0, places=5)
        self.assertIn('SourceIO UI: body_female: nodes and panel both changed; kept the panel', printed)

    def test_panel_wins_over_every_node_edit(self):
        row = self.material_row('body_female')
        row.phong_boost = 2.0
        self.vmt().rimlight_exponent = 6.0  # another field, in the same settle window
        self.settle()
        self.assertAlmostEqual(self.vmt().phong_boost, 2.0, places=5)
        self.assertAlmostEqual(self.vmt().rimlight_exponent, row.rimlight_exponent, places=5)
        self.assertNotAlmostEqual(row.rimlight_exponent, 6.0, places=5)

    def test_undo_of_a_consistent_step_writes_nothing(self):
        row = self.material_row('body_female')
        before = row.phong_boost
        row.phong_boost = 3.3
        self.settle()
        with self.counting('phong_boost') as calls:
            # What undo restores: both sides as they were, which the depsgraph reports as changes.
            row.phong_boost = before
            self.vmt().phong_boost = before
            self.handler('undo_post')(self.scene, None)
            printed = self.settle()
        self.assertEqual((calls, printed), ([], ''))
        self.assertAlmostEqual(row.phong_boost, before, places=5)

    def test_undo_to_a_half_synced_step_brings_the_nodes_to_the_panel(self):
        row = self.material_row('body_female')
        # Blender saves the step at the panel edit, before the timer writes the node: undo or
        # redo to it restores the panel's new value beside the node's old one.
        row.phong_boost = 3.3
        for name in ('undo_post', 'redo_post'):
            self.vmt().phong_boost = 1.0
            self.handler(name)(self.scene, None)
            self.assertAlmostEqual(self.vmt().phong_boost, 3.3, places=5)
            self.assertEqual(self.settle(), '')  # what it wrote is the synced state

    def test_undo_sends_the_derived_values_again(self):
        row = self.material_row('body_female')
        pbr = self.nodes()['pbr_to_phong'][0]
        want = derive.compute(derive.gather(row)).exponent_scale
        pbr.exponent_scale = want + 1.0  # derived from an older panel state
        self.handler('undo_post')(self.scene, None)
        self.assertTrue(derive.pending(row.mat.name))
        self.finish_worker()
        self.assertEqual(self.settle(), '')
        self.assertAlmostEqual(pbr.exponent_scale, want, places=5)
        self.assertEqual(list(row.node_overrides), [])

    def test_load_takes_the_file_as_synced(self):
        self.material_row('body_female').phong_boost = 3.3
        self.vmt().phong_boost = 1.0
        self.handler('load_post')(None)
        self.assertAlmostEqual(self.vmt().phong_boost, 1.0, places=5)

    def test_untagged_tree_never_syncs(self):
        del self.settings.tree[TREE_TAG]
        before = self.vmt().phong_boost
        self.material_row('body_female').phong_boost = 3.3
        self.settle()
        self.assertAlmostEqual(self.vmt().phong_boost, before, places=5)

    def test_renamed_material_still_syncs(self):
        row = self.material_row('body_female')
        row.mat.name = 'body_new'
        row.phong_boost = 3.3
        printed = self.settle()
        self.assertNotIn('both changed', printed)
        tree = self.settings.tree
        self.assertAlmostEqual(material_vmt(tree, row.mat).phong_boost, 3.3, places=5)
        self.assertIn('vmt', material_nodes(tree, row.mat))
        self.assertEqual([n.name for n in tree.nodes if n.get(MATERIAL_TAG) == 'body_female'], [])

    def test_swapped_material_names_keep_their_nodes(self):
        a, b = self.material_row('body_female'), self.material_row('head')
        a.mat.name = 'body_renamed'
        b.mat.name = 'body_female'  # takes the name a's nodes are tagged with
        a.phong_boost, b.phong_boost = 3.3, 4.4
        printed = self.settle()
        self.assertNotIn('both changed', printed)
        tree = self.settings.tree
        for row, want in ((a, 3.3), (b, 4.4)):
            vmt = material_vmt(tree, row.mat)
            self.assertAlmostEqual(vmt.phong_boost, want, places=5)
            self.assertEqual(material_nodes(tree, row.mat)['vmt'], [vmt])

    def test_signatures_read_no_pixels(self):
        self.roughness_texture()
        row = self.material_row('body_female')
        with mock.patch.object(phong_preview, 'source_mean', wraps=phong_preview.source_mean) as mean:
            sync.row_signature(row)
            sync.snapshot(self.settings)
        self.assertEqual(mean.call_count, 0)

    def test_signature_leaves_an_unloaded_image_unloaded(self):
        path = str(PurePosixPath(bpy.app.tempdir or '.', 'sio_unloaded.png'))
        image = bpy.data.images.new('to_save', 4, 4)
        image.filepath_raw, image.file_format = path, 'PNG'
        image.save()
        unloaded = bpy.data.images.load(path, check_existing=False)
        self.assertFalse(unloaded.has_data)
        sync._value(unloaded)
        self.assertFalse(unloaded.has_data)

    def test_image_loading_is_no_new_shape(self):
        source = (('image', 1, None, '//r.png', False), 'R', 0.5, 0.0)
        loaded = (('image', 1, (4, 4), '//r.png', False), 'R', 0.5, 0.0)
        metal = (None, None, 0.0, 0.0)
        self.assertFalse(sync._reshaped((source, metal), (loaded, metal)))
        resized = (('image', 1, (8, 8), '//r.png', False), 'R', 0.5, 0.0)
        self.assertTrue(sync._reshaped((loaded, metal), (resized, metal)))

    def test_skip_only_material_is_ignored(self):
        row = self.material_row('eyeball_l')  # its mesh is Skip: no nodes
        self.assertEqual(material_nodes(self.settings.tree, row.mat), {})
        row.phong_boost = 3.3
        self.assertEqual(self.settle(), '')

    def test_slider_drag_settles_once(self):
        row = self.material_row('body_female')
        with self.counting('phong_boost') as calls:
            for value in (1.1, 1.2, 1.3):
                row.phong_boost = value
                self.settle(ticks=1)
            sync.tick()
        self.assertEqual(len(calls), 1)
        self.assertAlmostEqual(calls[0], 1.3, places=5)
        self.assertAlmostEqual(self.vmt().phong_boost, 1.3, places=5)

    def test_derived_values_go_to_the_worker(self):
        row = self.material_row('body_female')
        compute, gate = derive.compute, threading.Event()

        def held(inputs):  # until the test has seen it pending
            gate.wait(5)
            return compute(inputs)
        with mock.patch.object(derive, 'compute', held):
            row.phong_tint = (0.5, 0.4, 0.3)  # $phongalbedotint follows it
            self.settle()
            self.assertTrue(derive.pending('body_female'))
            self.assertEqual(ui.sync_notes(self.settings, row), [('Updating Nodes…', 'TIME')])
            gate.set()
            self.finish_worker()
        sync.tick()
        self.assertFalse(derive.pending('body_female'))
        self.assertEqual(ui.sync_notes(self.settings, row), [])

    def test_older_worker_result_after_a_newer_edit_is_dropped(self):
        compute, gate, started = derive.compute, threading.Event(), threading.Event()

        def marked(inputs):
            """compute, its exponent scale a tenth of the row's $phongexponent: which edit it was."""
            if inputs.phong_exponent == 2.0:
                started.set()  # running: a newer submit can't cancel it, so it queues behind
                gate.wait(10)
            return dataclasses.replace(compute(inputs), exponent_scale=inputs.phong_exponent / 10)
        row = self.material_row('body_female')
        with mock.patch.object(derive, 'compute', marked):
            row.phong_exponent = 2.0
            self.settle()  # submitted, held on the worker
            self.assertTrue(started.wait(10))
            row.phong_exponent = 3.0
            self.settle()  # the newer one
            gate.set()
            self.finish_worker()
            with mock.patch.object(derive, 'apply', wraps=derive.apply) as apply:
                sync.tick()
        self.assertEqual([call.args[2].exponent_scale for call in apply.call_args_list], [0.3])
        self.assertAlmostEqual(self.nodes()['pbr_to_phong'][0].exponent_scale, 0.3, places=5)
        self.settle()  # the applied values are the synced state, not a node edit
        self.assertFalse(links.is_overridden(row, 'pbr_to_phong', 'exponent_scale'))

    def test_node_edit_waits_for_pending_derived_values(self):
        compute, gate = derive.compute, threading.Event()

        def held(inputs):
            gate.wait(10)
            return compute(inputs)
        row = self.material_row('body_female')
        with mock.patch.object(derive, 'compute', held):
            before, row.phong_tint = row.rimlight_exponent, (0.5, 0.4, 0.3)
            self.settle()
            self.vmt().rimlight_exponent = 6.0
            self.settle()
            self.assertAlmostEqual(row.rimlight_exponent, before, places=5)  # not read back yet
            gate.set()
            self.finish_worker()
            self.settle(ticks=3)
        self.assertAlmostEqual(row.rimlight_exponent, 6.0, places=5)
        self.assertEqual([(o.role, o.prop) for o in row.node_overrides], [])

    def test_fresnel_only_change_keeps_the_phong_warp_chain(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        build_tree(self.scene)
        sync.snapshot(self.settings)
        warp = self.nodes()['phongwarp'][0].name
        row.phong_warp_rows[0].fresnel = 0.25
        self.settle()
        node = self.nodes()['phongwarp'][0]
        self.assertEqual(node.name, warp)  # not rebuilt
        self.assertAlmostEqual(node.inputs['Fresnel 1'].default_value, 0.25, places=5)
        count = node.ramp_count
        bpy.ops.sio_character.phong_warp_add(material_name='body_female')
        self.settle()
        self.assertEqual(self.nodes()['phongwarp'][0].ramp_count, count + 1)

    def test_material_operators_mark_their_edits(self):
        row = self.material_row('body_female')
        row.use_phong_warp = True
        build_tree(self.scene)
        sync.snapshot(self.settings)
        count = self.nodes()['phongwarp'][0].ramp_count
        bpy.context.view_layer.update()  # what is tagged so far reaches the handler now
        for _ in range(5):
            if sync.tick() is None:
                break
        # Its Python writes tag nothing for the depsgraph; the ramp texture stays (the node has it).
        bpy.ops.sio_character.phong_warp_remove(material_name='body_female', index=0)
        sync.tick()
        sync.tick()
        self.assertEqual(self.nodes()['phongwarp'][0].ramp_count, count - 1)

    def test_light_warp_follows_the_tick(self):
        row = self.material_row('body_female')
        row.use_lightwarp = True
        self.settle()
        self.assertEqual(self.nodes()['lightwarp_ramp'][0].ramp, row.lightwarp)
        ramp = self.nodes()['lightwarp_ramp'][0].name
        row.lightwarp.color_ramp.elements[0].position = 0.1  # the ramp is the node's too
        self.assertEqual(self.settle(), '')
        self.assertEqual(self.nodes()['lightwarp_ramp'][0].name, ramp)  # not rebuilt

    def test_metallic_slider_past_zero_makes_the_metal_base(self):
        row = self.material_row('body_female')
        self.assertNotIn('metal_combine', self.nodes())
        row.metallic_offset = 0.5
        self.settle()
        combine = self.nodes()['metal_combine'][0]
        self.assertAlmostEqual(combine.inputs['A'].default_value, 0.5, places=5)
        self.finish_worker()
        sync.tick()
        self.assertTrue(self.vmt().blend_tint_by_base_alpha)

    def test_material_metallic_reaches_the_nodes(self):
        row = self.material_row('body_female')
        fixtures.principled(row.mat).inputs['Metallic'].default_value = 0.6
        self.settle()
        self.assertAlmostEqual(self.nodes()['metal_combine'][0].inputs['A'].default_value, 0.6, places=5)

    def test_shader_node_tree_update_marks_its_material(self):
        row = self.material_row('body_female')
        self.drain()
        fixtures.principled(row.mat).inputs['Metallic'].default_value = 0.6
        listed = SimpleNamespace(updates=[SimpleNamespace(id=SimpleNamespace(original=row.mat.node_tree))])
        sync.mark(self.scene, listed)  # a depsgraph listing only the material's node tree
        sync.tick()
        sync.tick()
        self.assertIn('metal_combine', self.nodes())

    def test_material_specular_reaches_the_derived_values(self):
        row = self.material_row('body_female')
        row.phong_exponent = 0.0  # the non-metal mask follows the material's F0
        build_tree(self.scene)
        sync.snapshot(self.settings)
        before = self.nodes()['pbr_to_phong'][0].dielectric_mask
        self.drain()
        fixtures.principled(row.mat).inputs['Specular IOR Level'].default_value = 0.25
        bpy.context.view_layer.update()  # the depsgraph handler marks what it lists
        sync.tick()
        sync.tick()
        self.finish_worker()
        sync.tick()
        synced = self.nodes()['pbr_to_phong'][0].dielectric_mask
        self.assertNotAlmostEqual(synced, before, places=4)
        build_tree(self.scene)
        self.assertAlmostEqual(synced, self.nodes()['pbr_to_phong'][0].dielectric_mask, places=5)

    def test_material_base_color_reaches_the_default_warp(self):
        row = self.material_row('shirt_loona')  # no texture: the material's base color counts
        principled = fixtures.principled(row.mat)
        principled.inputs['Metallic'].default_value = 0.5
        row.phong_exponent = 0.0
        build_tree(self.scene)
        sync.snapshot(self.settings)

        def stops():
            return [tuple((e.position, *e.color) for e in node.ramp.color_ramp.elements)
                    for node in self.nodes('shirt_loona')['phongwarp_ramp']]
        before = stops()
        self.drain()
        principled.inputs['Base Color'].default_value = (0.9, 0.1, 0.05, 1.0)
        bpy.context.view_layer.update()
        sync.tick()
        sync.tick()
        self.finish_worker()
        sync.tick()
        synced = stops()
        self.assertNotEqual(synced, before)
        build_tree(self.scene)
        np.testing.assert_allclose(synced, stops(), atol=1e-5)

    def test_shader_change_rebuilds_the_material(self):
        row = self.material_row('body_female')
        links.add_override(row, 'vmt', 'halflambert')  # set in the old VMT node
        row.shader = 'UNLIT'
        printed = self.settle_with_worker()
        vmt = material_vmt(self.settings.tree, row.mat)
        self.assertEqual(vmt.bl_idname, 'SourceIOUnlitGenericVMTNode')
        self.assertEqual(self.nodes()['vmt'][0], vmt)
        self.assertEqual(len(row.node_overrides), 0)
        self.assertNotIn('SourceIO UI: sync', printed)
        row.shader = 'VERTEXLIT'
        printed = self.settle_with_worker()
        self.assertEqual(self.vmt().bl_idname, 'SourceIOVertexLitGenericVMTNode')
        self.assertIn('pbr_to_phong', self.nodes())
        self.assertNotIn('SourceIO UI: sync', printed)
        self.assertEqual(self.settle(), '')  # synced: nothing more to do

    def test_roughness_offset_on_a_texture_adds_its_math_node(self):
        self.roughness_texture()
        build_tree(self.scene)
        sync.snapshot(self.settings)
        self.assertNotIn('roughness_offset', self.nodes())
        self.material_row('body_female').roughness_offset = 0.1
        self.settle()
        self.assertAlmostEqual(self.nodes()['roughness_offset'][0].inputs['B'].default_value, 0.1, places=5)

    def test_node_exponent_past_zero_brings_the_exponent_texture(self):
        self.vmt().phong_exponent = 0.0
        self.settle()
        self.assertEqual(self.material_row('body_female').phong_exponent, 0.0)
        self.assertIn('exponent_vtf', self.nodes())

    def test_a_failing_material_is_reported_and_the_others_sync(self):
        read_back = links.read_back

        def failing(row, nodes, derived=None):
            if row.mat.name == 'body_female':
                raise RuntimeError('boom')
            return read_back(row, nodes, derived)
        self.vmt('body_female').rimlight_exponent = 6.0
        self.vmt('head').rimlight_exponent = 7.0
        with mock.patch.object(links, 'read_back', failing):
            printed = self.settle()
        self.assertIn('SourceIO UI: sync body_female: boom', printed)
        self.assertAlmostEqual(self.material_row('head').rimlight_exponent, 7.0, places=5)

    def test_build_nodes_takes_the_snapshot(self):
        row = self.material_row('body_female')
        row.phong_boost = 3.3  # not synced yet: Build makes the nodes from it
        with self.counting('phong_boost') as calls:
            self.assertEqual(bpy.ops.sio_character.build(), {'FINISHED'})
            self.settle()
        self.assertEqual(calls, [])
        self.assertAlmostEqual(self.vmt().phong_boost, 3.3, places=5)

    def test_untagged_tree_asks_for_a_build(self):
        del self.settings.tree[TREE_TAG]
        self.assertEqual(ui.sync_notes(self.settings, self.material_row('body_female')),
                         [('Build Nodes Again to Link the Panel and the Nodes', 'INFO')])


class ModelSyncTest(test_build._EyeScene):
    """Model Setup and the eye settings ⇄ the model output and eye nodes, through the same engine."""
    settle, tearDown = SyncTest.settle, SyncTest.tearDown

    def setUp(self):
        super().setUp()
        self.build()

    def build(self):
        build_tree(self.scene)
        sync.snapshot(self.settings)
        self.output = self.settings.tree.nodes[build.OUTPUT_NODE_NAME]

    def eyeball(self, side='lefteye'):
        return next(n for n in self.settings.tree.nodes
                    if n.bl_idname == 'SourceIOEyeballNode' and n.eyeball_name == side)

    def tagged(self, attribute):
        """``{node name: attribute}`` of the tagged nodes having ``attribute``."""
        return {n.name: getattr(n, attribute) for n in self.settings.tree.nodes
                if MATERIAL_TAG in n and hasattr(n, attribute)}

    def test_model_path_both_ways(self):
        self.settings.model_path = 'models/x/y.mdl'
        self.settle()
        self.assertEqual(self.output.model_path, 'models/x/y.mdl')
        self.output.model_scale = 10
        self.settle()
        self.assertEqual(self.settings.model_scale, 10)

    def test_iris_size_round_trip(self):
        eyeball = self.eyeball()
        eyeball.iris_size = 0.9
        self.settle()
        row = self.row(self.s['eye_l'])
        self.assertAlmostEqual(row.iris_size * self.settings.iris_scale / 100 / eyeball.diameter, 0.9, places=5)
        self.settings.iris_scale = 50.0
        self.settle()
        self.assertAlmostEqual(eyeball.iris_size, 0.45, places=5)

    def test_node_placed_empty_becomes_eye_position(self):
        empty = bpy.data.objects.new('picked', None)
        self.scene.collection.objects.link(empty)
        empty.location = (0, -0.1, 1.6)
        bpy.context.view_layer.update()
        self.settings.use_eye_position = False
        sync.snapshot(self.settings)
        self.output.eye_position_empty = empty
        self.settle()
        self.assert_close(self.settings.eye_position, (0, -0.1, 1.6), places=5)
        self.assertTrue(self.settings.use_eye_position)
        self.assertIsNone(self.output.eye_position_empty)
        self.assertIn('picked', bpy.data.objects)  # not ours to delete

    def test_sourceio_placing_empty_is_left_until_stored(self):
        scene_objects = build.sourceio_module('source1.export_graph.scene_objects')
        empty = scene_objects.toggle_eye_position_empty(self.settings.tree, self.output, self.scene)  # Place
        self.settle()
        self.assertEqual(self.output.eye_position_empty, empty)
        self.settings.eye_range = 30.0  # a panel edit of the eye settings meanwhile
        self.settle()
        self.assertEqual((self.output.eye_range, self.output.eye_position_empty), (30.0, empty))
        moved = empty.matrix_world.copy()
        moved.translation += Vector((0, -0.02, 0.01))  # the user moves it
        empty.matrix_world = moved
        bpy.context.view_layer.update()
        want = scene_objects.rest_world_matrix(empty).translation.copy()
        scene_objects.toggle_eye_position_empty(self.settings.tree, self.output, self.scene)  # Store
        self.settle()
        self.assert_close(self.settings.eye_position, want, places=5)
        self.assertTrue(self.settings.use_eye_position)

    def test_material_dir_both_ways(self):
        names = {name: PurePosixPath(path).name for name, path in self.tagged('vmt_path').items()}
        vtfs = {name: PurePosixPath(path).name for name, path in self.tagged('vtf_name').items()}
        self.assertTrue(names and vtfs)
        self.settings.material_dir = 'models/other'
        self.settle()
        self.assertEqual(self.tagged('vmt_path'), {n: f'models/other/{f}' for n, f in names.items()})
        self.assertEqual(self.tagged('vtf_name'), {n: f'models/other/{f}' for n, f in vtfs.items()})
        vmt = material_vmt(self.settings.tree, self.material_row('eyeball_l').mat)
        vmt.vmt_path = 'models/third/' + names[vmt.name]
        self.settle()
        self.assertEqual(self.settings.material_dir, 'models/third')
        self.assertEqual(self.tagged('vmt_path'), {n: f'models/third/{f}' for n, f in names.items()})
        self.assertEqual(self.tagged('vtf_name'), {n: f'models/third/{f}' for n, f in vtfs.items()})

    def test_eye_diameter_and_eyerefract_radius(self):
        self.material_row('eyeball_l').shader = 'EYEREFRACT'
        self.build()
        vmt = material_vmt(self.settings.tree, self.material_row('eyeball_l').mat)
        row = self.row(self.s['eye_l'])
        row.eye_diameter = 0.05
        self.settle()
        self.assertAlmostEqual(vmt.eyeball_radius, 0.05 * self.settings.model_scale / 2, places=4)
        vmt.eyeball_radius = 1.0
        self.settle()
        self.assertAlmostEqual(row.eye_diameter, 2 / self.settings.model_scale, places=5)
        self.output.model_scale = 10.0  # the radius follows the scale
        self.settle()
        self.assertAlmostEqual(vmt.eyeball_radius, row.eye_diameter * 10.0 / 2, places=5)

    def test_eyeball_radius_is_owned_by_the_eye_diameter_link(self):
        self.assertEqual([link.fields[0] for link in links.owners('vmt', 'eyeball_radius')], ['eye_diameter'])
        self.assertFalse(hasattr(links, 'OUTPUT_SETTINGS'))

    def test_both_changed_panel_wins(self):
        self.settings.model_path = 'models/a/b.mdl'
        self.output.compiler_command = 'edited'
        printed = self.settle()
        self.assertIn('kept the panel', printed)
        self.assertEqual((self.output.model_path, self.output.compiler_command),
                         ('models/a/b.mdl', self.settings.compiler_command))

    def test_panel_edit_reaches_the_output_once(self):
        calls = []

        def counted(link):
            def forward(settings, output):
                calls.append(link.fields)
                link.forward(settings, output)
            return dataclasses.replace(link, forward=forward)
        with mock.patch.object(links, 'MODEL_LINKS', tuple(counted(link) for link in links.MODEL_LINKS)):
            self.settings.compiler_command = 'cmd'
            self.settle()
            self.assertEqual(self.output.compiler_command, 'cmd')
            self.assertEqual(self.settle(), '')  # the write's own depsgraph update
        self.assertEqual(calls, [('compiler_command',)])
        self.assertIsNone(sync.tick())

    def test_undo_brings_the_model_nodes_to_the_panel(self):
        self.output.model_scale = 10.0  # what a half-synced undo step restores: the node edited
        self.handler('undo_post')(self.scene, None)
        self.assertEqual(self.settle(), '')
        self.assertNotEqual(self.settings.model_scale, 10.0)
        self.assertEqual(self.output.model_scale, self.settings.model_scale)

    handler = SyncTest.handler


class SyncPartsTest(unittest.TestCase):
    """What the engine relies on: derived values only when needed, overrides of chains rebuilt
    anew, the worker's pending state."""
    setUp, tearDown = test_build.BuildTest.setUp, test_build.BuildTest.tearDown
    material_row = test_build.BuildTest.material_row

    def metal_texture(self):
        """body_female's Metallic from a texture."""
        material = self.s['materials']['body_female']
        metal = bpy.data.images.new('body_metal', 4, 4, float_buffer=True)
        metal.colorspace_settings.name = 'Non-Color'
        tex = material.node_tree.nodes.new('ShaderNodeTexImage')
        tex.image = metal
        material.node_tree.links.new(tex.outputs['Color'], fixtures.principled(material).inputs['Metallic'])

    def test_gather_reads_a_metal_image_only_when_needed(self):
        self.metal_texture()
        row = self.material_row('body_female')
        row.phong_exponent = 4.0
        with mock.patch.object(build, '_thumbnail', wraps=build._thumbnail) as thumbnail:
            inputs = derive.gather(row)
        self.assertEqual(thumbnail.call_count, 0)  # any image is metal above $phongexponent 0
        self.assertTrue(derive.compute(inputs).is_metal)
        row.phong_exponent = 0.0
        with mock.patch.object(build, '_thumbnail', wraps=build._thumbnail) as thumbnail:
            derive.gather(row)
        self.assertGreater(thumbnail.call_count, 0)

    def test_chain_rebuild_derives_values_only_for_their_chains(self):
        row = self.material_row('body_female')
        row.use_lightwarp = True
        settings = self.scene.sio_character
        build_tree(self.scene)
        with mock.patch.object(derive, 'gather', wraps=derive.gather) as gather:
            chains.rebuild_chain(settings, row, 'lightwarp')
            self.assertEqual(gather.call_count, 0)
            chains.rebuild_chain(settings, row, 'base')
            self.assertEqual(gather.call_count, 1)

    def test_phong_on_derives_values_once(self):
        row = self.material_row('body_female')
        row.phong = False
        settings = self.scene.sio_character
        build_tree(self.scene)
        row.phong = True
        (phong,) = [link for link in links.links_for_fields({'phong'}) if link.kind == 'structure']
        with mock.patch.object(derive, 'compute', wraps=derive.compute) as compute:
            phong.forward(row, material_nodes(settings.tree, row.mat))
        self.assertEqual(compute.call_count, 1)
        self.assertIn('pbr_to_phong', material_nodes(settings.tree, row.mat))

    def test_override_of_a_role_without_a_node_goes_with_the_rebuild(self):
        row = self.material_row('body_female')
        row.phong, row.phong_exponent = False, 0.0
        settings = self.scene.sio_character
        build_tree(self.scene)
        self.assertNotIn('pbr_to_phong', material_nodes(settings.tree, row.mat))
        links.add_override(row, 'pbr_to_phong', 'exponent_scale')  # left by an older tree
        row.phong = True
        (phong,) = [link for link in links.links_for_fields({'phong'}) if link.kind == 'structure']
        phong.forward(row, material_nodes(settings.tree, row.mat))
        self.assertFalse(links.is_overridden(row, 'pbr_to_phong', 'exponent_scale'))
        self.assertAlmostEqual(material_nodes(settings.tree, row.mat)['pbr_to_phong'][0].exponent_scale,
                               derive.compute(derive.gather(row)).exponent_scale, places=5)

    def test_cancel_drops_pending_results(self):
        inputs = derive.gather(self.material_row('body_female'))
        self.assertFalse(derive.pending())
        derive.submit('m', inputs)
        self.assertTrue(derive.pending('m'))
        self.assertFalse(derive.pending('other'))
        derive.cancel()
        self.assertFalse(derive.pending())
        self.assertEqual(derive.ready(), [])

    def test_unregister_does_not_wait_for_a_running_compute(self):
        inputs = derive.gather(self.material_row('body_female'))
        started, release = threading.Event(), threading.Event()

        def slow(_inputs):
            started.set()
            release.wait(5)
        with mock.patch.object(derive, 'compute', slow):
            derive.submit('m', inputs)
            self.assertTrue(started.wait(5))
            begun = time.monotonic()
            derive.unregister()
            elapsed = time.monotonic() - begun
        release.set()
        self.assertLess(elapsed, 1.0)
        self.assertFalse(derive.pending())


if __name__ == '__main__':
    unittest.main()
