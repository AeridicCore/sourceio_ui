# SourceIO UI

Export a rigged Blender character, or a static prop, to **Source Filmmaker** in a few clicks:
model, materials, bodygroups, eyes, facial flexes, twist helpers and jiggle
bones. You never write a QC file or run a command line:
[SourceIO](https://github.com/REDxEYE/SourceIO) writes and compiles
everything from the settings you pick here.

Every rule in detail: [How it works](docs/how-it-works.md).

- [What you need](#what-you-need)
- [Install](#install)
- [Quick start](#quick-start)
- [The panels](#the-panels)
- [If Build says no](#if-build-says-no)
- [Not supported yet](#not-supported-yet)

## What you need

- **Blender 5.2** or newer.
- **SourceIO** (below). The **Build** panel tells you if it's missing or too old.
- A character whose meshes are attached to an **armature** (rig), or a static
  prop with no armature at all.

## Install

Download both zips (don't extract them):

- **[SourceIO](https://github.com/REDxEYE/SourceIO/archive/refs/heads/master.zip)**
- **[SourceIO UI](https://github.com/AeridicCore/sourceio_ui/archive/refs/heads/main.zip)**

In Blender: **Preferences › Get Extensions › ⌄ › Install from Disk…**,
SourceIO first. The add-on appears in the 3D Viewport sidebar (**N**) under
**SFM Export**. To update, install the new zips the same way.

## Quick start

1. **Model Setup**: pick your SFM `game\usermod` folder as **Game Root**, type
   a **Model Path** (like `models/mychar/mychar.mdl`), press **Scan Scene**.
2. **Models**: check each mesh's role.
3. **Materials**: if any has a ⚠, press **Bake All Layered**.
4. **Eyes**: only if the eyes are separate meshes.
5. Optional: **Procedural Bones** (twist helpers) and **Jiggle Bones** (hair,
   tails, breasts…). In both, **A** sets them up from the bone names.
6. **Build**: press **Build Nodes**, then **Compile**.
7. In SFM, load the model from your Model Path.

Make changes in these panels, not in the node tree. Added meshes or materials?
**Scan Scene** again (it keeps your choices). Most edits reach the nodes on
their own; when the line under **Build Nodes** turns red, press it again. Then
**Compile**.

## The panels

### Model Setup

Where the model goes and how it's compiled.

![Model Setup panel](docs/images/model_setup.png)

| Setting | What it does |
|---|---|
| **Rig** | Your character's armature. If it's empty, Scan Scene fills in the armature most meshes' Armature modifiers use. No armature in the scene: the model is a static prop, and the Eyes, Procedural Bones and Jiggle Bones panels are hidden. |
| **Bone Renames** | Optional new bone names for SFM, like `bip_` names. **A** fills in SFM's `bip_` names for the bones it recognizes (`DEF-forearm.L` → `bip_lowerArm_L`); the folder button reads the `$RenameBone` lines of a `.qci` file. |
| **Game Root** | Your SFM mod folder, usually `…\SourceFilmmaker\game\usermod\`. Also fills Content Root. |
| **Content Root** | Where the source files go, usually `…\SourceFilmmaker\content\usermod\`. |
| **Model Path** | Where the model appears in SFM's model browser. Type it, or pick/name the `.mdl` with the folder button; `models/` and `.mdl` are added if you leave them out. |
| **Material Folder** | Where the textures go. Follows Model Path. Type it, or pick a folder under `materials\` with the folder button. |
| **Scale** | Blender-to-SFM size. Leave it at 39.37. |
| **Compiler** | Leave it on **Direct Export**: no QC needed and no 128-slider limit. The others use Valve's studiomdl. |
| **Keep Existing VMTs** | Don't overwrite `.vmt` files you edited by hand. |
| **Package to Content Root** | After each compile, copy the model with its materials and source files (and the IK rig script, if made) into Content Root, ready to share. |
| **Create IK Rig Script** | Also makes an SFM rig script for IK (in SFM: right-click the animation set › *Rig* › `<model name>_rig`). Greyed out and skipped without a Rig. |
| **Scan Scene** | Finds your character's meshes and materials. Without a Rig it takes every mesh in the scene, each as a `$model`. |

### Models

What each mesh becomes in SFM. Deleted meshes leave the list by themselves.

![Models panel](docs/images/models.png)

| Role | In SFM |
|---|---|
| **$model** | Always visible (body, head). |
| **$bodygroup** | Can be switched on and off (clothes, hair). |
| **Eye** | An eyeball that can look at things. |
| **Skip** | Not exported. |

**QC Name** is the mesh's name in the files; you rarely need to change it.

Selection follows both ways. Click a mesh in the viewport and its row, its
bodygroup and its place in that bodygroup's **Contents** light up. Click a
mesh's row (or its **Contents** row) and it becomes the selected mesh in the
viewport, in Object Mode. Clicking a bodygroup leaves the viewport alone, so
you can select meshes, pick the bodygroup and press **Assign**.

A ⚠ on a mesh means some of its vertices have no weight for a bone of the rig,
and the export would stop on them. Select it and press **Fix Missing Weights**:
each of those vertices gets the two nearest bones the mesh already uses,
blended by distance (every deform bone if it uses none). Ctrl+Z undoes it.

A ⚠ on an **Eye** mesh can also mean it holds both eyes (SFM needs one mesh
per eye). Select it and press **Split Eye Mesh**: you get `<name>.L` and
`<name>.R`, each an Eye, and the original is hidden and set to Skip. Ctrl+Z
undoes it.

**Bodygroups** are the switches in SFM's bodygroup list, each with one or more
choices (*short hair* / *long hair*). Select meshes in the viewport, then:

| Button | What it does |
|---|---|
| **+** / **−** | New bodygroup from the selected meshes / delete the bodygroup. |
| **Assign** / **Remove** | Put the selected meshes in / take them out. |
| **Select** / **Deselect** | Select the bodygroup's meshes. |
| Arrows | Order in SFM's list. In **Contents**, the top choice is the default. |
| **Blank** | Adds an "off" choice. |
| **Hidden** | Shown when Blank is on. Puts the "off" choice first, so the model loads with this bodygroup switched off until you switch it on in SFM. |
| **Create Bonemergeable .MDL** | Also compiles each mesh choice as its own model, `<choice>.mdl` next to your model, with its shape-key flexes and the jiggle and procedural bones on its bones. In SFM, bonemerge it onto any character with the same bone names (give your characters SFM's `bip_` names with **Bone Renames** to swap outfits between them). |

### Materials

How each material looks in SFM. Only materials of exported meshes are listed.

![Materials panel](docs/images/materials.png)

| Setting | What it does |
|---|---|
| Shader (in the list) | **VertexLitGeneric** for almost everything, **UnlitGeneric** for evenly glowing things. Eye shaders are set in the Eyes panel. |
| ⚠ | The material mixes several textures, which SFM can't read. Bake it. |
| **Bake Textures** / **Bake All Layered** | Bakes the selected / every ⚠ material into plain textures. Saves the .blend first and doesn't change your objects or materials. Blender freezes while a material bakes; **Esc** stops Bake All after the current one. |
| **Base Texture**, **Normal Map** | Found by Scan Scene. |
| **Flip Green** | Turn on if the bumps look inside-out in SFM. |
| **Flat Normal** | Normal map color used when there's none. Leave it at (0.5, 0.5, 1). |
| **Roughness**, **Metallic** | What SFM gets. Drag to change it for SFM only; your Blender material stays as it is. |
| **Preview Source Materials** | Shows the compiled model with SFM's shaders in the 3D view (after a Compile). |

An eye material shows its own fields instead:

| Setting | What it does |
|---|---|
| **Eye Bone** | The bone the eye moves with, usually the head. |
| **Iris Texture** | The iris picture. **Bake from Material** makes it from a procedural eye shader. Picking one also gives the other eye its mirror texture if the file has one (`iris.L` → `iris.R`, `eyeball_L_color` → `eyeball_R_color`), else a mirrored copy, unless it has its own; if both eyes share this material, the other eye gets its own copy of it too. |
| **Separate Eyeball Color** | For an iris picture with the eyeball painted around it: cuts the eyeball out and uses its color. |
| **Eyeball Texture** / **Color** | The rest of the eye (Eyes shader only), white by default. |

**Source Material Settings** (VertexLitGeneric) are the shine settings SFM
uses. They're set from your Blender material at the first scan: metal gets a
tinted highlight, everything else a soft sheen. Change them freely; the
refresh button next to **Phong** sets them from the material again. The
sphere shows the result (a second one uses SFM's own shader when Game Root
has it); your SFM lighting decides the final brightness. The header's copy
and paste buttons carry every setting to another material.

![Source Material Settings](docs/images/phong.png)

| Setting | What it does |
|---|---|
| **Phong** | Shiny highlights. Rim Light and the warps need it. |
| **$phongexponent** | Highlight size: 1 is a broad sheen, higher is sharper. **0** takes it from roughness, pixel by pixel (metal starts here). |
| **$phongboost** | Highlight brightness. Rough areas get less: roughness 0.3 full, 0.5 half, 1 none. |
| **$phongtint** | Highlight color. |
| **$phongfresnelranges** | Highlight strength facing you, at the side and edge-on. |
| **Rim Light** | A light outline around the silhouette: brightness and thickness. |
| **Ambient Occlusion** | How much of SFM's soft shading in corners and creases the material gets, and its color. Untick for none. |
| **Light Warp** | A ramp for how light fades into shadow (left: facing away, right: facing the light). Good for toon looks. |
| **Phong Warp** | Ramps that color and shape the highlight (iridescence, colored edges). Each sits at a **View Angle** (0 facing you, 1 edge-on); colors blend between them. They can only darken or color it: brighten with $phongboost. |

Metal also keeps only 0.3 of its ordinary lighting, so it looks like bare metal.

### Eyes

Only for separate eye meshes set to **Eye** in Models.

![Eyes panel](docs/images/eyes.png)

| Setting | What it does |
|---|---|
| **Place Eyeballs** | Adds a sphere on each eyeball. Move and scale the left eye's sphere over the eyeball (the other one mirrors it), then press **Store Eyeballs**: the eyeball centre and size come from the spheres instead of the eye meshes, which matters for flat eye shells. ↺ puts the sphere back on the mesh's measured spot; ✕ forgets the spheres. A mesh holding both eyes needs **Split Eye Mesh** first. |
| **Place Eye Position** | Adds a marker for where the eyes look from (the bridge of the nose). Move it, then press **Store Eye Position**; the ↺ button beside it puts the marker back between the eyes. Skipped, Build puts it between the eyes. It also measures the eyes again: press it after editing or splitting the eye meshes. |
| **Shader** | **Eyes** (what most SFM models use) or the more realistic **EyeRefract**. |
| **Eye Range** | How far the eyes turn. |
| **Eyes Convergence Offset** | Fixes cross-eyed or wall-eyed pupils; **Optimal convergence angle** under it suggests a value. |
| **Iris Angle** | Turns the irises slightly outward (Valve uses 2–4). |
| **Diameter**, **Iris Size** | Eyeball size (measured for you, or from the spheres) and how big the iris is on it. The line under them shows the eyeball numbers as the QC will write them: position, diameter, iris angle and iris size (`X: ±…` when the eyes are mirror images). |

### Flexes

Facial expressions, made from your shape keys.

![Flexes panel](docs/images/flexes.png)

It shows how many sliders your model gets in SFM. Over 128 is fine with
**Direct Export** (only HLMV's preview can't show it); other compilers fail,
so untick flexes in the list until it's 128 or fewer.

`Name.L` and `Name.R` become one left/right slider. `First_Second` (when both
are shape keys) is a corrective and gets no slider.

The list has one row per SFM slider. Drag its slider to try it: it moves that
shape key on every mesh that has it (a left/right slider has an **L** and an
**R** half). Untick a row to leave that flex, and the correctives it drives,
out of the model without muting anything on your meshes. Below the list: the
meshes the selected flex is on, and its correctives.

Every **Scan Scene** and **Build** skips flexes whose shape keys move nothing on
any mesh (divider keys like `___Eyes_Options___`, say): they get no row and stay
out of the model. Scan names them in its message; a key that starts moving gets
its row back on the next Scan or Build.

SourceIO's own compilers (**Built-in studiomdl** and **Direct Export**) take at
most 512 *flex keys*: one per shape key per mesh, so face shape keys copied onto
a headband or the teeth count again there. **Compile** checks this before it
starts and says which meshes carry keys that move nothing.

### Procedural Bones

Optional. SFM ignores Blender's bone constraints, so *helper bones* (forearm or
thigh twist, butt and shoulder helpers) stand still there. Here you tell SFM
how each helper moves when its *control* bone turns.

![Procedural Bones panel](docs/images/procedural_bones.png)

- **Twist helpers** (bones renamed to `hlp_…`): press **A**. Each gets three
  poses: rest, and its control twisted 90° either way with the helper at 45°.
- **A `.vrd` file** (some models come with one): press the folder button and pick it.
- **Your own**: press **+**, pick the **Helper** and its **Control**. For each
  pose, add a trigger (**+** under the lower list), pose the rig, press ●.
  To pose the helper by hand, turn on **Live Preview** first and click the
  helper.

| Setting | What it does |
|---|---|
| **Live Preview** | Moves the helpers the way SFM will while you pose. **Restore** turns it off and brings your constraints back. |
| Triggers | Example poses: "control turned like *this*, helper like *that*". SFM blends the nearest ones; the % shows how much each counts now. Double-click one to see it. |
| **Tolerance** | How close the control must be for a trigger to count. Bigger is smoother. |

`.L` helpers and their `.R` twins stay in sync. Helper names with a dot
(`DEF-forearm.R.001`) don't work in SFM: rename them in **Bone Renames**.

### Jiggle Bones

Optional. Hair, ears, tails, cloth or breasts swing and bounce in SFM on their
own.

![Jiggle Bones panel](docs/images/jiggle.png)

1. Press **A** to add a chain for every bone named like hair, a tail, ears,
   breasts, a butt or cloth, each with its preset. Or select the first bone of
   a chain in Pose Mode and press **+**. Every bone below it jiggles too, down
   to the first fork.
2. Pick a **Preset**: Hair, Ponytail, Ears, Tail, Cloth, Breasts, Butt or Dangling.
3. Turn on **Simulate** and pose or play the rig: it jiggles as in SFM, and
   every change shows at once. Adjust to taste.

| Setting | What it does |
|---|---|
| **Simulate** | Runs SFM's jiggle code on the rig in Blender. Off puts the bones back. |
| **Auto-Mirror** | Changes to a `.L` / `.R` chain are copied to the other side; removing one removes the other side too. |
| Folder button (under Auto-Mirror) | Reads the jiggle bones of a `.qc` or `.qci` (through **Bone Renames**) into chains; a chain with the same first bone is replaced. |
| Copy / Paste / Reset | Copy values between chains (in Pose Mode Paste reaches every chain with a selected bone); Reset goes back to the preset. |
| **Spring** / **Swing** / **Off** | Spring: swings and springs back. Swing: the tip stays put and the bone turns toward it, held only by its limits. Off: only Bounce moves it. |
| **Bounce** | The chain's root bounces on a spring (breasts, bellies). |
| **Stiffness**, **Damping** | How hard it springs back and how fast swinging dies down, around the bone's Z and X axes. |
| **Weight** | How much gravity pulls it. |
| **Looser Tip** | Softer toward the end of the chain. |
| **Limits**, **Stretch** | How far it may bend or turn, and whether it may stretch. |

Settings a motion doesn't use are hidden. Each tooltip names the QC setting it
writes.

### Build

Makes the model.

![Build panel](docs/images/build.png)

| Button | What it does |
|---|---|
| **Build Nodes** | Sets everything up for SourceIO. Press it again when the line under it turns red. |
| **Open Node Tree** | Shows what was built. Nothing to edit there. |
| **Preview** | Shows the compile script without writing files. |
| **Export** | Writes the files without compiling. |
| **Compile** | Writes the files and compiles the model. This is the one you want. |

Meshes attached to another armature than **Rig** (like Rigify's control rig)
still export with **Rig**; a line under Build Nodes says how many.

### Source Materials tab

A second sidebar tab that edits the materials of any SourceIO node tree (the
one Build made, or your own, picked in **Tree**): textures, Phong, Rim Light,
the warps and surface settings, with copy and paste. **Preview Compiled
Model** shows the edits live.

### Panels and nodes stay in sync

After **Build Nodes**, the panels and the node tree are linked: change one and
the other follows.

- **Updating Nodes…**: values taken from textures are being worked out.
- **Set in Nodes**: a node value you changed that no panel setting holds.
  **Reset to Panel** undoes it.
- Both changed at once: the panel wins.
- Changing a material's shader rebuilds its nodes (edits made there go).
- Models, Bodygroups, Flexes, Procedural Bones, eye-shader switches and
  adding or removing jiggle chains need **Build Nodes** again: the line under
  it turns red and names them.
- A jiggle node edited by hand marks its chain *Edited in nodes* until
  **Reset to Panel** or **Build Nodes**.
- A tree built by an older version syncs after one **Build Nodes**.

More in [How it works › Sync](docs/how-it-works.md#sync).

## If Build says no

Build changes nothing and tells you why:

| Message about… | Fix |
|---|---|
| No `$model` | Set at least one mesh (the body) to **$model**. |
| New materials | **Scan Scene** again. |
| Two meshes or materials with the same file name | Rename one. |
| Both eyes in one mesh | Select it in Models and press **Split Eye Mesh**. |
| Both eyes share a material | Pick the eye material's **Iris Texture** again: the other eye gets its own copy. |
| An eye with no iris texture | Select the eye material › **Bake from Material**, or pick a texture. |
| Bone Renames | Fix the line it names. Two bones with the same new name: rename one, or press **A**, which sorts it out. |
| A helper bone | It's missing from the rig, has no triggers, or has a dot in its name. |
| Jiggle Bones | A start bone is missing, a chain is Off without Bounce, two chains share a bone, or a jiggle bone is also a helper. |

## Not supported yet

Eyelid flexes, extra attachments, hitboxes, skins and LODs. You can add them
with SourceIO's own nodes after building, but the next **Build Nodes**
replaces them.

## For developers

Tests and the full rules: [How it works](docs/how-it-works.md#development).

## License

MIT, like SourceIO.
