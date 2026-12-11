# Jiggle bones along the Blender bone: design

## Intent

Source's jiggle code (SFM runs the CS:GO branch, `Code\refs\jigglebones\csgo.cpp`) puts a jiggle
bone's tip on the bone's local **+Z**; its sideways swing (yaw) turns about the bone's **Y**, its
up/down swing (pitch) about **X**. SourceIO exports every bone with its Blender rest frame unchanged,
and a Blender bone runs along its **Y**. So a chain built in Blender jiggles badly in SFM: its tip sticks
out sideways, "Side" twists the bone about its own length, nothing swings it about Z. The owner wants
SourceIO's export to compensate, so a Blender bone jiggles along its length, and the Jiggle Bones panel
to name what it does in Blender's axes. Simulate must show the same motion as SFM.

## Goals

- A jiggle bone marked "along the bone" exports with its frame turned so the engine's +Z is the
  Blender bone's +Y. Every path writing that bone's frame turns it the same way.
- Simulate (sourceio_ui) and Jiggle the rig (SourceIO) simulate in the turned frame.
- The Jiggle Bones panel names its axes in Blender bone terms.

## Non-goals / anti-goals

- Changing decompiled Valve models: their bones already carry Source frames (the importer keeps them,
  `mdl44/import_mdl.py:53-62`). Turning those would break working jiggle bones. Anti-goal.
- Changing any bone that isn't a marked jiggle bone.

## Constraints

- SourceIO is REDxEYE's add-on: the change goes to the clone's `feat/ambient-occlusion` branch and a
  patch for him; default behaviour of existing files must not change.
- Blender 5.2, headless tests in both repos.

## Approaches

1. **Turn the exported frame of marked jiggle bones (picked, owner's call).** One fixed rotation
   `Q = Rx(−90°)` post-multiplies the bone's rest matrix in every export path: engine left = Blender
   +X, up = Blender −Z, forward = Blender +Y. Skin weights are by name and meshes are in model space,
   so nothing else changes. Natural motion in SFM; one rule in a handful of places.
2. Relabel only (Side = twist about Y). Rejected by the owner: the motion stays unnatural.
3. Ask users to build bones with Z along the hair. Not possible with bone roll; rejected.

## The rule

`along_bone` (BoolProperty, default **off**) on SourceIO's Jiggle bone node, carried on
`JiggleBoneRecipe.along_bone`. Off keeps today's export for existing files and MDL rebuilds
(`procedural_graph.add_jiggle_nodes` leaves it off). sourceio_ui's Build turns it on for every
chain node. One SourceIO function gives a bone's exported rest frame:
`export_rest(matrix_local, turned) = matrix_local @ Q` when the bone is turned, else unchanged.
A pose matrix (armature space) turns the same way: `pose @ Q`.

## Where the turn applies (SourceIO)

| Place | What changes |
|---|---|
| `dmx_capture._rig_snapshot` (feeds DMX, SMD, Direct Export, Direct Export's idle) | turned bones' `matrix_local @ Q`; children's locals follow (computed from world matrices) |
| `capture_geometry` and its callers (`write.py`, `compile.py`) | take the turned bone names (`plan`: jiggle recipes with `along_bone`) |
| `export_cache` fingerprint | includes the turned bone names, so toggling re-exports |
| `export_graph/model.bone_space` (attachments, eyeballs) | the bone's exported frame |
| `procedural_graph` rest bones (VRD helpers whose control or parent is a turned bone) | the exported frame |
| `compiled_preview._pose` (HLMV and GPU previews) | rest and pose of turned bones `@ Q`, so `bind @ inv(rest) @ pose` stays right |
| `rig_jiggle._RigJiggle.step` (Jiggle the rig) | goals `@ Q` into the solver, results `@ Q⁻¹` back |
| `$hbox` on a turned bone (Hitbox node bounds, "in bone space") | corners to the turned basis `(x, −z, y)`, min/max re-sorted on the flipped axis (as REDxEYE's `ReorientMdlJiggle`) |

## REDxEYE's reference: studiomdl_v2 `src/hlmv/mdl/mdl_jiggle_axis.cpp`

His HLMV jiggle panel has a per-bone "Preview +Y forward" (`JiggleSimulation::SetYForward`: the rule's
length axis is the bone's +Y) and, on Save, `ReorientMdlJiggle` rebakes +Y as +Z in the compiled MDL.
Its basis is `X=(1,0,0), Y=(0,0,−1), Z=(0,1,0)`: the same `Q = Rx(−90°)` as here. It turns the bone's
local rotation (`q * rotation`), its children's (`invRotation * q`, positions `(x, −z, y)`), the bone's
`poseToBone`, attachments, hitboxes, mouth, eyeballs and src-bone transforms on that bone, and rewrites
animation tracks. Differences:

- **When:** his rewrites a compiled MDL afterwards (the tool for a finished model without its
  sources); this turns the frames before studiomdl compiles, so studiomdl derives `poseToBone`,
  animations and the bone tables itself, every compile path (QC, Direct Export) gets it with no extra
  step, and none of his refused layouts (IK chains, included models, compressed Euler tracks) apply.
- **Simulation:** pylib's `JiggleSimulation` doesn't expose `SetYForward` (`studiomdl.pyi`: `reset`,
  `set_rule`, `solve` only), so the drivers turn the goal frames themselves (`@ Q`), the same math.
  Using `set_y_forward` instead is a drop-in once pylib exposes it.
- SourceIO writes no `$mouth`, `$definebone` src-bone transforms, bone controllers or bone flex
  drivers, so those parts of his have no counterpart here.

## sourceio_ui

- Build sets `along_bone` on every chain node it makes; the live sync keeps it on.
- `jiggle_sim`: the simulated frame of every chain bone is turned (`@ Q`), results turned back.
- Panel and tooltips name Blender bone axes (the stored properties keep their identifiers):

  | Today | Becomes | Recipe field |
  |---|---|---|
  | Side (stiffness, damping, friction, bounciness, limit) | **Around Z** | yaw_*; limit (a, b) → yaw (−b, −a) |
  | Up/Down (same) | **Around X** | pitch_*; limit (a, b) → pitch (−b, −a) |
  | Bounce Left Range | **X Range** | left_constraint as is |
  | Bounce Up Range | **Z Range** | up_constraint (a, b) → (−b, −a) |
  | Bounce Forward Range | **Y Range** (along the bone) | forward_constraint as is |

  Signs follow from `Q`: a positive turn about Z takes the tail (+Y) toward −X while yaw is toward
  left = +X; a positive turn about X takes +Y toward +Z while pitch is toward up = −Z.
- Auto-Mirror is unchanged: an X mirror turns over rotations about Z and the X range (today's
  `side_limit`, `bounce_range_left`), and keeps X rotations, Y and Z ranges.
- Bounciness about Z stays "no effect in SFM" (yaw_bounce); friction/bounce semantics as documented.

## Verification

- SourceIO: a turned bone's DMX/SMD/Direct Export joint equals `matrix_local @ Q`, its child's local
  follows, an unmarked node exports as before; compiled preview of a turned bone poses like Blender;
  Jiggle the rig swings a turned chain along the bone; existing SourceIO tests pass.
- sourceio_ui: a hanging chain under Simulate bends about the bone's X and Z (not twisting about Y);
  limit and range sign conversions; Build sets `along_bone`; full suite.
- A compile of a turned chain with the built-in studiomdl succeeds.

## Calls made after the builder check

- Every sourceio_ui chain is an along-the-bone chain: Build and the live sync set `along_bone` on every
  chain node (an existing file switches on its next sync), and `chain_recipes` always converts the panel's
  Blender-axis values. "Existing files unchanged" holds for SourceIO graphs sourceio_ui doesn't manage.
- `build.sourceio_current` also requires `along_bone` on the Jiggle bone node; without it the panel asks
  to update SourceIO, like the other feature gates.
- Not turned: `dmx_capture.rest_world_matrix` (bone-parented meshes are written in model space, weighted
  by bone name, so the frame doesn't matter); `rig_graph` foot/heel attachments (biped feet, never jiggle
  bones); `scene_objects.attach_to_bone` (places Blender empties on import, not an export path).

## Left to the builder

Exact function and argument names, how the turned names reach `bone_space` and the procedural graph,
test fixtures.
