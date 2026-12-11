# Jiggle Bones Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Jiggle Bones panel (between Procedural Bones and Build) whose chain rows, set from presets and a few plain controls, become SourceIO Jiggle bone nodes on Build and stay in sync with them live.

**Architecture:** Chain rows (`SCB_JiggleChain`) on `scene.sio_character`; a new `jiggle.py` turns a row into SourceIO `JiggleBoneRecipe`s (chain walk, length, tip falloff, sections) and writes them into tagged nodes; Build makes the nodes; `sync.py` gets one more entry beside Model Setup; `stale.py` one more part.

**Tech Stack:** Blender 5.2 Python add-on (`sourceio_ui`), SourceIO (`procedural_bones.JiggleBoneRecipe`, `procedural_graph._fill_jiggle_node`, `SourceIOJiggleBoneNode.recipe()`), unittest run headless by `tests/run.py`.

**Spec:** `docs/superpowers/specs/2026-12-12-jiggle-bones-design.md`

## Global Constraints

- Run every test headless: `"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" -b --factory-startup --python-exit-code 1 --python tests/run.py -- C:/Users/aerid/AppData/Local/Temp/scb_sandbox <pattern>` from `C:/Cloud/Projects/Blender/sourceio_ui` (owner: headless unless absolutely necessary).
- Values are Source units and degrees, as the QC; studiomdl doesn't apply `$scale` to them. Degree properties are plain floats (not `subtype='ANGLE'`).
- Stiffness and damping properties: `min=0.0, max=1000.0` (studiomdl clamps, `JiggleBoneRecipe` rejects outside).
- Every value property's description ends with its QC field, e.g. `'… (yaw_stiffness)'`.
- New properties only; no existing identifier changes (saved files).
- Writes into the tree run inside `build._updates_paused(tree)`.
- Recipes name Blender bones (SourceIO maps them through the bone table), like helpers.
- Commit per task with `git commit -- <paths>` (other work is uncommitted in this repo: README.md, build.py, ui.py, docs/how-it-works.md, tests/test_build.py belong to the packaging change; never stage them wholesale).

## Review Focus

- A start bone renamed or deleted after the row was made: panel shows the error, Build refuses with the chain named, sync skips that chain (no traceback in the timer). → Task 1 `test_missing_start_bone`, Task 3 `test_missing_bone_skips_chain`.
- Motion Off with Bounce off (the only invalid combination the panel can make): flagged in the panel, Build refuses, sync never writes it. → Task 1 `test_off_without_bounce_invalid`, Task 2 `test_build_refuses_off_without_bounce`.
- Two rows covering the same bone, or a chain running into a Procedural Bones helper: Build refuses naming both. → Task 2 `test_build_refuses_overlap`, `test_build_refuses_helper_overlap`.
- A preset applied to a row whose nodes were edited in the graph: the row's values change, the nodes stay edited until Reset to Panel. → Task 3 `test_preset_on_edited_chain_keeps_nodes`.
- Model Setup Scale changed after Build: lengths follow live without a Build. → Task 3 `test_scale_change_updates_length`.

---

### Task 1: Chain rows, chain walk, recipes, presets

**Files:**
- Modify: `properties.py` (new `SCB_JiggleChain` before `SCB_Settings`; `SCB_Settings.jiggle_chains`, `jiggle_index`; add to `classes` before `SCB_Settings`)
- Create: `jiggle.py`
- Create: `jiggle_presets.py`
- Test: `tests/test_jiggle.py`

**Interfaces:**
- Produces (`properties.SCB_JiggleChain`, identifiers fixed):
  `uid` (str, hidden), `start_bone` (str), `preset` (str, last preset applied), `motion` (enum `SPRING`/`SWING`/`OFF`, default `SPRING`), `bounce` (bool),
  `side_stiffness`, `updown_stiffness` (default 100), `side_damping`, `updown_damping` (default 0), `weight` (tip_mass, default 0, min 0), `looser_tip` (0..1, `subtype='FACTOR'`, default 0),
  `use_bend_limit` + `bend_limit` (0..180, default 45), `use_side_limit` + `side_limit`, `use_updown_limit` + `updown_limit` (size-2 float, -180..180, default (-30, 30)),
  `side_friction`, `updown_friction`, `side_bounciness`, `updown_bounciness` (min 0, default 0),
  `allow_stretch` (bool), `stretch_stiffness` (default 100), `stretch_damping` (default 0),
  `bounce_stiffness` (default 100), `bounce_damping` (default 0), `bounce_mass` (min 0, default 0), `bounce_range_left`/`_up`/`_forward` (size-2 float, default (-100, 100)), `bounce_friction_left`/`_up`/`_forward` (min 0, default 0),
  `node_edited` (bool, hidden).
  Defaults equal studiomdl's (`JIGGLE_DEFAULTS`).
- Produces (`jiggle.py`):
  - `JIGGLE_TAG = 'sio_jiggle'` (node custom property: the row's `uid`)
  - `chain_bones(rig, start: str) -> tuple[list[str], str | None]`: bone names from `start` down while a bone has exactly one child; second item is the stop note (`'stops at X: 2 children'`), `None` at a leaf. Raises `ValueError(f"{start}: no such bone in {rig.name}")`.
  - `chain_problem(row, rig) -> str | None`: why the row can't make recipes (missing rig, empty or missing start bone, Motion Off without Bounce), else `None`.
  - `chain_recipes(row, rig, scale: float) -> tuple[JiggleBoneRecipe, ...]`: raises `ValueError` with `chain_problem`'s text.
  - `new_uid() -> str` (`uuid.uuid4().hex`).
- Produces (`jiggle_presets.py`): `PRESETS = {key: (label, {field: value})}`, `ITEMS` (Phong Warp's shape), `apply_preset(row, key)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_jiggle.py`. Fixture: `fixtures.make_scene()`, then in Edit mode add under `root`: `hair.1 → hair.2 → hair.3` (each 0.1 long), `tail.1 → tail.2 → {tail.3a, tail.3b}`, `breast.L` (0.05). `scan_scene`, scale 39.37.

```python
def test_chain_walk(self):
    self.assertEqual(jiggle.chain_bones(self.rig, 'hair.1'), (['hair.1', 'hair.2', 'hair.3'], None))
def test_chain_stops_at_split(self):
    bones, note = jiggle.chain_bones(self.rig, 'tail.1')
    self.assertEqual(bones, ['tail.1', 'tail.2'])
    self.assertEqual(note, 'stops at tail.2: 2 children')
def test_missing_start_bone(self):
    row = self.add('nope')
    self.assertIn('nope', jiggle.chain_problem(row, self.rig))
    with self.assertRaises(ValueError):
        jiggle.chain_recipes(row, self.rig, 39.37)
def test_length_is_source_units(self):
    recipes = jiggle.chain_recipes(self.add('hair.1'), self.rig, 39.37)
    self.assertAlmostEqual(recipes[0].length, 0.1 * 39.37, places=4)
def test_looser_tip(self):
    row = self.add('hair.1'); row.side_stiffness = row.updown_stiffness = 100; row.looser_tip = 0.5
    self.assertEqual([round(r.yaw_stiffness, 4) for r in jiggle.chain_recipes(row, self.rig, 39.37)], [100, 75, 50])
def test_motion_sections(self):
    row = self.add('hair.1'); row.motion = 'SWING'; row.side_stiffness = 10
    first = jiggle.chain_recipes(row, self.rig, 39.37)[0]
    self.assertTrue(first.rigid); self.assertFalse(first.flexible); self.assertEqual(first.yaw_stiffness, 100)  # not written
def test_bounce_on_start_bone_only(self):
    row = self.add('hair.1'); row.bounce = True
    self.assertEqual([r.base_spring for r in jiggle.chain_recipes(row, self.rig, 39.37)], [True, False, False])
def test_off_without_bounce_invalid(self):
    row = self.add('breast.L'); row.motion = 'OFF'
    self.assertIsNotNone(jiggle.chain_problem(row, self.rig))
    row.bounce = True
    self.assertEqual(len(jiggle.chain_recipes(row, self.rig, 39.37)), 1)
def test_every_preset_makes_valid_recipes(self):
    for key in jiggle_presets.PRESETS:
        row = self.add('hair.1'); jiggle_presets.apply_preset(row, key)
        self.assertTrue(jiggle.chain_recipes(row, self.rig, 39.37), key)
        self.assertEqual(row.preset, key)
def test_preset_resets_unlisted_fields(self):
    row = self.add('hair.1'); row.allow_stretch = True
    jiggle_presets.apply_preset(row, 'hair')
    self.assertFalse(row.allow_stretch)
```
(`self.add(start)` adds a row with `uid=jiggle.new_uid()` and `start_bone=start`.)

- [ ] **Step 2: Run** `... tests/run.py -- <sandbox> test_jiggle`. Expected: ImportError on `sourceio_ui.jiggle`.

- [ ] **Step 3: Implement** the property group, `jiggle.py`, `jiggle_presets.py`.
  - Field mapping (recipe ← row): Spring → `flexible`; Swing → `rigid`; Spring/Swing → `length`, `tip_mass=weight`, limits (`angle_constraint` if `use_bend_limit`, `yaw_constraint`/`pitch_constraint` if `use_side_limit`/`use_updown_limit`), `yaw/pitch_friction`, `yaw/pitch_bounce`; Spring only → yaw/pitch stiffness × falloff, yaw/pitch damping, and when `allow_stretch`: `allow_length_flex`, `along_stiffness` × falloff, `along_damping`; Bounce on the start bone → `base_spring` and every `bounce_*` field. Anything else stays at the recipe default.
  - Falloff for bone `i` of `n`: `1 - looser_tip * i / (n - 1)` (`n == 1`: 1).
  - Motion Off: the start bone only, base spring only.
  - `apply_preset`: `property_unset` every field except `uid`, `start_bone`, `node_edited`; then set the preset's fields and `row.preset = key`.
  - Presets (starting values; owner tunes later):

| key | label | fields |
|---|---|---|
| hair | Hair | SPRING; stiffness 60/60; damping 6/6; weight 20; looser_tip 0.5; bend 40 |
| ponytail | Ponytail | SPRING; 40/40; 4/4; weight 40; looser_tip 0.6; bend 60 |
| ears | Ears | SPRING; 150/150; 12/12; weight 0; looser_tip 0.2; bend 20 |
| tail | Tail | SPRING; 70/70; 5/5; weight 10; looser_tip 0.6; bend 70 |
| cloth | Cloth | SPRING; 40/40; 10/10; weight 30; looser_tip 0.3; bend 45 |
| breasts | Breasts | OFF; bounce; bounce stiffness 80, damping 8, mass 10; ranges ±1.5 on all three |
| dangling | Dangling | SWING; weight 60; bend 50; side/updown friction 5 |

  ("bend N" = `use_bend_limit=True, bend_limit=N`.)

- [ ] **Step 4: Run** `test_jiggle`. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "feat: jiggle chain rows, chain walk, recipes and presets" -- properties.py jiggle.py jiggle_presets.py tests/test_jiggle.py`

### Task 2: Build makes the nodes; stale warning; Build's confirm

**Files:**
- Modify: `build.py` (`_plan_jiggles`, `_build_jiggles`, calls in `build_tree` beside the helpers; `SCB_OT_Build.invoke` count; `execute` clears `node_edited`)
- Modify: `stale.py` (`'Jiggle Bones'` part, after `'Procedural Bones'`)
- Test: `tests/test_jiggle.py` (class `JiggleBuildTest`, fixture as `test_build.BuildTest.setUp` plus Task 1's bones)

**Interfaces:**
- Consumes: `jiggle.chain_recipes`, `jiggle.chain_bones`, `jiggle.JIGGLE_TAG`.
- Produces: `jiggle.write_chain(nodes: list, row, rig, scale) -> None` (fills existing nodes from `chain_recipes`, matched by `node.bone`, via SourceIO's `procedural_graph._fill_jiggle_node`; a comment `shortcut: private SourceIO helper, ask REDxEYE for a public one when it changes`); `jiggle.chain_nodes(tree, uid) -> list` (nodes tagged `uid`, in chain order).
- `_plan_jiggles(settings) -> tuple[tuple[row, tuple[JiggleBoneRecipe, ...]], ...]`, raising `PlanError` with:
  - `f'Jiggle Bones: {start}: {problem}'` for `chain_problem`;
  - `f'Jiggle Bones: {bone} is in the chains of {a} and {b}'`;
  - `f'Jiggle Bones: {bone} is also a Procedural Bones helper'`.
  Each recipe also passes `JiggleBoneRecipe`'s own validation (it's built through it).

- [ ] **Step 1: Write the failing tests:**
  - `test_build_makes_linked_nodes`: hair chain (preset hair) + breasts row on `breast.L` (preset breasts); `build_tree`; 4 `SourceIOJiggleBoneNode`s, each linked into the output's `Procedural bones` socket, tagged with its row's uid; `plan_model(output)` jiggle recipes equal `chain_recipes` of the rows (compare bone and `flexible/rigid/base_spring` and `round(length, 3)`).
  - `test_build_refuses_off_without_bounce`, `test_build_refuses_overlap` (rows on `hair.1` and `hair.2`), `test_build_refuses_helper_overlap` (a helper row with `bone='hair.2'`): `assertRaisesRegex(PlanError, …)` with the messages above.
  - `test_stale_after_start_bone_change`: build, change `start_bone` to `tail.1` → `'Jiggle Bones' in stale.changed_parts(settings)`; a slider change (`side_stiffness`) → not in it.
  - `test_build_clears_node_edited`: set `node_edited`, run `bpy.ops.sio_character.build('EXEC_DEFAULT')` → False.

- [ ] **Step 2: Run** `test_jiggle`. Expected: the new tests fail (no jiggle nodes).
- [ ] **Step 3: Implement.** Nodes go below the helper nodes (`y = -800 - 300 * len(helpers) - 700 * index`, x 1200), linked after the helpers through the existing `_link_in_order` on `Procedural bones` (one call with both lists); move the SFM rig's y below them. Stale signature per row: `(uid, start_bone, tuple(chain_bones names) or the error text, motion == 'OFF')`. Rest lengths are left out (deviation from the spec): Task 3 syncs them live (the rig's Armature update marks the scene), so a stale entry for them would warn about nodes that are already current. `invoke`'s count adds rows with `node_edited`; message stays one sentence: `f'{edited} materials or jiggle chains have edits made in the nodes; Build Nodes replaces them'`.
- [ ] **Step 4: Run** `test_jiggle`, `test_build`, `test_stale`, `test_procedural`. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "feat: Build makes jiggle bone nodes from the chain rows" -- build.py stale.py jiggle.py tests/test_jiggle.py` — **build.py carries the uncommitted packaging change**: commit that first if the owner agreed, else stage only the jiggle hunks (`git add -p build.py`).

### Task 3: Live sync

**Files:**
- Modify: `sync.py` (`JIGGLE = 'jiggle'` key beside `MODEL`; `jiggle_signature(settings)`, `jiggle_node_signature(tree)`, `_take_jiggle`, `_sync_jiggle`, `take_jiggle(settings)` public; `tick` runs `_sync_jiggle` after `_sync_model` with the same try/print; `snapshot` takes it and on `reconcile` writes every chain not `node_edited`; `mark` notes the scene with no materials when the update is the rig's Armature data)
- Modify: `jiggle.py` (`reset_chain`)
- Test: `tests/test_jiggle.py` (class `JiggleSyncTest`, `setUp` = `JiggleBuildTest.setUp` + `build_tree` + `sync.snapshot`; reuse `test_sync.SyncTest.settle`)

**Interfaces:**
- `jiggle_signature(settings) -> dict[uid, tuple]`: per row `chain_recipes(...)` or the problem text, plus `settings.model_scale`.
- `jiggle_node_signature(tree) -> dict[uid, tuple]`: per tagged node `(node.name, node.recipe())`, or the `ValueError` text.
- `_sync_jiggle(scene, settings) -> bool` (settled, like `_sync_model`): panel uids changed → `write_chain` for rows not `node_edited` and without a problem; node uids changed → `row.node_edited = True` (before the panel writes, so a hand edit is never overwritten); both → both rules, print `'SourceIO UI: Jiggle Bones: nodes and panel both changed; edited chains kept'` when any chain is in both.
- `jiggle.reset_chain(settings, row) -> None`: `write_chain` + `node_edited = False`; the operator (Task 4) calls it then `sync.take_jiggle(settings)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_panel_edit_reaches_nodes`: `row.side_stiffness = 30`; settle → the start node's `yaw_stiffness == 30`.
  - `test_node_edit_flags_chain`: start node `yaw_damping = 9`; settle → `row.node_edited`; then `row.side_damping = 1`; settle → node still 9.
  - `test_reset_to_panel`: after the above, `reset_chain` + `take_jiggle` → node `yaw_damping == row.side_damping`, flag clear, a further settle writes nothing (`counting`-style: node unchanged).
  - `test_scale_change_updates_length`: `settings.model_scale = 1.0`; settle → start node `length` ≈ 0.1.
  - `test_missing_bone_skips_chain`: rename `hair.1` in Edit mode; settle prints no traceback and nodes keep their values.
  - `test_preset_on_edited_chain_keeps_nodes`: flag chain by a node edit, `apply_preset(row, 'ears')`, settle → nodes unchanged.
  - `test_undo_snapshot_writes_unedited_chains`: change `row.side_stiffness` without settling, `sync.snapshot(settings, reconcile=True)` → node holds the panel value.

- [ ] **Step 2: Run** `test_jiggle`. Expected: the new tests fail.
- [ ] **Step 3: Implement** as the interfaces above; writes inside `build._updates_paused(tree)`.
- [ ] **Step 4: Run** `test_jiggle`, `test_sync`, `test_links`. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "feat: jiggle chains sync live into their nodes" -- sync.py jiggle.py tests/test_jiggle.py`

### Task 4: Panel, operators, docs

**Files:**
- Modify: `ui.py` (`SCB_UL_jiggle_chains`, `SCB_PT_jiggle` between `SCB_PT_procedural` and `SCB_PT_build` in `classes`, operators `SCB_OT_JiggleEdit` (`sio_character.jiggle_edit`, action ADD/REMOVE), `SCB_OT_JigglePreset` (`sio_character.jiggle_preset`, `preset` enum from `jiggle_presets.ITEMS`), `SCB_OT_JiggleReset` (`sio_character.jiggle_reset`))
- Modify: `README.md`, `docs/how-it-works.md` (one row each, the existing table style)
- Test: `tests/test_jiggle.py` (class `JiggleUiTest`)

**Interfaces:**
- ADD: new row, `uid=new_uid()`, `start_bone` = the rig's active bone when the rig is the active object (Pose or Edit mode), else empty; applies preset `hair`; becomes active. REMOVE: active row.
- Panel layout as the spec's sketch: list (name = start bone, preset label, bone count); Start Bone (`prop_search` on `rig.data.bones`) + preset menu (`operator_menu_enum`); the bone line (`'hair.1 → hair.3 (3 bones)'`, the stop note, `'Bounce only: start bone'` for Motion Off, or the problem as `ERROR`); `motion` expanded; `bounce`; Stiffness and Damping as Side/Up-Down pairs; Weight; Looser Tip; `layout.panel` drop-downs Limits, Stretch (active only when Spring), Bounce (active only when `bounce`); when `node_edited`: `'Edited in nodes: Build Nodes or Reset to Panel overwrites them'` with the Reset button. No rig → `'Pick the rig in Model Setup'` and nothing else.
- Every value change marks the scene for sync (`sync.mark(context.scene)` in the operators; property edits reach it through the depsgraph handler as today).

- [ ] **Step 1: Write the failing tests:** `test_add_takes_active_bone` (rig active, Pose mode, active bone `tail.1` → row start `tail.1`, preset `hair`); `test_preset_operator` (`bpy.ops.sio_character.jiggle_preset(preset='ears')` → `row.preset == 'ears'`); `test_panel_order` (`SCB_PT_jiggle` comes after `SCB_PT_procedural` and before `SCB_PT_build` in `ui.classes`).
- [ ] **Step 2: Run** `test_jiggle`. Expected: the new tests fail.
- [ ] **Step 3: Implement** the panel and operators; docs rows: *Jiggle Bones — chains of `$jigglebone` from presets; edits reach the nodes live; adding, removing or re-rooting a chain needs Build Nodes.*
- [ ] **Step 4: Run** the whole suite once: `... tests/run.py -- <sandbox>`. Expected: everything passes except the known pre-existing failures, if any (list them).
- [ ] **Step 5: Commit** `git commit -m "feat: Jiggle Bones panel" -- ui.py tests/test_jiggle.py` plus README.md and docs/how-it-works.md hunks (both carry the packaging change: same rule as Task 2).
- [ ] **Step 6: Visual check (needs GUI, owner's call).** Headless can't draw panels; ask the owner before opening Blender with a window, or let them look.
