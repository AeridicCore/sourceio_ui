# Flex sliders and panel mutes (Flexes panel)

## Intent

Try every SFM slider of the character from one place, and leave flexes out of the export
without muting shape keys on the models.

## Owner's rulings

- One row per **SFM slider** (`flex_plan` controller). A stereo controller (`X.L`/`X.R`) has its
  slider split in two (left, right). Correctives (`A_B`) get no row.
- Moving a slider sets the shape key of that name on **every** exported mesh that has it (no
  drivers). The selected row's info lists those meshes, and the correctives the flex feeds.
- Mute lives in the panel only; Build makes no rule nodes for muted flexes.
- Keeping them out of SourceIO's export: **approach 1**, mute for the run only.

## Approaches (for the export)

SourceIO's `complete_flex_rules` gives every unmuted shape key without a rule an automatic
controller, so leaving rules out is not enough.

1. **Chosen:** Run (Preview / Export / Compile, and Package's export) mutes the panel-muted keys
   on the meshes, runs SourceIO, then restores every key's mute exactly. No SourceIO change.
   Limit: running SourceIO from the node editor ignores panel mutes.
2. A SourceIO switch on the Flex Rules node turning off automatic controllers: needs an upstream
   PR; the add-on would depend on our fork until merged.
3. Build mutes them on the meshes: rejected (touches the models).

## Design

- `SCB_FlexRow` (`settings.flexes`, `flex_index`): `name` (controller), `stereo`, `mute`. The
  list is refreshed from the plan by Scan and when shape-key names or mutes change (the existing
  depsgraph handler); a row's mute follows its name.
- Sliders: row properties with get/set, no storage. Get = the key's value on the first mesh that
  has it; set = that value on every non-skipped mesh with the key. Stereo rows: Left sets `X.L`,
  Right sets `X.R`. Range soft 0..1, hard −10..10 (Blender's shape-key limits).
- `plan_flex(meshes, muted=())`: a muted controller's shape keys are skipped like mesh-muted ones,
  and so is every corrective with a part among them (builder's call: it only makes sense with
  its parts, instead of becoming its own slider as with mesh mutes). The plan reports the
  `(object, shape)` pairs muted for the run. Slider counts, the 128 warning and stale tracking
  all see panel mutes.
- Mesh-muted keys behave as today: no row, listed in "Will be muted", Build mutes other copies.
- Info under the list (selected row): `On: body, head` and `Correctives: Smile_Blink (body)`.

## Left to the builder

UI layout details, the refresh trigger's exact hook, test fixtures.
