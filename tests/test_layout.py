"""Generated tree layout: labelled frames in the main output's socket order, nothing overlapping."""

import math
import unittest

import bpy

from sourceio_ui import chains, layout
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree, piece_outputs, rebuild_material
from sourceio_ui.scan import init_phong
from sourceio_ui.tests import fixtures
from sourceio_ui.tests.test_jiggle import JiggleBuildTest
from sourceio_ui.tests.test_sfm_rig import SfmRigTest


def _box(node):
    x, y = node.location
    return x, x + node.width, y - layout.height(node), y


def _overlap(a, b):
    return a[0] < b[1] and b[0] < a[1] and a[2] < b[3] and b[2] < a[3]


def _frames(tree):
    return sorted((node for node in tree.nodes if node.bl_idname == 'NodeFrame'), key=lambda frame: -frame.location.y)


def _segments_cross(p, q, box):
    """Whether segment ``p``–``q`` passes through the inside of ``box`` (x0, x1, y0, y1)."""
    x0, x1, y0, y1 = box
    steps = 64
    return any(x0 < p[0] + (q[0] - p[0]) * t / steps < x1 and y0 < p[1] + (q[1] - p[1]) * t / steps < y1
               for t in range(1, steps))


def assert_links_clear(case, tree):
    """No link into a model output, or along the reroutes leading there, runs through a node: each
    hop as a straight line, the last one into the output level with the reroute it comes from."""
    outputs = {node for node in tree.nodes if node.bl_idname == 'SourceIOPropModelNode'}
    routed = [link for link in tree.links if link.to_node in outputs or link.to_node.type == 'REROUTE']
    nodes = [node for node in tree.nodes if node.bl_idname != 'NodeFrame' and node.type != 'REROUTE']
    for link in routed:
        start, end = link.from_node, link.to_node
        p = tuple(start.location) if start.type == 'REROUTE' else (start.location.x + start.width, start.location.y - 30)
        q = tuple(end.location) if end.type == 'REROUTE' else (end.location.x, p[1])
        for node in nodes:
            if node not in (start, end):
                case.assertFalse(_segments_cross(p, q, _box(node)),
                                 f'the link {start.name} → {end.name} runs through {node.name}')


def assert_tidy(case, tree):
    """Every node but the main output inside a frame, and no two nodes overlapping."""
    frames = [(frame.location.x, frame.location.x + frame.width, frame.location.y - frame.height,
               frame.location.y) for frame in _frames(tree)]
    nodes = [node for node in tree.nodes if node.bl_idname != 'NodeFrame']
    for node in nodes:
        if node.name == OUTPUT_NODE_NAME or node.type == 'REROUTE':  # the links' lane runs outside
            continue
        x0, x1, y0, y1 = _box(node)
        case.assertTrue(any(f[0] <= x0 and x1 <= f[1] and f[2] <= y0 and y1 <= f[3] for f in frames),
                        f'{node.name} is outside every frame')
    boxes = [(node.name, _box(node)) for node in nodes]
    for index, (name, box) in enumerate(boxes):
        for other, other_box in boxes[index + 1:]:
            case.assertFalse(_overlap(box, other_box), f'{name} overlaps {other}')


class LayoutTest(JiggleBuildTest):
    """BuildTest's scene (models, bodygroups, flexes, materials) with jiggle chains and bone renames;
    the shirt a metal (phong warp rows, exponent texture), the body with a light warp."""

    def setUp(self):
        super().setUp()
        table = bpy.data.texts.new('renames')
        table.from_string('root = bip_root\n')
        self.settings.bone_table = table
        shirt = next(r for r in self.settings.materials if r.mat.name == 'shirt_loona')
        fixtures.principled(shirt.mat).inputs['Metallic'].default_value = 1.0
        init_phong(shirt)
        next(r for r in self.settings.materials if r.mat.name == 'body_female').use_lightwarp = True

    def test_sections_are_framed_top_down_in_socket_order(self):
        tree = build_tree(self.scene)
        self.assertEqual([frame.label for frame in _frames(tree)],
                         ['Models & Eyes', 'Materials', 'Bodygroups', 'Flexes', 'Bone Renames',
                          'Procedural & Jiggle Bones'])
        output = tree.nodes[OUTPUT_NODE_NAME]
        for frame in _frames(tree):  # every frame sits left of the main output
            self.assertLess(frame.location.x + frame.width, output.location.x)

    def test_every_node_sits_in_its_frame_and_none_overlap(self):
        next(g for g in self.settings.bodygroups if g.name == 'shirt').bonemerge = True
        tree = build_tree(self.scene)
        self.assertTrue(piece_outputs(tree))
        assert_tidy(self, tree)

    def vmt(self, tree, name):
        return next(n for n in tree.nodes if getattr(n, 'vmt_path', '').endswith(f'/{name}.vmt'))

    def test_a_section_wraps_its_items_into_rows_in_list_order(self):
        tree = build_tree(self.scene)
        vmts = [self.vmt(tree, name) for name in ('body_female', 'head', 'eyelashes', 'shirt_loona')]
        rows = sorted({vmt.location.y for vmt in vmts}, reverse=True)
        self.assertTrue(1 < len(rows) < len(vmts))  # side by side, and wrapped
        self.assertEqual(sorted(vmts, key=lambda vmt: (-vmt.location.y, vmt.location.x)), vmts)

    def test_many_parts_make_a_tree_wider_than_tall(self):
        for index in range(16):  # sixteen more bodygroup meshes, each with its own material
            fixtures.add_mesh(f'part{index}', self.rig, [fixtures.color_material(f'part{index}', (0.5, 0.5, 0.5, 1))])
        from sourceio_ui.scan import scan_scene
        scan_scene(self.scene)
        tree = build_tree(self.scene)
        xs = [x for node in tree.nodes for x in (node.location.x, node.location.x + node.width)]
        ys = [y for node in tree.nodes for y in (node.location.y, node.location.y - layout.height(node))]
        self.assertGreater(max(xs) - min(xs), max(ys) - min(ys))

    def test_main_output_sits_level_with_the_middle_of_the_frames(self):
        tree = build_tree(self.scene)
        frames = [frame for frame in _frames(tree) if frame.label != 'Bonemergeable Models']
        top, bottom = frames[0].location.y, frames[-1].location.y - frames[-1].height
        output = tree.nodes[OUTPUT_NODE_NAME]
        self.assertAlmostEqual(output.location.y - layout.height(output) / 2, (top + bottom) / 2, delta=1)

    def test_phong_warp_ramps_sit_in_rows_of_three(self):
        bpy.ops.sio_character.phong_warp_preset(material_name='shirt_loona', preset='metal-steel')  # five rows
        tree = build_tree(self.scene)
        ramps = chains.material_nodes(tree, self.s['materials']['shirt_loona'])['phongwarp_ramp']
        self.assertEqual(len(ramps), 5)
        assert_tidy(self, tree)
        self.assertEqual(len({ramp.location.x for ramp in ramps}), 3)
        self.assertEqual(len({ramp.location.y for ramp in ramps}), math.ceil(len(ramps) / 3))

    def test_links_to_the_outputs_run_clear_of_the_nodes(self):
        next(g for g in self.settings.bodygroups if g.name == 'shirt').bonemerge = True
        tree = build_tree(self.scene)
        assert_links_clear(self, tree)

    def test_a_rebuilt_material_keeps_its_place(self):
        tree = build_tree(self.scene)
        row = next(r for r in self.settings.materials if r.mat.name == 'body_female')  # moved left in its row
        before = tuple(self.vmt(tree, 'body_female').location)
        row.shader = 'UNLIT'
        vmt = rebuild_material(self.settings, row)
        self.assertEqual(tuple(vmt.location), before)
        assert_tidy(self, tree)  # its new texture nodes came along

    def test_a_rebuilt_chain_stays_with_its_material(self):
        tree = build_tree(self.scene)
        row = next(r for r in self.settings.materials if r.mat.name == 'body_female')
        row.use_lightwarp = False
        chains.rebuild_chain(self.settings, row, 'lightwarp')
        row.use_lightwarp = True
        chains.rebuild_chain(self.settings, row, 'lightwarp')
        assert_tidy(self, tree)


class IkRigLayoutTest(SfmRigTest):
    def test_ik_rig_section_is_tidy(self):
        scene, _ = self.scene()
        tree = build_tree(scene)
        self.assertIn('IK Rig', [frame.label for frame in _frames(tree)])
        assert_tidy(self, tree)
        assert_links_clear(self, tree)


def load_tests(loader, tests, pattern):
    """Only the tests written here: the base classes' own tests run in their modules."""
    return unittest.TestSuite(cls(name) for cls in (LayoutTest, IkRigLayoutTest)
                              for name in vars(cls) if name.startswith('test_'))
