# Panel ⇄ Node Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After Build Nodes, the Materials, Eyes and Model Setup panels and the generated SourceIO node tree stay in sync both ways, live; Models/Bodygroups/Flexes/Procedural Bones changes show a red "Build Nodes again" line instead.

**Architecture:** Build splits each material into tagged chains (`sio_material`, `sio_role` custom properties on nodes). A link table (`links.py`) maps each panel field to the tagged node values it owns with a forward and an inverse function. One engine (`sync.py`) marks changes from `depsgraph_update_post`, settles them on a self-unregistering 0.3 s timer, diffs per-material signatures against the last synced snapshot and runs forward or inverse links; slow numpy work goes to a single worker thread.

**Tech Stack:** Blender 5.2 Python (bpy), numpy, `concurrent.futures.ThreadPoolExecutor`; SourceIO master node classes.

**Spec:** `docs/superpowers/specs/2026-12-11-panel-node-sync-design.md`

## Global Constraints

- Row property identifiers stay as they are (saved .blend data); new state is added beside them.
- Worker threads run numpy only; anything touching Blender data runs on the main thread and hands the worker plain values and arrays. No numeric port of Blender's B-spline ramp.
- Writes to the tree happen inside `build._updates_paused(tree)`.
- Undo, redo and file load take a new snapshot and sync nothing.
- Panel wins when the row and the nodes of one material both changed since the last sync.
- A node value with no panel field is never overwritten by forward sync while it is overridden.
- An idle scene costs nothing: the timer is registered only while something is marked.
- No dependency on SourceIO's `live_textures.node_signature`; the add-on computes its own value-only signature.
- UI copy follows Blender Title Case (minor words lowercase), as the rest of the add-on.
- Tests: `blender -b --factory-startup --python-exit-code 1 --python tests/run.py -- C:/Users/aerid/AppData/Local/Temp/scb_sandbox [PATTERN]` (sandbox = SourceIO branch `feat/ambient-occlusion`). Background Blender runs no timers: tests call `sync.tick()` directly.

## Review Focus

1. **Material renamed after Build** → the link still finds its nodes (through the row's `mat` pointer, tags updated) and nothing is rebuilt. Test in Task 6.
2. **A tagged node deleted or rewired by hand** → the timer never raises; that chain reads as "Built from nodes" and forward sync leaves it alone. Test in Task 5.
3. **Dragging a slider** → one node write after the value settles, and an older worker result arriving after a newer edit is dropped. Tests in Tasks 4 and 6.
4. **An image edited or reloaded** (pixels change, same pointer) → derived values are recomputed. Test in Task 4.
5. **A material used only by Skip meshes** (not in the tree) → no sync, no error, no warning. Test in Task 6.

---

### Task 0: Commit the pending work

The branch `feature/material-editor` holds uncommitted, owner-requested work (Source Materials patch, Separate Eyeball Color, color rename, eye UI moves, list filter, Ambient Occlusion, Title Case). Commit it before starting so each task's diff is its own.

- [ ] **Step 1:** Run the full suite; expected `Ran 252 tests … OK`.
- [ ] **Step 2:** Commit in this order, each with only its files' changes (use the eval `commit` namespace; if it writes CRLF into blobs, as seen on 2026-12-10, use `git add <files>` + `git commit` on this private branch instead): `feat: Source Materials tab and Phong Warp presets (owner's patch, ported to SourceIO export_graph)`, `feat: Separate Eyeball Color`, `refactor: color, not colour`, `feat: eye material setup in Materials; Advanced panel removed`, `feat: Materials list hides materials of skipped meshes`, `feat: Ambient Occlusion section`, `style: Blender Title Case labels`. Where hunks of two features share a file, one combined commit naming both is fine.

---

### Task 1: Build in tagged chains

**Files:**
- Modify: `build.py` (`_build_material`, `_build_phong`, `_metal_base`, `_channel`, `_base_texture`, `_phong_warp`, `_color_ramp` callers, `build_tree`)
- Create: `chains.py`
- Test: `tests/test_chains.py`

**Interfaces:**
- Produces: `chains.MATERIAL_TAG = 'sio_material'`, `chains.ROLE_TAG = 'sio_role'`, `chains.TREE_TAG = 'sio_sync'` (value 1 on a tagged tree).
- Produces: `chains.ROLES` (tuple of role names): `vmt`, `base_vtf`, `base_image`, `base_solid`, `metal_split`, `metal_combine`, `metal_offset`, `normal_vtf`, `normal_image`, `flip_green`, `flat_normal`, `pbr_to_phong`, `roughness_split`, `roughness_offset`, `metal_split_exp`, `exponent_vtf`, `lightwarp_vtf`, `lightwarp_ramp`, `phongwarp_vtf`, `phongwarp`, `phongwarp_ramp`, `iris_vtf`, `iris_image`, `resize` (extend as needed; every node Build makes for a material gets exactly one).
- Produces: `chains.tag(node, material_name: str, role: str) -> Node`.
- Produces: `chains.material_nodes(tree, material) -> dict[str, list[Node]]` (role → nodes, in creation order; empty dict when untagged).
- Produces: `chains.CHAINS = ('base', 'normal', 'exponent', 'lightwarp', 'phongwarp', 'iris')` and `chains.rebuild_chain(settings, row, chain: str) -> None`: removes the chain's tagged nodes and builds them again from the row, linked to the same VMT input with the same VTF name.
- Produces: `build._build_material(...)` unchanged signature, now composed of `build._chain_base/_chain_normal/_chain_exponent/_chain_lightwarp/_chain_phongwarp/_chain_iris(tree, row, vmt, name, material_dir, y, sources)`; `build_tree` sets `tree[TREE_TAG] = 1`.

- [ ] **Step 1: Write the failing tests** in `tests/test_chains.py` (scene from `fixtures.make_scene()` + `scan_scene`, as `test_build.BuildTest`):
  - `test_every_material_node_is_tagged`: after `build_tree`, for every VMT node, every node in `build._upstream(vmt) + [vmt]` has `node[MATERIAL_TAG] == vmt.mat.name` and a `node[ROLE_TAG] in ROLES`; `tree[TREE_TAG] == 1`.
  - `test_roles_of_body_female`: `set(material_nodes(tree, mat))` ⊇ `{'vmt', 'base_vtf', 'normal_vtf', 'pbr_to_phong', 'normal_image'}`.
  - `test_rebuild_chain_keeps_the_others`: add an unrelated node and link it nowhere; set a custom value on the `pbr_to_phong` node; `rebuild_chain(settings, row, 'lightwarp')` after ticking Light Warp: the `pbr_to_phong` node is the same object (`as_pointer()` equal) with its value, the VMT's `Light warp texture` is linked, the VTF name is `models/test/body_female_lightwarp.vtf`.
  - `test_export_unchanged_by_chains`: `self.export()` VMT text equals the text recorded before the refactor for body_female and shirt_loona (record it in the test as a literal, captured from the current code in Step 2).
- [ ] **Step 2:** Run `… tests/run.py -- SANDBOX test_chains`; expected FAIL (`ModuleNotFoundError: chains`). Capture the current VMT texts for the literal first.
- [ ] **Step 3:** Implement: move each chain of `_build_phong`/`_build_material` into its `_chain_*` function (same nodes, same values, same locations), tag every node via `chains.tag`; `rebuild_chain` removes nodes whose role belongs to the chain (map role → chain in `chains.py`) and calls the chain function. `phong_sources(row)` is computed once per material and passed as `sources`.
- [ ] **Step 4:** Run `test_chains`, then the full suite; expected all pass (252 + new).
- [ ] **Step 5:** Commit `refactor: build materials in tagged chains`.

---

### Task 2: Value links

**Files:**
- Create: `links.py`
- Test: `tests/test_links.py`

**Interfaces:**
- Consumes: `chains.material_nodes`, `chains.tag`.
- Produces: `links.Link` (frozen dataclass): `fields: tuple[str, ...]` (row property names), `roles: tuple[str, ...]`, `kind: str` (`'value'`, `'derived'`, `'structure'`), `forward: Callable[[row, dict[str, list[Node]]], None]`, `inverse: Callable[[row, dict[str, list[Node]]], dict[str, object] | None]` (field → value; `None` means "no panel value": an override, Task 5).
- Produces: `links.MATERIAL_LINKS: tuple[Link, ...]`, `links.links_for_fields(fields: set[str]) -> list[Link]`, `links.links_for_roles(roles: set[str]) -> list[Link]`.

Value links in this task (field → node value):
- VMT copies: `phong_boost`, `phong_exponent` (value part), `phong_tint`, `phong_fresnel_ranges`, `rimlight`, `rimlight_boost`, `rimlight_exponent`.
- Ambient occlusion: forward as `build._build_material` does; inverse `use_ambient_occlusion = vmt.ambient_occlusion > 0`, and only when > 0: `ambient_occlusion`, `ambient_occlusion_tint`.
- `base_color` ↔ `base_solid.color` (inverse: sRGB → linear per channel; add `build.srgb_to_linear(value: float) -> float`, the exact inverse of `linear_to_srgb`).
- `normal_color` ↔ `flat_normal.color[:3]`.
- `phong_warp_rows[i].fresnel` ↔ `phongwarp.inputs[f'Fresnel {i+1}']` (rows sorted as Build links them).
- Offsets: `roughness_offset` ↔ `roughness_offset` node `inputs['B']`, `metallic_offset` ↔ `metal_offset` node `inputs['B']`; for a value source (no node), `pbr_to_phong.inputs[label].default_value` / `metal_combine.inputs['A']` hold `shifted(value, offset)`: inverse stores `node − value` unless the row's current offset gives the same clamped value (then keep it).

- [ ] **Step 1: Write the failing tests** in `tests/test_links.py`:
  - `test_value_links_round_trip`: for each value link and a non-default value per field (`phong_boost 3.3`, `phong_tint (0.3, 0.6, 0.9)`, `rimlight_exponent 6`, `ambient_occlusion 0.4`, `base_color (0.2, 0.4, 0.6, 1)` on shirt_loona, `normal_color (0.4, 0.5, 1.0)`, `roughness_offset 0.1`), set the row, `link.forward(row, nodes)`, reset the row field to its default, `row` ← `link.inverse(row, nodes)`; assert the field equals the set value (floats `places=5`).
  - `test_inverse_then_forward_leaves_nodes`: set a node value by hand (`vmt.phong_boost = 7.0`), apply inverse, then forward; the node still reads 7.0.
  - `test_clamped_offset_keeps_the_row`: roughness value 0.9 (no image), offset 0.3 → node 1.0; inverse with row offset 0.3 keeps 0.3.
  - `test_ao_off_reads_back_as_unticked`: `vmt.ambient_occlusion = 0` → inverse gives `use_ambient_occlusion False` and leaves `ambient_occlusion` as it was.
- [ ] **Step 2:** Run `test_links`; expected FAIL (`ModuleNotFoundError: links`).
- [ ] **Step 3:** Implement `links.py` and `build.srgb_to_linear`.
- [ ] **Step 4:** Run `test_links` + full suite; pass.
- [ ] **Step 5:** Commit `feat: value links between panel fields and nodes`.

---

### Task 3: Structure links

**Files:**
- Modify: `links.py`
- Test: `tests/test_links.py`

**Interfaces:**
- Consumes: `chains.rebuild_chain`, `chains.CHAINS`.
- Produces: structure `Link`s whose `forward` calls `rebuild_chain(settings, row, chain)` (signature change: `forward(row, nodes)` gets `settings` through `row.id_data.sio_character`), and whose inverse reads presence:
  - `base_image` / `base_color` choice (chain `base`): inverse `base_image = base_image node.image` or `None` when the chain holds `base_solid`.
  - `normal_image`, `flip_green` (chain `normal`): pointer; `flip_green` = a `flip_green` node is present and its `flip_green` property is on.
  - `phong` (chains `base`, `normal`, `exponent`, `phongwarp`): inverse `vmt.phong`.
  - `phong_exponent` crossing 0 (chains `exponent`, `phongwarp`).
  - `use_lightwarp` / `lightwarp` (chain `lightwarp`): presence; the ramp Texture is shared already.
  - `use_phong_warp`, `phong_warp_rows` count and ramps (chain `phongwarp`): inverse adds/removes rows to match `phongwarp.ramp_count`, each row's `ramp` = the Texture of its Color Ramp node.
  - Eye materials: `iris_image` (chain `iris`), `base_image`/`base_color` as above.

- [ ] **Step 1: Write the failing tests:**
  - `test_tick_light_warp_adds_only_its_chain`: `row.use_lightwarp = True`, run the link's forward; the VMT `Light warp texture` is linked; the `pbr_to_phong` node pointer is unchanged.
  - `test_base_image_to_solid_and_back`: set `row.base_image = None` → forward → chain holds `base_solid` with sRGB of `base_color`; inverse of a chain whose `base_image` node points at image X gives `base_image == X`.
  - `test_phong_warp_rows_follow_the_node`: `ramp_count` raised by `sio_material.phong_warp_add` in the Source Materials tab → inverse gives one more row whose `ramp` is the new node's Texture and `fresnel` its socket value.
  - `test_phong_off_rebuilds_plain_chains`: `row.phong = False` → forward → no `pbr_to_phong` node, `vmt.phong` False, base still linked.
  - `test_no_orphans`: after `build_tree`, every (role, property) Build wrote on a tagged node is owned by some link in `MATERIAL_LINKS` or listed in `links.DERIVED_ONLY` (Task 4). Implement the check by diffing each tagged node's class-defined RNA values against a freshly created node of the same type.
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement the structure links.
- [ ] **Step 4:** Run `test_links` + full suite; pass.
- [ ] **Step 5:** Commit `feat: structure links rebuild one chain`.

---

### Task 4: Derived values on the worker

**Files:**
- Create: `derive.py`
- Modify: `build.py` (split `dielectric_mask`, `soft_tail`, `mean_f0`, `default_warp`, `warp_ranges`, `full_metal` into a main-thread gather and a pure-numpy compute; Build calls both in sequence, so its output is unchanged), `links.py`
- Test: `tests/test_derive.py`

**Interfaces:**
- Produces: `derive.Inputs` (frozen dataclass, plain values and numpy arrays only): roughness/metalness samples (from `build._samples`), their offsets, `trace_specular` result, base samples for `mean_f0`, `phong_exponent`, the B-spline basis array (from the cached `build._bspline_basis`, computed on the main thread), `use_phong_warp`, `phong_fresnel_ranges`.
- Produces: `derive.gather(row) -> Inputs` (main thread), `derive.compute(inputs: Inputs) -> Values` (numpy only; no `bpy` import reachable), `derive.Values` with `dielectric_mask`, `exponent_scale`, `mask_settings: dict`, `is_metal`, `metal_color2`, `blend_tint_by_base_alpha`, `phong_albedo_tint`, `default_warp_rows: list[(fresnel, positions, values)] | None`.
- Produces: `derive.apply(row, nodes, values) -> None` (main thread; skips overridden values, Task 5).
- Produces: `derive.submit(material_name: str, inputs: Inputs) -> None` and `derive.ready() -> list[(material_name, generation, Values)]`; one `ThreadPoolExecutor(max_workers=1, thread_name_prefix='sio_sync')`; per-material generation counter; results older than the material's latest generation are dropped by `ready()`.
- Produces: `links.DERIVED_ONLY`: the (role, property) pairs only `derive` writes (`pbr_to_phong`: `dielectric_mask`, `exponent_scale`, `mask_gloss_power`, `mask_gloss_reference`, `energy_peak`; `vmt`: `color`, `blend_tint_by_base_alpha`, `phong_albedo_tint`; default-warp ramp stops).

- [ ] **Step 1: Write the failing tests** in `tests/test_derive.py`:
  - `test_compute_matches_build`: for body_female (metal and non-metal variants via `make_gold`-style setup from `test_build`), `derive.apply(row, nodes, derive.compute(derive.gather(row)))` on a freshly built tree changes no node value (Build already wrote the same).
  - `test_compute_imports_no_bpy`: run `derive.compute` in a `threading.Thread`; it returns `Values`; `'bpy'` doesn't appear in the module globals reachable from `compute` (assert `derive.compute.__globals__` has no `bpy` and no `build`).
  - `test_stale_result_dropped`: `submit('m', a)`, `submit('m', b)`; wait for both futures; `ready()` yields only `b`'s generation.
  - `test_image_edit_recomputes`: change one pixel of the roughness image (same pointer) → `gather(row)` differs from before (inputs compare unequal).
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement the split in `build.py` and `derive.py`; Build's own path calls `derive.compute(derive.gather(row))` synchronously.
- [ ] **Step 4:** Run `test_derive` + full suite; pass.
- [ ] **Step 5:** Commit `feat: derived node values computed off the main thread`.

---

### Task 5: "Set in nodes" overrides

**Files:**
- Modify: `properties.py` (`SCB_MaterialRow.node_overrides: CollectionProperty` of a new `SCB_NodeOverride(PropertyGroup)` with `role: StringProperty`, `prop: StringProperty`), `links.py`, `derive.py`, `ui.py` (`_draw_phong`, `_draw_eye_material`, material panel), new operator in `ui.py`
- Test: `tests/test_overrides.py`

**Interfaces:**
- Produces: `links.is_overridden(row, role: str, prop: str) -> bool`, `links.add_override(row, role, prop)`, `links.clear_overrides(row, role: str | None = None)`.
- Produces: operator `sio_character.reset_node_override` (`material_name: StringProperty`, `role: StringProperty`), label `Reset to Panel`, tooltip "Drop the edit made in the nodes and set this part from the panel again"; runs the owning link's forward.
- Produces: `links.chain_state(row, nodes, chain) -> str` in {`'linked'`, `'custom'`}: `custom` when a tagged node of the chain is missing, an untagged node sits between tagged ones, or a link the chain function makes is absent.

Behavior: a changed (role, prop) in `DERIVED_ONLY`, or a changed node property no link owns, is recorded as an override; forward (value, structure, derived apply) skips overridden pairs and whole `custom` chains. Panel: per overridden part one line `"{Part}: Set in Nodes"` with a `Reset to Panel` button; per custom chain `"{Chain}: Built from Nodes, Edit It in the Graph"` (Title Case per Global Constraints) and the fields owned by it greyed (`active = False`).

- [ ] **Step 1: Write the failing tests:**
  - `test_edited_derived_value_survives`: set `pbr_to_phong.exponent_scale = 0.5` → `links.read_back(row, nodes)` → `is_overridden(row, 'pbr_to_phong', 'exponent_scale')`; change `row.roughness_offset`, run its link's forward and `derive.apply(row, nodes, derive.compute(derive.gather(row)))` → `exponent_scale` still 0.5.
  - `test_reset_reapplies`: `bpy.ops.sio_character.reset_node_override(material_name='body_female', role='pbr_to_phong')` → no override, `exponent_scale` back to the derived value.
  - `test_deleted_node_is_custom_and_harmless`: remove the `flat_normal`/`normal_image` node of body_female by hand → `chain_state(row, nodes, 'normal') == 'custom'`; forward of `normal_color` raises nothing and adds nothing.
  - `test_rewired_chain_is_custom`: insert a Math node between `roughness_split` and `pbr_to_phong` → `'custom'`.
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement (`links.read_back(row, nodes) -> dict[str, object]` collects inverses and records overrides).
- [ ] **Step 4:** Run `test_overrides` + full suite; pass.
- [ ] **Step 5:** Commit `feat: node edits without a panel field are kept and shown`.

---

### Task 6: The sync engine

**Files:**
- Create: `sync.py`
- Modify: `__init__.py` (register/unregister), `live_preview.py` (`tick` keeps only the preview state; the rebuild loop goes), `ui.py` (Materials panel: "Updating Nodes…" while `derive` has a pending generation; "Build Nodes Again to Link the Panel and the Nodes" when `settings.tree` lacks `TREE_TAG`)
- Test: `tests/test_sync.py`

**Interfaces:**
- Consumes: `links.links_for_fields`, `links.links_for_roles`, `links.read_back`, `derive.gather/submit/ready/apply`, `chains.material_nodes`.
- Produces: `sync.POLL = 0.3`; `sync.register()`, `sync.unregister()` (handlers `depsgraph_update_post`, `undo_post`, `redo_post`, `load_post`; all `@persistent`).
- Produces: `sync.mark(scene) -> None` (what the depsgraph handler calls: records which materials may have changed from `depsgraph.updates` ids — the generated tree, the scene, a Blender material; registers the timer if not registered).
- Produces: `sync.tick() -> float | None` (the timer body; returns `None` when nothing is marked or pending; wraps each material in `try/except Exception` and prints `SourceIO UI: sync {material}: {exc}`).
- Produces: `sync.snapshot(settings) -> None` (rebaseline all materials; used by undo/redo/load and after Build).
- Produces: `sync.row_signature(row)` (moved from `live_preview._row_signature`) and `sync.node_signature(nodes: dict[str, list[Node]])` (class-defined RNA values via `prop.is_runtime`, unlinked socket defaults, link structure among tagged nodes, ramp stops via `live_preview._value`; no pixels).

Per material in `tick()`: compute both signatures; unchanged since last tick → settled. Settled and row ≠ snapshot → forward links for the changed fields (diff the row's RNA values against the snapshot's) and `derive.submit`; settled and nodes ≠ snapshot → `links.read_back` and write the returned fields to the row; both → panel wins (forward) and print `SourceIO UI: {material}: nodes and panel both changed; kept the panel`. Then retake both signatures into the snapshot. Apply `derive.ready()` results whose generation is current. Material rename: rows are keyed by `row.mat.as_pointer()`; on a name mismatch with the tag, retag the material's nodes (`chains.tag`).

- [ ] **Step 1: Write the failing tests** in `tests/test_sync.py` (build once in `setUp`, then `sync.snapshot(settings)`):
  - `test_panel_edit_reaches_nodes_once`: `row.phong_boost = 3.3`; `sync.tick()` twice (settle) → `vmt.phong_boost == 3.3`; record `node_signature`; `sync.tick()` again → no write (signature unchanged, row unchanged).
  - `test_node_edit_reaches_panel`: `vmt.rimlight_exponent = 6.0`; tick twice → `row.rimlight_exponent == 6.0`.
  - `test_both_changed_panel_wins`: `row.phong_boost = 2.0` and `vmt.phong_boost = 9.0` before ticking → after settle `vmt.phong_boost == 2.0`.
  - `test_undo_does_not_sync`: after a synced edit, `bpy.ops.ed.undo_push()`, edit, `bpy.ops.ed.undo()` (or call the `undo_post` handler) → `sync.tick()` writes nothing (signatures equal snapshot).
  - `test_untagged_tree_never_syncs`: `del settings.tree['sio_sync']`; edit the row; tick → nodes unchanged.
  - `test_renamed_material_still_syncs`: rename `body_female` material to `body_new`; edit `row.phong_boost`; tick → that VMT gets the value; its nodes carry `sio_material == 'body_new'`.
  - `test_skip_only_material_is_ignored`: a material used only by a Skip mesh: edit its row; tick → no exception, nothing printed for it.
  - `test_slider_drag_settles_once`: set `phong_boost` to 1.1, tick, 1.2, tick, 1.3, tick, tick → node written once (count writes by wrapping the link's forward in the test) with 1.3.
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement `sync.py`; move `_row_signature`/`_value`/`_rna_values` out of `live_preview.py` into `sync.py` and import them back where still used; delete the rebuild loop from `live_preview.tick` (its preview-state bookkeeping stays); `__init__` registers `sync` after `live_preview`.
- [ ] **Step 4:** Run `test_sync` + full suite; the existing preview e2e test in `test_build.py` (`compiled_preview.poll_graph()` after `live_preview.tick()`) now ticks `sync.tick()` instead of `live_preview.tick()` for the rebuild: update that test's two calls.
- [ ] **Step 5:** Commit `feat: live panel ⇄ node sync`.

---

### Task 7: Model Setup and eye settings links

**Files:**
- Modify: `links.py` (`MODEL_LINKS`), `sync.py` (model links run when the scene or the output/eye nodes change), `build.py` (`apply_output_settings` becomes the forward of `MODEL_LINKS`; Build, Run and Preview keep calling it)
- Test: `tests/test_sync.py`

**Interfaces:**
- Produces: `links.MODEL_LINKS`: `model_path`, `content_root`, `game_root`, `keep_vmts`, `model_scale`, `compiler`, `compiler_command`, `bst_engine_root` ↔ the output node's `model_path`, `content_root`, `game_root`, `keep_existing_vmts`, `model_scale`, `compiler_backend`, `compiler_command`, `bst_engine_root`; `use_eye_position`, `eye_position`, `eye_range` ↔ the same names on the output; per eye row `iris_size` ↔ `SourceIOEyeballNode.iris_size` (inverse `node.iris_size * node.diameter * 100 / settings.iris_scale`), `eye_diameter` ↔ EyeRefract `eyeball_radius` (inverse `radius * 2 / model_scale`).
- Eye position empty: when the output's `eye_position_empty` is set (SourceIO's own Place), the inverse writes its rest-pose world location (`eyes._rest_world(empty).translation`) to `settings.eye_position`, sets `use_eye_position`, and clears the node's empty.

- [ ] **Step 1: Write the failing tests:**
  - `test_model_path_both_ways`: `settings.model_path = 'models/x/y.mdl'` → tick ×2 → output `model_path` equal; `output.model_scale = 10` → tick ×2 → `settings.model_scale == 10`.
  - `test_iris_size_round_trip`: `eyeball.iris_size = 0.9` → settled → row `iris_size * settings.iris_scale / 100 / diameter == 0.9` (`places=5`).
  - `test_node_placed_empty_becomes_eye_position`: create an empty at (0, -0.1, 1.6), set `output.eye_position_empty` → tick ×2 → `settings.eye_position ≈ (0, -0.1, 1.6)`, `settings.use_eye_position`, `output.eye_position_empty is None`.
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `test_sync` + full suite; pass.
- [ ] **Step 5:** Commit `feat: Model Setup and eye settings sync with the output node`.

---

### Task 8: Build Nodes: confirmation and stale-build line

**Files:**
- Modify: `build.py` (`SCB_OT_Build.invoke`, `build_tree`), `ui.py` (`SCB_PT_build.draw`)
- Create: `stale.py`
- Test: `tests/test_stale.py`

**Interfaces:**
- Produces: `stale.STALE_TAG = 'sio_built_from'` (tree custom property: JSON of part signatures).
- Produces: `stale.part_signatures(settings) -> dict[str, str]` with keys `'Models'` (mesh rows: object name, role, entry name, eye bone, diameter, iris size, iris angle), `'Bodygroups'` (names, choice object names in order, blank), `'Flexes'` (`plan_flex(mesh_shapes(rows))`: sliders, renamed, to_mute; empty on `PlanError` text), `'Procedural Bones'` (helper rows with their triggers' values); each value a stable hash (`hashlib.blake2b(repr(...).encode(), digest_size=8).hexdigest()`).
- Produces: `stale.changed_parts(settings) -> list[str]` (panel names whose signature differs from the tree's stored one, in the order above; `[]` without a tree or without the tag).
- Build: `build_tree` stores `tree[STALE_TAG] = json.dumps(part_signatures(settings))` and calls `sync.snapshot(settings)` at the end. `SCB_OT_Build.invoke`: when any material row has `node_overrides`, `context.window_manager.invoke_confirm(self, event, message=f'{n} materials have edits made in the nodes; Build Nodes replaces them')`; `execute` clears all `node_overrides` after building.
- Build panel: under **Build Nodes**, when `changed_parts(settings)` is non-empty, the info line is `row.alert = True`, icon `ERROR`, text `f'{", ".join(parts)} Changed since Build: Build Nodes Again'`; otherwise the existing `'Rebuilding replaces the generated node tree'` with INFO.

- [ ] **Step 1: Write the failing tests** in `tests/test_stale.py`:
  - `test_nothing_changed_after_build`: build → `changed_parts(settings) == []`.
  - `test_each_part_is_named`: after build, change a mesh role → `['Models']`; mute a shape key of an exported mesh → contains `'Flexes'`; toggle a bodygroup's `blank` → contains `'Bodygroups'`; change a helper trigger's `helper_rotation` (helper scene fixture) → contains `'Procedural Bones'`.
  - `test_material_edit_is_not_stale`: change `phong_boost` → `[]`.
  - `test_old_tree_has_no_warning`: `del tree[STALE_TAG]` → `[]`.
  - `test_build_clears_overrides`: add an override to body_female, call `bpy.ops.sio_character.build('EXEC_DEFAULT')` → no overrides left.
- [ ] **Step 2:** Run; expected FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `test_stale` + full suite; pass.
- [ ] **Step 5:** Commit `feat: Build warns when Models, Bodygroups, Flexes or Procedural Bones changed`.

---

### Task 9: Docs and live check

**Files:**
- Modify: `README.md`, `docs/how-it-works.md`, `docs/backlog.md` (nothing to close), `C:/Cloud/Projects/Code/MEMORY.md`

- [ ] **Step 1:** README: in *Source Materials (its own tab)* remove "The Materials panel rebuilds a material's nodes from its own settings when you change those, which replaces edits made in this tab"; add a short *Panel and nodes stay in sync* paragraph (panel edits reach the nodes, node edits reach the panel, "Set in Nodes" with Reset to Panel, Build Nodes needed only for Models/Bodygroups/Flexes/Procedural Bones, the red line). how-it-works: a *Sync* section summarizing tags, links, overrides, the engine, the worker; Preview Source Materials paragraph no longer describes its own rebuild loop.
- [ ] **Step 2:** Live check in the owner's Blender (save first; restart Blender so the new modules load), on a copy of `ReVAmped_v5_sekhmet_test.blend`: Build; drag `$phongboost` → the VMT node follows; edit the node's `$rimlightexponent` → the panel follows; edit PBR to Phong `exponent_scale` → "Set in Nodes" line appears, Reset to Panel restores; set a mesh to Skip → red line under Build Nodes names Models. Note what was seen.
- [ ] **Step 3:** Full suite; pass. Commit `docs: panel ⇄ node sync`.
