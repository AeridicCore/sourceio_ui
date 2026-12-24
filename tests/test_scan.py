"""Scene scan into editable mesh/material rows."""

import unittest

import bpy

from sourceio_ui.scan import (
    _upstream, drop_deleted, mesh_shapes, scan_scene, trace_base, trace_normal, trace_scalar)
from sourceio_ui.tests import fixtures


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        self.settings = self.scene.sio_character

    def row(self, obj):
        return next(r for r in self.settings.meshes if r.obj == obj)

    def material_row(self, name):
        return next(r for r in self.settings.materials if r.mat.name == name)

    def test_candidates_and_roles(self):
        s = self.s
        self.assertEqual({r.obj.name for r in self.settings.meshes},
                         {s['body'].name, s['head'].name, s['eye'].name,
                          s['shirt'].name})
        self.assertEqual(self.row(s['body']).role, 'MODEL')
        self.assertEqual(self.row(s['head']).role, 'MODEL')
        self.assertEqual(self.row(s['eye']).role, 'EYE')
        self.assertEqual(self.row(s['shirt']).role, 'BODYGROUP')
        self.assertEqual([(g.name, [c.obj for c in g.choices], g.blank)
                          for g in self.settings.bodygroups], [('shirt', [s['shirt']], True)])
        self.assertEqual(self.row(s['head']).entry_name, 'head_x')
        self.assertEqual(self.settings.rig, s['rig'])

    def rig(self, name):
        rig = bpy.data.objects.new(name, bpy.data.armatures.new(name))
        self.scene.collection.objects.link(rig)
        return rig

    def test_rig_counts_armature_modifiers_not_parents(self):
        # Parented to one rig, deformed by another: the mesh counts for the deforming one.
        other, shared = self.rig('other'), self.rig('shared')
        for index in range(5):
            mesh = fixtures.add_mesh(f'twin{index}', shared)
            mesh.parent = other
        for index in range(3):
            fixtures.add_mesh(f'solo{index}', other)
        self.settings.rig = None
        scan_scene(self.scene)
        self.assertEqual(self.settings.rig, shared)  # 5 modifiers; 'other' 3, the fixture's rig 4

    def test_scan_keeps_a_picked_rig(self):
        other = self.rig('other')
        for index in range(5):
            fixtures.add_mesh(f'more{index}', other)
        scan_scene(self.scene)
        self.assertEqual(self.settings.rig, self.s['rig'])

    def test_trace_scalar_finds_images_channels_values_and_layers(self):
        material = self.s['materials']['head']
        tree, principled = material.node_tree, fixtures.principled(material)
        principled.inputs['Metallic'].default_value = 0.3
        self.assertEqual(trace_scalar(material, 'Metallic'), (None, 'R', 0.30000001192092896, False))
        image = bpy.data.images.new('orm', 4, 4)
        tex = tree.nodes.new('ShaderNodeTexImage')
        tex.image = image
        separate = tree.nodes.new('ShaderNodeSeparateColor')
        tree.links.new(tex.outputs['Color'], separate.inputs['Color'])
        tree.links.new(separate.outputs['Blue'], principled.inputs['Metallic'])
        self.assertEqual(trace_scalar(material, 'Metallic')[:2], (image, 'B'))
        tree.links.new(tex.outputs['Alpha'], principled.inputs['Roughness'])
        self.assertEqual(trace_scalar(material, 'Roughness')[:2], (image, 'A'))
        math = tree.nodes.new('ShaderNodeMath')
        tree.links.new(tex.outputs['Color'], math.inputs[0])
        tree.links.new(math.outputs[0], principled.inputs['Roughness'])
        self.assertTrue(trace_scalar(material, 'Roughness')[3])
        scan_scene(self.scene)
        self.assertTrue(self.material_row('head').needs_check)  # layered roughness: bake it

    def test_eyelashes_not_eye(self):
        self.assertEqual(self.row(self.s['head']).role, 'MODEL')
        self.assertEqual(self.material_row('eyelashes').shader, 'VERTEXLIT')
        self.assertEqual(self.material_row('eyeball_l').shader, 'EYES')
        for name in ('Eye_Lashes', 'eye lash', 'Eye.Brow', 'eye_shadow', 'EyeLid'):
            mesh = fixtures.add_mesh(name + ' mesh', self.s['rig'],
                                     [fixtures.color_material(name, (0, 0, 0, 1))])
            scan_scene(self.scene)
            self.assertEqual(self.row(mesh).role, 'BODYGROUP', name)
            self.assertEqual(self.material_row(name).shader, 'VERTEXLIT', name)

    def test_mesh_mixing_eye_and_other_materials_skipped(self):
        # e.g. a merged VRChat eyes mesh: export the separate eye meshes instead
        merged = fixtures.add_mesh('eyes_merged', self.s['rig'],
                                   [self.s['materials']['head'], self.s['materials']['eyeball_l']])
        scan_scene(self.scene)
        self.assertEqual(self.row(merged).role, 'SKIP')

    def test_switching_material_to_eyes_moves_image_to_iris(self):
        row = self.material_row('head')  # scanned as VertexLitGeneric with an image
        image = row.base_image
        row.shader = 'EYES'
        self.assertEqual(row.iris_image, image)
        self.assertIsNone(row.base_image)
        self.assertEqual(tuple(row.base_color), (1.0, 1.0, 1.0, 1.0))
        row.shader = 'VERTEXLIT'  # a mistaken switch is undone by switching back
        self.assertEqual(row.base_image, image)

    def test_rescan_preserves_edits(self):
        group = self.settings.bodygroups[0]
        group.name, group.blank = 'top', False
        self.settings.bodygroups.add().name = 'empty'  # a 0.5.0 file's empty group
        head_mat = self.material_row('head')
        head_mat.shader = 'UNLIT'
        override = bpy.data.images.new('override', 4, 4)
        head_mat.base_image = override
        bpy.data.objects.remove(self.s['eye'])
        scan_scene(self.scene)
        self.assertEqual([(g.name, [c.obj for c in g.choices], g.blank)
                          for g in self.settings.bodygroups],
                         [('top', [self.s['shirt']], False)])
        self.assertEqual(self.material_row('head').shader, 'UNLIT')
        self.assertEqual(self.material_row('head').base_image, override)
        self.assertEqual(len(self.settings.meshes), 3)
        self.assertFalse([r for r in self.settings.meshes if r.obj is None])

    def test_deleted_mesh_leaves_models_and_its_bodygroup(self):
        s = self.s
        self.settings.mesh_index = [r.obj for r in self.settings.meshes].index(s['eye'])
        self.assertFalse(drop_deleted(self.scene))
        bpy.data.objects.remove(s['shirt'])  # pointer cleared
        self.scene.collection.objects.unlink(s['body'])  # still in bpy.data, not in the scene
        self.assertTrue(drop_deleted(self.scene))
        self.assertEqual({r.obj for r in self.settings.meshes}, {s['head'], s['eye']})
        self.assertEqual(self.settings.meshes[self.settings.mesh_index].obj, s['eye'])
        self.assertEqual(len(self.settings.bodygroups), 0)

    def test_material_rows(self):
        names = {r.mat.name for r in self.settings.materials}
        self.assertEqual(names, set(self.s['materials']))
        body = self.material_row('body_female')
        self.assertEqual(body.base_image.name, 'body_female_BaseColor.png')
        self.assertEqual(body.normal_image.name, 'body_female_Normal.png')
        self.assertTrue(body.flip_green)
        shirt = self.material_row('shirt_loona')
        self.assertIsNone(shirt.base_image)
        self.assertAlmostEqual(shirt.base_color[2], 0.6, places=5)

    def test_teeth_get_vertexlitgeneric(self):
        # Teeth is broken in SFM: never chosen, and a file that stored it gets VertexLitGeneric
        teeth = bpy.data.materials.new('teeth_loona')
        self.s['head'].data.materials.append(teeth)
        scan_scene(self.scene)
        self.assertEqual(self.material_row('teeth_loona').shader, 'VERTEXLIT')
        self.material_row('teeth_loona')['shader'] = 1  # what an older file stored for Teeth
        scan_scene(self.scene)
        self.assertEqual(self.material_row('teeth_loona').shader, 'VERTEXLIT')

    def test_trace_base_image_and_solid(self):
        mats = self.s['materials']
        image, _, check = trace_base(mats['head'])
        self.assertEqual((image.name, check), ('head_BaseColor.png', False))
        image, color, check = trace_base(mats['shirt_loona'])
        self.assertIsNone(image)
        self.assertEqual(tuple(round(c, 5) for c in color), (0.2, 0.4, 0.6, 1.0))
        self.assertFalse(check)

    def test_trace_base_from_rgb_node(self):
        material = bpy.data.materials.new('rgb')
        rgb = material.node_tree.nodes.new('ShaderNodeRGB')
        rgb.outputs[0].default_value = (0.1, 0.2, 0.3, 1.0)
        material.node_tree.links.new(rgb.outputs[0],
                                     fixtures.principled(material).inputs['Base Color'])
        image, color, check = trace_base(material)
        self.assertIsNone(image)
        self.assertEqual(tuple(round(c, 5) for c in color), (0.1, 0.2, 0.3, 1.0))
        self.assertFalse(check)
        mix = material.node_tree.nodes.new('ShaderNodeMix')
        mix.data_type = 'RGBA'
        material.node_tree.links.new(rgb.outputs[0], mix.inputs['A'])
        material.node_tree.links.new(mix.outputs['Result'],
                                     fixtures.principled(material).inputs['Base Color'])
        self.assertTrue(trace_base(material)[2])  # color is a guess: flag it

    def test_trace_base_mix_needs_check(self):
        material = fixtures.image_material('mixed')
        tree = material.node_tree
        mix = tree.nodes.new('ShaderNodeMix')
        mix.data_type = 'RGBA'
        tex_b = tree.nodes.new('ShaderNodeTexImage')
        tex_b.image = bpy.data.images.new('second', 4, 4)
        base = fixtures.principled(material).inputs['Base Color']
        first = base.links[0].from_socket
        tree.links.new(first, mix.inputs['A'])
        tree.links.new(tex_b.outputs['Color'], mix.inputs['B'])
        tree.links.new(mix.outputs['Result'], base)
        image, _, check = trace_base(material)
        self.assertIsNotNone(image)
        self.assertTrue(check)

    def test_trace_base_shared_branches_walked_once(self):
        # Each Mix takes both inputs from the one below: a walk per path reaches the image
        # 2**depth times (a Ucupaint body material froze the UI for 300 ms per pose edit).
        material = fixtures.image_material('diamond')
        tree = material.node_tree
        base = fixtures.principled(material).inputs['Base Color']
        below = base.links[0].from_socket
        depth = 24
        for _ in range(depth):
            mix = tree.nodes.new('ShaderNodeMix')
            mix.data_type = 'RGBA'
            tree.links.new(below, mix.inputs['A'])
            tree.links.new(below, mix.inputs['B'])
            below = mix.outputs['Result']
        tree.links.new(below, base)
        self.assertEqual(len(list(_upstream(base))), 2 * depth + 1)
        image, _, check = trace_base(material)
        self.assertEqual(image.name, 'diamond_BaseColor.png')
        self.assertTrue(check)

    def test_trace_base_through_group(self):
        material = bpy.data.materials.new('grouped')
        group = bpy.data.node_groups.new('layers', 'ShaderNodeTree')
        group.interface.new_socket('Color', in_out='OUTPUT', socket_type='NodeSocketColor')
        out = group.nodes.new('NodeGroupOutput')
        tex = group.nodes.new('ShaderNodeTexImage')
        tex.image = bpy.data.images.new('inner_color', 4, 4)
        group.links.new(tex.outputs['Color'], out.inputs['Color'])
        node = material.node_tree.nodes.new('ShaderNodeGroup')
        node.node_tree = group
        material.node_tree.links.new(node.outputs['Color'],
                                     fixtures.principled(material).inputs['Base Color'])
        self.assertEqual(trace_base(material)[0].name, 'inner_color')

    def test_trace_normal_flip(self):
        gl = fixtures.image_material('gl')
        fixtures.add_normal(gl, 'gl_Normal.png')
        self.assertTrue(trace_normal(gl)[1])
        dx = fixtures.image_material('dx')
        fixtures.add_normal(dx, 'dx_Normal.png', directx_nodes=True)
        self.assertEqual(trace_normal(dx)[0].name, 'dx_Normal.png')
        self.assertFalse(trace_normal(dx)[1])
        named = fixtures.image_material('named')
        fixtures.add_normal(named, 'x_Normal_DirectX.png')
        self.assertFalse(trace_normal(named)[1])
        self.assertEqual(trace_normal(self.s['materials']['head']), (None, False))

    def test_mesh_shapes_muted(self):
        shapes = {m.object_name: m.shapes for m in mesh_shapes(self.settings.meshes)}
        self.assertEqual(shapes[self.s['body'].name],
                         (('BodyCurvy', False), ('Belly', True)))
        self.assertNotIn(self.s['eye'].name, shapes)

    def test_scan_groups_loose_meshes_by_name(self):
        # A 0.4.0 file: rows named alike share a group, Blank kept from the row.
        head = self.row(self.s['head'])
        head.entry_name = 'shirt'
        head['blank'] = False
        head.role = 'BODYGROUP'
        self.settings.bodygroups.clear()
        scan_scene(self.scene)
        self.assertEqual([(g.name, [c.obj for c in g.choices], g.blank)
                          for g in self.settings.bodygroups],
                         [('shirt', [self.s['head'], self.s['shirt']], False)])

    def test_rescan_drops_deleted_and_non_bodygroup_choices(self):
        self.settings.bodygroups[0].choices.add().obj = self.s['head']  # a 0.5.0 greyed choice
        bpy.data.objects.remove(self.s['shirt'])
        scan_scene(self.scene)
        self.assertEqual(len(self.settings.bodygroups), 0)

    def groups(self):
        return [(g.name, [c.obj.name for c in g.choices]) for g in self.settings.bodygroups]

    def select(self, *keys):
        for obj in bpy.context.view_layer.objects:
            obj.select_set(False)
        for key in keys:
            self.s[key].select_set(True)

    def edit(self, action):
        return bpy.ops.sio_character.bodygroup_edit(action=action)

    def active(self):
        return self.settings.bodygroups[self.settings.bodygroup_index].name

    def test_role_change_joins_and_leaves(self):
        head = self.row(self.s['head'])
        head.role = 'BODYGROUP'
        self.assertEqual(self.groups(), [('shirt', ['shirt']), ('head_x', ['ReVAmped_head_x'])])
        head.role = 'MODEL'
        self.assertEqual(self.groups(), [('shirt', ['shirt'])])

    def test_assign_moves_the_selected_bodygroup_meshes(self):
        self.row(self.s['body']).role = self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0  # shirt
        self.select('head', 'body', 'eye', 'widget')  # an Eye and a non-row object are skipped
        self.assertEqual(self.edit('ASSIGN'), {'FINISHED'})
        self.assertEqual(self.groups(),
                         [('shirt', ['shirt', 'ReVAmped_body_x', 'ReVAmped_head_x'])])
        self.assertEqual(self.active(), 'shirt')
        self.edit('ASSIGN')  # already there: nothing changes
        self.assertEqual(self.groups(),
                         [('shirt', ['shirt', 'ReVAmped_body_x', 'ReVAmped_head_x'])])

    def test_assign_keeps_the_selected_bodygroup_when_an_earlier_one_goes(self):
        self.row(self.s['body']).role = self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 2  # head_x, after body_x
        self.select('body')
        self.edit('ASSIGN')  # body_x empties and goes
        self.assertEqual(self.active(), 'head_x')
        self.assertEqual(self.groups()[-1], ('head_x', ['ReVAmped_head_x', 'ReVAmped_body_x']))

    def test_remove_gives_each_mesh_a_bodygroup_of_its_own(self):
        self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0
        self.select('head')
        self.edit('ASSIGN')  # shirt: [shirt, head]
        self.select('head')
        self.edit('REMOVE')
        self.assertEqual(self.groups(), [('shirt', ['shirt']), ('head_x', ['ReVAmped_head_x'])])
        self.assertEqual(self.active(), 'shirt')

    def test_add_takes_the_selection_or_starts_empty(self):
        self.row(self.s['head']).role = 'BODYGROUP'  # shirt, head_x
        self.select('head')
        self.edit('ADD')  # head_x empties and goes
        self.assertEqual(self.groups(), [('shirt', ['shirt']), ('bodygroup', ['ReVAmped_head_x'])])
        self.assertEqual(self.active(), 'bodygroup')
        self.select()
        self.edit('ADD')
        self.assertEqual(self.groups()[-1], ('bodygroup_1', []))
        self.assertEqual(self.active(), 'bodygroup_1')

    def test_delete_gives_its_meshes_bodygroups_of_their_own(self):
        self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0
        self.select('head')
        self.edit('ASSIGN')  # shirt: [shirt, head]
        self.edit('DELETE')
        self.assertEqual(self.groups(), [('head_x', ['ReVAmped_head_x']), ('shirt', ['shirt'])])

    def test_delete_skips_meshes_whose_object_was_deleted(self):
        self.row(self.s['head']).role = self.row(self.s['body']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0
        self.select('head')
        self.edit('ASSIGN')  # shirt: [shirt, head]; body_x: [body]
        bpy.data.objects.remove(self.s['body'])  # no rescan: the depsgraph handler drops body_x
        bpy.data.objects.remove(self.s['head'])  # and shirt's head choice
        self.settings.bodygroup_index = next(i for i, g in enumerate(self.settings.bodygroups)
                                             if g.name == 'shirt')
        self.edit('DELETE')
        self.assertEqual([g.name for g in self.settings.bodygroups], ['shirt'])
        self.assertEqual([c.obj.name for c in self.settings.bodygroups[0].choices], ['shirt'])

    def test_select_and_deselect(self):
        self.settings.bodygroup_index = 0
        self.select('head')
        self.edit('SELECT')
        self.assertEqual({o.name for o in bpy.context.selected_objects}, {'ReVAmped_head_x', 'shirt'})
        self.edit('DESELECT')
        self.assertEqual({o.name for o in bpy.context.selected_objects}, {'ReVAmped_head_x'})

    def test_reorder(self):
        self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0
        self.select('head')
        self.edit('ASSIGN')  # shirt: [shirt, head]
        group = self.settings.bodygroups[0]
        group.choice_index = 1
        self.edit('DOWN')  # already last: nothing moves
        self.edit('UP')
        self.assertEqual(self.groups(), [('shirt', ['ReVAmped_head_x', 'shirt'])])
        self.assertEqual(group.choice_index, 0)
        self.edit('UP')  # already first
        self.assertEqual(self.groups(), [('shirt', ['ReVAmped_head_x', 'shirt'])])

    def test_reorder_bodygroups(self):
        self.row(self.s['body']).role = self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 2  # shirt, body_x, head_x
        self.edit('GROUP_DOWN')  # already last: nothing moves
        self.edit('GROUP_UP')
        self.assertEqual([g.name for g in self.settings.bodygroups], ['shirt', 'head_x', 'body_x'])
        self.assertEqual(self.active(), 'head_x')  # the selection follows the moved bodygroup
        self.edit('GROUP_UP')
        self.edit('GROUP_UP')  # already first
        self.assertEqual([g.name for g in self.settings.bodygroups], ['head_x', 'shirt', 'body_x'])

    def test_actions_without_a_bodygroup_cancel(self):
        self.settings.bodygroups.clear()
        self.select('shirt')
        for action in ('ASSIGN', 'REMOVE', 'DELETE', 'SELECT', 'DESELECT', 'UP', 'DOWN',
                       'GROUP_UP', 'GROUP_DOWN'):
            self.assertEqual(self.edit(action), {'CANCELLED'}, action)

    def mesh_index(self, key):
        self.settings.mesh_index = next(i for i, r in enumerate(self.settings.meshes)
                                        if r.obj == self.s[key])

    def test_assign_falls_back_to_the_models_list_row_for_hidden_meshes(self):
        self.row(self.s['head']).role = 'BODYGROUP'
        self.s['head'].hide_viewport = True  # can't be selected in the viewport
        self.settings.bodygroup_index = 0
        self.select('head')
        self.mesh_index('head')
        self.edit('ASSIGN')
        self.assertEqual(self.groups(), [('shirt', ['shirt', 'ReVAmped_head_x'])])
        self.edit('REMOVE')
        self.assertEqual(self.groups(), [('shirt', ['shirt']), ('head_x', ['ReVAmped_head_x'])])

    def test_a_viewport_selection_wins_over_the_models_list_row(self):
        self.row(self.s['body']).role = self.row(self.s['head']).role = 'BODYGROUP'
        self.settings.bodygroup_index = 0
        self.mesh_index('head')
        self.select('body')
        self.edit('ASSIGN')
        self.assertEqual(self.groups(), [('shirt', ['shirt', 'ReVAmped_body_x']),
                                         ('head_x', ['ReVAmped_head_x'])])

    def test_scan_groups_existing_rows_before_new_meshes(self):
        self.settings.bodygroups.clear()  # a 0.4.0 file
        fixtures.add_mesh('ReVAmped_aaa', self.s['rig'])
        scan_scene(self.scene)
        self.assertEqual([g.name for g in self.settings.bodygroups], ['shirt', 'aaa'])

    def test_empty_name_still_gets_a_bodygroup(self):
        head = self.row(self.s['head'])
        head.entry_name = ''
        head.role = 'BODYGROUP'
        self.assertEqual(self.groups(), [('shirt', ['shirt']), ('head_x', ['ReVAmped_head_x'])])


class EyeScanTest(unittest.TestCase):
    def setUp(self):
        self.s = fixtures.make_eye_scene()
        self.scene = bpy.context.scene
        scan_scene(self.scene)
        self.settings = self.scene.sio_character

    def row(self, obj):
        return next(r for r in self.settings.meshes if r.obj == obj)

    def material_row(self, name):
        return next(r for r in self.settings.materials if r.mat.name == name)

    def test_eye_rows_filled(self):
        row = self.row(self.s['eye_l'])
        self.assertEqual(row.role, 'EYE')
        self.assertEqual(row.eye_bone, 'DEF-head')
        self.assertAlmostEqual(row.eye_diameter, 2 * fixtures.EYE_RADIUS, places=5)
        # Iris size covers the exported eye, which the fixture's Displace moves 0.1 in X.
        self.assertAlmostEqual(row.iris_size, 2 * 1.05 * (0.1 + fixtures.EYE_RADIUS), delta=0.002)
        self.assertEqual(row.iris_angle, 0.0)

    def test_eye_material_defaults(self):
        row = self.material_row('eyeball_l')
        self.assertEqual(row.shader, 'EYES')
        self.assertEqual(row.iris_image.name, 'pupil_l.png')
        self.assertIsNone(row.base_image)
        self.assertEqual(tuple(row.base_color), (1.0, 1.0, 1.0, 1.0))

    def test_rescan_keeps_eye_edits(self):
        row = self.row(self.s['eye_l'])
        row.eye_bone, row.eye_diameter, row.iris_size, row.iris_angle = 'root', 0.03, 0.05, 4.0
        other = bpy.data.images.new('other_iris', 4, 4)
        self.material_row('eyeball_l').iris_image = other
        scan_scene(self.scene)
        row = self.row(self.s['eye_l'])
        self.assertEqual((row.eye_bone, row.iris_angle), ('root', 4.0))
        self.assertAlmostEqual(row.eye_diameter, 0.03, places=6)
        self.assertAlmostEqual(row.iris_size, 0.05, places=6)
        self.assertEqual(self.material_row('eyeball_l').iris_image, other)

    def test_switching_to_eye_fills_defaults(self):
        # Rows scanned before (e.g. as Skip) get eye settings when set to Eye.
        row = self.row(self.s['eye_l'])
        row.role, row.eye_bone, row.eye_diameter, row.iris_size = 'SKIP', '', 0.0, 0.0
        row.role = 'EYE'
        self.assertEqual(row.eye_bone, 'DEF-head')
        self.assertAlmostEqual(row.eye_diameter, 2 * fixtures.EYE_RADIUS, places=5)
        self.assertAlmostEqual(row.iris_size, 2 * 1.05 * (0.1 + fixtures.EYE_RADIUS), delta=0.002)
        row.eye_bone = 'root'
        row.role, row.role = 'SKIP', 'EYE'  # existing settings are kept
        self.assertEqual(row.eye_bone, 'root')

    def test_switching_to_eye_sets_an_eye_shader(self):
        # Eyes are always Eyes (default) or EyeRefract.
        row, material = self.row(self.s['eye_l']), self.material_row('eyeball_l')
        row.role, material.shader = 'SKIP', 'VERTEXLIT'
        row.role = 'EYE'
        self.assertEqual(material.shader, 'EYES')
        row.role, material.shader = 'SKIP', 'EYEREFRACT'
        row.role = 'EYE'
        self.assertEqual(material.shader, 'EYEREFRACT')  # an eye shader is kept

    def test_one_shader_for_both_eyes(self):
        self.settings.eyes_shader = 'EYEREFRACT'
        self.assertEqual([self.material_row(name).shader for name in ('eyeball_l', 'eyeball_r')],
                         ['EYEREFRACT', 'EYEREFRACT'])
        self.assertEqual(self.settings.eyes_shader, 'EYEREFRACT')
        self.settings.eyes_shader = 'EYES'
        self.assertEqual([self.material_row(name).shader for name in ('eyeball_l', 'eyeball_r')],
                         ['EYES', 'EYES'])


if __name__ == '__main__':
    unittest.main()
