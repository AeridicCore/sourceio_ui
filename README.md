# SourceIO UI

Get a rigged Blender character into **Source Filmmaker** without writing a
QC file or wiring SourceIO's node graph by hand.

You press **Scan scene**, check a few lists, press **Build nodes**, then
**Compile**. The add-on sets everything up for
[SourceIO](https://github.com/REDxEYE/SourceIO), which writes the files SFM
needs: the model, its materials and textures, bodygroups, eyes and facial
flexes. No QC to write, no studiomdl command line to run.

Want to know exactly what each step does? See
[How it works](docs/how-it-works.md).

- [What you need](#what-you-need)
- [Install](#install)
- [The short version](#the-short-version)
- [The panels, one by one](#the-panels-one-by-one)
- [If Build says no](#if-build-says-no)
- [Not supported yet](#not-supported-yet)

## What you need

- **Blender 5.2** or newer.
- **SourceIO** (linked below). If it's missing or out of date, the **Build**
  panel tells you.
- A character with an **armature** (rig) that its meshes are attached to.

## Install

Download both zips and don't extract them:

- **[SourceIO](https://github.com/REDxEYE/SourceIO/archive/refs/heads/master.zip)**
- **[SourceIO UI](https://github.com/AeridicCore/sourceio-ui/archive/refs/heads/main.zip)**

Install each one in Blender with **Preferences › Get Extensions › ⌄ ›
Install from Disk…**, SourceIO first. The add-on shows up in the 3D Viewport
sidebar (**N**) under **SFM Export**. To update, install the new zips the
same way.

## The short version

1. **Model Setup**: pick your SFM `game\usermod` folder in **Game root**
   and type a **Model path**. Press **Scan scene**.
2. **Models**: check that each mesh has the right role.
3. **Materials**: if you see warning triangles, press **Bake all layered**.
4. **Eyes**: only if your character has separate eye meshes.
5. **Flexes**: check the number of sliders (see [Flexes](#flexes) if it says "Over 128").
6. **Build**: press **Build nodes**, then **Compile**.
7. Open SFM and load your model from the path you typed.

Changed something? Press **Scan scene** again (it keeps your choices), then
**Build nodes** and **Compile** again. Make your changes in these panels, not
in the node tree: **Build nodes** throws the old tree away.

## The panels, one by one

### Model Setup

Where the model goes and how it's compiled.

![Model Setup panel](docs/images/model_setup.png)

| Field / button | What it does |
|---|---|
| **Rig** | Your character's armature. **Scan scene** fills it in for you (it prefers one called `rig_deform`). |
| **Bone renames** | Optional. A list that renames bones for SFM (for example to `bip_` names). The **A** button fills it with every bone, named the way ReVAmped's `bip_ify.qci` does (`DEF-forearm.L` → `bip_lowerArm_L`, `dress.L.001` → `bip_dress_2_L`; on a Rigify rig only the `DEF-` bones are renamed); the folder button reads renames from a `.qci` file. |
| **Model path** | Where the model ends up in SFM, such as `models/mychar/mychar.mdl`. This is what you look for in SFM's model browser. |
| **Material folder** | Where the textures go. It follows **Model path** on its own; change it only if you want textures somewhere else. |
| **Game root** | Your SFM mod folder, usually `…\SourceFilmmaker\game\usermod\`. Picking it also fills in **Content root**. |
| **Content root** | Where the source files go, usually `…\SourceFilmmaker\content\usermod\`, in `sourcefiles\<model name>\`. Filled in for you (and created if it's missing). |
| **Keep existing VMTs** | Leaves the `.vmt` files already in your game folder alone when you export, so changes you made to them by hand stay. Textures are still written, and materials without a `.vmt` yet still get one. |
| **Package to content root** | After each compile, copies the finished model with its materials and textures into the content root (`models\` and `materials\`), ready to share. |
| **Scale** | Size conversion from Blender to SFM. Leave it at 39.37. |
| **Compiler** | Leave it on **Direct export**. It compiles the model straight from Blender, with no QC files, and it can go past studiomdl's 128-flex limit. The other choices use studiomdl. |
| **Create IK rig script** | Also makes an SFM rig script, so you can add IK to the model in SFM (right-click the animation set › *Rig* › `<model name>_rig`). |
| **Scan scene** | Finds every mesh and material of your character. Press it first, and again after you add or remove meshes. |

### Models

What each mesh becomes in SFM.

![Models panel](docs/images/models.png)

Every mesh has a **role**:

| Role | In SFM |
|---|---|
| **$model** | Always visible (body, head). |
| **$bodygroup** | Something you can switch on and off, like clothes or hair. |
| **Eye** | An eyeball that can look at things. |
| **Skip** | Not exported. |

**QC name** is the name the mesh gets in the files. You rarely need to touch it.

**Bodygroups** (inside Models) are the switches you see in SFM's bodygroup
list. Each one has one or more choices, such as *short hair* / *long hair*.

| Button | What it does |
|---|---|
| **+** / **−** | Make a new bodygroup from the meshes selected in the viewport / delete the selected bodygroup. |
| Arrows | Move the bodygroup up or down in SFM's list. |
| **Assign** | Put the meshes selected in the viewport into this bodygroup. |
| **Remove** | Take the selected meshes out of it. |
| **Select** / **Deselect** | Select this bodygroup's meshes in the viewport. |
| **Contents** list | The meshes in this bodygroup. The top one is what SFM shows first. |
| **Blank** | Adds an "off" choice, so the bodygroup can be switched off entirely. |

### Materials

How each material looks in SFM.

![Materials panel](docs/images/materials.png)

| Field / button | What it does |
|---|---|
| Shader (in the list) | **VertexLitGeneric** for almost everything. **UnlitGeneric** for things that should glow evenly. Eye shaders are set in the Eyes panel. |
| **Preview Source Materials** | Shows the compiled model in the 3D view with SFM's own shaders (SourceIO's *Show compiled model*), and keeps its materials up to date as you change the settings below: values and warps right away, Roughness and Metallic after a few seconds on 4K textures. Greyed until you've compiled the model (Build › Compile). Press again to turn it off. |
| **Base texture** | The colour texture SFM uses. Found for you by **Scan scene**. |
| **Normal map** | The bumps texture. Found for you. |
| **Flip green** | Turn on if the bumps look inside-out in SFM. |
| **Flat normal** | Without a normal map: the colour of the one written for you. Leave it at (0.5, 0.5, 1) for a flat surface; other colours tilt the whole surface the same way. |
| ⚠ warning triangle | This material is made of several layered textures (colour, normal, roughness or metallic), which SFM can't read. Bake it. |
| **Bake textures** / **Bake again** | Bakes the selected material's layers into one texture. |
| **Bake all layered** | Bakes every material with a warning triangle in one go. |

Baking saves your .blend first, never changes your objects or materials, and
leaves no empty or black areas in the texture. While **Bake all layered**
runs, the status bar at the bottom shows which material it's on, and **Esc**
stops it after that material. Blender doesn't respond while a material bakes;
**Window › Toggle System Console** shows each texture as it's baked.

Under the bake button, **Roughness** and **Metallic** show what SFM gets: the
material's value, or its texture's average with a line naming the texture
(*layered* means press **Bake textures**). Drag them to make the SFM version
rougher, smoother or more or less metal without touching your Blender
material: a texture is shifted as a whole, every pixel by the same amount
(stopping at 0 and 1). The refresh button next to **Phong** keeps your
change.

**Source Material Settings** (VertexLitGeneric materials) are the VMT values
themselves, grouped by what they change. When a material is first scanned
they're set from it: metal (by its Metallic value) gets a highlight from its
roughness, `$phongboost` 15 and `$rimlightboost` 10; non-metal gets a broad
sheen, `$phongexponent 1`, `$phongboost 1`. Change them freely afterwards; the
refresh button next to **Phong** sets them from the material again, and the
phong warp too: on metal it's ticked with the warp for its Metallic value (the
reference gold's at 1), on non-metal unticked. The sphere
in the box shows what they all do: a key light from the upper left and a back
light from the upper right, Source's own shading maths, the material's average
colour, roughness and metalness. When your **Game root** has SFM's shaders, a
second sphere beside it is the same material drawn by SFM's own shader (through
SourceIO's HLMV viewer), for comparison. Both are guides, not SFM scenes: your
scene's lights decide how bright the real thing gets.

The two buttons in the **Source Material Settings** header copy all of a
material's settings, light and phong warp ramps included, and paste them onto
another material. The pasted material gets its own copies of the ramps, so
editing one doesn't change the other.

![Source Material Settings](docs/images/phong.png)

| Setting | What it does |
|---|---|
| **Phong** | Shiny highlights in SFM. Rim light and the warps need it. |
| **$phongexponent** | Highlight size: 1 is a broad sheen, higher is smaller and sharper. **0** takes it from the material's roughness, per texel, with a soft wide highlight like Blender's (metal starts here). Full metal (Metallic 1) gets the highlight shape and edge brightening of the tuned reference gold, whatever its colour or roughness. |
| **$phongboost** | Highlight brightness. Roughness scales it through the phong mask in the normal map's alpha, the same way in every material: roughness 0.3 or smoother gives full, 0.5 half, 1 none. |
| **$phongtint** | Highlight colour. Starts as the base colour on metal and the Specular Tint on non-metal. White on metal at `$phongexponent 0`: tinted by the base texture. |
| **$phongfresnelranges** | Highlight strength facing you, at the side and edge-on. `[0 0.5 8]`: none facing you, rising toward the edges. |
| **Rim light** / **$rimlightboost** / **$rimlightexponent** | A light edge around the silhouette, lit by the ambient light: its brightness and thickness (higher is thinner). SFM doesn't colour it. |
| **Light warp** | A colour ramp for how light falls off across the surface ($lightwarptexture): left is the side facing away from the light, the middle is the shadow edge, right faces the light. White is full light. Ticked the first time, it starts as Source's own falloff; unticked, your ramp is kept for next time. |
| **Phong warp** | Colour ramps that are the highlight's warp texture ($phongwarptexture): its shape and colour, for iridescence like Episode Two's Hunter or a coloured core or fringe. Each ramp runs across the highlight (left: its faint edge, right: its centre) and sits at a **View angle**: 0 facing you, 1 edge-on, as `$phongfresnelranges` map the angle. Between ramps the colours blend, so a few ramps make any gradient. They start as the warp the material gets anyway: on metal the soft highlight (the tuned gold's at Metallic 1), at `$phongexponent` above 0 Source's own edge brightening (black to white). **Add ramp** adds one in the widest gap, ✕ removes one. The square above them is the texture as written (across: edge → centre, down: facing → edge-on); the sphere shows the result on the highlight as you edit. The texture can only darken or colour: brighten with `$phongboost`. With a warp Source also reads `$phongfresnelranges` only up to 1, so values above 1 stop brightening the edges. |

Metal areas also keep only 0.3 of their ordinary lighting (`$color2`), so
they look like bare metal.

Changed a setting? Press **Build nodes** again.

### Eyes

Only matters if your character has separate eye meshes set to **Eye** in
Models.

![Eyes panel](docs/images/eyes.png)

| Field / button | What it does |
|---|---|
| **Place eye position** | Adds a small marker so you can show where the eyes look from (usually the bridge of the nose). Move it, then press **Store eye position**. If you never do this, **Build nodes** puts it between the eyes for you. |
| **Shader** | **Eyes** is what most SFM models use. **EyeRefract** is the fancier, more realistic one. |
| **Eye range** | How far the eyes can turn in SFM. |
| **Pupil Angle** | Use it if the pupils look cross-eyed or wall-eyed when looking straight ahead. The line under it shows a good starting value. |
| **Iris angle** | Turns the irises slightly outward. Valve uses 2–4. |
| **Diameter** | Eyeball size, measured for you. |
| **Iris size** | How big the iris texture is on the eye. |
| **Advanced** › **Bone** | The bone the eyes move with, usually the head. |
| **Advanced** › **Iris texture** / **Bake from material** | The picture of the iris. If your eye is a procedural shader, **Bake from material** makes the picture for you. |

### Flexes

Facial expressions, made from your shape keys.

![Flexes panel](docs/images/flexes.png)

It shows how many sliders your model will have in SFM. **"Over 128"** is
studiomdl's limit:

- With **Direct export** (the default compiler), it doesn't matter: the model
  compiles and works in SFM. Only HLMV's preview can't show it.
- With any other compiler, studiomdl fails. Mute some shape keys (the
  checkbox next to each shape key in Blender) until it's 128 or fewer.

Shape keys named `Something.L` and `Something.R` become one left/right slider
in SFM. A key named `First_Second` (where both are shape keys) is a
corrective and gets no slider of its own.

### Procedural Bones

Optional. SFM doesn't run Blender's bone constraints, so *helper bones* that
follow other bones in Blender (forearm twist, thigh twist, butt and
shoulder helpers) stand still in SFM. Procedural bones fix that: you tell SFM
how a helper should move when another bone (its *control*) turns, and SFM
moves it for you. Characters without helper bones don't need this panel. It
starts closed; click its title to open it.

![Procedural Bones panel](docs/images/procedural_bones.png)

**Top row**

| Button | What it does |
|---|---|
| **Live preview** | Moves the helper bones in Blender the way SFM will, while you pose the rig. Turn it on to check your work. |
| **Restore** | Turns Live preview off and puts your bone constraints back the way they were. |

**Helper list** (the upper list). One line per helper bone; the number is
how many triggers it has.

| Button | What it does |
|---|---|
| **+** / **−** | Add a helper / remove the selected one. |
| ● | Record: saves the current pose of the selected helper and its control into the selected trigger. |
| ⤓ | Import: loads helpers from a `.vrd` file (the file other Source tools use for procedural bones). |
| **A** | Auto: adds a twist helper for every bone renamed to `hlp_…` in **Bone renames**. It follows the bone next to it in the chain (the forearm's twist follows the hand) with three triggers: rest, and the control twisted 90° either way along its length with the helper turning 45°. Helpers already in the list are left alone. |
| **Helper** | The bone SFM moves (for example `DEF-forearm.R.001`). |
| **Control** | The bone it follows (for example `DEF-hand.R`). |

**Trigger list** (the lower list). A trigger is one example pose: "when the
control is turned like *this*, the helper looks like *that*". In between
examples, SFM mixes the nearest triggers. The percentage beside each trigger
shows how much of it the helper uses for the rig's current pose (a filled ◆
means it's in use).

| Field / button | What it does |
|---|---|
| **+** / **−** | Add a copy of the selected trigger / remove it. |
| Double-click a trigger | Poses the control and helper like that trigger, so you can see it. **Restore** puts things back. |
| **Control rotation** | How the control bone is turned in this pose, compared to its rest pose. |
| **Helper rotation** / **Helper location** | How the helper bone is turned and moved in this pose, compared to its rest pose. |
| **Tolerance** | How close (in degrees) the control has to be to this pose for the trigger to count. Bigger means a smoother, wider blend. |
| Line at the bottom | The trigger as it's written for SFM, for reference. You can't edit it. |

**Using it**

- *Twist helpers* (`hlp_` bones): press **A**, then adjust any helper that
  should turn more or less than half.
- *You have a `.vrd` file* (ReVAmped models come with one): press ⤓ and pick
  it. Helpers whose bones your rig doesn't have are skipped and listed.
- *Making your own*: press **+** and pick the **Helper** and **Control**
  bones. For each pose you want, press **+** under the trigger list, then:
  - If Blender already moves the helper right (through its constraints):
    with **Live preview** off, pose the control bone in Pose Mode and press ●.
  - To pose the helper yourself: turn on **Live preview**, pose the control
    bone, click the helper bone (Live preview leaves the bone you're working
    on alone), pose it how it should look, and press ●.

  Check the result with **Live preview** on while you pose the rig.
- Left and right are kept in sync: whatever you do to a `.L` helper is copied
  to its `.R` twin (and the other way round).
- Helper names with a dot, like `DEF-forearm.R.001`, don't work in SFM.
  Rename them in **Bone renames** (Model Setup), for example by importing
  ReVAmped's `bip_ify.qci` with the folder button. **Build nodes** tells you
  which ones still need it.

### Build

Makes the model.

![Build panel](docs/images/build.png)

| Button | What it does |
|---|---|
| **Build nodes** | Sets everything up for SourceIO. Press it again after any change. |
| **Open node tree** | Shows what was built, if you're curious. You don't need to edit anything there. |
| **Preview** | Shows the compile script without writing any files. |
| **Export** | Writes the files without compiling. |
| **Compile** | Writes the files and compiles the model for SFM. This is the one you want. |

### Source Materials (its own tab)

A second sidebar tab, **Source Materials**, edits the materials of a SourceIO
node tree directly: the one Build made, or any SourceIO model tree you pick in
**Tree** (one you wired yourself or imported). Pick a material in the list:

| Section | What you can change |
|---|---|
| **Textures** | Each linked texture: its image, solid colour or PBR to Phong settings. Textures made from other nodes (math, mixing, …) are only named here: edit them in the node tree. |
| **Phong** / **Rim light** | The VMT values, with the material on the HLMV sphere when SFM's shaders are next to the game root. |
| **Light warp** / **Phong warp** | Tick to add the ramps (as nodes in the tree), untick to remove them; edit the ramps, add or remove phong warp ramps. |
| **Surface** | `$color2`, `$blendtintbybasealpha`, `$halflambert`, transparency and culling. |

Copy and paste (the buttons by the material) carry the values and warp ramps
to another material. **Preview compiled model** shows the compiled model with
the edits live, ramps included, without compiling again. The Materials panel
rebuilds a material's nodes from its own settings when you change those, which
replaces edits made in this tab.

## If Build says no

Build changes nothing and tells you why. The usual reasons:

| Message is about… | Fix |
|---|---|
| No `$model` | Set at least one mesh (the body) to **$model** in Models. |
| New materials | Press **Scan scene** again. |
| Two meshes or materials with the same file name | Rename one of them in Blender. |
| Both eyes in one mesh | Split them: Edit Mode › **P** › *By Loose Parts*. |
| Both eyes use the same material | Give each eye its own material. |
| An eye with no iris texture | Eyes › Advanced › **Bake from material**, or pick a texture. |
| Bone renames | Fix the line it names in the **Bone renames** text. |
| A helper bone (Procedural Bones) | The bone is missing from the rig, has no triggers, or has a dot in its name: see [Procedural Bones](#procedural-bones). |

Over 128 flexes doesn't stop Build. With Direct export the model
works in SFM (not in HLMV); with the other compilers studiomdl fails. See
[Flexes](#flexes).

## Not supported yet

Eyelid flexes, jigglebones, extra attachments, hitboxes, skins and LODs. You
can add them with SourceIO's own nodes after building, but the next
**Build nodes** replaces them.

## For developers

Tests, the full rules and the design notes are in
[How it works](docs/how-it-works.md#development) and `docs/superpowers/`.

## License

MIT, like SourceIO.
