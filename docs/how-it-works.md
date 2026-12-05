# SourceIO UI: how it works

The full rules behind every panel, for when the [README](../README.md) is not enough.

## Panels

### Model Setup

| Setting | Meaning |
|---|---|
| Rig | The armature. Scan fills it when empty: `rig_deform` if the scene has it, else the armature the most meshes use (as their parent or in an Armature modifier). |
| Bone renames | Optional Text of `Blender name = exported name` lines (SourceIO's bone rename table). |
| Model path | Compiled `.mdl` path, starting with `models/`. Editing it sets Material folder to the same path without `.mdl`. |
| Material folder | Folder under `materials/` for the VMTs and VTFs. Editing it changes nothing else. |
| Game root | Game folder (with `gameinfo.txt`) that receives the materials and the compiled model. Picking `…/SourceFilmmaker/game/usermod` sets Content root to `…/SourceFilmmaker/content/usermod` and creates that folder if it's missing. |
| Content root | Folder that receives the QC and meshes. |
| Scale | Blender units to Source units; 39.37 (metres to inches) by default. Never add `$scale` yourself. |
| Compiler | *Direct export* (default; in memory, no QC files), *Built-in studiomdl* (SourceIO's), *Blender Source Tools* (folder containing `studiomdl.exe`), or *Custom command*. |
| Create IK rig script | Also write an SFM rig script named `<mdl name>_rig` (characters other than letters, digits and `_` become `_`). Build adds SourceIO's *SFM IK rig* node with *Detect bones* applied: pelvis, chest, head and an IK chain per arm and leg found in the rig. Build refuses when no pelvis is found. In SFM: right-click the model's animation set, *Rig* › `<mdl name>_rig`. |

A custom command takes `{game}` and `{qc}`, for example:

```
"C:/…/SourceFilmmaker/game/bin/studiomdl.exe" -nop4 -game {game} {qc}
```

Bone renames, beside the field:

- **Refresh** fills the Text with every bone of the rig and keeps the renames
  already in it. Edit the right-hand names.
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

*QC name* is the name of a `$model` or Eye mesh in the QC and its mesh file.
A bodygroup choice's mesh file is named after its object. Scan derives names
from the object: lower case, `.001` suffixes removed, other symbols turned
into `_`.

SFM also lists every `$model` (and each eye) as a bodygroup with one choice:
studiomdl makes each `$model` a bodypart.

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
| Choices list and arrows | Order of the choices. The first is the one SFM shows by default. |
| **Blank** | A switched-off choice after the meshes (on by default). |

Selection comes from the viewport or any Outliner (with Sync Selection on),
which is how you pick hidden alternatives. When no selected mesh is a
`$bodygroup`, Assign and Remove use the mesh selected in the Models list.

Every `$bodygroup` mesh is in exactly one bodygroup. Setting a mesh to
`$bodygroup` (or scanning it) puts it in the bodygroup named after it. A
bodygroup left empty is deleted.

### Materials

| Shader | Use |
|---|---|
| VertexLitGeneric | Default, teeth included. The Teeth shader renders broken in SFM, so it isn't offered. |
| UnlitGeneric | Unlit, full-bright. |
| Eyes / EyeRefract | Eye materials only; set up in the Eyes panel. |

The base texture and normal map are read from the material's Principled
BSDF. A material with no texture gets a 32×32 texture of its base colour.
*Flip green* converts an OpenGL (Blender) normal map to DirectX (Source). Scan
turns it on unless the map is already DirectX: its image name contains
`directx`, or its node chain separates and recombines the colour channels.

Files are named after the material, in `materials/<material folder>/`:
`<material>.vmt`, `<material>.vtf`, `<material>_n.vtf` (normal map),
`<material>_iris.vtf` (eyes). Dots become underscores (`eyeball.L` →
`eyeball_L`). Source cuts a name at its last dot, so the model would ask for a
missing material and show a checker. The meshes use the same dot-free name.
Eye materials always export as `eyeball_l` (left eye) and `eyeball_r` (right
eye), whatever their Blender names are. So each eye needs its own material.
Build stops if two materials end up with the same file name, ignoring case.

A warning icon means the material's colour, normal, roughness or metallic is
not a single plain image (several images, colour adjustments, Bump nodes, node
groups), as with Ucupaint and other layered setups: only the first image (or,
for roughness and metallic, the slider value) is exported. Under the warning,
**Bake textures** bakes what Blender shows into the textures the export uses.
**Bake all layered** (above the list) bakes every warned material that an
exported mesh uses. Eye materials and materials no exported mesh uses are
skipped; the skipped ones are listed when it finishes. Both buttons work like this:

- Only the layered channels: the base colour (exactly the Principled Base
  Color), the normal (tangent space; *Flip green* is turned on), and
  Roughness / Metallic (exact values, Non-Color) for Phong.
- On the exported meshes that use the material, at rest pose, in their
  active UV map. A mesh that lists the material without using it is left out;
  an exported mesh using it without UVs stops the bake.
- At the size of the largest image in that channel (1024 without one), into
  packed images `<material>_baked`, `<material>_baked_n`,
  `<material>_baked_rough` and `<material>_baked_metal`. The first two become
  the material's Base texture and Normal map; the others feed Phong.
- No transparent or black areas: everything outside the UV islands takes the
  colour of the nearest baked pixel (a jump-flood fill, on a grid at most 1024
  wide: about 2.5 s for a 4096² texture), as in the eye bake.
- Each texture is announced in the System Console (`SourceIO UI: baking
  body_female: normal (4096×4096) on the GPU`). **Bake all layered** bakes one
  material at a time and shows which in the status bar; **Esc** stops it after
  the current material, keeping what's baked.
- On the GPU when Cycles has one enabled (Preferences › System › Cycles Render
  Devices), whatever the scene's Device setting; otherwise on the CPU.
- The .blend is saved first. Your objects and materials are not changed.

Press **Bake again** after editing the layers; it reuses its images.

**Phong** (VertexLitGeneric only, on by default, settings per material).
Build puts SourceIO's *PBR to Phong* node between the material and its VMT:

- Roughness and Metallic: the baked image while the input is still layered
  (a bake left from before it was flattened is ignored), else an Image
  Texture plugged straight into the Principled input (its colour, or its
  Alpha), or one channel of it through Separate Color (RGB mode), else the
  input's value. Anything else counts as layered: bake it, or the value is
  used. Bakes go through a Math node first, so a colour or vector source is
  baked as the single value the Principled input reads (the average of a
  vector), not as its separate channels.
- The normal map, green flipped if *Flip green* is on; without one a 32×32 flat
  normal. Channel images (and the flat normal) of another size are resized
  to the normal map's, or to the largest channel image without a normal map.
- Its exponent output becomes `<material>_phong.vtf` (`$phongexponenttexture`,
  uncompressed RGBA8888 because the lowered exponents below sit in a few
  levels of red that DXT would round away); its normal output, with the phong
  mask in alpha, becomes `<material>_n.vtf` (`$bumpmap`). The exponent n is
  the Blinn exponent matching GGX, `2 / roughness⁴ - 2`, divided by 4, because
  Source raises R·L, not N·H.
- Any metalness (an image, or a value above 0): the base texture gets the
  metalness in its alpha and the VMT `$blendtintbybasealpha 1` with `$color2`,
  so only metal diffuse darkens. No `$envmap`.
- Non-metal reflects F0 = ((IOR - 1) / (IOR + 1))² × 2 × Specular IOR Level,
  as Cycles does (0.04 at IOR 1.5 and level 0.5).
- Highlight tint: a non-white *$phongtint* is written as is. Otherwise uniform
  metal (a Metallic value, not an image) on a solid colour gets `$phongtint` =
  lerp(1, Solid colour^1.2, metalness), linear; non-metal (Metallic 0, no
  image) gets its Specular Tint when that isn't white; everything else gets
  `$phongalbedotint`, which reads the undarkened base texture.
- The phong mask is energy-normalised: Source's `pow(R·L, n)` peaks at 1
  whatever the exponent, so the mask is multiplied by `(n + 2) / P`, where P is
  the material's largest mask × (n + 2) (64×64 samples of roughness and
  metalness). The mask is 1 on metal and F0 / *Spread*² on non-metal: metal
  keeps its brightness at any spread (calibrated in SFM), non-metal spreads
  the same light.
- Fresnel: without *Custom Fresnel* it is Schlick's curve relative to facing
  the camera, `[1, (F0 + (1 - F0)·0.5^2.5) / F0, 1 / F0]`, for the material's
  mean F0: its non-metal F0, and the linear luminance of the colour Blender
  renders on metal (the base image, or the Principled Base Color; *Solid
  colour* only changes the exported texture), mixed by the metalness (64×64
  samples). Plastic gives `[1 5.24 25]`. With it:
  `[Facing, Facing + Width × (Edge - Facing), Edge]`. Source reads the three at
  0°, 73° (where (1 - N·V)² = 0.5) and 90°; Schlick's width is 0.18.
- Soft highlight: the written exponent is n / (K × *Spread*²), with K = 3.5,
  or the roughest texel's n / *Spread*² when that is lower (so rough
  materials still widen instead of clamping at exponent 1). A 256×32
  `<material>_phongwarp.vtf` (`$phongwarptexture`, BGR888, clamped, no
  mipmaps) turns the shader's s = pow(R·L, n') back into a GGX-like lobe
  *Spread* times wider than the roughness's: texel F × 1 / ((1 - K ln s)² s),
  the lobe term capped at 1, with column s and the Fresnel value F per row; the
  VMT gets `$phongfresnelranges [0 0.5 1]` so the rows are looked up at
  (1 - N·V)², and the shader skips the ranges' own multiply. The texture is
  divided by its largest value; auto `$phongboost` = 40 / (129.5 × the
  reference warp's largest value) × P × this warp's largest value, calibrated
  on the owner's gold tuned in SFM: metal 1 at roughness 0.25 (P 129.5,
  Fresnel `[1 1.334 2.89]`), *Spread* 3 → `$phongboost 40`.
- Rim light: with any metalness `$rimlightboost` is the larger of the panel's
  *$rimlightboost* and *Metal*, and `$rimmask 1` with the exponent texture's alpha
  remapped from the metalness scales it down to the non-metal value. SFM's
  VertexLitGeneric doesn't tint the rim by `$phongalbedotint` or `$phongtint`
  (seen in SFM).
- *Light warp*: the ramp (a Blend texture's colour ramp) is sampled into a
  256×16 `<material>_lightwarp.vtf` (BGR888, no mipmaps, clamped) at half value,
  because the shader looks it up at (N·L + 1) / 2 and doubles the texel.
- The VMT gets `$phong 1`, `$phongboost`, `$phongtint` or `$phongalbedotint`,
  `$rimlight` / `$rimlightboost` / `$rimlightexponent` (rim light is on by
  default), `$phongwarptexture`, `$lightwarptexture`.
- Phong off: the normal map is exported as before and the VMT has no phong.

### Eyes

Setting a mesh to Eye switches its material to the Eyes shader and measures
the eyeball diameter, iris size and eye bone.

**Eye position (viewTarget)**

1. **Place eye position** adds an empty, parented to the eye bone, between
   the eyes.
2. Move it where the viewTarget should aim from, usually the bridge of the
   nose.
3. **Store eye position** keeps the point and deletes the empty. The first
   Store also sets *Pupil Angle* to the centred value.

The `eyes` attachment sits at the eye position, facing it from between the
eyes, and `$eyeposition` copies it. `lefteye` and `righteye` get the same
rotation at each eye's side and height, the same distance ahead. Rotations
are written the way QC authors write them (`rotate -90 -90 0` on an upright
head bone). With two Eye meshes and no stored eye position, Build stores the
default one between the eyes, as if you had placed and stored it without
moving the empty. It also centres *Pupil Angle* if it's still 0. With an
empty being placed, Build leaves it alone. With one Eye mesh and no stored
position, SourceIO places the attachments at the eye, facing forward, and warns.

**Shared by both eyes**

| Setting | Meaning |
|---|---|
| Shader | Eyes (dx8, default) or EyeRefract. |
| Eye range | Range of the `eyes_updown` / `eyes_rightleft` controllers, ±90° by default. |
| Pupil Angle | How far a pupil looking straight ahead moves toward the outer corners (negative: toward the nose). See below. |
| Iris angle | How far the irises turn outward (Valve uses 2–4°). Build gives the left eye the QC's negative sign. |
| Diameter | Eyeball diameter, measured from the mesh. |
| Iris size | Size of the iris texture on the eye, as a percentage of the measured or baked width (100%). The resulting width is listed below it. |

*Pupil Angle*: Source turns the pupil around the exported eyeball centre.
When a lattice moves the visible eye away from that centre, the pupil reaches
one corner early and rolls past it while never reaching the other. Build
moves the exported centre sideways along the eye bone's X by
radius × tan(angle); the meshes stay as they are and the per-eye attachments
follow. The hint below the field is the angle that centres the pivot under
the visible eye (after modifiers), where the pupil travels equally far both
ways.

**Advanced** (per eye, collapsed)

- *Bone*: the bone the eyeball turns with, usually the head. Scan takes the
  mesh's most-weighted bone, or its parent when that bone is an eye bone.
- *Iris texture*: the image found in the eye material, or **Bake from
  material**. The bake renders the eye straight from the front (the view
  Source projects onto the eye), so procedural and parallax irises work.
  Everything around the eye takes the colour of the eye's edge, so the
  texture has no transparent area. It saves the .blend first (when it has a
  path), renders 512×512 with CPU Cycles in a temporary scene, and doesn't
  change your mesh or material.
- *Eyeball texture / colour* (Eyes only): the rest of the eye, white by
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

### Procedural Bones

Quaternion helper bones (`$proceduralbones`): the game poses a *helper* bone
from the rotation of a *control* bone, relative to the control's parent. Each
*trigger* pairs a control rotation with a helper rotation and offset; the
helper blends the triggers whose rotation is within their *tolerance* of the
control's current rotation. Build writes one SourceIO Helper bone node per
helper, and SourceIO writes the `.vrd` next to the QC.

| Control | Action |
|---|---|
| **Live preview** | Pose every helper of the rig from its control the way the game will, while you pose the rig. |
| **Restore** | Turn Live preview off and unmute the constraints it muted. |
| List, **+** / **−** | The helpers, in VRD order. Removing one restores its constraints. Selecting a helper or control bone in the viewport selects its helper here. |
| Record (beside the list, ●) | Store the current pose of the control and helper in the selected trigger. |
| Import (beside the list) | Add the helpers of a `.vrd` (see below). |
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

**Fixing a trigger by hand.** Turn on Live preview. Pose the control (through
the control rig is fine), select the trigger, then select the helper bone in
Pose Mode: the preview leaves the active bone to you and the panel says
*Posed by hand*. Pose the helper and press Record. Select another bone to see
the preview again with the new values. With Live preview off, Record stores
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
preview mutes the helpers' enabled constraints and remembers exactly which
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

### Build

- **Build nodes** creates (or replaces) the generated node tree.
- **Open node tree** shows it in a node editor.
- **Preview**, **Export** and **Compile** run SourceIO on it with the current
  settings.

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

`eyelid` flexes, jigglebones, `<aimconstraint>` helpers, attachments other than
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
