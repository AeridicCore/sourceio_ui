# Phong warp: procedural `$phongwarptexture` per material

## Intent

New materials need `$phongwarptexture` effects (iridescence like Episode Two's
Hunter `models/ministrider/mini_iridescence`, coloured highlight cores and
fringes, cut or shaped highlights), designed in Blender and seen live on the
material sphere while editing. Procedural only: no painted or imported images.

**Revised (owner, same day):** ticked, the ramps are the whole texture, not a
multiplier over a hidden base, and they start as the warp the material gets
anyway (metal: the soft highlight, the reference gold's at Metallic 1; exponent
above 0: black→white, Source's own Fresnel). Reset ticks it on metal. Sections
below describing ramps as multipliers over a base are superseded; see
`docs/how-it-works.md`, *Phong warp*.

## How Source reads it (SDK `common_vertexlitgeneric_dx9.h`, wiki `$phong`)

`specular = pow(R·L, n) × warp(u = pow(R·L, n), v = Fresnel(ranges))`, then N·L,
mask, boost, tint. u = 0 is the highlight's faint edge, u = 1 its centre; v
is the `$phongfresnelranges` value, 0 facing the camera. With a warp, Source
skips its own Fresnel multiply: the rows carry it. 8-bit: texels ≤ 1, so the
warp colours or darkens, `$phongboost` brightens.

The Hunter's warp varies in hue along both axes at once (blue → cyan → green
across, purple → teal down, an orange corner): a product of one ramp per axis
can't make it.

## Approaches
- **A (picked, without images): rows of colour ramps.** Each row is a colour
  ramp across the highlight (edge → centre) at a Fresnel value; the texture
  blends between rows by it. Two rows (0 and 1) start white: no change. Any
  2D gradient like the Hunter's is a few rows.
- B: one image, generated from ramps once. Rejected: tweaks become painting.
- C: texture/shader node graph baked to the texture. Rejected: texture nodes
  are deprecated and a bake per edit is too slow to be live.
- Image source under A: dropped by the owner (procedural only).
- Rewriting `$phongfresnelranges` to `[0 0.5 1]` so rows are the viewing
  angle: dropped by the owner, the ranges stay the user's own values.

## Design
**Data** (`SCB_MaterialRow`): `use_phong_warp` (bool), `phong_warp_rows`
(collection of `fresnel` 0–1 and `ramp`, a Blend texture with a colour ramp,
like the light warp). Ticking the first time adds rows at 0 and 1, white.
Unticking keeps the rows.

**Texture** (`build.py`, one function used by Build and the preview): texel at
column u, row v = base(u, v) × user(u, v).
- v is the row the ranges pick: `clip(fresnel_at(ranges, (1 − N·V)²), 0, 1)`.
  The ranges are written as the user set them.
- user: the rows' ramps at u, blended linearly by v; clamped past the
  first/last row; one row means the same ramp at every v.
- base, `$phongexponent` > 0: v, the Fresnel multiply Source skips with a
  warp; above 1 it is capped (Source reads the texture at v ≤ 1).
- base, `$phongexponent` 0: the add-on's soft-highlight warp, as today.
- Size stays 256 × 32 (`PHONG_WARP_SIZE`), BGR888, no mipmaps.

**Panel** (Source Material Settings, after Light warp; greyed without Phong):
header tick **Phong warp**; the texture as written, drawn wide under it
(columns: edge → centre, rows: Fresnel 0 → 1); per row a Fresnel slider, its
ramp and a remove button; **Add ramp** (copies the nearest row, at the middle
of the widest gap). Ramp edits redraw the sphere and strip at once.

**Preview**: the sphere samples the same texture (64 × 16) at
(pow(R·L, n written), v), replacing its Fresnel strength, for both exponent
paths. Keyed into the icon cache like the light warp ramp.

**Copy / paste**: carry the warp tick and rows (Fresnel values and ramp data).

## Calls made by the builder

- Ramps are multipliers over what the material already does, not the whole
  texture: white = unchanged, so ticking it never breaks a tuned material
  (up to Source's cap of the Fresnel at 1 while a warp is on).
- Warp off: exports exactly as today.
- Blend between rows linearly in v, ramps keep Blender's own interpolation.

## Non-goals

Image warps, painting, importing Valve's VTFs, per-texel warp choice, HDR
warps.
