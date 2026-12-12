"""Jiggle simulation: SourceIO's native jiggle bone solver (SFM's engine code), and the driver on the rig."""

import math
import time
import unittest

import bpy
import numpy as np
from mathutils import Matrix

from SourceIO.blender_bindings.source1.model_export.procedural_bones import JiggleBoneRecipe, jiggle_rule_values
from sourceio_ui import jiggle_presets, jiggle_sim
from sourceio_ui.build import OUTPUT_NODE_NAME, build_tree
from sourceio_ui.jiggle_sim import Frame, NativeSimulator
from sourceio_ui.tests import test_build, test_jiggle

LENGTH = 10.0
#: The native solver works in 32-bit floats.
ATOL = 1e-4


def rule(**fields):
    return jiggle_rule_values(JiggleBoneRecipe('b', length=LENGTH, **fields))


def rotation(axis, degrees):
    """4x4 rotation about ``'X'``, ``'Y'`` or ``'Z'``."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    i, j = {'X': (1, 2), 'Y': (2, 0), 'Z': (0, 1)}[axis]
    matrix = np.eye(4)
    matrix[i, i], matrix[i, j], matrix[j, i], matrix[j, j] = c, -s, s, c
    return matrix


def translation(x=0.0, y=0.0, z=0.0):
    matrix = np.eye(4)
    matrix[:3, 3] = x, y, z
    return matrix


def one_bone(goal):
    """A frame of one bone whose goal world matrix is ``goal``."""
    return Frame(('b',), (-1,), np.eye(4)[None], np.asarray(goal, float)[None])


def angle(a, b):
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(a, b))))))


class SimulatorTest(unittest.TestCase):
    def simulator(self, **fields):
        simulator = NativeSimulator()
        simulator.reset({'b': rule(**fields)})
        return simulator

    def run_for(self, simulator, goal, seconds, step=1 / 60):
        """Step ``seconds`` at ``step``; the world matrices after each step."""
        return [simulator.step(step, one_bone(goal))[0] for _ in range(round(seconds / step))]

    def test_flexible_settles_back_to_goal(self):
        simulator = self.simulator(flexible=True, yaw_damping=5.0, pitch_damping=5.0)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = rotation('X', 30)
        lagging = self.run_for(simulator, goal, 0.05)[-1]  # well inside the first swing (10 rad/s)
        self.assertGreater(angle(lagging[:3, 2], goal[:3, 2]), 5.0)
        settled = self.run_for(simulator, goal, 5.0)[-1]
        self.assertLess(angle(settled[:3, 2], goal[:3, 2]), 0.5)

    def test_length_stays_fixed(self):
        simulator = self.simulator(flexible=True)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        for world in self.run_for(simulator, translation(x=20) @ rotation('Y', 45), 1.0):
            np.testing.assert_allclose(world[:3, :3].T @ world[:3, :3], np.eye(3), atol=ATOL)
            np.testing.assert_allclose(world[:3, 3], (20, 0, 0), atol=ATOL)  # the base stays at the goal's

    def test_angle_limit_holds(self):
        simulator = self.simulator(flexible=True, angle_constraint=20.0)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = rotation('X', 90)
        for world in self.run_for(simulator, goal, 1.0):
            self.assertLessEqual(angle(world[:3, 2], goal[:3, 2]), 20.0 + 1e-3)

    def test_yaw_limit_holds(self):
        simulator = self.simulator(flexible=True, yaw_constraint=(-10.0, 10.0))
        simulator.step(1 / 60, one_bone(np.eye(4)))
        for frame in range(60):  # the base jerked sideways: the tip lags behind along -X
            world = simulator.step(1 / 60, one_bone(translation(x=2.0 * (frame + 1))))[0]
            forward = world[:3, 2]
            self.assertLessEqual(abs(math.degrees(math.atan2(forward[0], forward[2]))), 10.0 + 1e-3)

    def test_swing_bone_stays_put(self):
        """SFM's engine never integrates a rigid bone's tip: its goal turning doesn't swing it back
        (Swing chains send no weight: jiggle._bone_settings)."""
        simulator = self.simulator(rigid=True)
        start = rotation('Y', 90)  # forward along +X
        simulator.step(1 / 60, one_bone(start))
        for world in self.run_for(simulator, rotation('X', 30) @ start, 1.0):
            self.assertLess(angle(world[:3, 2], start[:3, 2]), 0.5)

    def test_base_spring_stays_in_range(self):
        simulator = self.simulator(base_spring=True, base_stiffness=50.0, base_left_constraint=(-2.0, 2.0),
                                   base_up_constraint=(-2.0, 2.0), base_forward_constraint=(-2.0, 2.0))
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = translation(x=10.0)
        for world in self.run_for(simulator, goal, 1.0):
            self.assertTrue(np.all(np.abs(world[:3, 3] - goal[:3, 3]) <= 2.0 + 1e-3))
            np.testing.assert_allclose(world[:3, :3], goal[:3, :3], atol=ATOL)

    def test_child_follows_jiggled_parent(self):
        simulator = NativeSimulator()
        simulator.reset({'parent': rule(flexible=True)})
        local = np.stack([np.eye(4), translation(z=LENGTH)])
        frame = Frame(('parent', 'child'), (-1, 0), local, np.stack([np.eye(4), np.eye(4)]))
        simulator.step(1 / 60, frame)
        moved = Frame(frame.names, frame.parents, local, np.stack([rotation('X', 40), np.eye(4)]))
        worlds = simulator.step(0.1, moved)
        np.testing.assert_allclose(worlds[1], worlds[0] @ local[1], atol=ATOL)

    def test_long_gap_reinitialises(self):
        simulator = self.simulator(flexible=True)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = rotation('X', 60)
        simulator.step(1 / 60, one_bone(goal))
        np.testing.assert_allclose(simulator.step(3.0, one_bone(goal))[0], goal, atol=ATOL)

    def test_rule_edit_keeps_the_swing(self):
        """A slider edit mid-swing changes the rule, not the motion so far: the bone doesn't jump to its goal."""
        simulator = self.simulator(flexible=True)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = rotation('X', 60)
        swinging = self.run_for(simulator, goal, 0.05)[-1]
        simulator.reset({'b': rule(flexible=True, yaw_stiffness=50.0, pitch_stiffness=50.0)})
        after = simulator.step(1 / 60, one_bone(goal))[0]
        self.assertGreater(angle(after[:3, 2], goal[:3, 2]), 20.0)
        self.assertLess(angle(after[:3, 2], swinging[:3, 2]), 10.0)


STEP = 1 / 60


class DriverTest(unittest.TestCase):
    """The driver on the chain-bone fixture: a hair chain with the Ears preset (stiff, no weight)."""

    def setUp(self):
        test_jiggle.JiggleTest.setUp(self)
        self.settings.rig = self.rig
        self.row = test_jiggle.JiggleTest.add(self, 'hair.1')
        jiggle_presets.apply_preset(self.row, 'ears')

    def tearDown(self):
        jiggle_sim.stop_all()

    def bone(self, name):
        return self.rig.pose.bones[name]

    def bases(self):
        return {name: self.bone(name).matrix_basis.copy() for name in ('hair.1', 'hair.2', 'hair.3')}

    def advance(self, seconds):
        for _ in range(round(seconds / STEP)):
            jiggle_sim.advance(self.scene, STEP)

    def swing(self):
        """Step once, jerk the rig sideways and step on: the chain is mid-swing afterwards."""
        resting = self.bases()
        self.advance(STEP)
        self.rig.location.x += 0.5
        bpy.context.view_layer.update()
        self.advance(5 * STEP)
        moved = max(np.abs(np.array(self.bone(name).matrix_basis) - np.array(basis)).max()
                    for name, basis in resting.items())
        self.assertGreater(moved, 1e-3, 'the chain should be swinging')

    def assert_bases(self, expected):
        for name, basis in expected.items():
            np.testing.assert_allclose(np.array(self.bone(name).matrix_basis), np.array(basis), atol=1e-5,
                                       err_msg=name)

    def assert_rest(self, names=('hair.1', 'hair.2', 'hair.3')):
        self.assert_bases({name: Matrix.Identity(4) for name in names})

    def test_stop_resets_to_rest_pose(self):
        self.bone('hair.2').matrix_basis = Matrix.Rotation(math.radians(15), 4, 'X')
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.advance(STEP)
        self.rig.location.x += 0.5  # a sudden move: the chain lags behind
        bpy.context.view_layer.update()
        self.advance(10 * STEP)
        moved = np.abs(np.array(self.bone('hair.3').matrix_basis) - np.array(before['hair.3'])).max()
        self.assertGreater(moved, 1e-3)
        jiggle_sim.stop(self.scene)
        self.assert_rest()  # even hair.2, posed before Simulate (owner: always the rest pose)
        self.assertFalse(any(jiggle_sim.BASIS_PROP in self.bone(name) for name in before))

    def test_still_rig_stays_put(self):
        """Weightless chains on a rig that doesn't move keep their pose (no drift or spin)."""
        self.bone('hair.2').matrix_basis = Matrix.Rotation(math.radians(25), 4, 'Z')
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.advance(2.0)
        self.assert_bases(before)

    def test_hand_pose_becomes_goal(self):
        jiggle_sim.start(self.scene)
        self.advance(STEP)
        posed = Matrix.Rotation(math.radians(40), 4, 'X')
        self.bone('hair.1').matrix_basis = posed
        self.advance(5.0)
        bpy.context.view_layer.update()
        rest = self.rig.data.bones['hair.1'].matrix_local
        goal = (self.rig.matrix_world @ rest @ posed).col[2].xyz.normalized()
        now = (self.rig.matrix_world @ self.bone('hair.1').matrix).col[2].xyz.normalized()
        self.assertLess(math.degrees(goal.angle(now)), 1.0)
        jiggle_sim.stop(self.scene)
        self.assert_rest()

    def test_removed_chain_restores_its_bones(self):
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.swing()
        self.settings.jiggle_chains.remove(0)
        self.advance(STEP)
        self.assert_rest()

    def test_constrained_bone_skipped(self):
        target = bpy.data.objects.new('target', None)
        self.scene.collection.objects.link(target)
        self.bone('hair.3').constraints.new('COPY_LOCATION').target = target
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.swing()
        self.assertEqual(jiggle_sim.skipped(self.scene), 1)
        self.assert_bases({'hair.3': before['hair.3']})

    def test_load_restores_pose(self):
        before = self.bases()
        self.settings.jiggle_simulate = True
        self.swing()
        jiggle_sim.load_pre(None)
        self.assert_rest()
        self.assertFalse(self.settings.jiggle_simulate)

    def test_file_saved_while_simulating_is_restored_on_load(self):
        """A file saved mid-simulation holds jiggled poses and the stored ones: load_post restores them."""
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.swing()
        jiggle_sim._runs.clear()  # what a reload leaves: the data, not the run
        jiggle_sim.load_post(None)
        self.assert_rest()
        self.assertFalse(any(jiggle_sim.BASIS_PROP in self.bone(name) for name in before))

    def test_undo_while_simulating_keeps_running(self):
        """Ctrl+Z frees the rig's Python object: the simulation finds it again and keeps going."""
        before = self.bases()
        self.settings.jiggle_simulate = True
        self.advance(STEP)
        bpy.ops.ed.undo_push(message='simulating')
        self.row.side_stiffness = 40.0
        bpy.ops.ed.undo_push(message='stiffness')
        bpy.ops.ed.undo()
        self.scene, self.rig = bpy.context.scene, bpy.data.objects['rig']
        self.settings = self.scene.sio_character
        self.assertTrue(self.settings.jiggle_simulate)
        self.swing()  # no exception, still simulating
        self.assertIn(self.scene.name, jiggle_sim._runs)
        self.settings.jiggle_simulate = False
        self.assert_rest()

    def test_undo_back_to_before_simulate_resets_to_rest(self):
        self.bone('hair.2').matrix_basis = Matrix.Rotation(math.radians(15), 4, 'X')
        bpy.ops.ed.undo_push(message='before')
        self.settings.jiggle_simulate = True
        self.swing()
        bpy.ops.ed.undo_push(message='simulating')
        bpy.ops.ed.undo()  # back to Simulate off
        self.scene, self.rig = bpy.context.scene, bpy.data.objects['rig']
        self.assertFalse(self.scene.sio_character.jiggle_simulate)
        self.assertNotIn(self.scene.name, jiggle_sim._runs)
        self.assert_rest()

    def test_hand_rotation_moves_the_goal_by_the_users_change(self):
        """With gravity sagging the chain, a 5 degree turn by hand turns the stored pose by 5 degrees."""
        jiggle_presets.apply_preset(self.row, 'hair')  # weight 20: the chain sags
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.advance(3.0)
        turn = Matrix.Rotation(math.radians(5), 4, 'X')
        hair = self.bone('hair.1')
        hair.matrix_basis = turn @ hair.matrix_basis
        self.advance(STEP)
        goal = jiggle_sim._stored(hair)  # the target the simulation now springs toward
        np.testing.assert_allclose(np.array(goal), np.array(turn @ before['hair.1']), atol=1e-4)

    def test_keyed_rotation_leaves_location_alone(self):
        """Keys on rotation only: the bounce moves the location, which mustn't become the bone's own."""
        breast = test_jiggle.JiggleTest.add(self, 'breast.L')
        jiggle_presets.apply_preset(breast, 'breasts')
        bone = self.bone('breast.L')
        bone.rotation_mode = 'XYZ'
        for frame, degrees in ((1, 0.0), (20, 30.0)):
            bone.rotation_euler = (math.radians(degrees), 0.0, 0.0)
            bone.keyframe_insert('rotation_euler', frame=frame)
        self.scene.frame_set(1)
        jiggle_sim.start(self.scene)
        for frame in range(1, 21):
            self.rig.location.z += 0.05  # the rig keeps rising: the base lags below
            self.scene.frame_set(frame)
            self.advance(2 * STEP)
        location, rotation, _ = jiggle_sim._stored(bone).decompose()
        np.testing.assert_allclose(tuple(location), (0.0, 0.0, 0.0), atol=1e-5)
        self.assertAlmostEqual(math.degrees(rotation.to_euler('XYZ').x), 30.0, places=3)

    def test_renamed_start_bone_gets_its_pose_back(self):
        before = self.bases()
        jiggle_sim.start(self.scene)
        self.swing()
        bpy.context.view_layer.objects.active = self.rig
        bpy.ops.object.mode_set(mode='EDIT')
        self.rig.data.edit_bones['hair.1'].name = 'strand'
        bpy.ops.object.mode_set(mode='OBJECT')
        self.advance(STEP)  # the row's start bone is gone: its bones aren't simulated any more
        strand = self.bone('strand')
        self.assert_rest(('strand', 'hair.2', 'hair.3'))
        self.assertNotIn(jiggle_sim.BASIS_PROP, strand)

    def test_stall_reinitialises(self):
        """After a long hitch the chain restarts at its pose instead of carrying on its swing."""
        before = self.bases()
        self.settings.jiggle_simulate = True
        self.swing()
        jiggle_sim._runs[self.scene.name].clock = time.monotonic() - 1.0
        jiggle_sim.tick()
        self.assert_bases(before)

    def test_chain_droops_along_its_length(self):
        """The tail lies along world -Y with its bones' Z up: jiggling along the bone, its weight pulls the bone's
        length (+Y) down; jiggling along Z (Source's axis, unturned) it would stand still."""
        row = test_jiggle.JiggleTest.add(self, 'tail.1')
        row.motion, row.weight, row.use_bend_limit = 'SPRING', 200.0, False
        row.side_stiffness = row.updown_stiffness = 0.0
        row.side_damping = row.updown_damping = 5.0
        jiggle_sim.start(self.scene)
        self.advance(1.0)
        bpy.context.view_layer.update()
        length_axis = (self.rig.matrix_world @ self.bone('tail.1').matrix).col[1]
        self.assertLess(length_axis.z, -0.3)

    def test_limit_around_z_holds_in_blender_terms(self):
        """Limit Around Z (0, 30): swung both ways, the bone turns around its own Z only between 0 and 30
        degrees as Blender measures it (a flipped engine sign would keep it between -30 and 0)."""
        row = test_jiggle.JiggleTest.add(self, 'tail.1')
        row.motion, row.weight, row.use_bend_limit = 'SPRING', 0.0, False
        row.side_stiffness = row.updown_stiffness = 5.0
        row.use_side_limit, row.side_limit = True, (0.0, 30.0)
        jiggle_sim.start(self.scene)
        self.advance(STEP)
        turns = []
        for tick in range(240):
            self.rig.location.x = 0.3 * math.sin(2 * math.pi * 1.5 * tick * STEP)
            bpy.context.view_layer.update()
            self.advance(STEP)
            along = self.bone('tail.1').matrix_basis.col[1]  # the bone's Y in its rest frame
            turns.append(math.degrees(math.atan2(-along.x, along.y)))  # a turn about Z takes Y toward -X
        self.assertGreaterEqual(min(turns), -0.5)
        self.assertLessEqual(max(turns), 30.5)
        self.assertGreater(max(turns), 5.0, 'the push should swing it toward the allowed side')

    def test_toggle_property_starts_and_stops(self):
        self.settings.jiggle_simulate = True
        self.assertTrue(bpy.app.timers.is_registered(jiggle_sim.tick))
        self.settings.jiggle_simulate = False
        self.assertFalse(bpy.app.timers.is_registered(jiggle_sim.tick))


class DriverNativeTest(unittest.TestCase):
    """SourceIO's own "Jiggle the rig" on the model output stays off while Simulate runs."""
    add = test_jiggle.JiggleTest.add

    def setUp(self):
        test_jiggle.JiggleBuildTest.setUp(self)
        self.output = build_tree(self.scene).nodes[OUTPUT_NODE_NAME]

    def tearDown(self):
        jiggle_sim.stop_all()
        test_build.BuildTest.tearDown(self)

    def test_native_rig_jiggle_off_while_simulating(self):
        self.output.simulate_rig_jiggle = True
        jiggle_sim.start(self.scene)
        self.assertFalse(self.output.simulate_rig_jiggle)
        self.output.simulate_rig_jiggle = True
        jiggle_sim.advance(self.scene, STEP)
        self.assertFalse(self.output.simulate_rig_jiggle)
        jiggle_sim.stop(self.scene)
        self.assertTrue(self.output.simulate_rig_jiggle)


if __name__ == '__main__':
    unittest.main()
