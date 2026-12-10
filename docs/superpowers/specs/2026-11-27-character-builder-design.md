# SourceIO Character Builder — design

Date: 2026-11-27
Status: draft, awaiting approval

## Intent

SourceIO (REDxEYE) compiles Source 1 / SFM models from a node graph
("SourceIO model definition" tree). The graph is powerful but needs node
knowledge: one Geometry + Model entry/Bodygroup per mesh, one VMT node per
Blender material, VTF Output nodes per texture, and a flex graph per shape key.
A character like ReVAmped Loona (`ReVAmped_v5_Loona.blend`, reference QC
`C:/Cloud/Sourcefiles/ReVAmped_v5/QC/loona.qc`) needs ~20 meshes, ~21
materials and ~500 shape keys wired by hand.

The add-on scans the scene, shows the result as plain editable lists, and
builds the SourceIO node tree from them. An average user should get a
compilable SFM character without opening the node editor.

It ships as a **separate add-on** that the owner will later pitch to the
SourceIO author, so it must use SourceIO's public node types and operators
only, never patch SourceIO, and read like code that could be merged upstream.

## Goals

1. **Scan** the scene into an editable manifest (meshes, materials, flex
   summary, output settings).
2. **Review** in a sidebar panel: per mesh pick `$model`, `$bodygroup`, or
   Skip; for a bodygroup pick what it switches to (blank, or another bodygroup
   it shares a `$bodygroup` block with).
3. **Build** a complete SourceIO model-definition tree from the manifest; the
   user then presses SourceIO's own Preview / Export / Compile buttons (also
   surfaced in the panel).
4. Re-scan keeps the user's choices for objects/materials already known.

## Non-goals (v1)

- Eyes / `eyeball` QC lines (SourceIO has no eyeball support; owner deferred).
- `$proceduralbones` / Helper bone nodes (owner will brainstorm separately).
- Jigglebones, `bip_ify` bone renames, attachments, hitboxes, skin families,
  LODs, collision, sequences beyond SourceIO's automatic idle.
- PBR→Phong conversion, phong exponent (`_e`) textures, VMT shader tuning.
  VMT nodes get SourceIO defaults; users tune them in the node if needed.
- Two-way sync between panel and nodes (rejected approach C).

## Anti-goals

- Editing the user's mesh/shape-key/material data. The add-on only reads the
  scene and writes its own node tree, property group and generated
  solid-color images. Sole exception: Build propagates shape-key mutes
  (see *Muted shape keys*), listed in the panel beforehand and undoable.
- Silently dropping a material slot: every exported slot must end up bound
  to a VMT (SourceIO aborts export otherwise).

## Constraints

- Blender 5.2; extension format (`blender_manifest.toml`), Python 3.11+.
- Requires SourceIO **master at or after commit `44e2cf0` (2026-11-25)**: that
  version omits muted shape keys from DMX capture. The installed copy is
  older and must be updated first. The add-on checks SourceIO is enabled
  (`bpy.types` has `sourceio.model_definition` tree type) and greys out
  Build otherwise. *(Builder's call)* It also probes whether the installed
  SourceIO filters muted keys; if not and the scene has muted keys, the
  panel warns "update SourceIO or muted keys will still be exported".
- SourceIO rules the builder must satisfy (from the Export Nodes wiki):
  - Model output `model_path` starts with `models/`, ends `.mdl`;
    `content_root` and `game_root` required.
  - Entry and bodygroup names unique together; Geometry basenames only
    letters, digits, `_ . -`.
  - Every material slot of every exported mesh bound to a linked VMT node.
  - A flex rule set linked to the output's Flex Rules socket is *shared*: it
    binds to every entry whose geometry has a targeted mesh; rules must target
    existing `(object, shape)` pairs, one rule per pair.
  - Flex data needs DMX format and `$model` (not `$body`) entries.

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | Scan → review lists → build tree | Users fix detections in plain lists; add-on owns the generated tree, rebuild is safe | **Chosen** |
| B | One-click generator, tweak in nodes | Least code, but every fix happens in nodes and rerun clobbers edits | Rejected: defeats "average user" goal |
| C | Live two-way panel ↔ nodes | Most seamless, much code, fights SourceIO's own shape-key sync handlers | Rejected: fragile |

Owner picked A, adding the per-mesh `$model`/`$bodygroup` choice and the
bodygroup "switches to" choice.

## Decided by the owner

- **Scale**: whole model scaled ×39.37 (Blender metres → SFM units) via the
  Model output's *Model scale* (not QC `$scale`). Default 39.37.
- **Stereo**: `.L`/`.R` shape-key pairs become one stereo controller.
- **Correctives**: names `ShapeA_ShapeB` (every `_` part an existing shape key
  on the same mesh) are correctives driven by the product of their parts'
  controllers. Includes stereo correctives `A.L_B.L` / `A.R_B.R`.
- **Naming**: VMT named after the Blender material; its VTFs too
  (`<mat>.vtf` base, `<mat>_n.vtf` normal — the existing `port/` layout), with
  dots replaced by underscores (Source cuts names at the last dot). Eye
  materials always export as `eyeball_l` / `eyeball_r` by side, one material per eye.
- **Textureless materials**: base texture is a 32×32 single-color VTF of the
  material's color.
- **Shared shape keys**: one flex controller per unique shape-key name across
  the `$model`s and all bodygroups.
- **Muted shape keys**: a name muted on **any** exported mesh is skipped on
  **all** of them (no rule, no controller). SourceIO master only omits a key
  on the mesh where it is muted, so Build mutes the same-named key on the
  other meshes. Loona: 37 muted on the body, 39 live copies elsewhere
  (e.g. `BellyStuffed` on `panties1`/`bra1`).
- **Flex selection**: muting is the way to choose flexes. No separate
  checklist. The panel warns, without blocking, above SourceIO's
  128-controller HLMV limit (stereo counts twice). Loona after skipping:
  120 sliders / 143 `.mdl` controllers.
- **Eyes**, **$proceduralbones**: skipped for now.
- Separate add-on, later pitched to the SourceIO author.

## Design

### UI

3D Viewport sidebar tab **SFM Export**, panels top to bottom:

```
┌ Character ───────────────────────────────┐
│ Rig        [rig_deform        ▾]         │
│ Model path [models/reVAmped_v5/Loona.mdl]│
│ Materials  [models/aeridiccore/loona_v5] │
│ Content root [...]   Game root [...]     │
│ Scale 39.37                              │
│ [ Scan scene ]                           │
├ Meshes ──────────────────────────────────┤
│ ReVAmped_body_base…  [$model ▾] name body│
│ ReVAmped_head_Loona  [$model ▾] name head│
│ ReVAmped_shirt_loona [Bodygroup▾] shirt  │
│        switches to  [Blank ▾]            │
│ ReVAmped_panties1    [Bodygroup▾]        │
│        switches to  [pants ▾]            │
│ Eye.L                [Skip ▾]            │
├ Materials ───────────────────────────────┤
│ body_female  VertexLitGeneric  base: img │
│              normal: img (flip green)    │
│ teeth        VertexLitGeneric  base: ■   │
├ Flexes ──────────────────────────────────┤
│ 212 controllers (3 muted keys skipped)   │
│ ⚠ over StudioMDL limit (shown if so)     │
├ Build ───────────────────────────────────┤
│ [ Build nodes ]  [ Open node tree ]      │
│ [ Preview ] [ Export ] [ Compile ]       │
└──────────────────────────────────────────┘
```

Meshes and materials are `UIList`s; the active row shows its detail fields
below the list, so long lists stay compact.

### Data model

`Scene.sio_character` (`PropertyGroup`):

- Settings: `rig` (armature pointer), `model_path`, `material_dir`,
  `content_root`, `game_root`, `model_scale` (default 39.37), `compiler`
  (mirrors SourceIO's backend enum, default Built-in studiomdl), `tree`
  (pointer to the generated node tree).
- `meshes`: collection of `obj` (pointer), `role` (`MODEL` / `BODYGROUP` /
  `SKIP`), `entry_name` (for `$model`, or the bodygroup name), `switch_to`
  (empty = blank, or an Object pointer to another bodygroup row's mesh, so
  renaming the object keeps the link).
- `materials`: collection of `mat` (pointer), `shader` (VMT node type),
  `base_image` (Image pointer, empty = solid color), `base_color` (used when
  no image), `normal_image` (Image pointer, optional), `flip_green` (bool).

Rows are keyed by datablock pointer, so Scan updates existing rows in place
and only adds new ones / drops rows whose object or material is gone.

### Scan rules

Meshes:
- Candidates: mesh objects linked into the active scene whose Armature
  modifier (or armature parent) is the chosen rig. Objects not in the scene
  (e.g. `ReVAmped_Loona.004`) and widget meshes (no armature) are excluded.
- Rig default: the armature most candidate meshes deform with.
- Default role: `SKIP` if any material is detected as an eye (shader
  EyeRefract/Eyes, see below); otherwise `MODEL` for the mesh with the most
  shape keys whose name contains `body`, and for a name containing `head`;
  `BODYGROUP` for the rest.
- Default `entry_name`: object name with a leading `ReVAmped_` and any
  `.###` suffix stripped, lower-cased, made basename-safe.
- Default `switch_to`: `BLANK`.

Bodygroup semantics: a row with `switch_to = BLANK` owns a `$bodygroup`
named after its `entry_name`, with choices *[itself, blank]*. A row with
`switch_to = <other>` adds itself as a choice of `<other>`'s group, after
the owner and before `blank`. Chains resolve to the root owner; cycles are
reported in the panel and block Build. Example from `loona.qc`:

```
pants    (switch_to Blank)   → $bodygroup "pants" { pants, panties1, blank }
panties1 (switch_to pants)
```

Materials:
- One row per unique material across non-skipped meshes.
- Shader default: material/name contains `teeth` → Teeth; `eye` → EyeRefract
  (eyes are skipped in v1, so these rows are only shown greyed); otherwise
  VertexLitGeneric.
- Base image: the first Image Texture found depth-first from Principled
  *Base Color*, following intermediate nodes and node groups. None → solid
  color from the Principled *Base Color* default value (no Principled node →
  `material.diffuse_color`). *(Builder's call)* If the chain held more than
  one image or a color-changing node (Mix, Color Ramp, tint), the row gets a
  "check" warning icon; the user can override the image.
- Normal image: the Image Texture feeding Principled *Normal* through a Normal
  Map node. `flip_green` default: off if the path passes through a
  Separate/Combine Color pair (image already DirectX) or the image name
  contains `DirectX`; on otherwise (OpenGL source, Source expects DirectX).
  Checked against Loona: all `*_Normal_DirectX` images pass through
  Separate/Combine, all `*_Normal` images connect directly.

Flex summary: counts controllers the build would create (see below) as
sliders and as `.mdl` controllers (stereo ×2), and warns above 128. Lists:
- keys Build will mute because the name is muted on another mesh
  ("BellyStuffed: also muted on 4 meshes");
- *(Builder's call)* divider keys named `=== … ===`, always treated as muted
  (propagated like the above);
- other names that are not valid flex names (e.g. `Key 1` on the head):
  kept (owner's call); the shape key exports under its own name and its
  controller gets SourceIO's identifier form (`Key 1` → `Key_1`), listed in
  the panel as "renamed".

### Build

Build always **regenerates the whole tree** named
`SFM character - <scene name>` (created on first build, stored in
`tree`). The panel warns that manual edits inside that tree are replaced.
Build is an undoable operator.

Nodes created:

1. **Source 1 model output**: `model_path`, `content_root`, `game_root`,
   `model_scale`, `geometry_format = DMX`, `compiler_backend`,
   `material_dirs` = `material_dir`.
2. Per `MODEL` row: Geometry (`obj`, `rig`, `basename = entry_name`) →
   Model entry (`entry_name`, `$model`) → output *Models*, in list order.
3. Per bodygroup root: Bodygroup node (`bodygroup_name`) with its Geometry
   choices in order, then a Blank node → output *Bodygroups*.
4. Per material row: VMT node of `shader`, `mat` bound,
   `vmt_path = <material_dir>/<mat name>.vmt`.
   - Base: Image Source (`base_image`, or a generated 32×32 image filled with
     `base_color`, named `<mat>_solid`) → VTF Output `vtf_name = <mat>` →
     base texture input.
   - Normal (if any): Image Source → (Normal Map Ops, flip green, if
     `flip_green`) → VTF Output `vtf_name = <mat>_n`, normal flag on →
     normal input.
   - VMT → output *Materials*.
5. **Flex**: one Flex rule group → output *Flex Rules* (shared set). Inside
   it, over all non-skipped meshes' shape keys (Basis, muted names and
   divider keys excluded):
   - One controller per unique name: stereo pair `X.L`/`X.R` → stereo
     controller `X`; other names → mono controller.
   - Per mesh and shape: stereo pair → Stereo rule (value = controller `X`);
     plain → Shape rule (value = its controller).
   - Corrective: a key `P1_P2[_…]` whose every `_` part is an unmuted shape
     key on the same mesh. It gets **no controller of its own**; it is driven
     by the product of its parts' controllers, where a sided part `X.L`/`X.R`
     stands for stereo controller `X`.
     - Correctives with no sided part (`EyesAngry_EyesSad`) → Corrective rule,
       drivers = the parts' controllers.
     - Correctives with a sided part (`A.L_B.L`, `A_B.L`, `A.L_B`, 225 on
       Loona) → one Shape rule per key, its value a Flex raw expression of
       the side-qualified product (`left_A * left_B`, `MouthOpen *
       left_MouthGrin`). *(Revised during implementation)* The first design
       paired mirrors into a Stereo rule with a Multiply value, but SourceIO
       splits **every** controller used in a Stereo rule, so mono parts
       (`MouthOpen`) became stereo: 134 real controllers against 128 shown.
       Verified on the exported DMX.
     - *(Builder's call)* Not a Corrective rule with stereo drivers: that node
       re-splits one key by stereo balance, which is wrong for keys that are
       already one-sided.
   - Every controller linked to the collector's *Controllers*, every rule to
     *Rules*.
   - Nodes laid out in columns (controllers | math | rules) so the inner tree
     stays readable.

After building, the panel shows SourceIO's own Preview / Export / Compile
operators targeting the generated output node, and Build reports any
SourceIO planning errors (from a Preview run) in the Info bar.

### Code layout

```
sourceio_character_builder/
  blender_manifest.toml
  __init__.py        register/unregister
  properties.py      PropertyGroups
  scan.py            scene → manifest (pure functions + operator)
  build.py           manifest → node tree (operator)
  flex.py            shape-key naming → controller/rule plan (pure)
  ui.py              panels, UILists
  tests/             flex/bodygroup plan unit tests (run in Blender)
```

`flex.py` and the bodygroup resolution are pure functions over names, so the
tricky rules (stereo, correctives, sharing, muted skipping, switch chains)
are testable without a node tree.

## Left to the builder

- Exact node layout coordinates, panel wording, icons.
- How images inside node groups are followed (depth limit etc.).
- Whether Build triggers a Preview automatically or only on button press.
- Test harness shape (headless `blender -b --python`), as long as the pure
  planning functions are covered.
