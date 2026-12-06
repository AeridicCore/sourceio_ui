# Backlog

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
