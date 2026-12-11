"""Jiggle simulation: the Python port of Source's jiggle bones, and the driver on the rig."""

import math
import unittest

import numpy as np

from SourceIO.blender_bindings.source1.model_export.procedural_bones import JiggleBoneRecipe, jiggle_rule_values
from sourceio_ui import jiggle_sim
from sourceio_ui.jiggle_sim import Frame, PythonSimulator

LENGTH = 10.0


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
        simulator = PythonSimulator()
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
            np.testing.assert_allclose(world[:3, :3].T @ world[:3, :3], np.eye(3), atol=1e-6)
            np.testing.assert_allclose(world[:3, 3], (20, 0, 0), atol=1e-6)  # the base stays at the goal's
            # the simulated tip, which drives the next swing, stays one bone length out
            self.assertAlmostEqual(np.linalg.norm(simulator.states['b'].tip_pos - world[:3, 3]), LENGTH, places=6)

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

    def test_rigid_hangs_under_gravity(self):
        simulator = self.simulator(rigid=True, tip_mass=200.0)
        goal = rotation('Y', 90)  # forward along +X
        simulator.step(1 / 60, one_bone(goal))
        later = self.run_for(simulator, goal, 2.0)[60:]
        self.assertLess(np.mean([world[2, 2] for world in later]), -0.4)  # swinging below the base

    def test_base_spring_stays_in_range(self):
        simulator = self.simulator(base_spring=True, base_stiffness=50.0, base_left_constraint=(-2.0, 2.0),
                                   base_up_constraint=(-2.0, 2.0), base_forward_constraint=(-2.0, 2.0))
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = translation(x=10.0)
        for world in self.run_for(simulator, goal, 1.0):
            self.assertTrue(np.all(np.abs(world[:3, 3] - goal[:3, 3]) <= 2.0 + 1e-3))
            np.testing.assert_allclose(world[:3, :3], goal[:3, :3], atol=1e-9)

    def test_child_follows_jiggled_parent(self):
        simulator = PythonSimulator()
        simulator.reset({'parent': rule(flexible=True)})
        local = np.stack([np.eye(4), translation(z=LENGTH)])
        frame = Frame(('parent', 'child'), (-1, 0), local, np.stack([np.eye(4), np.eye(4)]))
        simulator.step(1 / 60, frame)
        moved = Frame(frame.names, frame.parents, local, np.stack([rotation('X', 40), np.eye(4)]))
        worlds = simulator.step(0.1, moved)
        np.testing.assert_allclose(worlds[1], worlds[0] @ local[1], atol=1e-9)

    def test_long_gap_reinitialises(self):
        simulator = self.simulator(flexible=True)
        simulator.step(1 / 60, one_bone(np.eye(4)))
        goal = rotation('X', 60)
        simulator.step(1 / 60, one_bone(goal))
        np.testing.assert_allclose(simulator.step(3.0, one_bone(goal))[0], goal, atol=1e-9)


if __name__ == '__main__':
    unittest.main()
