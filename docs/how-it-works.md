# SourceIO UI: how it works

The full rules behind every panel, for when the [README](../README.md) is not enough.

## Panels

### Model Setup

| Setting | Meaning |
|---|---|
| Rig | The armature. Scan fills it when empty with the armature in the most meshes' Armature modifiers (parenting doesn't count). A rig already in the field is kept. Still empty (no armature in any modifier): a static prop, see Models. Without a Rig the Eyes, Procedural Bones and Jiggle Bones panels are hidden. |
| Bone Renames | Optional Text of `Blender name = exported name` lines (SourceIO's bone rename table). |
| Game Root | Game folder (with `gameinfo.txt`) that receives the materials and the compiled model. Picking `…/SourceFilmmaker/game/usermod` sets Content Root to `…/SourceFilmmaker/content/usermod` and creates that folder if it's missing. |
| Content Root | Folder that receives the compile sources in `sourcefiles/<model name>/` (QC, meshes, VRD, SourceIO's export cache; *Direct Export* writes only the cache and VRD unless *Package to Content Root* is on), and the packaged model. |
| Model Path | Compiled `.mdl` path, starting with `models/`. Read as SourceIO needs it: `\` becomes `/`, a missing `models/` or `.mdl` is added (`models/a/b` → `models/a/b.mdl`). Editing it sets Material Folder to the same path without `.mdl`. The folder button opens the game root's `models/` (the file may be new) and keeps the path from the last `models` folder on. |
| Material Folder | Folder under `materials/` for the VMTs and VTFs. Editing it changes nothing else. The folder button opens the game root's `materials/` and keeps the path below the last `materials` folder. |
| Scale | Blender units to Source units; 39.37 (metres to inches) by default. Never add `$scale` yourself. |
| Compiler | *Direct Export* (default; in memory, no QC files), *Built-in studiomdl* (SourceIO's), *Blender Source Tools* (folder containing `studiomdl.exe`), or *Custom Command*. |
| Keep Existing VMTs | SourceIO's *Keep existing VMTs* on the output node: VMTs already in the game folder are not written over; VTFs are, and missing VMTs are created. |
| Package to Content Root | After a successful **Compile**, SourceIO's *Package* copies the `.mdl` with its sidecars and the VMTs and VTFs it uses into the content root, in the game layout (`models/…`, `materials/…`). With *Direct Export*, SourceIO's *Export* also writes the QC and DMX meshes into `sourcefiles/<model name>/`, so the model can be compiled from them. With *Create IK Rig Script* on, the rig script is copied too, from the game root's `scripts/sfm/animset/<name>.py` to the same place under the content root. Over 128 flex controllers, the QC's first line is a warning comment: stock studiomdl can't compile it; use [REDxEYE's studiomdl_v2](https://github.com/REDxEYE/studiomdl_v2). |
| Create IK Rig Script | Also write an SFM rig script named `<mdl name>_rig` (characters other than letters, digits and `_` become `_`). Build adds SourceIO's *SFM IK rig* node with *Detect bones* applied: pelvis, chest, head and an IK chain per arm and leg found in the rig. Build refuses when no pelvis is found. Greyed out without a Rig, and Build leaves it out then. In SFM: right-click the model's animation set, *Rig* › `<mdl name>_rig`. |

A custom command takes `{game}` and `{qc}`, for example:

```
"C:/…/SourceFilmmaker/game/bin/studiomdl.exe" -nop4 -game {game} {qc}
```

Bone Renames, beside the field:

- **Auto** (A) fills the Text with `bip_` names by the pattern of ReVAmped's
  `bip_ify.qci` (`bip_names.py`). On a rig with `DEF-` bones only those are
  renamed (named without the prefix); on any other rig every bone is, except
  names already `bip_`/`hlp_`. Spine, limbs, toes and fingers get Valve biped
  names, from Rigify names (`forearm.L` → `bip_lowerArm_L`, twist segment
  `forearm.L.001` → `hlp_forearm_L`) and the older ReVAmped ones
  (`LeftForearm`, `Spine1`, `LeftFinger21`). Every other bone:
  `<stem>[.<qualifier>…][.L|.R][.NNN]` → `bip_<stem>[_<qualifier>…][_n][_L|_R]`
  with `n = NNN + 1`; the side may also be a last `_L`/`_R` or a
  `Left`/`Right` word; a chain's first bone gets `_1` when the rig has more of
  it, a lone bone no number; digits in the stem go before the qualifiers
  (`lid1.B.L` → `bip_lid_1_B_L`) except on lips (`lip1.T.L` → `bip_lip_T_2_L`);
  CamelCase is split and lower-cased (`UpperTeeth.L` → `bip_upper_teeth_L`),
  all-caps words stay. Renames already in the Text stay. No two bones end up
  with one name (`bip_names.unique_names`; SourceIO refuses it, and Build
  checks it first). A clash goes to the bone whose own name says it, and the
  other takes its own name bip_-ified: `DEF-pelvis` keeps `bip_pelvis` and
  `DEF-spine` (Valve's pelvis) becomes `bip_spine`; `DEF-jaw` keeps `bip_jaw`
  and `DEF-jaw_master` becomes `bip_jaw_master`. A hand rename in the Text
  gives way to another bone's Auto name and takes its own Auto name; when every
  candidate is taken, `_2`, `_3` … follow. A few qci lines are one-off choices the
  rule doesn't reproduce (`pompom_handle` → `bip_pompom_1`, `UpperTeeth` →
  `bip_teeth_T_1`, `LeftEarTip` → `bip_ear_2`); import the qci after Auto
  when an existing model must keep those.
- **Folder** imports the `$RenameBone` lines of a `.qci` (e.g. `bip_ify.qci`).
  Names match in any case, as in studiomdl (`DEF-Head` renames `DEF-head`),
  and a line in the rig's own case wins. A rename from the file replaces that
  bone's line. Lines for bones the rig doesn't have are dropped.

### Models

Every mesh deformed by the rig, with a role:

| Role | Exported as | Scan picks it for |
|---|---|---|
| `$model` | Always-on part | Meshes named *head*, and the *body* mesh (the one with most shape keys if several) |
| `$bodygroup` | A switchable choice in a bodygroup | Other meshes |
| Eye | Its own `$model` with an `eyeball` | Meshes made only of eye materials |
| Skip | Nothing | Merged meshes mixing eye and other materials |

*QC Name* is the name of a `$model` or Eye mesh in the QC and its mesh file.
A bodygroup choice's mesh file is named after its object. Scan derives names
from the object: lower case, `.001` suffixes removed, other symbols turned
into `_`.

SFM also lists every `$model` (and each eye) as a bodygroup with one choice:
studiomdl makes each `$model` a bodypart.

Without a Rig (a static prop), Scan takes every mesh in the scene, each as a
`$model`, and the model compiles with one `root` bone (SourceIO's).

A ⚠ on a row: Scan found vertices with no weight above 0 in a vertex group
named after a bone of the rig, which SourceIO's export refuses (a mesh parented
to a bone of the rig needs none). *Fix Missing Weights* (selected row, not in
Edit Mode) gives each of those vertices its two nearest bones in the rest
pose, measured to the bone segment in world space, blended by inverse
distance. Only bones the mesh already has weights for count; a mesh with none
uses every deform bone. The count refreshes on Scan and after the fix.

On an Eye row the ⚠ can also be `both_eyes`: Scan found the mesh holding both
eyes (`eyes.holds_both_eyes`). Its faces are grouped by loose part and
material, and their rest-world centres lie on both sides of X = 0. That
catches eyes joined at the middle with a material each, while one eyeball
wider than its offset from the middle stays one group. *Split Eye Mesh*
(selected row, Object Mode) copies the mesh into `<name>.L` and `<name>.R`,
each with its side's groups, only the materials it uses, and nothing
selected, so a leftover selection can't move the eye's centre. Modifiers,
vertex groups, parent and shape keys come along. The original is hidden and
set to Skip, and a Scan makes the copies Eye rows with the original's eye
bone and iris angle.

#### Bodygroups

Inside Models. Works like Blender's bone collections:

| Control | Action |
|---|---|
| List | Pick a bodygroup. Double-click renames it. |
| **+** / **−** | Add a bodygroup with the selected `$bodygroup` meshes (empty if none) / delete it, giving its meshes bodygroups of their own. |
| Arrows beside the list | Order of SFM's bodygroup list. |
| **Assign** | Move the selected `$bodygroup` meshes into it, last, in Models-list order. Other selected meshes are skipped. |
| **Remove** | Take the selected meshes out; each gets a bodygroup of its own. |
| **Select** / **Deselect** | Select the bodygroup's meshes in the viewport. |
| Contents list and arrows | Order of the choices. The first is the one SFM shows by default. |
| **Blank** | A switched-off choice after the meshes (on by default). |
| **Hidden** | Drawn when Blank is on: the blank choice goes before the meshes instead, so it is the default and the bodygroup starts switched off in SFM. |
| **Create Bonemergeable .MDL** | Every mesh choice is also its own model output (`SFM piece <file>`, model path `<Model Path folder>/<file>.mdl`, `<file>` its mesh file name), compiled, exported, previewed and packaged right after the main model by the Build panel's buttons. It has one `$model` (the mesh), only that mesh's materials (the main model's VMT nodes), Bone Renames, and the flexes planned on that mesh alone: only shape keys it has, panel mutes and keys skipped on the character skipped too; a corrective whose parts aren't all on the mesh is its own slider. It gets the helpers whose helper bone, and the jiggle chains of which any bone, has weight on the mesh. The compiler keeps the bones the mesh and its helpers use (with their parents) and drops the rest, which bonemerge doesn't need. Build refuses two models with the same file name. Live preview and Simulate stay on the main model. |

Selection comes from the viewport or any Outliner (with Sync Selection on),
which is how you pick hidden alternatives. When no selected mesh is a
`$bodygroup`, Assign and Remove use the mesh selected in the Models list.

Every `$bodygroup` mesh is in exactly one bodygroup. Setting a mesh to
`$bodygroup` (or scanning it) puts it in the bodygroup named after it. A
bodygroup left empty is deleted. A mesh deleted from the scene leaves the
Models list and its bodygroup at once, without a new scan.

### Materials

| Shader | Use |
|---|---|
| VertexLitGeneric | Default, teeth included. The Teeth shader renders broken in SFM, so it isn't offered. |
| UnlitGeneric | Unlit, full-bright. |
| Eyes / EyeRefract | Eye materials only; the shader is chosen in the Eyes panel. |

The list shows only materials an exported mesh (not *Skip*) uses, and rows of
deleted materials (scan again); *Bake All Layered* counts only those.

The base texture and normal map are read from the material's Principled
BSDF. A material with no texture gets SourceIO's *Solid Color* node of its base
color (8×8, or the size of the textures it's combined with).
*Flip Green* converts an OpenGL (Blender) normal map to DirectX (Source). Scan
turns it on unless the map is already DirectX: its image name contains
`directx`, or its node chain separates and recombines the color channels.

Files are named after the material, in `materials/<material folder>/`:
`<material>.vmt`, `<material>.vtf`, `<material>_n.vtf` (normal map),
`<material>_iris.vtf` (eyes). Dots become underscores (`eyeball.L` →
`eyeball_L`). Source cuts a name at its last dot, so the model would ask for a
missing material and show a checker. The meshes use the same dot-free name.
Eye materials always export as `eyeball_l` (left eye) and `eyeball_r` (right
eye), whatever their Blender names are. So each eye needs its own material
(picking an Iris Texture splits a shared one, see Eyes).
Build stops if two materials end up with the same file name, ignoring case.

A warning icon means the material's color, normal, roughness or metallic is
not a single plain image (several images, color adjustments, Bump nodes, node
groups), as with Ucupaint and other layered setups: only the first image (or,
for roughness and metallic, the slider value) is exported. Under the warning,
**Bake Textures** bakes what Blender shows into the textures the export uses.
**Bake All Layered** (above the list) bakes every warned material that an
exported mesh uses. Eye materials and materials no exported mesh uses are
skipped; the skipped ones are listed when it finishes. Both buttons work like this:

- Only the layered channels: the base color (exactly the Principled Base
  Color), the normal (tangent space; *Flip Green* is turned on), and
  Roughness / Metallic (exact values, Non-Color) for Phong.
- On the exported meshes that use the material, at rest pose, in their
  render UV map. Copies of them are joined into one object first: Cycles sets
  up each bake once per object (about 10 s at 4096², however few faces). A
  mesh that lists the material without using it is left out; an exported mesh
  using it without UVs stops the bake.
- One sample per pixel, Cycles' default 2048-pixel tiles (one sample is exact
  for these flat emission and normal bakes; the time goes into evaluating the
  material's nodes for every covered pixel).
- At the size of the largest image in that channel (1024 without one), into
  packed images `<material>_baked`, `<material>_baked_n`,
  `<material>_baked_rough` and `<material>_baked_metal`. The first two become
  the material's Base Texture and Normal Map; the others feed Phong.
- No transparent or black areas: everything outside the UV islands takes the
  color of the nearest baked pixel (a jump-flood fill, on a grid at most 1024
  wide: about 2.5 s for a 4096² texture), as in the eye bake.
- Each texture is announced in the System Console with its time
  (`SourceIO UI: baking body_female: normal (4096×4096)`, then `… baked
  body_female: normal in 9.6 s`). **Bake All Layered** bakes one material at a
  time and shows which in the status bar; **Esc** stops it after the current
  material, keeping what's baked.
- On the CPU, like the iris bake: on the owner's eGPU a live-session bake ran
  8× slower on the GPU (10 s against 1.3 s at 1024²), and an eGPU can drop out
  mid-bake.
- The .blend is saved first. Your objects and materials are not changed.

Press **Bake Again** after editing the layers; it reuses its images.

**Roughness / Metallic sliders** (above Source Material Settings): export-only
offsets (`roughness_offset`, `metallic_offset`, −1..1) on what `scan.phong_sources`
traces. A value gets the offset added; an image channel gets it per texel
through a SourceIO Math node (ADD, clamped 0..1) before PBR to Phong and the
base alpha, and every sampled use (mean F0, soft tail, full metal, reset
defaults, the sphere) applies the same `scan.shifted`. The sliders show the
mean as the export reads it (per-texel clamped, over `build._thumbnail`'s 64²
evenly spaced samples) and set the offset that gives the dragged mean by
bisection. The Blender material is never written. Copy/paste of material
settings doesn't carry them: they're relative to each material's own maps.

**Source Material Settings** (VertexLitGeneric only, settings per material):
Phong (on by default), Rim Light, Ambient Occlusion, Light Warp and Phong Warp;
Rim Light and the warps grey out without Phong. *Ambient Occlusion* works
without Phong: `$ambientocclusion` (0–1, how much of SFM's screen space AO the
material takes) and `$ambientocclusiontint` (the color the AO darkens towards),
written only when changed from 1 and black; with its checkbox off (on by default)
the VMT gets `$ambientocclusion 0` and no tint. They're SFM VertexLitGeneric's own
(stdshader_dx9: "Amount of screen space ambient occlusion to use (0..1
range)", "Ambient occlusion tint"); `$AmbientOcclColor` is EyeRefract's. Needs
SourceIO's VertexLitGeneric node with both (upstream since 2e7a2294); the HLMV and numpy
spheres don't show SSAO. The panel holds the VMT values
themselves. They are set from the material once, when the row is first scanned
(or built, for rows from before), and stay the user's afterwards; the refresh
button on *Phong* sets them again, Phong Warp included (*Phong Warp* below:
ticked with its default ramps on metal, unticked and empty on non-metal). From
the mean metalness m (the Metallic value, or its image's mean):

| Value | Starts at |
|---|---|
| `$phongexponent` | 0 on metal (from the roughness, below), 1 on non-metal |
| `$phongboost` | 1 + 14 m (1 non-metal, 15 metal) |
| `$phongtint` | non-metal: the Specular Tint; uniform metal on a solid color: lerp(1, Solid color^1.2, m), linear; otherwise white |
| `$phongfresnelranges` | `[0 0.5 8]` |
| `$rimlight` / `$rimlightboost` / `$rimlightexponent` | on / 1 + 9 m / 4 |

These are the owner's gold (metal 1, roughness 0.25; `$phongboost` 15, as set
in its SFM VMT) and cloth (non-metal) tuned in SFM. The panel calls a phong
warp row's position (`fresnel`) *View Angle*. Build then:

- Any metalness (an image, or a value above 0): the base texture gets the
  metalness in its alpha and the VMT `$blendtintbybasealpha 1` with
  `$color2 [0.3 0.3 0.3]`, so only metal diffuse darkens. No `$envmap`.
- The normal map, green flipped if *Flip Green* is on (without one a *Solid
  Color* node of *Flat Normal*, (0.5, 0.5, 1) by default, rendered at the
  roughness/metalness images' size or 8×8), goes through SourceIO's *PBR to Phong*, whose output with the
  phong mask in alpha becomes `<material>_n.vtf` (`$bumpmap`).
- `$phongexponent` above 0: written as is, no exponent texture (a warp texture only with *Phong Warp* ticked). The
  phong mask (normal map alpha) is one rule of the roughness for every
  material, `min(1, ((1 - r) / 0.7) ^ 2.06)`: full at 0.3 and smoother, 0.5 at
  0.5, 0 at 1. Equal roughness gets equal mask wherever two materials meet;
  an earlier rule anchored each material at its own glossiest part and left a
  seam between head and hair, both 0.5 there. The two points are the owner's
  calls in SFM (the body's glossiest skin at full mask, a single 0.5 at half);
  the curve was picked there over linear 1 - r and a steeper energy curve.
- `$phongexponent` 0: from the roughness per texel. Roughness and Metallic are
  the baked image while the input is still layered (a bake left from before it
  was flattened is ignored), else an Image Texture plugged straight into the
  Principled input (its color, or its Alpha), or one channel of it through
  Separate Color (RGB mode), else the input's value; anything else counts as
  layered: bake it, or the value is used. Channel images (and the flat
  normal) of another size are resized to the normal map's, or to the largest
  channel image without a normal map.
  - The exponent n is the Blinn exponent matching GGX, `2 / roughness⁴ - 2`,
    divided by 4 because Source raises R·L, not N·H. It is written as
    n / (K × 3²) into `<material>_phong.vtf` (`$phongexponenttexture`,
    uncompressed RGBA8888: these low exponents sit in a few levels of red that
    DXT would round away), K = 3.5, or the roughest texel's n / 9 when that is
    lower (so rough materials still widen instead of clamping at exponent 1).
    Full metal (Metallic averaging 1) always uses K = 3.5, to match its warp
    (below): its texels rougher than about 0.35 clamp at exponent 1, a narrower
    highlight than 3 times the roughness's.
  - A 256×32 `<material>_phongwarp.vtf` (`$phongwarptexture`, BGR888, clamped,
    no mipmaps, written from ramps: see *Phong Warp* below) turns the shader's s = pow(R·L, n') back into a GGX-like lobe
    3 times wider than the roughness's (standing in for Blender's large lights
    and environment): texel F × 1 / ((1 - K ln s)² s), the lobe term capped at
    1, with column s and per row F, the material's Schlick Fresnel curve
    `[1, (F0 + (1 - F0)·0.5^2.5) / F0, 1 / F0]` for its mean F0 (non-metal
    F0 = ((IOR - 1) / (IOR + 1))² × 2 × Specular IOR Level, as Cycles; metal the
    linear luminance of the color Blender renders). The shader looks the row
    up at the `$phongfresnelranges` value and skips the ranges' own multiply.
    The texture is divided by the reference gold's largest value (Fresnel
    `[1 1.334 2.89]`), clipping at 1, so `$phongboost` means the same on every
    material.
  - Full metal gets the owner's reference gold warp whatever its color or
    roughness: Fresnel `[1 1.334 2.89]` (the gold's F0 0.346) and K 3.5, the
    curve of `gold_phongwarp.vtf` tuned in SFM. Metallic below 1 keeps its
    own Fresnel curve and K. The sphere preview follows both, including the
    clamp at exponent 1.
  - The mask is energy-scaled against the reference gold: 1 on metal and
    F0 / 9 on non-metal texels, × (n + 2) / 129.5, because Source's
    `pow(R·L, n)` peaks at 1 whatever the exponent.
  - White `$phongtint` on metal means `$phongalbedotint` (the undarkened base
    texture, masked by the metalness in the exponent texture's G).
- SFM's VertexLitGeneric doesn't tint the rim by `$phongalbedotint` or
  `$phongtint` (seen in SFM).
- *Light Warp*: SourceIO's *Color Ramp* node on the row's own ramp (a Blend
  texture, so edits show in the tree without a rebuild) becomes a 256×16
  `<material>_lightwarp.vtf` (`$lightwarptexture`, BGR888, no mipmaps,
  clamped) at half value (*Scale* 0.5), because the shader looks it up at (N·L + 1) / 2 and
  doubles the texel. Ticking *Light Warp* the first time makes a ramp with
  Source's own falloff; unticking keeps the ramp aside (`lightwarp_off`) for the
  next tick.
- *Phong Warp*: rows of color ramps (`phong_warp_rows`: a Fresnel value and a
  Blend texture each). The shader samples the warp at
  `(u = pow(R·L, n), v = clamp(Fresnel(ranges), 0, 1))` and multiplies the
  highlight by it instead of by the Fresnel (SDK
  `common_vertexlitgeneric_dx9.h`). Ticked, the ramps are the texture: texel
  at (u, v) = the ramps sampled at the texel centres and blended linearly by v
  between the rows around it (clamped past the first and last), clipped to
  0..1. Unticked, metal at `$phongexponent` 0 still gets the soft-highlight
  warp above, written from the same default ramps the rows start as
  (`build.default_warp`, on ticking without ramps and on reset), so ticking
  changes nothing until a ramp is edited: at exponent 0 the soft highlight as ramps
  at Fresnel 0, 0.5 and 1 (its Fresnel curve is linear between them; values
  above 1 kept so the blend is exact), each with 4 stops and B-spline
  interpolation. Full metal uses `build.REFERENCE_STOPS` (stops at 0, 0.016,
  0.70 and 1), searched against the preview sphere of the exact
  `gold_phongwarp.vtf`: within 13 of 255 there, 1 on average, a faint ring
  around the highlight; with 4 stops linear and ease reached 31 at best, and
  10 linear stops were within 5. Other metals fit their own curve
  (`build._fit_lobe`: inner stops from a grid, values minimax relative to the
  curve; about 2 s the first time in a session, 0.4 s after). Above 0 Source's own Fresnel multiply,
  black at 0 and white at 1. Reset ticks it on metal (the warp it exports
  anyway) and unticks it, ramps deleted, on non-metal. Either way the warp is
  SourceIO's *Phong Warp* node with one *Color Ramp* node per ramp (ticked: on
  the row's own ramp; unticked: on the node's own, filled with the default
  stops), written as the 256×32 `<material>_phongwarp.vtf`; no image is
  generated. Against the exact curve the 4 stops undershoot the highlight's
  centre on the gold's texture (texel 72 where `gold_phongwarp.vtf` has 91 on
  the facing row); on the sphere, with `$phongboost` 15, that is the 13 of 255
  above. `$phongfresnelranges` are always written as set. The sphere and the panel's
  square use the same `warp_at` as Build, at the texture's 256 columns,
  interpolated between them as Source filters the texture.
- VMT numbers are written with 6 significant digits, so float32 values come
  out as typed (`0.3`, not `0.300000012`).
- Phong off: the normal map is exported as before and the VMT has no phong.
- Bakes of Roughness and Metallic go through a Math node first, so a color or
  vector source is baked as the single value the Principled input reads (the
  average of a vector), not as its separate channels.
- The panel's sphere (`phong_preview.py`) runs the same maths on a 256² sphere
  seen head-on: half-Lambert squared (or the light warp ramp) for a key light
  (upper left, front, 1.0) and a back light (upper right, behind, 0.6), ambient
  0.05, `$color2` 0.3 by the metalness; Phong `pow(R·L, n)` × mask (1 -
  roughness) × Fresnel × boost × tint, or on `$phongexponent 0` the warp's lobe
  1 / (1 - n/9 · ln R·L)² with its Fresnel rows and energy mask; the untinted
  rim (ambient × boost × (1 - N·V)^exponent, up-facing) over it by `max()`.
  Roughness, metalness and color are the texture averages (images read once
  and cached). Soft-clipped with 1 - e^(-x), then sRGB. A new look renders on a
  worker thread; the panel keeps the last sphere until it's done.
- Beside it, when the game root's `../platform/shaders/fxc` has SFM's
  VertexLitGeneric and SourceIO's viewer takes in-memory materials (master
  ≥ 7ddf7396), `hlmv_preview.py` renders the same look through SourceIO's HLMV
  `OffscreenViewer`: one viewer per session with a UV sphere of radius 10 (about
  a head; clockwise triangles, Source's front faces) and an empty temporary game
  folder, an orthographic camera in front on −Y in Source's axes (Z up), and the
  numpy sphere's lights and ambient (`hlmv_preview.LIGHTS`: view (x, y, z) →
  model (x, −z, y), as directions of travel). SFM's rim light comes from those
  lights and the ambient, which the numpy sphere only approximates, so the rims
  still differ. One in-memory `Material` updated in place, with 4×4 `Texture`s: base
  (average color in sRGB, metalness in alpha), normal (*Flat Normal*, the mask
  in alpha), exponent (R = (n′ − 1) / 149, G = metalness), plus the real phong
  warp (`build.phong_warp_texels`) and light warp; VMT values as Build writes
  them (`phong_preview.phong_terms` shares the mask and exponent with the numpy
  sphere). Alpha from the depth. A new look is set on the swatch from a timer and
  the viewer renders it while the UI goes on (`request_frame`, polled), into the
  same icon cache; the last sphere stays meanwhile. Without HLMV only the numpy
  sphere shows.

**Preview Source Materials** (under the material list): turns on SourceIO's
*Show compiled model* for the generated tree (the last compiled `.mdl` drawn in
the 3D view by SFM's shaders), greyed with the reason until the tree exists and
`<game root>/<model path>` is compiled. It has no rebuild loop of its own: it
shows the tree the sync (below, *Sync*) keeps current, and SourceIO's graph sync
(0.3 s) carries tree changes to the compiled model's materials, with the
textures the compiled files don't match made in memory. Eye materials, meshes,
bones, flexes and new materials need a compile.
shortcut: reads SourceIO's preview internals (`compiled_preview._previews`); a
public hook from SourceIO would replace that.

### Eyes

Setting a mesh to Eye switches its material to the Eyes shader and measures
the eyeball diameter, iris size and eye bone.

**Eye Position (viewTarget)**

1. **Place Eye Position** adds an empty, parented to the eye bone, between
   the eyes. It first measures every Eye mesh again (Diameter and the iris
   width, otherwise measured once when the mesh is first set to Eye), so
   meshes edited or split since then are measured as they are now.
2. Move it where the viewTarget should aim from, usually the bridge of the
   nose. The ↺ button beside **Store Eye Position** puts it back between the
   eyes (the spot Build uses when it was never placed).
3. **Store Eye Position** keeps the point and deletes the empty. The first
   Store also sets *Eyes Convergence Offset* to the optimal convergence angle.

The `eyes` attachment sits at the eye position, facing it from between the
eyes, and `$eyeposition` copies it. `lefteye` and `righteye` get the same
rotation at each eye's side and height, the same distance ahead. Rotations
are written the way QC authors write them (`rotate -90 -90 0` on an upright
head bone). With two Eye meshes and no stored eye position, Build stores the
default one between the eyes, as if you had placed and stored it without
moving the empty. It also centres *Eyes Convergence Offset* if it's still 0. With an
empty being placed, Build leaves it alone. With one Eye mesh and no stored
position, SourceIO places the attachments at the eye, facing forward, and warns.

**Shared by both eyes**

| Setting | Meaning |
|---|---|
| Shader | Eyes (dx8, default) or EyeRefract. |
| Eye Range | Range of the `eyes_updown` / `eyes_rightleft` controllers, ±90° by default. |
| Eyes Convergence Offset | How far a pupil looking straight ahead moves toward the outer corners (negative: toward the nose). See below. (Stored as `pupil_angle`.) |
| Iris Angle | How far the irises turn outward (Valve uses 2–4°). Build gives the left eye the QC's negative sign. |
| Diameter | Eyeball diameter, measured from the mesh or stored from the spheres. |
| Iris Size | Size of the iris texture on the eye, as a percentage of the measured or baked width (100%). Below it, each eyeball's QC numbers (`build.eyeball_qc_lines`, from the same `eyeball_values` Build uses, rounded to float32 like the Eyeball node): `X: ±x Y: y Z: z \| diameter angle iris` when the eyes mirror each other within 1e-6, else one line per eye. |

**Eyeballs** (`eyes.SCB_OT_PlaceEyeballs`): an eye's centre is
`eyes.eyeball_centre`, the stored sphere's when placed, else the mesh's vertex
average (the selection's, if any). A flat eye shell puts that average on the
shell, while Source's eyeball is a sphere behind it. *Place Eyeballs* adds a
wireframe UV sphere per Eye row: a unit-sphere mesh (not rendered, drawn in
front, tagged `eyes.SPHERE_TAG` so Scan leaves it out) scaled to the eye's
radius. The left eye's is parented to the eye bone like the eye position
empty. The right one shares its mesh and follows it, mirrored across X = 0
(Copy Location with X inverted, Copy Scale), and can't be selected. *Store
Eyeballs* takes the left sphere's rest-world centre and its diameter, 2 ×
the largest world scale (SourceIO's rule for a sphere of size 1), gives the
right eye the mirror image, measures the iris
width again from the new centres, and deletes the spheres and their mesh. The centre feeds
Build's eyeball, the optimal convergence angle, the default eye position, the
iris measurement and the iris bake. *Place Eye Position*'s re-measure leaves a
stored diameter alone. ↺ puts the sphere on the mesh's measured centre and
size; ✕ forgets the spheres and measures again. Place and Store refuse an Eye
mesh that holds both eyes, checked then rather than from Scan's flag (which
they set, so the ⚠ and *Split Eye Mesh* show): one sphere over both eyes has
no mirror, and the default eye position would land on that one eye. *Split
Eye Mesh* deletes a sphere left on the mesh it splits.

*Eyes Convergence Offset*: Source turns the pupil around the exported eyeball centre.
When a lattice moves the visible eye away from that centre, the pupil reaches
one corner early and rolls past it while never reaching the other. Build
moves the exported centre sideways along the eye bone's X by
radius × tan(angle); the meshes stay as they are and the per-eye attachments
follow. *Optimal convergence angle*, below the field, is the angle that
centres the pivot under the visible eye (after modifiers), where the pupil
travels equally far both ways.

**Per eye**: set in Materials when the eye material is selected there (the
bone belongs to the eye mesh using that material).

- *Eye Bone*: the bone the eyeball turns with, usually the head. Scan takes
  the mesh's most-weighted bone, or its parent when that bone is an eye bone.
- *Iris Texture*: the image found in the eye material, or **Bake from
  Material**. The bake renders the eye straight from the front (the view
  Source projects onto the eye), so procedural and parallax irises work.
  Everything around the eye takes the color of the eye's edge, so the
  texture has no transparent area. It saves the .blend first (when it has a
  path), renders 512×512 with CPU Cycles in a temporary scene, and doesn't
  change your mesh or material.
- Picking an *Iris Texture* in the panel (also again, the same image) pairs
  the other eye (`eyes.pair_other_eye`): if its material has no iris texture it gets the
  image under the mirrored name (`bpy.utils.flip_name`, extension kept; else
  the last side marker between separators flipped, `eyeball_L_color` →
  `eyeball_R_color`, `iris_Left_blue` → `iris_Right_blue`; `<name>.R`/`.L` when
  the name has no side), or a copy of the picked one under that name. An existing
  image or material counts whatever its letter case (`eye_r_iris.png`). When both
  eyes use the picked material, the other eye's
  slots first get a copy of it under the mirrored name (an existing material
  with that name is used instead), with a material row holding the same
  settings; mesh-linked slots shared by both eyes switch to Object links.
  Scans, shader switches, bakes, Separate Eyeball Color and node read-back
  don't pair.
- **Separate Eyeball Color**: for an iris texture with the eyeball painted
  around it (a bake, or a texture that came that way). The eyeball color is
  the median of the image's border. Pixels within a small tolerance of it
  that connect to the border become transparent, so eyeball-colored
  catchlights inside the iris stay. Rim pixels are unmixed: their alpha is
  how far they sit from the eyeball color towards the nearest iris color,
  and the eyeball part is taken out of their color, so no fringe of the old
  eyeball shows over a new one. The result is a new packed image
  `<material>_iris` (your image is kept), and the eyeball color becomes the
  material's *Eyeball Color*. An image that already has transparency is
  refused. About 0.4 s at 1024², 7 s at 4096².
- *Eyeball Texture / Color* (Eyes only): the rest of the eye, white by
  default. EyeRefract has no base texture; its `$eyeballradius` comes from
  the diameter.

The eye's centre is the average of its **selected vertices** (all vertices
when none are selected), read before modifiers. Select the eyeball's
vertices in Edit Mode and Build again to move it.

### Flexes

Shows how many sliders and flex controllers the model will have, the shape
keys Build will mute, and the controllers it will rename.

- Muting a shape key leaves that flex out: a name muted on any mesh is left
  out on every mesh. Build mutes the other copies too (Ctrl+Z undoes it).
- Keys named like `=== Section ===` are dividers and are always left out.
- Keep it at 128 flex controllers or fewer: SFM's studiomdl and HLMV crash at
  129. A stereo controller counts as two, and the eyes add their own.
- Flex keys are counted apart from controllers: each rule target `(mesh, shape
  key)` is one. SourceIO's own studiomdl (*Built-in studiomdl*, *Direct
  Export*) stops at 512, and an older SourceIO sends keys that move nothing too
  (the compiler drops them only after counting them). **Compile** runs
  `build.flex_key_problem` first and stops with the count and the meshes whose
  keys move nothing, instead of failing after every mesh is captured. SFM's
  studiomdl.exe takes more (600 compiled in a test).

**The list** (`settings.flexes`, `flex_rows.py`) has a row per controller of the
plan made without panel mutes (Scan and the depsgraph handler refresh it when a
mesh row, its role, or its shape keys' names or mutes change; a row's tick
follows its name). Its sliders store nothing: they read the key's value on the
first exported mesh that has it and write it on every one (a stereo row's Left
and Right: `X.L`, `X.R`). Below the list, the selected row's meshes and the
correctives (`A_B`, `A.L_B`) whose rule reads it.

**Scan and Build skip flexes that do nothing** (`flex_rows.skip_static_flexes`):
a controller whose rule targets, its correctives included, all move no vertex
from their reference key. That's measured like SourceIO, under 1e-6 after the
object's scale and the Model Scale. Their names go in `settings.static_flexes`:
they get no row and are left out like unticked ones (`muted_names`, so their
keys are run mutes too). Only Scan and Build measure, since the panel and the
stale check read the plan on every redraw.

**Unticked rows** (panel mutes): `plan_flex(…, muted)` skips their keys and
every rule reading them, so Build makes no rule nodes, and the counts and the
stale check see it. Unticking `JawOpen` drops `Smile.L_JawOpen` too, where a
mesh mute would turn it into a slider of its own. The meshes are left as they
are, except while **Run** (Preview / Export / Compile, and Package's export)
calls SourceIO: SourceIO's `complete_flex_rules` gives every unmuted shape key
without a rule an automatic controller, so those keys (`FlexPlan.run_mutes`)
are muted for the call and unmuted after, also when it fails. Running SourceIO
from the node editor doesn't do this: the unticked flexes come back as
automatic controllers there. SourceIO's capture updates the depsgraph while
those keys are muted, so `refresh_if_changed` stands down for the call: a
refresh then would drop the muted rows, and they'd come back ticked.

### Procedural Bones

Quaternion helper bones (`$proceduralbones`): the game poses a *helper* bone
from the rotation of a *control* bone, relative to the control's parent. Each
*trigger* pairs a control rotation with a helper rotation and offset; the
helper blends the triggers whose rotation is within their *tolerance* of the
control's current rotation. Build writes one SourceIO Helper bone node per
helper, and SourceIO writes the `.vrd` next to the QC.

| Control | Action |
|---|---|
| **Live Preview** | Pose every helper of the rig from its control the way the game will, while you pose the rig. |
| **Restore** | Turn Live Preview off and unmute the constraints it muted. |
| List, **+** / **−** | The helpers, in VRD order. Removing one restores its constraints. Selecting a helper or control bone in the viewport selects its helper here. |
| Record (beside the list, ●) | Store the current pose of the control and helper in the selected trigger. |
| Import (beside the list, folder button) | Add the helpers of a `.vrd` (see below). |
| Auto (beside the list, A) | Add a twist helper for every bone the bone rename table exports as `hlp_…` (see below). |
| Helper / Control | The two bones, picked from the rig. |
| Trigger list, **+** / **−** | Add a copy of the selected trigger / remove it. Beside each trigger: its part of the blend for the current pose. Double-click a trigger to pose its control and helper like it (their constraints are muted until Restore). |
| Below | The selected trigger: control and helper pose, tolerance, and its `<trigger>` line (read only). |

The control rotation, helper rotation and helper location are changes from
the rest pose, as the bones' own pose channels show them in Blender. Record
rounds them to 0.0001° and 0.001 mm, so axes you didn't turn stay at exactly
0. The line at the bottom is the trigger's `<trigger>` line as Build writes it
(widen the sidebar to see all of it): tolerance, the control's rotation relative to its
parent, the helper's rotation relative to its parent, and the helper's move
from its rest position in Source units (counted from `<basepos>`). Angles past
±90° up or down can show as an equivalent set of angles, the same rotation.

**Auto twist helpers.** Each `hlp_` bone gets a row whose control is the other
child of the helper's parent (`DEF-forearm.L.001` → `DEF-hand.L`,
`DEF-thigh.L.001` → `DEF-shin.L`) and three triggers, tolerance 90: rest;
control Y +90° → helper Y +45°; control Y −90° → helper Y −45°. The set is the
same on both sides, so it isn't mirrored. Helpers already listed keep their
rows; a helper whose parent has no other child, or several, is skipped and
reported.

**Fixing a trigger by hand.** Turn on Live Preview. Pose the control (through
the control rig is fine), select the trigger, then select the helper bone in
Pose Mode: the preview leaves the active bone to you and the panel says
*Posed by hand*. Pose the helper and press Record. Select another bone to see
the preview again with the new values. With Live Preview off, Record stores
the pose the constraints give the helper (for example Rigify's twist).

**Left and right.** Every edit of a `.L` / `.R` (`Left` / `Right`) helper is
copied onto the opposite side's helper, which is added if the rig has its
bones: recording, editing a value, adding or removing a trigger, picking its
bones. Either side can be edited. Importing a `.vrd` keeps both sides as the
file has them until one is edited. The rig is assumed symmetric across its X
axis: a rotation (x, y, z) becomes (x, −y, −z) and a location (x, y, z)
becomes (−x, y, z).

**Importing a .vrd.** Positions are
Source units counted from `<basepos>`: they are divided by *Scale* (Model
Setup), so keep it at the value the VRD was compiled with (39.37 for
`$scale 39.37`). The import refuses a VRD whose `<basepos>` values are far from
the rig at that scale (a wrong Scale). Bone names may be the rig's own or the
exported names of the bone rename table. Helpers whose bones the rig doesn't
have are skipped and listed (for example the `DEF-RightHam.001` helpers of
older ReVAmped rigs). Each helper's parents must match the rig, as studiomdl
requires. The ReVAmped VRDs describe the deform skeleton (`rig_deform`), where
the `.001` bones sit beside the chain. In Rigify's `rig` they are chain
segments, so their parents don't match. Importing a helper that is already
listed replaces it.

**Constraints.** Helper bones on a deform rig usually follow the control rig
through constraints (Copy Transforms), which would hide a preview. Live
Preview mutes the helpers' enabled constraints and remembers exactly which
ones it muted and on which rig, so turning it off or **Restore** unmutes only
those, even after the file is saved and reopened or *Rig* is changed (a
preview on the new rig first restores the old one). A constraint or bone
renamed since stays muted; Restore lists it. Turning it off also clears the
helpers' pose channels.

**Build refuses** when SourceIO would: a bone missing from the rig, a helper
without triggers, a control bone inside its helper, or an exported name with a
`.` (studiomdl can't match it in procedural bones). Rename such bones with the
bone rename table, e.g. ReVAmped's `bip_ify.qci` (`DEF-forearm.R.001` →
`hlp_forearm_R`).

### Jiggle Bones

`$jigglebone` chains (`jiggle.py`). A chain is its start bone and every bone
below it while each bone has exactly one child; it stops at a split (the split
bone is in, its children aren't). Build writes one SourceIO Jiggle bone node
per bone, tagged with the chain (`sio_jiggle`), into *Procedural bones* after
the helper nodes. Values are Source units and degrees, as in the QC; `length`
is the bone's rest length × Scale.

Every chain bone is exported **along the bone** (the node's *Use +Y as tip*,
SourceIO's `JiggleBoneRecipe.y_forward`). Source jiggles a bone along its
local +Z, and SourceIO exports Blender's rest frames, where a bone runs along
its +Y. So SourceIO turns these bones' exported frames by `JIGGLE_Y_FORWARD`
(columns X, −Z, Y; the basis of studiomdl_v2's `ReorientMdlJiggle`). Engine
forward is then the bone's +Y, left its +X and up its −Z. Only those bones
turn: every other bone keeps its frame and world place. Attachments, hitboxes
and helper triggers on them are re-expressed to stay put, and the compiled
preview and SourceIO's Jiggle the rig turn them the same way. Loading a file whose chain
nodes predate this (`sync._bring_along_the_bone`) writes its unedited chains
from the panel and turns the frame of edited ones, so the export jiggles as
Simulate shows. The panel's axes are the
Blender bone's: a turn about Z (toward its X) is the engine's yaw, a turn
about X (toward its Z) its pitch, with signs turned over
(`jiggle._bone_settings`: limit `(a, b)` → `(−b, −a)`, and the same for the
Z range → `up_constraint`).

| Control | QC |
|---|---|
| Motion Spring / Swing / Off | `is_flexible` / `is_rigid` / neither (Bounce only, start bone only). Flexible + rigid is never written: it behaves as flexible. |
| Bounce | `has_base_spring`, on the start bone only, with Bounce Stiffness, Damping, Mass (`stiffness`, `damping`, `base_mass`), X/Y/Z Range (`left/forward/up_constraint`, Z turned over) and Friction (`left/forward/up_friction`). |
| Stiffness, Damping (Around Z, Around X) | `yaw_stiffness`, `pitch_stiffness`, `yaw_damping`, `pitch_damping` (Spring). |
| Weight | `tip_mass` (Spring, Swing). |
| Looser Tip `t` | Bone `i` of `n` gets yaw, pitch and along stiffness × (1 − t·i/(n−1)). |
| Bend Limit, Around Z, Around X | `angle_constraint`, `yaw_constraint`, `pitch_constraint` (turned over), each written only when ticked; Friction and Bounciness: `yaw/pitch_friction`, `yaw/pitch_bounce`. |
| Allow Stretch | `allow_length_flex` with `along_stiffness`, `along_damping` (Spring). |

A setting whose section is off isn't written (studiomdl's default stays). A
preset sets every value; those it doesn't list go back to the defaults.

**A** (`sio_character.jiggle_auto`, `jiggle.auto_chains`) adds a chain for each
bone whose name has a preset's word (`jiggle_presets.preset_for`; whole words, so
`DEF-forearm` has no ear and `DEF-buttcrack` is no butt): ponytail/pigtail/braid →
Ponytail, hair… /bangs/fringe → Hair, tail → Tail, ear → Ears, breast/boob/bust →
Breasts, butt/buttock/glute → Butt, dress/skirt/cloth/cape/cloak/coat/scarf/sleeve
→ Cloth, earring/pendant/tassel/charm → Dangling. On a rig with `DEF-` bones only
those count. A bone starts a chain unless it is its parent's only child with the
same preset (then it continues the parent's chain). Chains sharing a bone with an
existing chain are skipped, so existing rows are never changed and pressing it
again adds nothing new. Auto-Mirror doesn't run (both sides are found by name).

**Build refuses** a chain whose start bone is missing, Motion Off without
Bounce, a bone in two chains, or a bone that is also a Procedural Bones helper.

**Auto-Mirror** (`jiggle.mirror_chain`, on by default): an edit to a chain row whose
start bone has an opposite (`bpy.utils.flip_name`: `.L`/`.R`, `Left`/`Right`, …)
copies every value onto the opposite start bone's row, adding that row when
there's none (+ adds both; − removes both). As for the helper bones, the rig is taken as
symmetric across X: the opposite bone's frame is mirrored with its X axis
flipped, so the Around Z limit and the bounce X Range turn over (`(min, max)` →
`(−max, −min)`), and the rest is copied unchanged.

**Import from .qc** (folder button, `sio_character.import_jiggle_qc`, `jiggle.import_qc`)
reads the `$jigglebone` blocks of a `.qc`/`.qci` (comments and other commands
skipped; `is_boing` isn't read). Exported names go back to Blender names through
the bone rename table; a name not in it is taken as a Blender name, and names not in
the rig are listed as skipped. A chain starts at each jiggle bone whose parent
isn't a jiggle bone it continues (the parent's only child). The values are
`jiggle.chain_recipes` reversed: they come from the start bone's block (Motion
from its sections, Bounce from `has_base_spring`, the Around Z / Around X limits
and the Z Range turned back), Looser Tip from the stiffness of the chain's last
jiggle bone; values a block leaves out are studiomdl's defaults. Values are read
as Build writes them (along the bone, Source units). A row with the same start
bone is replaced in place (its other values reset); Auto-Mirror doesn't run.

**Simulate** (`jiggle_sim.py`) runs SourceIO's native jiggle bone solver
(`pylib.studiomdl.JiggleSimulation`) on the rig's pose bones from a 60 Hz timer,
with the panel's recipes (no Build or compile), once per tick with the real time
since the last one, as the engine runs it once per frame. That solver is the
jiggle code of the engine branch SFM runs: SFM's `client.dll`, `ifm.dll` and
`hlmv.exe` carry that branch's `cl_jiggle_bone_sanity`/`cl_jiggle_bone_invert`
(the CS:GO source, `cstrike15_src/public/jigglebones.cpp`), not Source SDK 2013's
`cl_jiggle_bone_framerate_cutoff`. A line-for-line port of the CS:GO code matches
the solver within 0.003° at 60, 30 and 20 fps (`Code\jiggle_compare\csgo_check.py`;
the one exception is up/down bounce at 30 fps or lower in a chain flipping past
170°). So the preview has SFM's quirks:

- A frame is cut to 1/30 s (slow motion below 30 fps) and run in 1/120 s
  sub-steps whose spring force adds up, so springs act stiffer at lower frame
  rates (about 1.5 times at 60 fps). Motion depends on the frame rate, in SFM too.
- A Swing (rigid) bone's tip is never integrated: Weight does nothing, and the
  tip stays where it is while the bone turns to follow it, moved only by its limits.
- At a side limit, friction slows a Spring bone; side bounce does nothing
  (multiplied by zero). At an up/down limit, bounce works and friction only acts
  along the bone.
- A bone pointing almost straight away from its target (cl_jiggle_bone_sanity)
  and any gap over 0.5 s restart it at its pose.

The solver jiggles a bone along its frame's +Z (the tip at base + length · Z),
with gravity along world −Z. Simulate gives it each chain bone's turned frame
(`rest @ JIGGLE_ALONG_BONE`, as exported), so the tip runs along the Blender
bone, and turns the results back before writing the pose. A slider edit reaches
the running simulation (the swing carries on); adding or removing bones restarts
the chains at their pose.

Each bone's own pose is stored on it (`sio_jiggle_basis`) before it's first
written, as the target it springs toward. When a bone's simulation ends (Simulate
turned off, its chain removed or re-rooted, undo back to before Simulate, or a
file saved while simulating loaded), it goes to its rest pose, always. Undo and
redo while simulating carry on with the
restored rig. A pose channel (location, rotation, scale) that differs from what
the simulation wrote becomes the target: as keyed when the frame changed,
otherwise as a hand edit applied on top of the target, so the jiggle offset on
screen doesn't become part of the pose. Bones with enabled constraints are
skipped. While Simulate runs,
SourceIO's own *Jiggle the rig* on the model output is kept off (it would write
the same bones), and it gets its value back afterwards.

### Build

- **Build Nodes** creates (or replaces) the generated node tree. Its model output
  starts with *Ambient occlusion* on (SFM's SSAO in SourceIO's HLMV and GPU previews of
  the compiled model) and *Fit weight poses* 128
  (SourceIO's default is 24). Neither has a panel field: change them on the node.
- The tree is laid out in labelled frames, top down in the model output's socket order:
  Models & Eyes, Materials, Bodygroups, Flexes, Bone Renames, IK Rig, Procedural & Jiggle
  Bones, each holding its models, materials, bodygroups, helpers or jiggle chains in list order,
  left to right, wrapped into rows as wide as makes the tree about twice as wide as tall
  (`layout.ASPECT`, at least `MIN_WIDTH`). The model output sits level with the frames' middle,
  Bonemergeable Models below it (`layout.py`). Links into the outputs run through reroutes
  (SourceIO looks through them): down to the gap under their row, along it to a lane between
  the frames and the output, then into the output. Phong Warp ramps sit in rows of three, IK
  chains in two columns. The frames are backdrops: nodes aren't parented to them. Row heights
  come from measured node heights (`layout.HEIGHTS`); a material the live sync rebuilds bigger
  can overlap the next row until Build Nodes.
- Exported meshes parented to or deformed by an armature other than Model Setup's Rig
  (`build.other_armatures`: a Rigify control rig whose game copy is the Rig) export with
  the Rig: SourceIO captures them before skinning and weights them by bone name, and the
  geometry node's rig wins over the meshes' own (SourceIO patch 3/3,
  `resolve_geometry_rig`). A line under Build Nodes counts them per armature.
- **Open Node Tree** shows it in a node editor.
- **Preview**, **Export** and **Compile** run SourceIO on it with the current
  settings.

## Sync

After Build Nodes the panels and the generated tree stay in sync both ways
(`chains.py`, `links.py`, `sync.py`, `derive.py`).

**Tags.** Build tags every material node it makes with `sio_material` (the
Blender material's name; a rename is followed and the nodes tagged again) and
`sio_role` (what the node is for: `vmt`, `base_image`, `pbr_to_phong`,
`lightwarp_ramp`, …), and the links into it with `sio_links`. The tree gets
`sio_sync` = 1. A tree without it (built before this change) isn't synced; the
Materials panel says "Build Nodes Again to Link the Panel and the Nodes".

**Links** (`links.MATERIAL_LINKS`, `links.MODEL_LINKS`). One entry per panel
field: the node roles it owns, a forward (panel → nodes) and an inverse
(nodes → panel). Kinds:

- *value*: a node value written in place (VMT values, colors, offsets,
  Fresnel, Model Setup paths, scale, compiler, Material Folder, eye position,
  iris size, diameter);
- *structure*: the field decides which nodes exist (base image or solid,
  normal map, flip green, light and phong warps): forward rebuilds just that
  chain in place, inverse reads what's there;
- *derived*: values worked out from the material (PBR to Phong mask
  settings, the metal base's VMT values, the default phong warp): they have no
  panel field and go through the worker.

**Overrides.** A node value no field holds (a derived one) edited in the
graph is recorded on the row (`node_overrides`); forward sync never writes it.
The panel shows "{Part}: Set in Nodes" with **Reset to Panel**, which drops the
override and runs the forward again. A chain rewired so the table can't read it
shows "{Chain}: Built from Nodes, Edit It in the Graph" and is left as it is.
Build Nodes clears overrides; when any material has some it asks first ("N
materials have edits made in the nodes; Build Nodes replaces them").

**Engine** (`sync.py`). The `depsgraph_update_post` handler only marks what
may have changed (the tree, the scene, an image or texture: every material; a
Blender material or its node tree: that one) and registers a 0.3 s timer, which
unregisters itself when nothing is marked. Each tick takes two signatures per
marked material: its row's and its tagged nodes'. Once both held for one tick
(a slider drag settles first) they're compared with the last synced snapshot:
row changed → forward the changed fields' links; nodes changed → read back;
both → the panel wins (a Blender material edit counts as the panel side) and
the console says so. Then both signatures are taken again as the snapshot (the
echo guard), so a write doesn't come back as an edit. Model Setup and the eye
settings sync the same way as one more entry. Undo, redo and load take what
they restored as the snapshot and sync nothing. A shader change rebuilds that
material (`build.rebuild_material`) and clears its overrides; switching to or
from an eye shader needs Build Nodes. Not seen by the depsgraph, so no sync of
their own: image painting after the first stroke, edits inside a node group a
material uses. A VTF Output's folder changed in the nodes isn't read back: it
goes back to the Material Folder the next time that changes.

**Worker** (`derive.py`). Derived values are gathered from Blender on the main
thread (pixels, traced sources, the B-spline basis), computed on one worker
thread with numpy only, and applied from the timer; a result older than the
material's latest edit is dropped. Meanwhile the panel shows "Updating Nodes…".

**Jiggle Bones** sync per chain (`sync._sync_jiggle`): the recipes the row
makes (Scale and bone lengths included; editing the rig's bones marks the
scene) against what its tagged nodes make. A panel change is written into the
chain's nodes. A node change isn't read back (a per-bone edit has no per-chain
value): it flags the chain (`node_edited`), which forward sync then leaves
until Reset to Panel or Build Nodes; when both change at once the flag wins.

**Stale build** (`stale.py`). Models, Bodygroups, Flexes and Procedural Bones
aren't synced, nor which nodes each jiggle chain has (its bones, Motion Off).
Build Nodes stores a signature of what it built each from on
the tree (`sio_built_from`); the Build panel compares it when it draws, and the
line under Build Nodes ("Rebuilding replaces the generated node tree") turns
red naming what changed: "Models, Flexes Changed since Build: Build Nodes
Again". A tree without the signature gives no warning.

## Shape-key naming

| Shape keys | Becomes |
|---|---|
| `Smile` | controller `Smile` |
| `Smile.L`, `Smile.R` | one stereo controller `Smile` |
| `EyesAngry_EyesSad` (both parts are shape keys) | corrective driven by `EyesAngry × EyesSad`, no controller of its own |
| `A.L_B.L` / `A.R_B.R`, `A_B.L` / `A_B.R` | stereo corrective: each side driven by its half of `A × B` |
| Same name on several meshes | one controller driving all of them |
| `Key 1` (not a valid controller name) | controller `Key_1`, listed under *Renamed controllers* |

## When Build refuses

Build writes nothing and reports why when, for example:

- there is no `$model`, or materials were added since the last Scan;
- two meshes have the same QC name or export to the same file;
- an Eye mesh holds both eyes, two Eye meshes are on the same side, or an eye
  material has no iris texture;
- the bone rename Text has an invalid line;
- two shape-key names become the same controller, or a stereo pair is used
  as a single key on another mesh.

## Not supported yet

`eyelid` flexes, `<aimconstraint>` helpers, attachments other than
the eyes, hitboxes, skins and LODs. Add them in the node tree with SourceIO's
own nodes after building; they are replaced on the next Build.

## Development

Tests run in headless Blender against a *copy* of SourceIO:

```bash
blender -b --factory-startup --python-exit-code 1 --python tests/run.py -- SANDBOX [test_flex_plan*]
```

`SANDBOX` is a folder containing a `SourceIO` package. `tests/smoke_loona.py`
builds and compiles the ReVAmped Loona file end to end; run it on a copy of
the .blend.
