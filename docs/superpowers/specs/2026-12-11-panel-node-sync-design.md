# Panel ⇄ node sync: the panels and the generated node tree stay one thing

## Intent

Today a panel edit reaches the SourceIO node tree only on **Build Nodes**, or,
while **Preview Source Materials** is on, by rebuilding the whole material
(`live_preview.tick` → `build.rebuild_material`). Edits made in the tree (by
hand, or in the Source Materials tab) never come back to the panels, and the
next rebuild throws them away.

Owner (2026-12-11): once the tree is built, a panel change shows in the nodes
live, always (not only during preview); math only this add-on has runs in the
background to produce what SourceIO needs. A node change shows in the panel the
same way, through the inverse of that math. Build Nodes stays for what only a
build can make (meshes, bodygroups, flexes, helpers, a new tree).

## Goals

- Every panel field that ends up in the tree is linked to the node values it
  makes, both ways, live (one settle tick, as live preview does today).
- Panel → nodes writes only what the changed field owns; no whole-material
  rebuild for a value change.
- Nodes → panel runs the inverse of the forward math; values with no panel
  field stay as the nodes have them and the panel says so.
- Slow math (image sampling, warp fitting) runs on a worker thread; the UI
  never waits on it.
- Undo, redo and file load never trigger a sync of their own.

## Non-goals

- Models, Bodygroups, Flexes, Procedural Bones: still made by Build Nodes (they
  change meshes, flex rules and helper nodes; a compile is needed anyway).
  Owner (2026-12-11): no sync for these; instead the Build panel warns when
  they changed since the last Build (*Stale build warning* below).
- SourceIO's own pixel work (PBR to Phong at 4K, VTF encoding): it runs in
  SourceIO when the preview or export needs it, as today.
- Syncing the Blender material itself (Principled values) from the tree: the
  material is an input only, never written.

## Anti-goals

- A sync loop (A writes B, B's change writes A …) or a value that flickers.
- Silently losing a hand edit in the tree.
- Lag while dragging a slider: no main-thread work proportional to image size
  per redraw.

## Constraints

- Blender's data is main-thread only: image pixels are read on the main thread,
  numpy work goes to the worker, results are applied from a timer.
- Saved files: row property identifiers stay (saved .blend data); new state is
  added beside them.
- SourceIO's tree update (`build._updates_paused`) and flex sync
  (`_flex_sync_paused`) are paused while the add-on writes nodes, as Build does.
- SourceIO's compiled preview syncs the tree on its own (0.3 s poll); a node
  change reaches the viewport through it with no extra code.

## Approaches (owner picked A)

- **A, picked: a table of links per field.** Each linked field has one entry: the
  node values it owns (found by a tag on the node), a forward function (panel →
  node values) and an inverse (node values → panel, or "no panel value"). One
  change detector covers both sides.
- B: the nodes as the only store after Build; panel fields read and write the
  nodes through RNA getters/setters. Dropped: two code paths for every field
  (before and after Build), inverse math on every redraw, and copy/paste, Build
  and the spheres all reading nodes.
- C: today's whole-material rebuild, always on, plus a reverse copy of plain
  values. Dropped: computed values can't flow back and any panel change still
  wipes hand edits.

## Design

### Node tags

Build (and every chain the sync makes) tags each node it creates with two
custom properties: `sio_material` (the Blender material's name; renames are
followed through the row's `mat` pointer at sync time) and `sio_role` (what the
node is for, e.g. `vmt`, `base_image`, `base_solid`, `metal_alpha`,
`normal_image`, `flip_green`, `flat_normal`, `pbr_to_phong`,
`roughness_offset`, `metal_offset`, `exponent_vtf`, `lightwarp_ramp`,
`phongwarp`, `phongwarp_ramp_<n>`). A tree without tags (built before this
change) isn't linked: the Materials panel shows "Build Nodes again to link the
panel and the nodes" until it is rebuilt. No automatic rebuild of old trees
(it would drop hand edits).

### The link table (`sync.py`)

One entry per field: `Link(field, roles, forward, inverse, kind)`.

- `kind='value'`: forward and inverse are pure functions of the row (plus its
  sources) and the owned node values. Applied immediately on the main thread.
- `kind='derived'`: the forward needs slow math; inputs are gathered on the
  main thread, computed on the worker, applied by a timer. Each material has a
  generation number: a result older than the latest edit is dropped.
- `kind='structure'`: the field decides which nodes exist (a chain appears or
  goes). Forward rebuilds only that chain (tagged nodes of those roles) in
  place, keeping its VTF Output name and the VMT input it feeds. Inverse reads
  presence (chain there or not).

First table (materials; every value below is what Build already writes, now
owned by a link):

| Field | Owns | Kind | Inverse |
|---|---|---|---|
| `phong`, `phong_exponent`, `phong_boost`, `phong_tint`, `phong_fresnel_ranges`, `rimlight`, `rimlight_boost`, `rimlight_exponent`, `ambient_occlusion`, `ambient_occlusion_tint`, `use_ambient_occlusion` | VMT node values | value (`phong` and `phong_exponent` crossing 0 are also structure: the PBR to Phong path changes) | copy back; `use_ambient_occlusion` = node AO > 0 |
| `base_image` / `base_color` | `base_image` / `base_solid` (sRGB stored) | structure (image ↔ solid), value (color) | image pointer; color sRGB → linear |
| `normal_image`, `flip_green` | `normal_image`, `flip_green` | structure | pointer; flip node present |
| `normal_color` | `flat_normal` | value | copy |
| `roughness` / `metallic` sliders (`*_offset`) | `roughness_offset`, `metal_offset` Math nodes, or the PBR to Phong input value when the source is a value | value (structure when the offset becomes 0 or not) | offset = node value − material value (clamped as `scan.shifted`) |
| derived PBR to Phong settings (`dielectric_mask`, `exponent_scale` from `soft_tail`, mask settings), metal base (`$color2`, `$blendtintbybasealpha`, `$phongalbedotint`) | `pbr_to_phong`, `vmt` | derived (recomputed when the row or its sources change) | none: an edited one is "set in nodes" |
| `use_lightwarp`, `lightwarp` | `lightwarp_ramp` chain | structure; ramp stops are the same Texture (already shared) | chain present |
| `use_phong_warp`, `phong_warp_rows` (fresnel, ramp) | `phongwarp`, `phongwarp_ramp_<n>` | structure (row count), value (fresnel); ramps shared | Fresnel sockets → rows; ramp added/removed in the node → row added/removed |
| unticked default warp (exponent 0) | `phongwarp` + its own ramps | derived (`default_warp` fit, worker) | an edited default ramp ticks `use_phong_warp` and adopts the node's ramps as the rows |
| Eye materials: `iris_image`, `base_image`, `base_color` | Eyes/EyeRefract VMT chains | structure / value | as base above |
| Model Setup paths, scale, compiler; eye position, eye range, iris size, diameter | model output and eye nodes (what `apply_output_settings` writes today) | value | copy back (iris size through the node's diameter and `iris_scale`) |

The builder fills the remaining rows from `build._build_material` /
`_build_phong` / `apply_output_settings`: every value those write is owned by
exactly one link, and a test checks there are no orphans.

### "Set in nodes"

A node value with no panel field (a derived value edited by hand, a node the
user inserted into a chain, a rewired input) is kept. The row records it
(`node_overrides`: role + property names). Forward sync never overwrites an
overridden value. The panel shows a line per overridden part ("PBR to Phong:
set in nodes") with a reset button that drops the override and re-runs the
forward link. A chain whose tagged nodes were rewired so the table can't read
it shows the same way ("Built from nodes: edit it in the graph", as the
Source Materials tab says today).

**Build and overrides (my call, after the builder check):** Build Nodes still
makes a fresh tree, so hand edits and `node_overrides` go with it. When any
material has overrides, Build asks first ("N materials have edits made in the
nodes; Build Nodes replaces them") and clears the overrides when confirmed.
With the sync in place Build is only needed for meshes, bodygroups, flexes,
helpers or a first tree.

**Offsets (my call):** with an offset Math node, its `B` input *is* the
offset: the inverse reads it directly. With a value source (no image) the
PBR to Phong / combine input holds `shifted(value, offset)`; the inverse
stores node value − material value. Where clamping makes that ambiguous (the
result at 0 or 1), the row keeps its offset if it gives the same clamped
value. Round-trip tests skip the clamped ends.

**Eye position (my call):** the eye position link owns `use_eye_position` and
`eye_position`. An empty placed with the model output node's own Place button
counts as a node edit: its rest-pose world location becomes the panel's eye
position (as **Store Eye Position** does) and the node's empty is cleared, so
nothing is silently dropped.

### Change detection (one place, both directions)

**Who drives it (my call):** `depsgraph_update_post` only marks what changed
(the generated tree, the scene, a linked Blender material: an id check, no
signatures). A 0.3 s timer is registered while something is marked and
unregisters itself when nothing is left, so an idle scene costs nothing.

- The timer computes per marked material two cheap signatures: the row's (as
  `live_preview._row_signature`) and its tagged nodes' (the add-on's own,
  values only: each tagged node's class-defined RNA values and unlinked
  socket defaults, no pixels; no dependency on SourceIO's
  `live_textures.node_signature`). Compare with the last synced snapshot.
  - Row changed → forward the links whose inputs changed.
  - Nodes changed → inverse the links whose nodes changed.
  - Both (rare: a script) → panel wins; the node side is reported in the
    console.
  - After writing, the snapshot of both sides is taken again, so the write
    doesn't come back as a change (the echo guard).
- Debounce: a change is applied once it has been the same for one tick
  (dragging a slider doesn't queue a write per redraw), as live preview does.
- `undo_post`, `redo_post`, `load_post`: take a new snapshot, sync nothing.

### Background work

A single worker thread (the numpy spheres' pool already exists in
`phong_preview`; reuse it). **What goes to it (my call):** only numpy. Anything
touching Blender data runs on the main thread first and hands the worker
plain values and arrays: image pixels, `scan.trace_base` / `trace_specular` /
`phong_sources` results, and the B-spline basis (`build._bspline_basis` builds
it through a Blender texture; it's already cached, so it's computed on the main
thread once per stop layout). No numeric port of Blender's B-spline ramp. Worker
jobs: texture means and samples (`_thumbnail`, `_samples`, `soft_tail`,
`mean_f0`), the `default_warp` / `_fit_lobe` least squares, `dielectric_mask`.
While a material has work pending, its panel shows "Updating nodes…".

### Stale build warning (owner, 2026-12-11)

Models, Bodygroups, Flexes and Procedural Bones aren't synced. Build Nodes
stores a signature of what it built them from on the tree (a custom property):
the mesh rows (object, role, QC name, eye settings that change the mesh nodes),
the bodygroups and their choices and Blank, the flex plan
(`plan_flex(mesh_shapes(...))`: what the Flexes panel shows, so muting a shape key
counts) and the helper rows with their triggers. The Build panel compares it
with the current one when it draws. When they differ, the info line under
**Build Nodes** (today "Rebuilding replaces the generated node tree", INFO)
turns red (`alert`, ERROR icon) and names what changed: "Models, Flexes
changed since Build: Build Nodes again". No tree, or nothing changed: the line
stays as it is today. A tree from before this change has no signature: no
warning.

### What it replaces

- `live_preview.tick`'s rebuild loop: the sync engine does it, preview or not.
  `live_preview` keeps the button and `apply_output_settings` moves into the
  links.
- The README line "the Materials panel rebuilds a material's nodes … which
  replaces edits made in this tab" goes; edits in the Source Materials tab now
  flow back.
- Copy/paste and **Phong from Material** write rows; the links carry them.

## Testing

- Every link: forward then inverse returns the field's value (round trip), and
  inverse then forward leaves the nodes unchanged.
- No orphans: after Build, every value Build wrote is owned by a link.
- Echo: one panel change writes the nodes once and nothing writes back.
- A node edit with no panel field survives later panel edits; reset reapplies.
- Worker: a stale result (older generation) is dropped.
- Undo after a synced edit restores both sides and doesn't sync.
- Old untagged tree: nothing syncs, the panel says to Build again.
- Stale build warning: changing a mesh role, a bodygroup, a muted shape key or
  a helper trigger after Build turns the line red naming that panel; Build
  clears it; material edits never trigger it.

## Left to the builder

- Module layout (`sync.py` for the table and the engine is a suggestion).
- Exact role names, the snapshot format, the signature function.
- Whether a structure change rebuilds a chain by removing and re-adding its
  tagged nodes or by editing them in place, per chain.
