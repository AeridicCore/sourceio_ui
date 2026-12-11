# Jiggle Simulation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Simulate toggle in the Jiggle Bones panel that jiggles the chains live on Blender's rig with a Python port of Valve's jiggle code, behind an interface an HLMV-backed simulator can replace.

**Architecture:** `jiggle_sim.py` holds the `Simulator` interface, `PythonSimulator` (port of `jigglebones.cpp` without boing, pure numpy) and the driver (timer, goal/pose bookkeeping, write-back, HLMV flag). `properties.py` gets the toggle; `ui.py` draws it.

**Tech Stack:** Blender 5.2 Python, numpy, SourceIO `procedural_bones.jiggle_rule_values` (recipe → engine rule fields, angles in radians, flags), headless unittest via `tests/run.py`.

**Spec:** `docs/superpowers/specs/2026-12-12-jiggle-simulation-design.md` (read *Decided after the builder check*). Engine reference: `C:/Cloud/Projects/Code/jigglebones_ref.cpp` (Source SDK 2013).

## Global Constraints

- Tests headless: `"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" -b --factory-startup --python-exit-code 1 --python tests/run.py -- C:/Users/aerid/AppData/Local/Temp/scb_sandbox <pattern>`.
- Engine frame: columns left = X, up = Y, forward = Z of the bone's world matrix; tip = base + length · Z. Source units = Blender units × `settings.model_scale`. Gravity world −Z.
- Rules come from `jiggle_rule_values(recipe)` (flags bits: 1 flexible, 2 rigid, 4 yaw, 8 pitch, 16 angle, 32 length, 64 base spring).
- No undo pushes, no writes the panel ⇄ node sync reacts to; writes to pose bones only.
- Commit per task with `git commit -- <paths>`.

## Review Focus

- Simulate on, then the file is saved and reopened, or another file is loaded: the jiggle bones get their own pose back. → Task 2 `test_load_restores_pose`.
- A jiggle bone posed by hand or keyed while simulating: it swings toward the new pose instead of snapping back. → Task 2 `test_hand_pose_becomes_goal`.
- A chain row deleted, its start bone renamed, or the rig changed in Model Setup while simulating: no traceback, removed bones get their pose back. → Task 2 `test_removed_chain_restores_its_bones`.
- A large frame hitch (several seconds): no explosion, the state re-initialises. → Task 1 `test_long_gap_reinitialises`.
- A bone driven by constraints: skipped and counted, pose untouched. → Task 2 `test_constrained_bone_skipped`.

---

### Task 1: The simulator

**Files:** Create `jiggle_sim.py` (simulator part). Test: `tests/test_jiggle_sim.py`.

**Interfaces (produced):**
- `class Simulator(Protocol)`: `reset(rules: dict[str, dict]) -> None` (bones keep their state when still present; new bones start at their goal); `step(dt: float, frame: Frame) -> np.ndarray` (world matrices `(n, 4, 4)`, Source units, in `frame.names` order).
- `@dataclass(frozen=True) class Frame`: `names: tuple[str, ...]` (parent first), `parents: tuple[int, ...]` (index into `names`, −1 when the parent isn't simulated), `local: np.ndarray (n,4,4)` (animated pose relative to the parent, Source units), `anchor: np.ndarray (n,4,4)` (world matrix of the parent for `parents[i] == -1`, else unused).
- `class PythonSimulator(Simulator)`: goal world of bone i = (simulated world of parent or anchor) @ local[i]; bones with a rule are jiggled (`jigglebones.cpp` `BuildJiggleTransformations` minus boing and the framerate cut-off), others pass the goal through. `step` splits `dt` into sub-steps of at most `1/60`; `dt > 0.5` re-initialises every bone at its goal (the engine's `timeTolerance`).
- `SUBSTEP = 1/60`, `REINIT_GAP = 0.5`.

- [ ] **Step 1: Failing tests** (`tests/test_jiggle_sim.py`, pure numpy; rules built with `jiggle_rule_values(JiggleBoneRecipe(...))`; one bone of length 10 at the origin, forward +Z, unless stated):
  - `test_flexible_settles_back_to_goal`: flexible (stiffness 100, damping 5); step once at the goal, then rotate the goal 30° about X and step 0.2 s → forward lags behind the goal (angle > 5°); step 5 s more → forward within 0.5° of the goal.
  - `test_length_stays_fixed`: flexible, after any step, `|tip − base| == length` (tip = base + length · forward) and the matrix columns are orthonormal.
  - `test_angle_limit_holds`: flexible + angle 20°, goal flipped 90° in one step → angle(forward, goal forward) ≤ 20° + 1e-3 after every sub-step of 1 s.
  - `test_yaw_limit_holds`: flexible + yaw (−10°, 10°), goal jerked sideways (translate base fast along +X) → `atan2(local x, local z)` of the tip within ±10° (+1e-3).
  - `test_rigid_hangs_under_gravity`: rigid, tip_mass 200, goal forward +X → after 5 s forward · (0,0,−1) > 0.95 (with damping only through the angle limit off: rigid has no damping; assert after 5 s that the time-average of forward.z over the last second < −0.5 instead if it swings).
  - `test_base_spring_stays_in_range`: base spring only (stiffness 50, ranges ±2 on all axes), goal base jumps 10 units along +X → base offset in goal axes within ±2 (+1e-3) at every step, and the rotation equals the goal's.
  - `test_child_follows_jiggled_parent`: two bones (parent flexible, child no rule, local = translate 10 along Z) → child world == parent simulated world @ local.
  - `test_long_gap_reinitialises`: flexible, displaced → `step(3.0)` returns exactly the goal.
- [ ] **Step 2: Run** `... test_jiggle_sim`. Expected: ImportError.
- [ ] **Step 3: Implement** in `jiggle_sim.py`. State per bone: tip pos/vel, base pos/vel, base last pos. Port order: tip flex (gravity, flexible springs or along spring, Euler integrate, yaw then pitch clip with `tipVel = 0`, angle limit, length constraint with along-velocity removal, matrix from forward and goal up: `left = up_goal × forward`, `up = forward × left`), then base spring (gravity, spring, integrate, clamp in goal axes with friction terms added to next step's accel, velocity fix-up, `boneMX = goal` when neither flexible nor rigid, base position into column 3).
- [ ] **Step 4: Run** `test_jiggle_sim`. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "feat: Python port of Source's jiggle bone simulation" -- jiggle_sim.py tests/test_jiggle_sim.py`

### Task 2: Driver, toggle, panel

**Files:** Modify `jiggle_sim.py` (driver), `properties.py` (`SCB_Settings.jiggle_simulate: BoolProperty(name='Simulate', update=...)`), `ui.py` (`SCB_PT_jiggle`: toggle row at the top with icon `FORCE_HARMONIC`; when on, a line `f'{n} bones skipped: driven by constraints'` if any), `__init__.py` (register/unregister the driver: load_pre handler, timer removal), README + `docs/how-it-works.md` rows. Test: `tests/test_jiggle_sim.py` (class `DriverTest`, fixture as `test_jiggle.JiggleTest.setUp` with the chain rows set to rig `settings.rig`).

**Interfaces:**
- `jiggle_sim.start(scene)`, `jiggle_sim.stop(scene)` (restore), `jiggle_sim.advance(scene, dt)` (one driver step; the timer calls it with real elapsed time capped at 0.25 s), `jiggle_sim.skipped(scene) -> int`.
- `SIMULATOR = PythonSimulator` (module constant: the one place option A swaps in `HlmvSimulator`).
- Stored goal basis: pose bone custom property `'sio_jiggle_basis'` (16 floats) written at start, removed at stop; the last written basis kept in memory per bone.
- Bones simulated: every bone of every row's `chain_recipes` (rows with a problem skipped) without enabled constraints, plus nothing else; frame anchors = rig world @ evaluated parent pose matrix.
- HLMV flag: the generated tree's output node (`build.OUTPUT_NODE_NAME`) `compiled_preview_jiggle`; its value at start stored in memory, forced False each `advance`, restored at `stop`.

- [ ] **Step 1: Failing tests:**
  - `test_start_stop_restores_pose`: set a pose on `hair.2`, start, move the rig object 0.5 along X, `advance` 10 × 1/60 → `hair.3`'s world matrix differs from its goal; stop → every jiggle bone's `matrix_basis` equals what it was before start and no `sio_jiggle_basis` property is left.
  - `test_hand_pose_becomes_goal`: start, advance, set `hair.1.matrix_basis` to a 40° rotation, advance 5 s in 1/60 steps → `hair.1` world forward within 1° of the posed goal; stop → `hair.1.matrix_basis` is the 40° pose (the new goal is kept).
  - `test_removed_chain_restores_its_bones`: start, advance, remove the row, advance → its bones' bases are back to their stored values; no exception.
  - `test_constrained_bone_skipped`: add a Copy Location constraint on `hair.3`, start → `skipped(scene) == 1` and `hair.3.matrix_basis` untouched after advancing.
  - `test_hlmv_flag_off_while_simulating`: build the tree (as `test_jiggle.JiggleBuildTest`), set the output's `compiled_preview_jiggle = True`, start → False; set True again, advance → False; stop → True.
  - `test_load_restores_pose`: start, advance, call the load_pre handler → pose restored and `settings.jiggle_simulate` False.
  - `test_toggle_property_starts_and_stops`: `settings.jiggle_simulate = True` registers the timer; False unregisters it and restores.
  - Extend `test_jiggle.JiggleUiTest.test_panel_draws_every_section` to expect `'jiggle_simulate'` drawn.
- [ ] **Step 2: Run** `test_jiggle_sim`, `test_jiggle`. Expected: the new tests fail.
- [ ] **Step 3: Implement** the driver as the interfaces above; write-back `basis = (parent_world_sim_blender @ parent_rest⁻¹ @ rest)⁻¹ @ world_blender` (Source units → Blender units by `/ scale` on translations), from the simulator's own matrices, never from `pose_bone.matrix` of a bone written this step.
- [ ] **Step 4: Run** `test_jiggle_sim`, `test_jiggle`, then the whole suite once. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "feat: Simulate jiggle bones live on the rig" -- jiggle_sim.py properties.py ui.py __init__.py README.md docs/how-it-works.md tests/test_jiggle_sim.py tests/test_jiggle.py`
