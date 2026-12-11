# Backlog

## Preview Source Materials: live materials on SourceIO's compiled model (paused)

**Status:** paused by the owner (2026-12-07) until SourceIO has gradient nodes for
the light and phong warps (REDxEYE).

**Plan as discussed:** a *Preview Source Materials* button builds and compiles
once, turns on SourceIO's *Show compiled model* (`compiled_preview`, the HLMV
viewer in the viewport), and keeps every material slot bound to an in-memory
`Material` from the panel. VMT values (boost, tint, Fresnel ranges, exponent,
rim, albedo tint), the warps and the flat normal update instantly; the Roughness
and Metallic sliders need the full-size textures recomputed (on release);
meshes, bones, flexes and new materials need a recompile.

**Open:** the viewer isn't public (`compiled_preview._previews`); ask REDxEYE
for a hook or read the internals. SourceIO's own `sync_graph` polls the tree's
VMT text every 0.3 s; it shouldn't override, since the tree only changes on
Build (unchecked). With gradient nodes the warps may come from the tree
instead of in-memory textures.

## Opacity: transparent materials and SFM's ambient occlusion

**Status:** open, for when opacity ($translucent / $alphatest) is worked on (owner, 2026-12-10).

SFM draws its screen space AO of what's behind a `$translucent` or `$alphatest`
material onto it, and on every material of a model that uses one unless the QC
has `$opaque` / `$mostlyopaque` (VDC `$ambientocclusion`, tested in SFM). Hair
cards and eyelashes are the usual victims. Options to weigh then: `$ambientocclusion 0`
on those materials by default, and writing `$mostlyopaque` in the QC.

## Phong Warp: removing every default-warp ramp in the nodes

**Status:** open, minor (final review of the panel ⇄ node sync, 2026-12-11).

Removing every ramp of a material's default warp in the node editor reads back
as Phong Warp ticked with no rows, and ticking it with no rows makes the default
ones again (`set_default_warp`): the panel gets new ramps the nodes don't have,
and the two stay apart until the next warp edit or Build Nodes.

## viewTarget: check in SFM (owner)

**Status:** the eye position patch is merged upstream (SourceIO `master` `271303c`; the
add-on needs that or newer). Originally `../sourceio_eye_position.diff`, branch `eye-position`,
for REDxEYE). The owner places the eye position with an empty (bridge of the
nose); the `"eyes"` attachment sits there facing it from between the eyes,
`$eyeposition` copies it, and the eye range is a setting (add-on default ±90).

**$eyeposition finding (2026-12-01):** in compiled models (studiomdl and
pylib) the meshes, bones, eyeballs and attachments keep the frame they are
given in (Loona faces −Y), but `$eyeposition` is stored as (−y, x, z) of the
QC values. Upstream SourceIO wrote the point unchanged, so it landed 90° off
(beside the head). The patch writes (y, −x, z).

**Verified 2026-12-01** on a compiled copy of Loona (built-in compiler), read
back from the `.mdl`, eye position level with the eyes, 3.5 units ahead:

- `eyes`, `lefteye`, `righteye` attachments on `DEF-head`: `eyes` at the eye
  position, each eye's at its side and height with the same offset ahead,
  all X forward, Z up. QC text `rotate -90.54 -90 0` (DEF-head is tilted
  0.54°; the old text `-89.46 90 180` was the same rotation).
- Header eye position equals the eye position, in the eyeballs' frame.
- `eyes_updown`, `eyes_rightleft`: category `eyes`, range −90…90.
- Eyeball centres, forward axis and iris value match the scene.

**TF2 HWM comparison (2026-12-01):** heavy, medic and scout have `eyes`
between the eyeballs and `lefteye` / `righteye` at them, all with X along the
eyeballs' forward and Z along the model's up, the same as ours. Their
`rotate 90 -90 0` is relative to Valve's `bip_head`, whose Y points down and Z
backward (DEF-head turned 180° around X); on DEF-head the same orientation is
`-90 -90 0`. Writing `90 -90 0` on DEF-head would face the attachments
backward. The literal value needs a Valve-oriented head bone (a rig change).

**Left:** owner checks viewTarget in SFM.
