# SourceIO Character Builder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Blender 5.2 extension that scans a rigged character scene into editable lists and builds a complete SourceIO "model definition" node tree from them.

**Architecture:** Two pure, bpy-free planners (`flex_plan.py` for shape keys → controllers/rules, `model_plan.py` for `$model`/`$bodygroup` resolution and naming) carry all tricky rules and are unit-tested. `scan.py` fills a scene PropertyGroup from the scene; `build.py` turns that PropertyGroup plus the two plans into SourceIO nodes; `ui.py` is the sidebar. The add-on only *uses* SourceIO node types and operators.

**Tech Stack:** Blender 5.2 Python API (Python 3.13), SourceIO master ≥ `44e2cf0`, `unittest` run inside headless Blender.

**Spec:** `docs/superpowers/specs/2026-11-27-character-builder-design.md`

## Global Constraints

- Repo root (also the Python package): `C:/Cloud/Projects/Blender/sourceio_character_builder/`. Package name `sourceio_character_builder`; all internal imports relative (it installs as `bl_ext.user_default.sourceio_character_builder`).
- Extension manifest: `schema_version = "1.0.0"`, `id = "sourceio_character_builder"`, `version = "0.1.0"`, `name = "SourceIO Character Builder"`, `type = "add-on"`, `blender_version_min = "5.2.0"`, `license = ["SPDX:MIT"]` (matches SourceIO).
- SourceIO target: master at `211908e` (cloned at `$TEMP/sourceio_master`); requires muted-key omission from `44e2cf0`. Never import SourceIO private helpers except `build_graph.plan_model` (tests only).
- Defaults: `model_scale = 39.37`; `geometry_format = 'DMX'`; `compiler_backend = 'BUILTIN'`.
- Naming: VMT `"<material_dir>/<mat.name>.vmt"`; VTF `vtf_name = "<material_dir>/<mat.name>.vtf"` (base), `"<material_dir>/<mat.name>_n.vtf"` (normal); solid image `"<mat.name>_solid"`, 32×32.
- Generated tree name: `"SFM character - <scene.name>"`.
- Flex: divider keys match `^\s*=+.*=+\s*$`; a name muted on any exported mesh is skipped on all; controller names are SourceIO's `_identifier` rule: `re.sub(r"[^A-Za-z0-9_]", "_", name.strip())`, prefixed `_` if it starts with a digit. HLMV limit 128, counted as mono + 2×stereo.
- Docstrings on every module/class/public function; code as if bundled with Blender (AGENTS.md).

## Test harness (used by every task)

All tests run in headless Blender with SourceIO master loaded from a sandbox, never the user's install:

```bash
SANDBOX="$TEMP/scb_sandbox"   # contains SourceIO/ (copy of $TEMP/sourceio_master)
"/c/Program Files/Blender Foundation/Blender 5.2/blender.exe" -b --factory-startup \
  --python-exit-code 1 --python tests/run.py -- "$SANDBOX" [pattern]
```

`tests/run.py` (Task 1) inserts `$SANDBOX` and the repo's parent dir into `sys.path`, calls `SourceIO.register()` and `sourceio_character_builder.register()`, then runs `unittest` discovery over `tests/test_*.py` (optional pattern = test module glob) and exits non-zero on failure. Expected success output ends with `OK`.

## Review Focus

1. **Eye-like material names that aren't eyes.** `eyelashes` is on the head; only `eyeball*`/`eye` tokens may mark a mesh Skip. Test in Task 3: head mesh with `eyelashes` stays `MODEL`.
2. **One name in conflicting roles across meshes.** `X` mono on one mesh and an `X.L`/`X.R` pair on another → one controller name used two ways. Expect a clear `PlanError`, not a SourceIO crash mid-build. Test in Task 1.
3. **Re-scan after the user edited rows.** Rows for objects/materials that still exist keep `role`, `entry_name`, `switch_to`, `shader` and image overrides. Rows whose datablock is gone disappear. Test in Task 3.
4. **Rebuild idempotence.** Building twice leaves exactly one generated tree, one inner flex tree and no orphan `_solid` images. Test in Task 4.
5. **Bodygroup target removed.** `switch_to` names a row that became `SKIP` or `MODEL` → Build refuses with the row name. Test in Task 2.

---

### Task 1: Repo scaffold, test runner, flex planner

**Files:**
- Create: `blender_manifest.toml`, `__init__.py` (register/unregister stubs iterating a `classes` tuple, empty for now), `flex_plan.py`, `tests/run.py`, `tests/test_flex_plan.py`, `.gitignore` (`__pycache__/`)
- Run once: `git init` in repo root; prepare `$TEMP/scb_sandbox/SourceIO` as a copy of `$TEMP/sourceio_master`

**Interfaces:**
- Produces (`flex_plan.py`, no bpy):
  - `class PlanError(ValueError)`
  - `@dataclass(frozen=True) class MeshShapes: object_name: str; shapes: tuple[tuple[str, bool], ...]` — `(shape_name, muted)`, Basis excluded, in key order
  - `@dataclass(frozen=True) class Controller: name: str; stereo: bool`
  - `@dataclass(frozen=True) class ShapeRule: object_name: str; shape: str; controller: str`
  - `@dataclass(frozen=True) class StereoRule: object_name: str; left: str; right: str; factors: tuple[str, ...]` — value = product of these controllers (len 1 for plain stereo)
  - `@dataclass(frozen=True) class CorrectiveRule: object_name: str; shape: str; drivers: tuple[str, ...]`
  - `@dataclass(frozen=True) class FlexPlan: controllers: tuple[Controller, ...]; rules: tuple[ShapeRule | StereoRule | CorrectiveRule, ...]; skipped_names: frozenset[str]; to_mute: tuple[tuple[str, str], ...]; unpaired: tuple[tuple[str, str], ...]; renamed: tuple[tuple[str, str], ...]` with properties `slider_count -> int` (len controllers) and `mdl_count -> int` (mono + 2×stereo)
  - `def identifier(name: str) -> str`
  - `def plan_flex(meshes: Sequence[MeshShapes]) -> FlexPlan`

Rules `plan_flex` must implement, per mesh, on that mesh's *active* shapes (= not in `skipped_names`):
1. `skipped_names` = names muted on any mesh ∪ divider names on any mesh. `to_mute` = every `(object, shape)` whose name is in `skipped_names` and is not muted there, in input order.
2. Corrective: name split on `_` into ≥2 distinct parts, every part an active shape of the same mesh. Correctives never get a controller.
3. Stereo pair: active non-corrective `X.L` and `X.R` both present → controller `identifier(X)`, `stereo=True`, one `StereoRule(obj, X.L, X.R, (ctrl,))`.
4. Everything else active and non-corrective → mono controller `identifier(name)` + `ShapeRule`. Record `(name, controller)` in `renamed` when they differ.
5. A part's controller: stereo stem controller if the part is one side of a stereo pair on that mesh, else its mono controller.
6. Corrective with no sided part → `CorrectiveRule(drivers=part controllers in part order)`. Corrective whose sided parts are all `.L` and whose mirror (swap `.L`→`.R` in every part, rejoin with `_`) is an active corrective → one `StereoRule(left=self, right=mirror, factors=part controllers)`; the `.R` one is consumed by its `.L` partner. Anything else sided (no mirror, or mixed `.L`/`.R`) → `CorrectiveRule` and appended to `unpaired`.
7. Controllers are unique by name across all meshes. The same name with different `stereo` flags, or two different source names mapping to one identifier, → `PlanError` naming both.
8. Output order is deterministic: controllers sorted by name; rules in mesh order, then shape order.

- [ ] **Step 1: Scaffold** manifest, `__init__.py`, `.gitignore`, `tests/run.py` as described in *Test harness*; create the sandbox copy.
- [ ] **Step 2: Write failing tests** in `tests/test_flex_plan.py` (`unittest.TestCase`), using `m = lambda obj, *shapes, muted=(): MeshShapes(obj, tuple((s, s in muted) for s in shapes))`:
  - `test_mono_and_stereo`: `plan_flex([m('head', 'Smile.L', 'Smile.R', 'JawOpen')])` → controllers `(Controller('JawOpen', False), Controller('Smile', True))`; rules contain `StereoRule('head', 'Smile.L', 'Smile.R', ('Smile',))` and `ShapeRule('head', 'JawOpen', 'JawOpen')`; `slider_count == 2`, `mdl_count == 3`.
  - `test_plain_corrective`: shapes `EyesAngry, EyesSad, EyesAngry_EyesSad` → `CorrectiveRule('head', 'EyesAngry_EyesSad', ('EyesAngry', 'EyesSad'))`, 2 controllers.
  - `test_stereo_corrective_both_sided`: `A.L A.R B.L B.R A.L_B.L A.R_B.R` → `StereoRule('head', 'A.L_B.L', 'A.R_B.R', ('A', 'B'))`, controllers only `A`, `B`.
  - `test_stereo_corrective_mixed_forms`: `MouthOpen MouthGrin.L MouthGrin.R MouthOpen_MouthGrin.L MouthOpen_MouthGrin.R` → `StereoRule('head', 'MouthOpen_MouthGrin.L', 'MouthOpen_MouthGrin.R', ('MouthOpen', 'MouthGrin'))`; and `MouthGrin.L_MouthO / MouthGrin.R_MouthO` (with `MouthO`) → factors `('MouthGrin', 'MouthO')`.
  - `test_underscore_non_corrective`: `FootReshape_REVERSED` alone → `ShapeRule` with controller `FootReshape_REVERSED`.
  - `test_unpaired_sided_corrective`: `A.L A.R B A.L_B` (no `A.R_B`) → `CorrectiveRule('head', 'A.L_B', ('A', 'B'))` and `('head', 'A.L_B') in plan.unpaired`.
  - `test_shared_names_one_controller`: `[m('body', 'BodyCurvy'), m('shirt', 'BodyCurvy')]` → one controller, two `ShapeRule`s.
  - `test_muted_anywhere_skips_everywhere`: `[m('body', 'BellyStuffed', 'Keep', muted={'BellyStuffed'}), m('bra', 'BellyStuffed')]` → no rule mentions `BellyStuffed`, `'BellyStuffed' in plan.skipped_names`, `plan.to_mute == (('bra', 'BellyStuffed'),)`.
  - `test_divider_keys_skipped`: `'=== Mouth Shapes ==='` → skipped and in `to_mute`.
  - `test_bad_name_kept_and_renamed`: `'Key 1'` → `ShapeRule('head', 'Key 1', 'Key_1')`, `('Key 1', 'Key_1') in plan.renamed`.
  - `test_stereo_mono_conflict`: `[m('a', 'X'), m('b', 'X.L', 'X.R')]` → `assertRaises(PlanError)`.
- [ ] **Step 3: Run** `... --python tests/run.py -- "$SANDBOX" test_flex_plan*` → FAIL (`ModuleNotFoundError: flex_plan` or assertion errors).
- [ ] **Step 4: Implement** `flex_plan.py` per the rules above.
- [ ] **Step 5: Run** same command → `OK`.
- [ ] **Step 6: Commit** `feat: flex planner for stereo, corrective and muted shape keys` (first commit also adds `docs/`).

### Task 2: Model planner (`$model`/`$bodygroup` resolution, naming)

**Files:**
- Create: `model_plan.py`, `tests/test_model_plan.py`

**Interfaces:**
- Consumes: `PlanError` from `flex_plan.py`.
- Produces (`model_plan.py`, no bpy):
  - `@dataclass(frozen=True) class MeshRow: key: str; name: str; role: str; switch_to: str` — `key` = object name; `role` ∈ `'MODEL' | 'BODYGROUP' | 'SKIP'`; `switch_to` = `''` (blank) or another row's `key`
  - `@dataclass(frozen=True) class Parts: models: tuple[MeshRow, ...]; bodygroups: tuple[tuple[str, tuple[MeshRow, ...]], ...]` — group name + choices in row order (owner first); blank is implied last
  - `def resolve_parts(rows: Sequence[MeshRow]) -> Parts`
  - `def default_entry_name(object_name: str) -> str`
  - `def vmt_path(material_dir: str, material_name: str) -> str`
  - `def vtf_path(material_dir: str, material_name: str, suffix: str = '') -> str`

Rules: a `BODYGROUP` row with `switch_to == ''` owns group `row.name`; a row with `switch_to = k` joins the group of `k`, following chains to the owner. Errors (`PlanError`, message names the row): `switch_to` targets a missing, `MODEL` or `SKIP` row; a cycle; duplicate names across model entries and bodygroup names; a name not matching `^[A-Za-z0-9][A-Za-z0-9_.-]*$`.

- [ ] **Step 1: Write failing tests** `tests/test_model_plan.py`:
  - `test_loona_pants`: rows `body(MODEL)`, `pants(BODYGROUP,'')`, `panties1(BODYGROUP,'ReVAmped_pants_loona')` (keys are object names) → `parts.bodygroups == (('pants', (pants_row, panties_row)),)`, `parts.models == (body_row,)`.
  - `test_chain_resolves_to_owner`: c → b → a(owner) → one group `a` with choices a, b, c.
  - `test_cycle_rejected`, `test_target_is_model_rejected`, `test_target_is_skip_rejected`, `test_duplicate_names_rejected` → `assertRaises(PlanError)`, `assertIn(<row name>, str(err))`.
  - `test_default_entry_name`: `'ReVAmped_shirt_loona' → 'shirt_loona'`, `'ReVAmped_head_Loona.001' → 'head_loona'`, `'Eye.L' → 'eye.l'`, `'My Mesh' → 'my_mesh'`.
  - `test_paths`: `vmt_path('models/aeridiccore/loona_v5/', 'body_female') == 'models/aeridiccore/loona_v5/body_female.vmt'`; `vtf_path('models/x', 'collar', '_n') == 'models/x/collar_n.vtf'`; backslashes in `material_dir` become `/`.
- [ ] **Step 2: Run** `... test_model_plan*` → FAIL.
- [ ] **Step 3: Implement** `model_plan.py`.
- [ ] **Step 4: Run** → `OK`.
- [ ] **Step 5: Commit** `feat: bodygroup resolution and asset naming`.

### Task 3: Properties and scene scan

**Files:**
- Create: `properties.py`, `scan.py`, `tests/test_scan.py`
- Modify: `__init__.py` (register property classes, `Scene.sio_character` PointerProperty, scan operator)

**Interfaces:**
- Consumes: `default_entry_name` (Task 2).
- Produces:
  - `properties.py`: `SCB_MeshRow(obj: Object ptr, role: Enum MODEL/BODYGROUP/SKIP, entry_name: str, switch_to: str)`; `SCB_MaterialRow(mat: Material ptr, shader: Enum VERTEXLIT/TEETH/EYEREFRACT/UNLIT, base_image: Image ptr, base_color: float[4] COLOR, normal_image: Image ptr, flip_green: bool, needs_check: bool)`; `SCB_Settings(rig: Object ptr (armatures only), model_path='models/character.mdl', material_dir='models/character', content_root: DIR_PATH, game_root: DIR_PATH, model_scale=39.37, compiler: Enum COMMAND/STUDIOMDL/BUILTIN/DIRECT default BUILTIN, tree: NodeTree ptr, meshes: Collection[SCB_MeshRow], mesh_index: int, materials: Collection[SCB_MaterialRow], material_index: int)`; `Scene.sio_character: PointerProperty(SCB_Settings)`
  - `SHADER_NODE = {'VERTEXLIT': 'SourceIOVertexLitGenericVMTNode', 'TEETH': 'SourceIOTeethVMTNode', 'EYEREFRACT': 'SourceIOEyeRefractVMTNode', 'UNLIT': 'SourceIOUnlitGenericVMTNode'}` in `properties.py`
  - `scan.py`: `def detect_rig(scene) -> Object | None`; `def trace_base(material) -> tuple[Image | None, tuple[float, float, float, float], bool]` (image, fallback color, needs_check); `def trace_normal(material) -> tuple[Image | None, bool]` (image, flip_green); `def scan_scene(scene) -> None` (updates `scene.sio_character` in place); operator `SCB_OT_Scan` (`bl_idname = 'sio_character.scan'`, UNDO)
  - `def mesh_shapes(rows) -> list[MeshShapes]` in `scan.py` (non-SKIP rows → Task 1 input)

Scan rules are the spec's *Scan rules* section, with these pinned values: candidate = mesh in `scene.objects` deforming with the rig (Armature modifier `object` or armature parent); eye material = name matches `(?i)(^|[_.\s])eye(ball)?s?([_.\s]|$)|^eyeball`; teeth = `'teeth' in name.lower()`; `MODEL` default = names containing `body` (only the one with most shape keys) or `head`; trace_base = depth-first from Principled `Base Color`, entering `GROUP` nodes' inner `Group Output` links, first `TEX_IMAGE` with an image wins; `needs_check` if more than one image was reachable or a `MIX`, `VALTORGB`, `MIX_RGB`, `MATH`, `HUE_SAT`, `BRIGHTCONTRAST`, `CURVE_RGB` node was on the path; no Principled → color from `material.diffuse_color`. `flip_green = False` if the normal path contains `SEPARATE_COLOR` and `COMBINE_COLOR` or the image name contains `directx` (case-insensitive), else `True`.

Tests build a synthetic scene in `setUp` (fresh `bpy.ops.wm.read_homefile(use_empty=True)`): armature `rig`; meshes `ReVAmped_body_x` (2 shape keys), `ReVAmped_head_x` with materials `head`, `eyelashes`; `Eye.L` with material `eyeball_l`; `shirt`; an unrigged `WGT-x`; materials built with Principled + Image Texture (+ Normal Map / Separate→Combine variants) using `bpy.data.images.new` images.

- [ ] **Step 1: Write failing tests** `tests/test_scan.py`:
  - `test_candidates_and_roles`: after `scan_scene`, row objects == {body, head, Eye.L, shirt}; roles body/head `MODEL`, Eye.L `SKIP`, shirt `BODYGROUP`; `WGT-x` absent; `settings.rig.name == 'rig'`.
  - `test_eyelashes_not_eye`: head row role `MODEL` (Review Focus 1).
  - `test_rescan_preserves_edits`: set shirt `entry_name='top'`, `role='SKIP'`; delete Eye.L; rescan → shirt keeps both; no Eye.L row; material row `shader` override kept (Review Focus 3).
  - `test_trace_base_image_and_solid`: image material → `(img, _, False)`; Principled with only `Base Color` default `(0.2, 0.4, 0.6, 1)` → `(None, (0.2, 0.4, 0.6, 1), False)`; Mix of two images → `needs_check True`.
  - `test_trace_normal_flip`: direct Normal Map → `flip_green True`; via Separate→Combine → `False`; image named `x_Normal_DirectX` direct → `False`.
  - `test_mesh_shapes_muted`: muted key on body comes through as `('Key', True)`; Basis absent; SKIP rows excluded.
- [ ] **Step 2: Run** `... test_scan*` → FAIL.
- [ ] **Step 3: Implement** `properties.py`, `scan.py`; register in `__init__.py`.
- [ ] **Step 4: Run** `... ` (all tests) → `OK`.
- [ ] **Step 5: Commit** `feat: scene scan into editable mesh/material rows`.

### Task 4: Build the SourceIO tree

**Files:**
- Create: `build.py`, `tests/test_build.py`
- Modify: `__init__.py` (register `SCB_OT_Build`)

**Interfaces:**
- Consumes: `plan_flex`, `FlexPlan` rule types (Task 1); `resolve_parts`, `MeshRow`, `vmt_path`, `vtf_path` (Task 2); `SCB_Settings`, `SHADER_NODE`, `mesh_shapes` (Task 3).
- Produces: `def build_tree(scene) -> bpy.types.NodeTree` (raises `PlanError` before touching data if planning fails); `def sourceio_available() -> bool` (`hasattr(bpy.types, 'SourceIOPropModelNode')`); `def sourceio_skips_muted() -> bool` (feature probe: `SourceIO.blender_bindings.source1.model_export.dmx_capture` has a module-level function whose source filters `key.mute`; use `inspect.getsource` on the module and look for `if not key.mute`); operator `SCB_OT_Build` (`'sio_character.build'`, UNDO); `OUTPUT_NODE_NAME = 'SFM character output'`.

Build order (spec *Build* section), with these pinned socket names: Geometry `outputs['Geometry']`; Model entry `inputs['Geometry']`, `outputs['Model']`; Bodygroup `inputs['Choices']` (multi; link in choice order, then the Blank node's `outputs['Blank']`), `outputs['Bodygroup']`; output `inputs['Models'|'Materials'|'Bodygroups'|'Flex Rules']`; Image Source `outputs['Texture']`; Normal Map Ops `inputs['texture']`/`outputs['texture']`, `flip_green = True`; VTF Output `inputs['Texture']`, `outputs['VTF']`, `is_normal = True` for normals; VMT `inputs['Base texture']`, `inputs['Normal texture']`, `outputs['Material']`; Flex group: create `SourceIOFlexGroupNode`, its `node_tree` already holds a `SourceIOFlexRulesNode` collector (`inputs['Controllers']`, `inputs['Rules']`); every controller/rule node created inside gets `group_id = collector.group_id`; controller `control_name`, `stereo`; `outputs['Value']` and `outputs['Controller']`; Shape rule `obj`, `shape_name`, `inputs['Value']`; Stereo rule `obj`, `left_shape`, `right_shape`, `inputs['Value']`; Corrective rule `obj`, `shape_name`, `inputs['Drivers']` (multi, link in reverse driver order so it reads in order); Flex math `operation = 'MULTIPLY'`, `inputs['A']`, `inputs['B']`, `outputs['Value']`, chained left to right for >2 factors; group `outputs['Flex Rules']` → output `Flex Rules`.

Steps that touch user data happen in this order: plan (no writes) → mute `plan.to_mute` keys → remove previous `settings.tree` and its flex group inner trees and previous `*_solid` images created by this add-on (tag them with `image['sio_character'] = True`) → create the tree. Materials used only by SKIP meshes are not built.

Tests use the Task 3 synthetic scene plus shape keys `Smile.L/Smile.R/JawOpen/Smile.L_JawOpen/Smile.R_JawOpen` on head, `BodyCurvy` on body and shirt, muted `Belly` on body and live `Belly` on shirt; settings `model_path='models/test/char.mdl'`, temp `content_root`/`game_root` (`tempfile.mkdtemp()`, write an empty `gameinfo.txt` in game root).

- [ ] **Step 1: Write failing tests** `tests/test_build.py`:
  - `test_qc_structure`: `tree = build_tree(scene)`; `plan = SourceIO...build_graph.plan_model(tree.nodes[OUTPUT_NODE_NAME])`; `qc = plan.qc_text`; `assertIn('$bodygroup "shirt"', qc)`; `assertIn('blank', qc)`; `$model` lines for `body` and `head` in that order; no `eye` entry.
  - `test_materials_bound`: `plan_model` raises nothing (all slots bound); VMT nodes' `vmt_path` == `vmt_path(material_dir, mat.name)`; solid material's Image Source image is 32×32 with pixel 0 == its base color (±1/255).
  - `test_flex_graph`: inner tree has exactly one controller per `plan.controllers` (names equal); a `SourceIOFlexStereoRuleNode` with `left_shape == 'Smile.L_JawOpen'` whose `Value` input comes from a `SourceIOFlexMathNode` (`MULTIPLY`); two `SourceIOFlexShapeRuleNode` for `BodyCurvy` sharing one controller.
  - `test_muted_propagated`: after build, `shirt` key `Belly`.mute is True; no rule node targets `Belly`.
  - `test_rebuild_idempotent` (Review Focus 4): build twice → `len([t for t in bpy.data.node_groups if t.name.startswith('SFM character - ')]) == 1`, one `Flex rules - ` inner tree, one `_solid` image per solid material.
  - `test_plan_error_writes_nothing`: set shirt `switch_to` to a SKIP row → `build_tree` raises `PlanError`; no node group created, no key muted.
- [ ] **Step 2: Run** `... test_build*` → FAIL.
- [ ] **Step 3: Implement** `build.py` and register the operator (operator reports `PlanError` text via `self.report({'ERROR'}, ...)`, and on success reports controller counts).
- [ ] **Step 4: Run** all tests → `OK`.
- [ ] **Step 5: Commit** `feat: build SourceIO model definition tree from scan`.

### Task 5: Sidebar UI and SourceIO action buttons

**Files:**
- Create: `ui.py`
- Modify: `__init__.py` (register panels, UILists, `SCB_OT_OpenTree`, `SCB_OT_RunSourceIO`)

**Interfaces:**
- Consumes: everything above; SourceIO operators `sourceio.preview_export_graph`, `sourceio.export_model_graph`, `sourceio.compile_model_graph` (each takes `output_node: str` and polls for a `NODE_EDITOR` space whose `edit_tree` is the model tree).
- Produces: panels in `VIEW_3D` / `UI`, `bl_category = 'SFM Export'`: *Character* (settings + Scan), *Meshes* (UIList: object name, role dropdown, name; active row shows `switch_to` as a dropdown of BODYGROUP rows plus "Blank", only when role is BODYGROUP), *Materials* (UIList: material, shader; active row: base image or color, normal image, flip green, a `ERROR` icon when `needs_check`; rows used only by SKIP meshes drawn inactive), *Flexes* (slider and `.mdl` counts from a cached `plan_flex` run refreshed on Scan/Build; warning row above 128; lists of to-mute names with mesh counts, renamed names, unpaired correctives, first 5 each + "and N more"), *Build* (Build, Open node tree, Preview/Export/Compile; Build disabled with a label when `not sourceio_available()`; a warning label when `not sourceio_skips_muted()` and any muted keys exist).
  - `SCB_OT_OpenTree` (`'sio_character.open_tree'`): use an existing `NODE_EDITOR` area in the window, else open a new window (`bpy.ops.wm.window_new()`) and set its area to `NODE_EDITOR`; set `tree_type = 'sourceio.model_definition'` and `node_tree = settings.tree`.
  - `SCB_OT_RunSourceIO` (`'sio_character.run'`, `action: Enum PREVIEW/EXPORT/COMPILE`): finds a `NODE_EDITOR` area showing `settings.tree` (calls OpenTree first if none), then runs the SourceIO operator under `context.temp_override(window=..., area=..., region=<its WINDOW region>, space_data=area.spaces.active)` with `output_node = OUTPUT_NODE_NAME`.
  - `switch_to` dropdown: `EnumProperty` with an `items` callback on a module-level list kept alive between calls (Blender enum-string GC rule).

- [ ] **Step 1: Implement** `ui.py` and registration.
- [ ] **Step 2: Verify** headless: `... tests/run.py` → `OK` (registration must not break earlier tests); then in the live Blender, install the add-on from the repo (Task 6 method) and check with the `look` MCP tool that the *SFM Export* tab shows all five panels after Scan on the Loona file.
- [ ] **Step 3: Commit** `feat: SFM Export sidebar`.

### Task 6: Loona end-to-end, install, README

**Files:**
- Create: `tests/smoke_loona.py`, `README.md`
- Modify: none in SourceIO

**Interfaces:**
- Consumes: all of the above.

- [ ] **Step 1: Write** `tests/smoke_loona.py` (run with the *sandbox* SourceIO on a **copy** of `C:/Cloud/Projects/Blender/Finalized/Update/ReVAmped_v5_Loona.blend` in `$TEMP`, never the original): `scan_scene`; set `model_path='models/reVAmped_v5/reVAmped_Loona.mdl'`, `material_dir='models/aeridiccore/loona_v5'`, temp roots with `gameinfo.txt`; time `build_tree`; `plan_model(...)`; print `slider_count`, `mdl_count`, the `$model`/`$bodygroup` lines of `qc_text`, build seconds; then run SourceIO's compile via `build_graph.export_plan` + `compile_plan` with backend `BUILTIN` and print the compiler log tail.
- [ ] **Step 2: Run** `blender -b "$TEMP/loona_copy.blend" --factory-startup --python-exit-code 1 --python tests/smoke_loona.py -- "$SANDBOX"`. Expected: `mdl_count == 143`, `slider_count == 120`, a `$bodygroup` per non-model mesh, build < 60 s, compile log reports the `.mdl` written (HLMV 128 warning expected). Fix any failure in the owning task's module with a regression test there.
- [ ] **Step 3: Write** `README.md`: what it does, requirement on SourceIO ≥ `44e2cf0`, install (Blender → Get Extensions → Install from Disk on a zip of the repo, or symlink into `extensions/user_default/`), the panel walk-through, the muting = flex selection rule, limits (no eyes, no procedural bones yet).
- [ ] **Step 4: Install for the owner** — only after the owner closes Blender and agrees: replace the installed SourceIO with master, then link the repo into `%APPDATA%/Blender Foundation/Blender/5.2/extensions/user_default/sourceio_character_builder`; reopen Blender, enable the extension.
- [ ] **Step 5: Commit** `docs: README and Loona smoke test`.
