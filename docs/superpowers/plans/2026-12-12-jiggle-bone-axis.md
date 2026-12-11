# Jiggle Bones Along the Blender Bone Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Jiggle bones marked "along the bone" export with their frame turned so Source's jiggle axis (+Z) runs along the Blender bone (+Y), and both simulations and the panel follow.

**Architecture:** One fixed turn `Q` (SourceIO `procedural_bones.JIGGLE_ALONG_BONE`, `Rx(−90°)`) post-multiplies the rest/pose matrix of each turned jiggle bone at SourceIO's shared choke points (`transform_capture`, the model recipe, the compiled preview pose, Jiggle the rig) and in sourceio_ui's Simulate driver. Only jiggle bones with `along_bone` turn (owner: "only affects jiggles"); other bones keep their frames, their parent-relative offsets follow from world matrices.

**Tech Stack:** Python 3.13 in Blender 5.2, numpy, mathutils; headless unittest runners.

**Spec:** `docs/superpowers/specs/2026-12-12-jiggle-bone-axis-design.md`

## Global Constraints

- `Q` columns: X = (1,0,0), Y = (0,0,−1), Z = (0,1,0) (REDxEYE's `ReorientMdlJiggle` basis); vectors to the turned basis: `(x, y, z) → (x, −z, y)`.
- `along_bone` defaults **off** (node and recipe): existing graphs and MDL rebuilds export exactly as before.
- Only bones named by a jiggle recipe with `along_bone` turn. No other bone's world frame changes.
- SourceIO work goes on the clone `C:\Cloud\Projects\Blender\SourceIO`, branch `feat/ambient-occlusion`; sourceio_ui on `feature/material-editor`. Neither pushed.
- Tests headless: SourceIO `blender -b --factory-startup --python-exit-code 1 --python C:/Cloud/Projects/Code/scratch/run_sourceio_tests.py -- C:/Cloud/Projects/Blender MODULE…`; sourceio_ui `… --python tests/run.py -- C:/Cloud/Projects/Blender [PATTERN]` (sandbox = the clone's parent, so both repos are live).

## Review Focus

1. A non-jiggle child of a turned bone (e.g. an accessory bone under a hair strand): its exported world matrix must equal its Blender rest world matrix.
2. A Procedural Bones helper, axis interpolation or aim rule whose bone, control, parent or target (or the bone's/control's Blender parent) is a turned bone: export must refuse with a message naming both, not write wrong VRD/PRC math.
3. Toggling `along_bone` must re-export meshes (export cache key), not reuse the old DMX.
4. A hitbox on a turned bone whose bounds are asymmetric in Z: the turned min/max stay ordered (min ≤ max on every axis).
5. An unmarked jiggle node (decompiled model) next to a marked one: the unmarked bone exports unchanged.

---

### Task 1: SourceIO — the flag and the turned skeleton

**Files:**
- Modify: `blender_bindings/source1/model_export/procedural_bones.py` (`JiggleBoneRecipe.along_bone: bool = False`; `JIGGLE_ALONG_BONE` 4×4 numpy constant `Q`; `turned_jiggle_bones(jiggles) -> frozenset[str]`)
- Modify: `blender_bindings/ui/export_nodes/nodes/procedural_bone_nodes.py` (node `along_bone` BoolProperty, drawn under the bone field; `recipe()` passes it)
- Modify: `blender_bindings/source1/export_graph/procedural_graph.py` (`_fill_jiggle_node` sets `node.along_bone = jiggle.along_bone`)
- Modify: `blender_bindings/source1/model_export/dmx_transform.py` (`transform_capture(capture, scale=1.0, bone_names=None, turned=())`: rig bones whose original name is in `turned` get `matrix_local @ Q`, before renaming)
- Modify: `blender_bindings/source1/export_graph/write.py` (both `transform_capture` calls pass `turned_jiggle_bones(plan.model.jiggle_bones)`; `_geometry_key` settings tuple gains `tuple(sorted(...))` of the same)
- Modify: `blender_bindings/source1/export_graph/compile.py:92` (same `turned=`)
- Test: `tests/test_procedural_bones.py` (new `JiggleAxisTests`)

**Interfaces:**
- Produces: `procedural_bones.JIGGLE_ALONG_BONE` (np.ndarray 4×4), `procedural_bones.turned_jiggle_bones(jiggles: Iterable[JiggleBoneRecipe]) -> frozenset[str]`, `JiggleBoneRecipe.along_bone`, node property `SourceIOJiggleBoneNode.along_bone`, `transform_capture(..., turned: Collection[str] = ())`.

- [ ] **Step 1: Write the failing tests** in `JiggleAxisTests`:
  - `test_q_maps_z_to_bone_y`: `JIGGLE_ALONG_BONE[:3, :3] @ (0,0,1) == (0,1,0)`, `@ (0,1,0) == (0,0,−1)`, `@ (1,0,0) == (1,0,0)`.
  - `test_turned_bones_only_along_bone`: recipes `a` (along_bone=True), `b` (False) → `{'a'}`.
  - `test_transform_capture_turns_only_marked_bones`: a `Capture` with rig bones `root` → `hair` (turned) → `bead` (not jiggle), plus `other`; after `transform_capture(capture, 2.0, {}, turned={'hair'})`: `hair.matrix_local == scaled(original) @ Q`; `root`, `bead`, `other` equal their scaled originals.
  - `test_direct_skeleton_keeps_untouched_bones_in_place` (Review Focus 1): `direct_build._skeleton` on that turned capture; rebuild world matrices from the returned locals; `bead`'s world equals its original world, `hair`'s equals original @ Q.
  - `test_along_bone_not_written_to_qc`: `render_jiggle(JiggleBoneRecipe('b', flexible=True, along_bone=True), 'b')` equals the same with `along_bone=False`.
- [ ] **Step 2: Run** `run_sourceio_tests.py -- C:/Cloud/Projects/Blender test_procedural_bones` → Expected: FAIL (`JIGGLE_ALONG_BONE` missing).
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run** the same → Expected: PASS; then `blender_tests.test_export_graph test_dmx_builder test_procedural_bones` → Expected: OK (nothing else changed).
- [ ] **Step 5: Commit** `feat(export): jiggle bones along the Blender bone (turned exported frame)`.

### Task 2: SourceIO — attachments, hitboxes, dependent rules

**Files:**
- Modify: `blender_bindings/source1/export_graph/model.py` (`collect_model`: after building the recipe, attachments and hitboxes on turned bones are converted: attachment local matrix `L` (position + QC angles) → `Q⁻¹ @ L` back to position/angles with `bone_space(None, …)`; hitbox corners `(x, −z, y)`, then elementwise min/max)
- Modify: `blender_bindings/source1/export_graph/plan.py` (`plan_model`: when any bone is turned, refuse a helper / axis interpolation / aim whose named bones or their Blender parents (via `model_armature`) are turned: `GraphBuildError("<kind> <bone>: depends on jiggle bone <name>, which is exported along its length; turn off 'Along the bone' on it or move the rule")`)
- Test: `tests/blender_tests/test_export_graph.py`

- [ ] **Step 1: Write the failing tests**:
  - `test_attachment_on_turned_jiggle_bone_keeps_its_world_place`: rig with a bone, Attachment node on it at an empty, Jiggle node `along_bone=True`; `plan_model` recipe attachment: `Q @ Matrix(position, angles)` equals the unturned recipe's matrix (within 1e-5).
  - `test_hitbox_on_turned_bone_turns_and_stays_ordered` (Review Focus 4): bounds `(−1,−2,−3)`/`(4,5,6)` → `(−1,−6,−2)`/`(4,3,5)`.
  - `test_helper_depending_on_turned_bone_is_refused` (Review Focus 2): helper whose control is the turned bone → `GraphBuildError` naming both; with `along_bone` off → plans.
  - `test_unmarked_jiggle_exports_unchanged` (Review Focus 5) and `test_turning_changes_the_geometry_key` (Review Focus 3): `_geometry_key` differs when the flag flips.
- [ ] **Step 2: Run** `blender_tests.test_export_graph` → Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → Expected: OK.
- [ ] **Step 5: Commit** `feat(export): attachments and hitboxes follow turned jiggle bones; rules depending on them refused`.

### Task 3: SourceIO — compiled preview and Jiggle the rig

**Files:**
- Modify: `blender_bindings/ui/export_nodes/compiled_preview.py` (`_Preview.__init__`: `self.turned = turned_jiggle_bones(plan.model.jiggle_bones)`; `_pose`: rest and pose of turned names `@ Q`)
- Modify: `blender_bindings/ui/export_nodes/rig_jiggle.py` (`refresh`: `self.turned` per position from the recipes; `step`: solver input `scale @ goal @ Q` for turned, result `unscale @ M @ Q⁻¹`)
- Test: `tests/blender_tests/test_export_graph.py`

- [ ] **Step 1: Write the failing tests**:
  - `test_compiled_pose_of_a_turned_bone`: `compiled_pose(bind=[R@Q], parents=[-1], rest=[R@Q], pose=[P@Q]) == P@Q` and `compiled_pose(bind=[R@Q], [-1], [R], [P]) != P@Q` (why the preview must turn both).
  - `test_rig_jiggle_swings_a_turned_bone_along_its_length`: horizontal bone (+X world), `along_bone=True`, tip_mass 200, no stiffness: after 1 s of `step`, the pose bone's Y axis (its length) points below horizontal (world Z < −0.3); with `along_bone=False` the Y axis stays horizontal (|Z| < 0.05).
- [ ] **Step 2: Run** → FAIL (second test).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `blender_tests.test_export_graph test_procedural_bones` → OK.
- [ ] **Step 5: Commit** `feat(preview): compiled preview and Jiggle the rig follow turned jiggle bones`.

### Task 4: sourceio_ui — chains along the bone, panel in Blender axes

**Files:**
- Modify: `jiggle.py` (`chain_recipes`: `along_bone=True`; `_bone_settings`: `yaw_constraint = (−b, −a)` of `side_limit`, `pitch_constraint = (−b, −a)` of `updown_limit`, `base_up_constraint = (−b, −a)` of `bounce_range_up`; `chain_problem` labels `Around Z Limit`, `Around X Limit`, `X/Y/Z Range`)
- Modify: `properties.py` (names/descriptions: side → "Around Z", updown → "Around X", bounce ranges "X Range" (left), "Z Range" (up), "Y Range" (forward, along the bone); each names the Blender axis and the QC key)
- Modify: `ui.py` (`_pair` labels `Around Z`, `Around X`; limits panel labels; bounce ranges drawn X, Y, Z)
- Modify: `build.py` (`sourceio_current` also needs `along_bone` on `SourceIOJiggleBoneNode`; message "needs master … with jiggle bones along the bone")
- Modify: `README.md`, `docs/how-it-works.md`
- Test: `tests/test_jiggle.py`

- [ ] **Step 1: Write the failing tests**: `test_recipes_are_along_the_bone` (every recipe `along_bone`); `test_limits_convert_to_engine_signs` (`side_limit (−10, 30)` → `yaw_constraint (−30, 10)`; `updown_limit (−5, 20)` → `pitch_constraint (−20, 5)`; `bounce_range_up (−1, 3)` → `base_up_constraint (−3, 1)`; left/forward unchanged); `test_build_marks_nodes_along_the_bone` (Build → every tagged node `along_bone`). Update existing assertions that pinned yaw/pitch/up values to the converted ones.
- [ ] **Step 2: Run** `tests/run.py -- C:/Cloud/Projects/Blender test_jiggle` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → OK.
- [ ] **Step 5: Commit** `feat: jiggle chains export along the bone; panel axes in Blender terms`.

### Task 5: sourceio_ui — Simulate in the turned frame

**Files:**
- Modify: `jiggle_sim.py` (`advance`: `local'_i = (Q⁻¹ if parent simulated else I) @ local_i @ Q`; results `worlds @ Q⁻¹` before write-back; `Q` from SourceIO `procedural_bones.JIGGLE_ALONG_BONE`)
- Test: `tests/test_jiggle_sim.py`

- [ ] **Step 1: Write the failing test** `test_chain_droops_along_its_length`: a chain along world +X, Spring with weight 200 and stiffness 0 (Swing would ignore weight), Simulate 1 s: the start bone's Y axis (pose `matrix`) has world Z < −0.3. Existing driver tests stay as they are.
- [ ] **Step 2: Run** `test_jiggle_sim` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `test_jiggle_sim test_jiggle` → OK.
- [ ] **Step 5: Commit** `feat: Simulate jiggles chains along the bone`.

### Task 6: Integration

- [ ] Full suites: SourceIO `blender_tests.test_export_graph test_procedural_bones test_dmx_builder test_direct_build test_smd_builder`; sourceio_ui all. Expected: OK (pre-existing `test_direct_build` path-separator failure noted, not fixed).
- [ ] Compile check (throwaway, `Code\scratch`): sourceio_ui fixture with a turned hair chain, Build, Direct Export with the built-in studiomdl → the MDL loads; its jiggle bone's compiled bind matrix equals Blender rest @ Q (scaled).
- [ ] Install: mirror the clone into the installed `SourceIO-master` and the Temp sandbox (backup first, in-use pyd moved aside), `Code\sourceio_jiggle_along_bone.patch` = `git format-patch` of Tasks 1–3 for REDxEYE.
- [ ] MEMORY.md.
