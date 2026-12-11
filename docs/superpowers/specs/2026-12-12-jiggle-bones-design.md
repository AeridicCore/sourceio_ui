# Jiggle Bones: chains of `$jigglebone` from the panel, tuned live

## Intent

SourceIO now writes `$jigglebone` (its *Jiggle bone* node feeds the model output's
*Procedural bones* socket; QC and Direct Export both compile it) and its HLMV compiled
preview simulates jiggle bones and re-syncs their rules from the graph without a
recompile. Jiggle bones have never had a controllable place to be tuned; this makes one.

Owner (2026-12-12): a **Jiggle Bones** section under Procedural Bones, above Build. Pick
a preset by what the part is (hair, ears, tail, cloth, breasts …), much like the Phong
Warp presets. Pick the bone at the start of a chain and the whole chain becomes jiggle
bones. Simple and concise. The owner's knowledge of jiggle parameters is limited and
studiomdl's names don't match what a Blender user expects: the UX of the parameters is
left to sound judgement (below, as decided).

## Goals

- One row per chain: start bone + preset + a handful of plain-named controls.
- A chain is the start bone and every bone below it while each bone has exactly one
  child; it stops at a split (owner). The split bone is in the chain; its children are
  not.
- Presets replace the chain's values in one click (Phong Warp's menu pattern).
- Once the tree is built, a value edit in the panel reaches the generated Jiggle bone
  nodes live, so SourceIO's compiled preview re-simulates it without a compile.
- Each bone's `length` is computed, never typed.

## Non-goals

- `is_boing` (the engine has it; SourceIO's recipe does not).
- Per-bone overrides inside a chain (the tip falloff covers the common case; a bone that
  needs its own values gets its own chain row starting at it).
- Importing jiggle bones from a .vrd/.qc/.mdl into the panel (SourceIO's MDL rebuild
  already makes nodes from a compiled model).
- Live sync of structure: adding/removing a chain or changing its start bone needs Build
  Nodes, as Procedural Bones does (a new jiggle bone needs a compile anyway).

## Anti-goals

- Three raw checkboxes (Flexible/Rigid/Base spring) that suggest combinations the engine
  doesn't have.
- Silently losing a hand edit made to a generated Jiggle bone node.
- A panel that shows all ~30 studiomdl fields at once.

## Constraints

- Engine semantics (Valve `src/public/jigglebones.cpp`, SourceIO
  `procedural_bones.jiggle_rule_values`):
  - *is_flexible*: the tip springs back toward the animated pose (yaw/pitch/along
    stiffness + damping), length locked unless *allow_length_flex*.
  - *is_rigid*: no spring; the tip falls under `tip_mass` and swings, held only by limits;
    length locked.
  - Both: the same as flexible (rigid adds only the length lock flexible already has,
    and with *allow_length_flex* it cancels the stretch). The UI never writes both.
  - *has_base_spring*: the bone's root translates on its own spring; combines with either.
- `JiggleBoneRecipe.__post_init__` rules: at least one section; flexible-only fields stay
  at default unless flexible; base fields stay at default unless base spring; stiffness and
  damping 0..1000. The panel must only produce valid recipes.
- Values are Source units and degrees; studiomdl doesn't apply `$scale` to them.
- Saved files: new properties only; existing identifiers untouched.
- Writes to the tree pause SourceIO's tree update (`build._updates_paused`), as Build and
  the sync engine do.

## Approaches (owner picked A)

- **A, picked: chain rows, live.** One row per chain; Build expands it into one Jiggle
  bone node per bone; value edits sync into those nodes through the existing sync engine
  (`sync.py`), so SourceIO's compiled preview (0.3 s graph poll) re-simulates.
- B: chain rows, Build only, like Procedural Bones. Less code; every tweak needs Build
  Nodes before the preview sees it.
- C: one row per bone, the chain tool only fills rows. Simplest data; tuning a six-bone
  strand is six edits.

## Design

### Panel (`SCB_PT_jiggle`, `bl_label = 'Jiggle Bones'`, DEFAULT_CLOSED, between
`SCB_PT_procedural` and `SCB_PT_build`)

```
Jiggle Bones
┌ chains ───────────────────────────┐ [+]
│ ⦿ hair_front_L   Hair    5 bones  │ [-]
│ ⦿ tail_1         Tail    6 bones  │
└───────────────────────────────────┘
Start Bone  [tail_1          ]   [Preset ▾]
tail_1 → tail_6 (6 bones)                          (or: stops at tail_4: 2 children)
Motion   [ Spring | Swing | Off ]   [✓ Bounce]
Stiffness        Side 80        Up/Down 80
Damping          Side 6         Up/Down 6
Weight           20
Looser Tip       0.5
▸ Limits      Bend Limit ☐ 45°  · Side ☐ -30..30 · Up/Down ☐ -30..30 · Friction · Bounciness
▸ Stretch     ☐ Allow Stretch · Stiffness · Damping              (Spring only)
▸ Bounce      Stiffness · Damping · Mass · Range L/U/F · Friction L/U/F   (Bounce on)
⚠ Edited in nodes: panel edits don't reach this chain   [Reset to Panel]
```

- Unknown rig → the panel says to pick it in Model Setup (as Procedural Bones does).
- Sub-sections are `layout.panel` drop-downs, closed by default, greyed when their
  switch is off.
- Each control's tooltip names the QC field it writes.

### Plain names → recipe fields

| Panel | Recipe |
|---|---|
| Motion: Spring | `flexible` |
| Motion: Swing | `rigid` |
| Motion: Off | neither (then Bounce must be on; otherwise the row is invalid, see Build) |
| Bounce | `base_spring` |
| Stiffness Side / Up-Down | `yaw_stiffness` / `pitch_stiffness` (Spring) |
| Damping Side / Up-Down | `yaw_damping` / `pitch_damping` (Spring) |
| Weight | `tip_mass` (Spring or Swing) |
| Looser Tip | per-bone scale of the stiffness (below), no field of its own |
| Bend Limit | `angle_constraint` |
| Side / Up-Down limit | `yaw_constraint` / `pitch_constraint` |
| Limit Friction / Bounciness (Side, Up-Down) | `yaw_friction`/`pitch_friction`, `yaw_bounce`/`pitch_bounce` |
| Allow Stretch, Stretch Stiffness/Damping | `allow_length_flex`, `along_stiffness`/`along_damping` |
| Bounce Stiffness/Damping/Mass | `base_stiffness`/`base_damping`/`base_mass` |
| Bounce Range Left/Up/Forward | `base_left/up/forward_constraint` |
| Bounce Friction Left/Up/Forward | `base_left/up/forward_friction` |
| (computed) | `length` |

A setting whose section is off is not written (the recipe gets the default), so a row can
keep its Stretch values while Motion is Swing.

### Per-bone values

- `length` = the bone's rest length in armature data units (`bone.length`, the same space
  `procedural.rest_bones`/SourceIO's `armature_rest_bones` read; the rig object's
  transform is ignored, as for helpers) × Model Setup's Scale, in Source units.
- Bounce (`base_spring` and its values) goes on the **start bone only** (my call): the
  chain's root bounces and the rest follows; a base spring at every joint would make a
  chain wobble at each one. A single-bone chain (the usual breast bone) is its own start.
  With Motion Off the other bones would have no section, so such a chain jiggles its start
  bone only (the panel's bone line says "Bounce only: start bone").
- Looser Tip `t` (0..1): bone `i` of `n` gets stiffness × (1 − t·i/(n−1)) on yaw, pitch
  and along stiffness (bone 0 = start bone keeps the full value; one bone: no change).
  Damping and the rest stay the same along the chain.

### Presets

`jiggle_presets.py`, shaped like `phong_warp_presets.py`: `PRESETS = {key: (label,
values)}`, `ITEMS` for the menu, applied by an operator (`sio_character.jiggle_preset`,
`operator_menu_enum` next to Start Bone) that replaces every value of the active row and
records the preset name on the row (shown in the list as the last preset applied; hand
edits don't clear it).

Presets (each sets Motion, Bounce and the values; numbers are starting points the builder
tunes in the HLMV compiled preview on a test rig). Owner named hair, ears, tails, cloth,
breasts; Ponytail and Dangling are my additions:

| Preset | Motion | Bounce | Character |
|---|---|---|---|
| Hair | Spring | off | soft, light damping, some weight, Looser Tip 0.5 |
| Ponytail | Spring | off | softer and heavier than Hair, bend limit |
| Ears | Spring | off | stiff, damped, small bend limit, no weight |
| Tail | Spring | off | medium, Looser Tip 0.6, wide limits |
| Cloth | Spring | off | soft, heavily damped, weight, bend limit |
| Breasts | Off | on | base spring only, small bounce range, damped |
| Dangling | Swing | off | free swing under weight with a bend limit (earrings, pendants, straps) |

### Data (properties.py)

`SCB_JiggleChain(PropertyGroup)`: `start_bone` (str), `preset` (str), `motion` (enum
SPRING/SWING/OFF), `bounce` (bool), the value properties above, `looser_tip`,
`use_bend_limit`/`use_side_limit`/`use_updown_limit`, `allow_stretch`, `node_edited`
(bool, hidden). `settings.jiggle_chains: CollectionProperty`, `settings.jiggle_index`.

### Build (build.py)

- `_plan_jiggles(settings)` → recipes (one `JiggleBoneRecipe` per bone of every chain) or
  `PlanError` for: no rig, a missing start bone, a row with Motion Off and no Bounce, a
  bone in two chains, a bone that is also a Procedural Bones helper. Recipes are built
  through SourceIO's `JiggleBoneRecipe` so its validation runs at plan time.
- `_build_jiggles(tree, rig, recipes, target)`: one `SourceIOJiggleBoneNode` per recipe,
  linked into the output's *Procedural bones* socket after the helper nodes, placed below
  them. Each node is tagged with its chain row (a stable row id custom property) and bone.

### Live sync (sync.py / links.py)

- The jiggle chains join the sync engine as one more entry beside Model Setup: a panel
  signature of the rows' values plus Model Setup's Scale (so a scale change rewrites every
  `length` live), a node signature of the tagged jiggle nodes.
- Panel changed → the chain's recipes are recomputed and written into its nodes (values
  and section switches only; never adding or removing nodes).
- A chain's nodes changed in the graph → the chain is flagged `node_edited`; forward sync
  skips it and the panel shows *Edited in nodes* with **Reset to Panel** (writes the panel
  values into its nodes and clears the flag). No reading back: a per-bone edit has no
  per-chain value to land in.
- Structure (rows added/removed, start bone, the chain's bone list and their rest
  lengths) isn't synced: `stale.py` gets a *Jiggle Bones* entry with that signature, so
  the Build panel warns "Jiggle Bones changed since Build".
- Build Nodes replaces the whole tree, as it does today ("Rebuilding replaces the
  generated node tree"): it writes every chain from the panel and clears `node_edited`
  (my call). The *Edited in nodes* line says so: "Build Nodes or Reset to Panel
  overwrites these nodes".

## Left to the builder

- Exact preset numbers (tune in the HLMV compiled preview against a test rig with a
  hair strand, a tail and a breast bone).
- Property ranges/soft limits for the sliders (inside studiomdl's 0..1000 where it clamps).
- The row id scheme for node tags, list row drawing, icons.
- Tests (`tests/test_build.py` style): chain walk and the split stop, length, Looser Tip,
  every preset yields a valid recipe, Build makes and links the nodes, a panel edit
  reaches the nodes, a node edit flags the chain and Reset to Panel clears it, the stale
  warning.
- README row and `docs/how-it-works.md` row for the new panel.
