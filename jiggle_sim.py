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

import time
from dataclasses import dataclass, field
from math import acos, atan2, cos, pi, sin
from typing import Protocol

import bpy
import numpy as np
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

from .jiggle import chain_problem, chain_recipes
from .sourceio_api import sourceio_module

#: The simulated step, in seconds: the engine running at 60 fps.
SUBSTEP = 1 / 60
#: A step longer than this re-initialises every bone at its goal, as the engine does.
REINIT_GAP = 0.5
#: Most steps simulated at once: a viewport slower than the simulation gets slow motion, not a
#: spiral of ever longer catch-up steps.
MAX_STEPS = 4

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


def _cross(a, b):
    """Cross product of two 3-vectors (``np.cross`` costs ten times as much on one pair)."""
    return np.array((a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]))


def _normalized(vector):
    length = np.linalg.norm(vector)
    return vector / length if length > 1e-12 else vector


class PythonSimulator:
    """:class:`Simulator` in Python: the engine's jiggle bones on the CPU."""

    def __init__(self):
        self.rules: dict[str, dict] = {}
        self.states: dict[str, _State] = {}
        self.carry = 0.0  # time not simulated yet (less than a step)
        self.last = None  # (names, worlds) of the last step

    def reset(self, rules):
        self.rules = dict(rules)
        self.states = {name: state for name, state in self.states.items() if name in self.rules}

    def step(self, dt, frame):
        if dt > REINIT_GAP:
            self.states.clear()
            self.carry = 0.0
            worlds = self._advance(frame, None)
        else:
            self.carry += dt
            count = int((self.carry + 1e-9) // SUBSTEP)
            self.carry = max(0.0, self.carry - count * SUBSTEP)
            if count > MAX_STEPS:
                count, self.carry = MAX_STEPS, 0.0
            if count == 0:
                if self.last is not None and self.last[0] == frame.names:
                    return self.last[1]
                count = 1
            for _ in range(count):
                worlds = self._advance(frame, SUBSTEP)
        self.last = frame.names, worlds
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
            bone_left = _normalized(_cross(up, tip_forward))
            bone_up = _cross(tip_forward, bone_left)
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


# The driver: the chains of a scene's Jiggle Bones panel simulated on its rig. Before a bone is
# first written, its own pose (``matrix_basis``) is stored on it (:data:`BASIS_PROP`): the target it
# springs toward, which also marks it as simulated. When its simulation ends (Simulate off, its chain
# gone, undo to before Simulate, a file saved while simulating loaded) it goes to the rest pose
# (owner: always) and the stored pose is forgotten.
# A pose channel (location, rotation, scale) that isn't what the simulation last wrote was changed
# by the animation (the frame moved: taken as it is) or by hand (the change is applied to the goal,
# so the jiggle offset on screen doesn't become part of the bone's own pose).

#: Pose bone custom property: the bone's own ``matrix_basis`` (16 floats, row by row).
BASIS_PROP = 'sio_jiggle_basis'
#: Longest real time simulated per tick (a stalled UI doesn't fling the bones).
MAX_TICK = 0.25
#: Tolerance when comparing a basis with the one last written (stored as 32-bit floats).
_WRITTEN_TOLERANCE = 1e-5
#: Chain row properties that don't change the simulation.
_IGNORED_FIELDS = frozenset({'rna_type', 'name', 'preset', 'node_edited'})


@dataclass
class _Run:
    """A scene's simulation. The rig is kept by name: undo frees Blender's Python objects."""
    rig_name: str
    simulator: object
    native: object = None  # SourceIO's "Jiggle the rig" before Simulate, None when there is no output
    clock: float = 0.0
    frame: float = 0.0  # scene frame at the last step: a change means the animation moved
    key: object = None  # what the bones and rules were made from (:func:`_signature`)
    bones: list = field(default_factory=list)  # simulated, parents first
    goals: dict = field(default_factory=dict)  # bone -> goal basis (Matrix)
    written: dict = field(default_factory=dict)  # bone -> basis last written (Matrix)
    skipped: int = 0


_runs: dict[str, _Run] = {}


def _rig(run):
    rig = bpy.data.objects.get(run.rig_name)
    return rig if rig is not None and rig.type == 'ARMATURE' else None


def _output(settings):
    from .build import OUTPUT_NODE_NAME
    return settings.tree.nodes.get(OUTPUT_NODE_NAME) if settings.tree is not None else None


def _store(pose_bone):
    """The bone's own pose, stored on it once."""
    if BASIS_PROP not in pose_bone:
        pose_bone[BASIS_PROP] = [value for row in pose_bone.matrix_basis for value in row]


def _stored(pose_bone):
    """The stored own pose of a bone, or None."""
    stored = pose_bone.get(BASIS_PROP)
    if stored is None:
        return None
    values = list(stored)
    return Matrix([values[row * 4:row * 4 + 4] for row in range(4)])


def _rest_rig(rig, keep=(), also=()):
    """End the simulation of every bone of ``rig`` that carries a stored pose, or is in ``also``,
    but those in ``keep``: back to the rest pose (owner: always), stored pose forgotten."""
    for pose_bone in rig.pose.bones:
        if pose_bone.name not in keep and (BASIS_PROP in pose_bone or pose_bone.name in also):
            pose_bone.matrix_basis = Matrix.Identity(4)
            pose_bone.pop(BASIS_PROP, None)


def _plain(value):
    return value if isinstance(value, (str, int, float, bool)) else tuple(value)


def _signature(settings, rig) -> tuple:
    """What the simulated bones and their rules are made from: the chain rows, Scale, the rig's
    bones (names, lengths) and which pose bones constraints drive."""
    rows = tuple(tuple(_plain(getattr(row, prop.identifier)) for prop in row.bl_rna.properties
                       if prop.identifier not in _IGNORED_FIELDS)
                 for row in settings.jiggle_chains)
    bones = tuple((bone.name, bone.length) for bone in rig.data.bones)
    driven = tuple(pose_bone.name for pose_bone in rig.pose.bones
                   if any(constraint.enabled and constraint.influence > 0 for constraint in pose_bone.constraints))
    return rows, settings.model_scale, bones, driven


def _rules(settings, run, rig) -> dict:
    """Bone -> engine rule of every chain bone the rig can simulate; counts the ones skipped
    because enabled constraints drive them."""
    rule_values = sourceio_module('source1.model_export.procedural_bones').jiggle_rule_values
    rules, run.skipped = {}, 0
    for row in settings.jiggle_chains:
        if chain_problem(row, rig) is not None:
            continue
        try:
            recipes = chain_recipes(row, rig, settings.model_scale)
        except ValueError:
            continue
        for recipe in recipes:
            pose_bone = rig.pose.bones[recipe.bone]
            if any(constraint.enabled and constraint.influence > 0 for constraint in pose_bone.constraints):
                run.skipped += 1
            else:
                rules[recipe.bone] = rule_values(recipe)
    return rules


def _update_bones(settings, run, rig):
    """Follow the panel: new bones get their pose stored, every other bone of the rig carrying a
    stored pose (dropped from a chain, renamed) goes to the rest pose."""
    rules = _rules(settings, run, rig)
    _rest_rig(rig, keep=rules)
    for name in [name for name in run.goals if name not in rules]:
        del run.goals[name]
        run.written.pop(name, None)
    for name in rules:
        if name not in run.goals:
            pose_bone = rig.pose.bones[name]
            _store(pose_bone)
            run.goals[name] = pose_bone.matrix_basis.copy()
    run.bones = sorted(rules, key=lambda name: len(rig.data.bones[name].parent_recursive))
    run.simulator.reset(rules)


def start(scene) -> None:
    """Start simulating the scene's chains (nothing without a rig)."""
    settings = scene.sio_character
    if scene.name in _runs or settings.rig is None:
        return
    run = _runs[scene.name] = _Run(settings.rig.name, SIMULATOR(), clock=time.monotonic(),
                                   frame=scene.frame_current)
    output = _output(settings)
    if output is not None:  # SourceIO's own rig jiggle would write the same bones
        run.native = output.simulate_rig_jiggle
        output.simulate_rig_jiggle = False
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, first_interval=SUBSTEP)


def stop(scene) -> None:
    """Stop simulating: the bones go to the rest pose, SourceIO's "Jiggle the rig" gets its value back."""
    run = _runs.pop(scene.name, None)
    if run is not None:
        rig = _rig(run)
        if rig is not None:
            _rest_rig(rig, also=run.goals)
        output = _output(scene.sio_character)
        if output is not None and run.native is not None:
            output.simulate_rig_jiggle = run.native
    if not _runs and bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)


def stop_all() -> None:
    for name in list(_runs):
        scene = bpy.data.scenes.get(name)
        if scene is None:
            _runs.pop(name)
        else:
            stop(scene)
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)


def skipped(scene) -> int:
    """Chain bones not simulated because constraints drive them."""
    run = _runs.get(scene.name)
    return run.skipped if run is not None else 0


def _to_source(matrix, scale):
    """A Blender-unit matrix in Source units (the same transform, distances × scale)."""
    result = np.array(matrix, dtype=float)
    result[:3, 3] *= scale
    return result


def _from_source(matrix, scale):
    result = np.array(matrix, dtype=float)
    result[:3, 3] /= scale
    return Matrix(result.tolist())


def _follow(goal, written, basis, animated):
    """The goal after the pose channels of ``basis`` that differ from ``written`` changed:
    animated, as they are; by hand, by the same change."""
    written_loc, written_rot, written_scale = written.decompose()
    loc, rot, scale = basis.decompose()
    goal_loc, goal_rot, goal_scale = goal.decompose()
    if (loc - written_loc).length > _WRITTEN_TOLERANCE:
        goal_loc = loc if animated else goal_loc + (loc - written_loc)
    if rot.rotation_difference(written_rot).angle > _WRITTEN_TOLERANCE:
        goal_rot = rot if animated else (rot @ written_rot.inverted()) @ goal_rot
    if (scale - written_scale).length > _WRITTEN_TOLERANCE:
        goal_scale = scale if animated else Vector(
            g * (s / w if w else 1.0) for g, s, w in zip(goal_scale, scale, written_scale))
    return Matrix.LocRotScale(goal_loc, goal_rot, goal_scale)


def advance(scene, dt: float) -> None:
    """One driver step of ``dt`` seconds: follow the panel and the rig, take posed or keyed
    channels into the goals, simulate, write each bone's pose relative to its simulated parent."""
    run = _runs.get(scene.name)
    settings = scene.sio_character
    if run is None:
        return
    rig = _rig(run)
    if rig is None or settings.rig is None or settings.rig.name != run.rig_name:  # the rig changed or went
        stop(scene)
        start(scene)
        return
    if rig.mode == 'EDIT':
        return
    output = _output(settings)
    if output is not None and output.simulate_rig_jiggle:
        run.native = True  # turned on meanwhile: what to restore
        output.simulate_rig_jiggle = False
    key = _signature(settings, rig)
    if key != run.key:
        _update_bones(settings, run, rig)
        run.key = key
    animated, run.frame = scene.frame_current != run.frame, scene.frame_current
    if not run.bones:
        return
    scale = settings.model_scale
    pose = rig.pose.bones
    index = {name: i for i, name in enumerate(run.bones)}
    parents, local, anchor = [], [], []
    for name in run.bones:
        pose_bone, bone = pose[name], rig.data.bones[name]
        written = run.written.get(name)
        if written is not None and not _close(pose_bone.matrix_basis, written):
            run.goals[name] = _follow(run.goals[name], written, pose_bone.matrix_basis, animated)
            pose_bone[BASIS_PROP] = [value for row in run.goals[name] for value in row]
        parent = bone.parent
        rest = parent.matrix_local.inverted() @ bone.matrix_local if parent else bone.matrix_local
        parents.append(index.get(parent.name, -1) if parent else -1)
        local.append(_to_source(rest @ run.goals[name], scale))
        world = rig.matrix_world @ pose[parent.name].matrix if parent else rig.matrix_world
        anchor.append(_to_source(world, scale))
    frame = Frame(tuple(run.bones), tuple(parents), np.stack(local), np.stack(anchor))
    worlds = run.simulator.step(dt, frame)
    for i, name in enumerate(run.bones):
        bone = rig.data.bones[name]
        parent_world = worlds[parents[i]] if parents[i] >= 0 else frame.anchor[i]
        rest = bone.parent.matrix_local.inverted() @ bone.matrix_local if bone.parent else bone.matrix_local
        basis = _from_source(np.linalg.inv(parent_world @ _to_source(rest, scale)) @ worlds[i], scale)
        pose[name].matrix_basis = basis
        run.written[name] = pose[name].matrix_basis.copy()


def _close(a, b) -> bool:
    return all(abs(x - y) <= _WRITTEN_TOLERANCE for row_a, row_b in zip(a, b) for x, y in zip(row_a, row_b))


def tick():
    """Timer: advance every simulating scene by the real time since its last step."""
    now = time.monotonic()
    for name, run in list(_runs.items()):
        scene = bpy.data.scenes.get(name)
        if scene is None:
            _runs.pop(name)
            continue
        gap, run.clock = now - run.clock, now
        dt = gap if gap > REINIT_GAP else min(gap, MAX_TICK)  # a long stall re-initialises the bones
        try:
            advance(scene, dt)
        except Exception as exc:  # stop this scene rather than fail every tick
            print(f'SourceIO UI: Jiggle simulation stopped: {exc}')
            scene.sio_character.jiggle_simulate = False  # its update stops and restores
    return SUBSTEP if _runs else None


def simulate_toggled(settings, _context):
    """``jiggle_simulate``'s update."""
    (start if settings.jiggle_simulate else stop)(settings.id_data)


@persistent
def load_pre(*_args):
    """Before a file loads: stop and restore every simulation (it isn't saved running)."""
    for name in list(_runs):
        scene = bpy.data.scenes.get(name)
        if scene is not None and scene.sio_character.jiggle_simulate:
            scene.sio_character.jiggle_simulate = False
    stop_all()


@persistent
def undo_post(*_args):
    """After undo or redo: Blender's Python objects were replaced, and the restored scene may have
    Simulate off (its bones go to the rest pose) or on (the simulation picks the rig up again)."""
    for name, run in list(_runs.items()):
        scene, rig = bpy.data.scenes.get(name), _rig(run)
        if scene is None or rig is None:
            del _runs[name]
        elif not scene.sio_character.jiggle_simulate:
            _rest_rig(rig, also=run.goals)
            del _runs[name]
        else:
            run.goals = {bone: _stored(rig.pose.bones[bone]) or rig.pose.bones[bone].matrix_basis.copy()
                         for bone in run.goals if bone in rig.pose.bones}
            run.written = {bone: rig.pose.bones[bone].matrix_basis.copy() for bone in run.goals}
            run.key = None
    for scene in bpy.data.scenes:
        if scene.sio_character.jiggle_simulate and scene.name not in _runs:
            start(scene)  # redone back to Simulate on
    if not _runs and bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)


@persistent
def load_post(*_args):
    """After a file loads: the bones of a file saved while simulating go to the rest pose."""
    for scene in bpy.data.scenes:
        settings = scene.sio_character
        if settings.jiggle_simulate:
            settings.jiggle_simulate = False  # no run: its update only unregisters
    for obj in bpy.data.objects:
        if obj.type == 'ARMATURE' and obj.pose is not None:
            _rest_rig(obj)


_HANDLERS = ((bpy.app.handlers.load_pre, load_pre), (bpy.app.handlers.load_post, load_post),
             (bpy.app.handlers.undo_post, undo_post), (bpy.app.handlers.redo_post, undo_post))


def register():
    for handlers, handler in _HANDLERS:
        handlers.append(handler)


def unregister():
    stop_all()
    for handlers, handler in _HANDLERS:
        if handler in handlers:
            handlers.remove(handler)
