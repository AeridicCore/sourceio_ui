"""Jiggle simulation: Source's jiggle bones, live on the rig, for tuning the Jiggle Bones chains.

A :class:`Simulator` turns the animated pose of the jiggle chains into the jiggled world matrices,
in Source units. :class:`PythonSimulator` ports Valve's ``CJiggleBones::BuildJiggleTransformations``
(Source SDK 2013 ``public/jigglebones.cpp``) without ``is_boing`` and without the 20 fps cut-off
(it depends on the machine running Blender, not on the model): every bone keeps a tip and a base
point integrated with Euler steps of at most :data:`SUBSTEP`. The engine's frame is the bone's
matrix with columns left = X, up = Y, forward = Z, the tip at base + length · forward, gravity along
world −Z. Friction and bounce at the yaw and pitch limits are not applied: Valve removed them
("was causing simulation blowups"); the tip's velocity is zeroed at a limit instead.

Option A (SourceIO's HLMV simulating, Blender reading the jiggled bones back) implements the same
:class:`Simulator` and replaces :data:`SIMULATOR`.
"""

from dataclasses import dataclass, field
from math import acos, atan2, ceil, cos, pi, sin
from typing import Protocol

import numpy as np

#: Longest simulated step, in seconds: the engine running at 60 fps.
SUBSTEP = 1 / 60
#: A step longer than this re-initialises every bone at its goal, as the engine does.
REINIT_GAP = 0.5
#: Shortest step the engine integrates.
_MIN_STEP = 0.001

_FLEXIBLE, _RIGID, _YAW, _PITCH, _ANGLE, _LENGTH, _BASE = 1, 2, 4, 8, 16, 32, 64


@dataclass(frozen=True)
class Frame:
    """The animated pose of the simulated bones, parents first, in Source units."""
    names: tuple[str, ...]
    parents: tuple[int, ...]  # index into names, -1 when the parent isn't simulated
    local: np.ndarray  # (n, 4, 4) animated pose relative to the parent
    anchor: np.ndarray  # (n, 4, 4) world matrix of the parent where parents[i] == -1


class Simulator(Protocol):
    def reset(self, rules: dict[str, dict]) -> None:
        """Use ``rules`` (bone → ``jiggle_rule_values``); bones still present keep their state."""

    def step(self, dt: float, frame: Frame) -> np.ndarray:
        """Advance ``dt`` seconds; the world matrices ``(n, 4, 4)`` of ``frame.names``."""


@dataclass
class _State:
    tip_pos: np.ndarray
    base_pos: np.ndarray
    tip_vel: np.ndarray = field(default_factory=lambda: np.zeros(3))
    base_vel: np.ndarray = field(default_factory=lambda: np.zeros(3))
    base_accel: np.ndarray = field(default_factory=lambda: np.zeros(3))  # friction carries to the next step
    base_last: np.ndarray = None

    def __post_init__(self):
        if self.base_last is None:
            self.base_last = self.base_pos.copy()


def _axes(goal):
    """The goal's left, up and forward unit vectors, base position and column scales."""
    scales = np.linalg.norm(goal[:3, :3], axis=0)
    rotation = goal[:3, :3] / scales
    return rotation[:, 0], rotation[:, 1], rotation[:, 2], goal[:3, 3].copy(), scales


def _normalized(vector):
    length = np.linalg.norm(vector)
    return vector / length if length > 1e-12 else vector


class PythonSimulator:
    """:class:`Simulator` in Python: the engine's jiggle bones on the CPU."""

    def __init__(self):
        self.rules: dict[str, dict] = {}
        self.states: dict[str, _State] = {}

    def reset(self, rules):
        self.rules = dict(rules)
        self.states = {name: state for name, state in self.states.items() if name in self.rules}

    def step(self, dt, frame):
        if dt > REINIT_GAP:
            self.states.clear()
            return self._advance(frame, None)
        count = max(1, ceil(dt / SUBSTEP - 1e-9))
        sub = max(dt / count, _MIN_STEP)
        for _ in range(count):
            worlds = self._advance(frame, sub)
        return worlds

    def _advance(self, frame, dt):
        """One step of every bone, parents first (``dt`` None: place new bones at their goal only)."""
        worlds = np.empty((len(frame.names), 4, 4))
        for index, name in enumerate(frame.names):
            parent = frame.parents[index]
            goal = (worlds[parent] if parent >= 0 else frame.anchor[index]) @ frame.local[index]
            rule = self.rules.get(name)
            worlds[index] = goal if rule is None else self._jiggle(name, rule, goal, dt)
        return worlds

    def _jiggle(self, name, rule, goal, dt):
        left, up, forward, base, scales = _axes(goal)
        length = rule['length']
        goal_tip = base + length * forward
        state = self.states.get(name)
        if state is None:
            state = self.states[name] = _State(goal_tip.copy(), base.copy())
        if dt is None:
            return goal
        flags = int(rule['flags'])
        bone = goal.copy()
        if flags & (_FLEXIBLE | _RIGID):
            tip_accel = np.array((0.0, 0.0, -rule['tip_mass']))
            if flags & _FLEXIBLE:
                error = goal_tip - state.tip_pos
                vel = state.tip_vel
                yaw = rule['yaw_stiffness'] * (left @ error) - rule['yaw_damping'] * (left @ vel)
                pitch = rule['pitch_stiffness'] * (up @ error) - rule['pitch_damping'] * (up @ vel)
                tip_accel += yaw * left + pitch * up
                if not flags & _LENGTH:
                    tip_accel += (rule['along_stiffness'] * (forward @ error)
                                  - rule['along_damping'] * (forward @ vel)) * forward
            state.tip_vel = state.tip_vel + tip_accel * dt
            state.tip_pos = state.tip_pos + state.tip_vel * dt
            if flags & (_YAW | _PITCH):
                self._limit_yaw_pitch(state, rule, flags, left, up, forward, base)
            tip_forward = _normalized(state.tip_pos - base)
            if flags & _ANGLE:
                dot = float(np.clip(tip_forward @ forward, -1.0, 1.0))
                between = acos(dot)
                if dot < 0.0:
                    between = 2.0 * pi - between  # as the engine computes it
                if between > rule['angle_limit']:
                    delta = _normalized(goal_tip - state.tip_pos)
                    state.tip_pos = goal_tip - length * sin(rule['angle_limit']) * delta
                    tip_forward = _normalized(state.tip_pos - base)
            if flags & _LENGTH:
                state.tip_pos = base + length * tip_forward
                state.tip_vel = state.tip_vel - (state.tip_vel @ tip_forward) * tip_forward
            bone_left = _normalized(np.cross(up, tip_forward))
            bone_up = np.cross(tip_forward, bone_left)
            bone[:3, :3] = np.column_stack((bone_left, bone_up, tip_forward)) * scales
            bone[:3, 3] = base
        if flags & _BASE:
            self._base_spring(state, rule, left, up, forward, base, dt)
            bone[:3, 3] = state.base_pos
        return bone

    @staticmethod
    def _limit_yaw_pitch(state, rule, flags, left, up, forward, base):
        """Clip the tip to the yaw (left-forward plane) and pitch (up-forward plane) limits."""
        along = state.tip_pos - base
        if flags & _YAW:
            yaw = atan2(left @ along, forward @ along)
            limit = rule['min_yaw'] if yaw < rule['min_yaw'] else rule['max_yaw'] if yaw > rule['max_yaw'] else None
            if limit is not None:
                c, s = cos(limit), sin(limit)
                limit_forward = s * left + c * forward
                state.tip_pos = base + (up @ along) * up + (limit_forward @ along) * limit_forward
                state.tip_vel = np.zeros(3)
                along = state.tip_pos - base
        if flags & _PITCH:
            pitch = atan2(up @ along, forward @ along)
            limit = (rule['min_pitch'] if pitch < rule['min_pitch']
                     else rule['max_pitch'] if pitch > rule['max_pitch'] else None)
            if limit is not None:
                c, s = cos(limit), sin(limit)
                limit_forward = s * up + c * forward
                state.tip_pos = base + (left @ along) * left + (limit_forward @ along) * limit_forward
                state.tip_vel = np.zeros(3)

    @staticmethod
    def _base_spring(state, rule, left, up, forward, base, dt):
        """The bone's base on its own spring, clamped to its ranges in the goal's axes."""
        accel = state.base_accel + np.array((0.0, 0.0, -rule['base_mass']))
        accel += rule['base_stiffness'] * (base - state.base_pos) - rule['base_damping'] * state.base_vel
        state.base_vel = state.base_vel + accel * dt
        state.base_pos = state.base_pos + state.base_vel * dt
        state.base_accel = np.zeros(3)
        error = state.base_pos - base
        local = np.array((left @ error, up @ error, forward @ error))
        velocity = np.array((left @ state.base_vel, up @ state.base_vel, forward @ state.base_vel))
        axes = (left, up, forward)
        for axis, side in enumerate(('left', 'up', 'forward')):
            low, high = rule[f'base_min_{side}'], rule[f'base_max_{side}']
            if low <= local[axis] <= high:
                continue
            local[axis] = min(max(local[axis], low), high)
            others = [k for k in range(3) if k != axis]
            state.base_accel -= rule[f'base_{side}_friction'] * sum(velocity[k] * axes[k] for k in others)
        state.base_pos = base + local[0] * left + local[1] * up + local[2] * forward
        state.base_vel = (state.base_pos - state.base_last) / dt
        state.base_last = state.base_pos.copy()


#: The simulator the driver uses; option A swaps in an HLMV-backed one here.
SIMULATOR = PythonSimulator
