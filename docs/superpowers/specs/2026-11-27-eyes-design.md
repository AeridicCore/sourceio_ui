# SourceIO Character Builder: eyes

Date: 2026-11-27
Status: draft, awaiting approval
Extends: `2026-11-27-character-builder-design.md`

## Intent

SFM characters need working eyes: eyeballs that follow `viewTarget`, with the
dx8 `Eyes` VMT most SFM models use. Setting it up by hand is error-prone
(eyeball line, iris projection size, scale, attachment), so the add-on
detects the eyes and builds SourceIO's Eyeball, Eyes VMT and Attachment nodes.

## Decided by the owner

- Approach **A**: a dedicated **Eyes** panel (left and right slots), not
  eye settings scattered over the mesh and material lists.
- Eye material shader: **VMT Eyes** (dx8). `$basetexture` is the eyeball
  surface, `$iris` the iris.
  - Usual case: the eye's image is the **iris** texture; base is a solid color.
  - Loona: no eye texture, so the eye material's color is **baked**.
- Left and right eye are separate.
- **Eyeball centre = median of the eye mesh's selected vertices, read from
  the mesh before modifiers** (Loona's eyes have Lattice modifiers that would
  move it).
- Scale must be right for eyeballs and the attachment so `viewTarget` works.

## Facts the design rests on

- SourceIO *Model scale* multiplies eyeball position, eyeball diameter and
  attachment offsets itself and never writes `$scale`
  (`prop_qc.py` `eyeball_origin`, `scaled`). The add-on passes Blender units
  and must never emit `$scale` (attachments would scale twice).
- SourceIO writes the eyeball's last number (its *Pupil scale*) **unscaled**.
- studiomdl (`Option_Eyeball`): last number → `iris_scale = 1 / value`; eye
  forward = `(1,0,0)` un-rotated by the default 90° Z rotation = Blender
  **−Y**; up = Blender **+Z**.
- Engine (`r_studioflex.cpp`): `$iris` is projected flat along forward,
  spanning `value` units: `u = 0.5 - dot(p - centre, right) / value`,
  `v = 0.5 - dot(p - centre, up) / value`, `right = forward × up` (Blender
  −X). In Blender image UVs that is
  `(0.5 + dx / W, 0.5 + dz / W)`, `W` = iris size in Blender units: a plain
  front view.
- Loona: `Eye.L`/`Eye.R` centres (±0.02376, −0.04351, 1.62414) = heads of
  `DEF-eye.L/.R`, children of `DEF-head`. `ReVAmped_eyes_Loona_VRC` (merged
  VRChat mesh) also uses the eyeball materials and stays Skip.

## Design

### Mesh roles

New role **Eye** (`$model`, Bodygroup, **Eye**, Skip). Scan's default: a
mesh whose only material is an eye material → Eye; other meshes with eye
materials stay Skip (Loona's VRC mesh). Each Eye mesh exports as its own
`$model` entry carrying its eyeball.

### Eyes panel

```
┌ Eyes ─────────────────────────────────────┐
│ Left eye   [Eye.L ▾]      (lefteye)       │
│   Bone      [DEF-head ▾]                  │
│   Diameter  0.085   Iris angle 0          │
│   Iris      [image ▾]  [Bake from material]│
│   Iris size 0.085                         │
│   Base      ■ solid color                 │
│ Right eye  [Eye.R ▾]      (righteye)      │
│   …                                       │
│ ☑ "eyes" attachment and $eyeposition      │
└───────────────────────────────────────────┘
```

Per eye (stored on the Eye mesh row; iris/base on its material row):

- **Side**: `.L`/`_L`/`left` in the object name, else the sign of the centre's
  X (+X = character's left). QC names `lefteye` / `righteye`.
- **Centre**: median of selected vertices of the original mesh data (all
  vertices if none selected; the live edit-mesh selection when the eye is in
  Edit Mode), in the same rest-pose world space SourceIO uses. Recomputed at
  Build, so re-selecting vertices and rebuilding is how the user adjusts it.
  Shown read-only.
- **Bone**: the parent of the mesh's main deform bone when that bone is an
  eye bone (Loona: `DEF-eye.L` → `DEF-head`), else that bone. Editable.
- **Diameter**: twice the median vertex distance from the centre (original
  mesh). Editable.
- **Iris angle**: default 0. Editable (Valve uses 2–4 outward).
- **Iris**: an image (default: the image found in the material), or **Bake
  from material**.
- **Iris size** (`W`): Blender units, default = twice the exported eye's
  furthest reach from the centre across the front (rest pose, modifiers
  applied), so the iris picture always covers what is exported. QC value
  written = `W × model scale`. *(Revised during implementation)* Loona's
  lattice squashes a 0.1345 sphere into a 0.09-wide eye shifted 0.026
  outward from its pivot: "default = diameter" only covered it by chance,
  and the visible width alone would have cut it off.
- **Base color**: solid 32×32 VTF, default white.

Defaults are filled when a row first becomes Eye (Scan, or switching the
role by hand on a row scanned earlier) and when a material is switched to
Eyes. Every dropdown choice has a fixed stored number (`.blend` files store
the number), so adding Eye/Eyes does not change saved choices.

### Bake from material

Operator on an eye. Saves the .blend first. Renders the eye straight from
the front (orthographic camera along +Y, `W` wide, centred on the eye centre,
i.e. the `$iris` projection frame) into a 512×512 packed RGBA image
`<material>_iris`, transparent outside the eye. It uses a temporary scene
holding only a copy of the eye (modifiers applied, rest pose) whose
material copy emits the Principled Base Color, rendered with CPU Cycles and
the Standard view transform. The user's scene, mesh and material are not
modified.

*(Revised during implementation)* The first version was a texture bake
through a temporary front-projection UV map. Loona's iris is drawn by
parallax rings that use the view direction, which a texture bake does not
provide: it came out as plain red. The front render shows the eye as
Source's projection does.

### Build

Per Eye mesh: Geometry → Model entry with an **Eyeball** node (name, bone,
position = centre, material, diameter, iris angle, pupil scale = `W × model
scale`). The eye material gets a **VMT Eyes** node: iris image → VTF
`<material>_iris.vtf` → *Iris texture*; solid color → `<material>.vtf` →
*Base texture*.

**`"eyes"` attachment** (*builder's call, confirm*): on the eyes' bone,
halfway between the two centres, X axis forward (Blender −Y), Z up; plus
`$eyeposition` at the same point. Only when both eyes exist.

## Non-goals

Eyelid flexes / `eyelid` lines, EyeRefract tuning, `eyes_updown` /
`eyes_rightleft` flex controllers (not needed for `viewTarget`), `$scale`.

## Risks and verification

- Iris orientation: unit test pins the projection formula; Loona compile,
  then read the compiled eyeball (`org`, `forward`, `iris_scale`) and
  `eyes` attachment back from the `.mdl` and compare to the scene.
- `viewTarget` behaviour in SFM: owner checks.
