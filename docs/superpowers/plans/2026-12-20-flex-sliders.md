# Flex Sliders and Panel Mutes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Flexes panel lists every SFM slider with a live slider (mirrored to every mesh with the key) and a
panel-only mute that keeps the flex out of Build and SourceIO's export.

**Architecture:** `flex_plan.plan_flex` learns panel mutes (`muted` controller names) and reports the
`(object, shape)` pairs to mute for a SourceIO run. New `flex_rows.py` keeps `settings.flexes` in step with
the shape keys and holds the run-time mute context. UI: a UIList in `SCB_PT_flexes`.

**Tech Stack:** Blender 5.2 Python (bpy), headless unittest runner `tests/run.py`.

**Spec:** `docs/superpowers/specs/2026-12-20-flex-sliders-design.md`

## Global Constraints

- No drivers; sliders write `ShapeKey.value` directly on every non-Skip mesh with the key.
- Panel mutes never change a mesh's `ShapeKey.mute` outside a SourceIO run; the run restores every
  key's mute exactly (also on error).
- Mesh-muted keys keep today's behaviour (`to_mute`, no row).
- Slider range: soft 0..1, hard −10..10.

## Review Focus

- A key already muted on the mesh must stay muted after a run (restore = previous value, not False).
- A SourceIO error inside the run must still restore mutes (`try/finally`).
- Renaming a shape key: row list refreshes; the renamed row starts unmuted.
- Controller renamed by `identifier` (`Key 1` → `Key_1`): slider must find the key by its source name.
- Muting a stereo stem also drops the one-sided correctives (`Smile.L_JawOpen`).

---

### Task 1: Panel mutes in the flex plan

**Files:** Modify `flex_plan.py`; Test `tests/test_flex_plan.py`

**Interfaces:**
- Produces: `plan_flex(meshes, muted: frozenset[str] = frozenset()) -> FlexPlan`; new field
  `FlexPlan.run_mutes: tuple[tuple[str, str], ...]` (panel-skipped keys not muted on the mesh);
  `FlexPlan.sources: tuple[tuple[str, str], ...]` (controller → source shape name or stereo stem).

- [ ] Tests: `test_panel_mute_drops_mono_controller` (JawOpen muted: no JawOpen controller/rule,
  `run_mutes == (('head','JawOpen'), ('head','Smile.L_JawOpen'), ('head','Smile.R_JawOpen'))` — correctives
  of a muted part go too), `test_panel_mute_drops_stereo_pair` (Smile muted: Smile.L/R and both sided
  correctives in run_mutes, JawOpen stays), `test_panel_mute_skips_mesh_muted_keys` (key muted on mesh is
  not in run_mutes, still in to_mute logic unchanged), `test_sources_map_renamed_controller`
  (`Key 1` → `('Key_1', 'Key 1')`).
- [ ] Implement: plan once without panel mutes; collect shape names of rules whose controller (or any
  factor/driver, `left_`/`right_` stripped for stereo controllers) is muted; plan again with those names
  skipped (not added to `to_mute`).
- [ ] Run `tests/run.py -- SANDBOX test_flex_plan`: PASS.

### Task 2: Flex rows, sliders, run mutes, Build/stale/UI wiring, docs

**Files:** Create `flex_rows.py`; Modify `properties.py` (`SCB_FlexRow`, `settings.flexes`,
`flex_index`), `scan.py` (`scene_flex_plan`, Scan refreshes rows), `procedural.py` (`_on_update` calls
`flex_rows.refresh_if_changed`), `build.py`, `stale.py`, `ui.py` (`SCB_UL_flexes`, panel, Run wraps
`flex_rows.muted_for_run`), `__init__.py` if registration lists modules, README, how-it-works.
Test `tests/test_flex_rows.py`.

**Interfaces:**
- Consumes: Task 1.
- Produces: `scan.scene_flex_plan(settings) -> FlexPlan` (panel mutes applied; replaces every
  `plan_flex(mesh_shapes(...))` call); `flex_rows.refresh(settings) -> None`;
  `flex_rows.refresh_if_changed(scene) -> bool`; `flex_rows.muted_for_run(settings)` context manager;
  `flex_rows.row_info(settings, row) -> tuple[list[str], list[str]]` (meshes, correctives).
- `SCB_FlexRow`: `name`, `shape` (source name / stem), `stereo`, `mute`; get/set floats `value`, `left`,
  `right`.

- [ ] Tests: rows from the fixture are `BodyCurvy`, `JawOpen`, `Smile`(stereo) (Belly mesh-muted: none);
  mute survives refresh; `value` set on BodyCurvy writes body + shirt; `left` writes only `Smile.L`;
  `muted_for_run` mutes JawOpen + its correctives inside and restores after (also after an exception),
  leaving body's `Belly` muted; Build with Smile muted makes no stereo rule; stale marks Flexes after a
  panel mute; `row_info` for JawOpen lists `Smile.L_JawOpen (ReVAmped_head_x)`.
- [ ] Implement, run `test_flex_rows`, `test_flex_plan`, `test_build`, `test_stale`: PASS.
- [ ] Full suite once at the end.
