# Backlog

## Material sphere rendered by HLMV (ready to pick up)

**Status:** was on hold until REDxEYE had a better way for live materials (owner,
2026-12-06). Then: show the HLMV sphere next to the numpy one
(`phong_preview.sphere`, kept as the reference), side by side for comparison.

**Unblocked by SourceIO `master` `7ddf7396`** (installed 2026-12-06): in-memory
`Material` and `Texture` objects. `Texture.from_pixels((H, W, 4) uint8/float32,
srgb=, normal=, clamp_s=, clamp_t=, mipmaps=)` and `texture.update(pixels)`
(bound viewers re-upload); `Material('VertexLitGeneric', {'$basetexture': tex,
'$bumpmap': ..., '$phongboost': 15, ...})`, `material.update({...})` re-renders
every viewer it's bound to; `viewer.set_material(slot, material)` binds it
(None restores the file). No VTF files needed, which removes the blocker below;
`set_material_vmt` / `set_material_params` / `save_material` are gone.

**API REDxEYE sent** (`pylib.studiomdl.OffscreenViewer`, in the installed SourceIO):

```python
viewer = OffscreenViewer(256, 256, shader_dir=sfm_dir)
viewer.load_mesh(positions, normals, indices, uvs, materials=["swatch"], game_dir=mod_dir)
viewer.set_material_vmt(0, vmt_text)   # the current material, no file write
viewer.set_light((0, 1, -1), (1, 1, 1), (0.2, 0.2, 0.2))
frame = viewer.request_frame()         # poll frame.ready() from a Blender timer, then frame.result()
```

**Spike (2026-12-06):** works on the owner's machine (RTX 3070 Ti). Viewer start
0.07 s, `load_mesh` of a 64×32 UV sphere 0.08 s, `set_material_vmt` 0.1 s,
render 5 ms. `shader_dir` is `<game_root>/../platform/shaders/fxc`, as SourceIO's
`compiled_preview._viewer`. `materials()` reports params, errors and ignored keys.

**What blocks a live preview:** textures only load from VTF files under
`game_dir/materials`; there is no in-memory texture call. Phong needs a
`$bumpmap` (the mask is its alpha), so every look needs files: base (colour,
metal in alpha), normal (flat, mask in alpha), `$phongexponenttexture`
(R = (n − 1) / 149, G = albedo tint), phong warp, light warp. Two ways were
offered and parked: tiny swatch VTFs written to a temp folder per change (the
material's averages, like the numpy sphere), or the last export's VTFs (real
detail, stale until the next export). `pylib.vtf.VTFFile.create_from_data`
writes them. Unknown: whether HLMV re-reads a VTF rewritten under the same
name (else use content-hashed names).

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
