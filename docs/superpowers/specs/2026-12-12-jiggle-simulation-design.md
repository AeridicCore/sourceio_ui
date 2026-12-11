# Jiggle simulation: tune jiggle bones live on the rig

## Intent

Owner (2026-12-12): tuning jiggle chains needs to see them move. SourceIO's compiled preview
already runs Valve's jiggle code in HLMV, but only after Build and a compile, and it moves the
compiled model, not Blender's bones. Add a **Simulate** toggle to the Jiggle Bones panel that
makes the chains jiggle live in the viewport on Blender's own rig, read straight from the panel
(no Build, no compile).

Owner picked option B for now: a Python port of Valve's `jigglebones.cpp` on Blender's pose bones.
Option A (HLMV simulates, Blender reads the jiggled bones back) needs REDxEYE to expose the
simulated bone matrices from SourceIO's HLMV viewer; the design lays the groundwork so A replaces B
without touching the rest.

## Goals

- One toggle; while on, every valid chain row jiggles in the 3D view, about 60 steps a second of
  real time, reacting to posing, playback and moving the rig object.
- Panel edits take effect on the next step (recipes come from `jiggle.chain_recipes`).
- Same behaviour as the engine for what the panel writes: `is_flexible`, `is_rigid`, angle / yaw /
  pitch constraints with friction and bounce, length constraint and `allow_length_flex`,
  `has_base_spring` with its ranges and friction, `tip_mass` / `base_mass` gravity.
- Turning it off (or loading a file, or the add-on unregistering) puts the jiggle bones' own pose
  values back as they were.

## Non-goals

- `is_boing` (not in SourceIO's recipe; SFM support unconfirmed, see the owner note below).
- Rendering or baking the jiggle (it runs on wall-clock time, like HLMV's).
- Simulating rows with a problem (`chain_problem`): they're skipped, the panel already says why.

## Anti-goals

- Losing the user's pose or keyframes on the jiggle bones.
- An undo step or a sync write per simulation step.
- Double jiggle: HLMV's own simulation on top of an already jiggled pose.

## Constraints

- Engine reference: Valve `src/public/jigglebones.cpp` (Source SDK 2013). Bones are processed
  parent before child; each jiggle bone's goal is its animated transform under its (already
  jiggled) parent; the simulation runs in world space, gravity along world −Z.
- Units: recipes are Source units and degrees; Blender world × Model Setup's Scale = Source units.
- Blender only updates a child's `pose_bone.matrix` after the depsgraph evaluates: pose values are
  computed from matrices kept by the simulation, never by reading back a just-written parent.
- Writes from a timer don't make undo steps; they must not trigger the panel ⇄ node sync (pose
  changes mark nothing there today; keep it so).

## Approaches (owner picked B, groundwork for A)

- **B, picked:** port the flexible/rigid/constraint/base-spring parts of `jigglebones.cpp` to
  Python (numpy/mathutils), run it on the rig's pose bones from a timer.
- **A, later:** send the pose to SourceIO's HLMV viewer with jiggle on, `advance()`, read the bone
  matrices back (needs a new pylib getter from REDxEYE).
- Both behind one interface (below), so the timer, pose bookkeeping and writing are shared.

## Design

### Interface (`jiggle_sim.py`)

```
class Simulator(Protocol):
    def reset(self, recipes, scale) -> None        # new chains/values: keep state of bones still present
    def step(self, dt, goals: dict[bone, Matrix]) -> dict[bone, Matrix]   # world-space, Source units
```
`PythonSimulator` (B) keeps per-bone state (tip position/velocity, base position/velocity, last
goal). A later `HlmvSimulator` implements the same two calls. A module constant picks the class.

### Driver (`jiggle_sim.py`)

- **Simulate** (`settings.jiggle_simulate`, a scene property, shown at the top of the Jiggle Bones
  panel as a toggle with the harmonic icon) starts/stops a timer (`1/60` s; step = real elapsed
  time capped at 0.1 s, as SourceIO's HLMV stepping).
- Start: store each jiggle bone's `matrix_basis` on the bone's pose channel (custom property, so a
  saved file can still restore it), then simulate.
- Each step: recipes from the panel rows (rows with a problem skipped); goals = the rig's world
  matrix @ the bone's animated pose (stored basis, or the keyed value when animated) under its
  simulated parent; `Simulator.step`; write each bone's `matrix_basis` from the result relative to
  its simulated parent.
- Stop (toggle off, file load, unregister, rig changed or deleted): restore the stored bases,
  remove the custom properties, stop the timer.
- While on, HLMV's own jiggle on SourceIO's compiled preview is turned off (`compiled_preview_jiggle`
  false) and restored when Simulate stops.

### Owner note on `is_boing`

Not added: it exists in the Source SDK 2013 / TF2 branch, but SFM support is unconfirmed and
neither SourceIO's recipe nor its bundled compiler has it. If the owner confirms SFM's
`studiomdl.exe` and client accept it, it goes into the QC route and this simulation as a follow-up.

### Decided after the builder check

- **Axes (engine + SourceIO export):** the engine's goal frame is the exported bone's matrix with
  columns left = X, up = Y, forward = Z, tip = base + `length` · Z (`jigglebones.cpp`).
  SourceIO exports each joint with Blender's rest-bone frame (`dmx_capture.py`,
  `bone.matrix_local`), so in SFM the jiggle tip lies along the Blender bone's local **Z** (its
  roll axis), not along the bone (Y). The simulation copies that exactly, so what the owner tunes
  is what SFM does. [INFERENCE from code; not seen in SFM.]
- **Goal and posing:** goal world = simulated parent world @ (parent rest⁻¹ @ rest) @ the bone's
  goal basis. The goal basis is the bone's `matrix_basis` as the user or the animation sets it:
  each step, a basis that differs from the one the simulation last wrote is a new goal (posing by
  hand and keyframes both land there); otherwise the stored goal stays.
- **Constraints:** bones with enabled constraints are skipped (their constraints would override
  the written pose), and the panel says how many (`rig_deform` in the owner's files has none on
  hair, tail, ear and breast bones; the Rigify `rig`'s DEF bones are Copy Transforms).
- **Stepping:** real elapsed time cut into sub-steps of at most 1/60 s (the engine at 60 fps), so
  a slow viewport doesn't trip the engine's 20 fps cut-off (`cl_jiggle_bone_framerate_cutoff`,
  which depends on the machine, not the model); a gap over 0.5 s re-initialises the state, as the
  engine does; at most 0.25 s is simulated per tick.
- **Space and gravity:** world space, like the engine and like SourceIO's preview (which keeps model
  space at the rig's first placement, so moving the rig moves the bones the same way). Gravity is
  world −Z.
- **HLMV flag:** the generated tree's model output's *Simulate jiggle bones*
  (`compiled_preview_jiggle`): stored and set off at start, forced off each step if turned on,
  restored at stop. It isn't a model link, so the panel ⇄ node sync ignores it.
- **Friction and bounce at the yaw/pitch limits:** Valve removed them in 2010 (`tipVel.Zero()`
  at a limit, "was causing simulation blowups"); the port matches, so those sliders do nothing
  in the simulation, and [INFERENCE] in SFM. Reported to the owner, UI unchanged.

## Left to the builder

- Data layout of the per-bone state; numpy vs mathutils.
- How "animated pose" is read when the bone is keyed (evaluating the action at the current frame,
  or reading `matrix_basis` after Blender applied the fcurves before the step).
- Tests: the simulator against hand-checked cases (a flexible bone springs back toward its goal and
  settles; angle/yaw/pitch limits hold; length stays fixed without stretch; base spring stays in
  its range; gravity pulls a rigid bone down), the driver (pose restored on stop and on reload,
  no undo steps, HLMV jiggle off while simulating), the panel toggle drawing.
