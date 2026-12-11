# SourceIO UI

Get a rigged Blender character into **Source Filmmaker** without writing a
QC file or wiring SourceIO's node graph by hand.

You press **Scan Scene**, check a few lists, press **Build Nodes**, then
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

1. **Model Setup**: pick your SFM `game\usermod` folder in **Game Root**
   and type a **Model Path**. Press **Scan Scene**.
2. **Models**: check that each mesh has the right role.
3. **Materials**: if you see warning triangles, press **Bake All Layered**.
4. **Eyes**: only if your character has separate eye meshes.
5. **Flexes**: check the number of sliders (see [Flexes](#flexes) if it says "Over 128").
6. **Build**: press **Build Nodes**, then **Compile**.
7. Open SFM and load your model from the path you typed.

Changed something? Press **Scan Scene** again (it keeps your choices), then
**Build Nodes** and **Compile** again. Make your changes in these panels, not
in the node tree: **Build Nodes** throws the old tree away.

## The panels, one by one

### Model Setup

Where the model goes and how it's compiled.

![Model Setup panel](docs/images/model_setup.png)

| Field / button | What it does |
|---|---|
| **Rig** | Your character's armature. **Scan Scene** fills it in for you (it prefers one called `rig_deform`). |
| **Bone Renames** | Optional. A list that renames bones for SFM (for example to `bip_` names). The **A** button fills it with every bone, named the way ReVAmped's `bip_ify.qci` does (`DEF-forearm.L` → `bip_lowerArm_L`, `dress.L.001` → `bip_dress_2_L`; on a Rigify rig only the `DEF-` bones are renamed); the folder button reads renames from a `.qci` file. |
| **Model Path** | Where the model ends up in SFM, such as `models/mychar/mychar.mdl`. This is what you look for in SFM's model browser. |
| **Material Folder** | Where the textures go. It follows **Model Path** on its own; change it only if you want textures somewhere else. |
| **Game Root** | Your SFM mod folder, usually `…\SourceFilmmaker\game\usermod\`. Picking it also fills in **Content Root**. |
| **Content Root** | Where the source files go, usually `…\SourceFilmmaker\content\usermod\`, in `sourcefiles\<model name>\`. Filled in for you (and created if it's missing). |
| **Keep Existing VMTs** | Leaves the `.vmt` files already in your game folder alone when you export, so changes you made to them by hand stay. Textures are still written, and materials without a `.vmt` yet still get one. |
| **Package to Content Root** | After each compile, copies the finished model with its materials and textures into the content root (`models\` and `materials\`), ready to share, and puts the QC and meshes that compile it in `sourcefiles\<model name>\`. Over 128 flex controllers, the QC starts with a comment saying to compile it with [REDxEYE's studiomdl_v2](https://github.com/REDxEYE/studiomdl_v2). |
| **Scale** | Size conversion from Blender to SFM. Leave it at 39.37. |
| **Compiler** | Leave it on **Direct Export**. It compiles the model straight from Blender, with no QC files, and it can go past studiomdl's 128-flex limit. The other choices use studiomdl. |
| **Create IK Rig Script** | Also makes an SFM rig script, so you can add IK to the model in SFM (right-click the animation set › *Rig* › `<model name>_rig`). |
| **Scan Scene** | Finds every mesh and material of your character. Press it first, and again after you add or remove meshes. |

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

**QC Name** is the name the mesh gets in the files. You rarely need to touch it.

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

How each material looks in SFM. Only materials used by a mesh that's exported
are listed: set a mesh to **Skip** and its materials leave the list.

![Materials panel](docs/images/materials.png)

| Field / button | What it does |
|---|---|
| Shader (in the list) | **VertexLitGeneric** for almost everything. **UnlitGeneric** for things that should glow evenly. Eye shaders are set in the Eyes panel. |
| **Preview Source Materials** | Shows the compiled model in the 3D view with SFM's own shaders (SourceIO's *Show compiled model*). Its materials follow the node tree, which follows the settings below (see *Panel and nodes stay in sync*). Greyed until you've compiled the model (Build › Compile). Press again to turn it off. |
| **Base Texture** | The color texture SFM uses. Found for you by **Scan Scene**. |
| **Normal Map** | The bumps texture. Found for you. |
| **Flip Green** | Turn on if the bumps look inside-out in SFM. |
| **Flat Normal** | Without a normal map: the color of the one written for you. Leave it at (0.5, 0.5, 1) for a flat surface; other colors tilt the whole surface the same way. |
| ⚠ warning triangle | This material is made of several layered textures (color, normal, roughness or metallic), which SFM can't read. Bake it. |
| **Bake Textures** / **Bake Again** | Bakes the selected material's layers into one texture. |
| **Bake All Layered** | Bakes every material with a warning triangle in one go. |

An eye material (Eyes or EyeRefract) shows its own fields instead:

| Field / button | What it does |
|---|---|
| **Eye Bone** | The bone the eye using this material moves with, usually the head. |
| **Iris Texture** | The picture of the iris. |
| **Bake from Material** | If your eye is a procedural shader, makes the iris picture for you. |
| **Separate Eyeball Color** | For an iris picture with the eyeball painted around it: makes a copy with the eyeball cut out (transparent) and sets the eyeball color to the one it found. |
| **Eyeball Texture** / **Eyeball Color** | The rest of the eye (Eyes only), white by default. |

Baking saves your .blend first, never changes your objects or materials, and
leaves no empty or black areas in the texture. While **Bake All Layered**
runs, the status bar at the bottom shows which material it's on, and **Esc**
stops it after that material. Blender doesn't respond while a material bakes;
**Window › Toggle System Console** shows each texture as it's baked.

Under the bake button, **Roughness** and **Metallic** show what SFM gets: the
material's value, or its texture's average with a line naming the texture
(*layered* means press **Bake Textures**). Drag them to make the SFM version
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
color, roughness and metalness. When your **Game Root** has SFM's shaders, a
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
| **Phong** | Shiny highlights in SFM. Rim Light and the warps need it. |
| **$phongexponent** | Highlight size: 1 is a broad sheen, higher is smaller and sharper. **0** takes it from the material's roughness, per texel, with a soft wide highlight like Blender's (metal starts here). Full metal (Metallic 1) gets the highlight shape and edge brightening of the tuned reference gold, whatever its color or roughness. |
| **$phongboost** | Highlight brightness. Roughness scales it through the phong mask in the normal map's alpha, the same way in every material: roughness 0.3 or smoother gives full, 0.5 half, 1 none. |
| **$phongtint** | Highlight color. Starts as the base color on metal and the Specular Tint on non-metal. White on metal at `$phongexponent 0`: tinted by the base texture. |
| **$phongfresnelranges** | Highlight strength facing you, at the side and edge-on. `[0 0.5 8]`: none facing you, rising toward the edges. |
| **Rim Light** / **$rimlightboost** / **$rimlightexponent** | A light edge around the silhouette, lit by the ambient light: its brightness and thickness (higher is thinner). SFM doesn't color it. |
| **Ambient Occlusion** / **$ambientocclusion** / **$ambientocclusiontint** | How much of SFM's ambient occlusion (the soft darkening in corners and creases) the material takes, 1 full to 0 none, and the color it darkens towards (black is SFM's usual look). Untick it for no ambient occlusion at all. Works without Phong. |
| **Light Warp** | A color ramp for how light falls off across the surface ($lightwarptexture): left is the side facing away from the light, the middle is the shadow edge, right faces the light. White is full light. Ticked the first time, it starts as Source's own falloff; unticked, your ramp is kept for next time. |
| **Phong Warp** | Color ramps that are the highlight's warp texture ($phongwarptexture): its shape and color, for iridescence like Episode Two's Hunter or a colored core or fringe. Each ramp runs across the highlight (left: its faint edge, right: its centre) and sits at a **View Angle**: 0 facing you, 1 edge-on, as `$phongfresnelranges` map the angle. Between ramps the colors blend, so a few ramps make any gradient. They start as the warp the material gets anyway: on metal the soft highlight (the tuned gold's at Metallic 1), at `$phongexponent` above 0 Source's own edge brightening (black to white). **Add Ramp** adds one in the widest gap, ✕ removes one. The square above them is the texture as written (across: edge → centre, down: facing → edge-on); the sphere shows the result on the highlight as you edit. The texture can only darken or color: brighten with `$phongboost`. With a warp Source also reads `$phongfresnelranges` only up to 1, so values above 1 stop brightening the edges. |

Metal areas also keep only 0.3 of their ordinary lighting (`$color2`), so
they look like bare metal.

Changed a setting? Press **Build Nodes** again.

### Eyes

Only matters if your character has separate eye meshes set to **Eye** in
Models.

![Eyes panel](docs/images/eyes.png)

| Field / button | What it does |
|---|---|
| **Place Eye Position** | Adds a small marker so you can show where the eyes look from (usually the bridge of the nose). Move it, then press **Store Eye Position**. If you never do this, **Build Nodes** puts it between the eyes for you. |
| **Shader** | **Eyes** is what most SFM models use. **EyeRefract** is the fancier, more realistic one. |
| **Eye Range** | How far the eyes can turn in SFM. |
| **Pupil Angle** | Use it if the pupils look cross-eyed or wall-eyed when looking straight ahead. The line under it shows a good starting value. |
| **Iris Angle** | Turns the irises slightly outward. Valve uses 2–4. |
| **Diameter** | Eyeball size, measured for you. |
| **Iris Size** | How big the iris texture is on the eye. |

Each eye's bone and its iris and eyeball textures are set in **Materials**: select the eye material there.

### Flexes

Facial expressions, made from your shape keys.

![Flexes panel](docs/images/flexes.png)

It shows how many sliders your model will have in SFM. **"Over 128"** is
studiomdl's limit:

- With **Direct Export** (the default compiler), it doesn't matter: the model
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
| **Live Preview** | Moves the helper bones in Blender the way SFM will, while you pose the rig. Turn it on to check your work. |
| **Restore** | Turns Live Preview off and puts your bone constraints back the way they were. |

**Helper list** (the upper list). One line per helper bone; the number is
how many triggers it has.

| Button | What it does |
|---|---|
| **+** / **−** | Add a helper / remove the selected one. |
| ● | Record: saves the current pose of the selected helper and its control into the selected trigger. |
| ⤓ | Import: loads helpers from a `.vrd` file (the file other Source tools use for procedural bones). |
| **A** | Auto: adds a twist helper for every bone renamed to `hlp_…` in **Bone Renames**. It follows the bone next to it in the chain (the forearm's twist follows the hand) with three triggers: rest, and the control twisted 90° either way along its length with the helper turning 45°. Helpers already in the list are left alone. |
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
| **Control Rotation** | How the control bone is turned in this pose, compared to its rest pose. |
| **Helper Rotation** / **Helper Location** | How the helper bone is turned and moved in this pose, compared to its rest pose. |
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
    with **Live Preview** off, pose the control bone in Pose Mode and press ●.
  - To pose the helper yourself: turn on **Live Preview**, pose the control
    bone, click the helper bone (Live Preview leaves the bone you're working
    on alone), pose it how it should look, and press ●.

  Check the result with **Live Preview** on while you pose the rig.
- Left and right are kept in sync: whatever you do to a `.L` helper is copied
  to its `.R` twin (and the other way round).
- Helper names with a dot, like `DEF-forearm.R.001`, don't work in SFM.
  Rename them in **Bone Renames** (Model Setup), for example by importing
  ReVAmped's `bip_ify.qci` with the folder button. **Build Nodes** tells you
  which ones still need it.

### Jiggle Bones

Optional. Makes hair, ears, tails, cloth or breasts swing and bounce in SFM on
their own. Pick the first bone of a chain and a preset; every bone below it
jiggles too, down to the first bone with more than one child (a split). The
panel starts closed; click its title to open it. The bones jiggle along their
length as Blender draws them: SourceIO exports them turned so Source's jiggle
axis runs along the bone (needs the SourceIO build with "Along the bone" on
its Jiggle bone node), and nothing else in the skeleton changes. A Procedural
Bones helper can't use a jiggle bone (or a bone directly under one) as its
control or parent.

| Control | What it does |
|---|---|
| **Simulate** | Jiggles the chains on the rig live with SFM's own jiggle code, while you pose, play the animation or move the rig. It reads the panel directly, so every change shows at once, with no Build or compile. Turning it off puts the simulated bones in their rest pose. Bones driven by constraints aren't simulated (the panel says how many). |
| **+** / **−** | Add a chain starting at the bone selected in Pose Mode (with the Hair preset) / remove the selected chain. |
| **Auto-Mirror** (mirror icon under **+** / **−**) | On by default. Every change to a chain on a `.L` or `.R` bone (values, presets, pastes) is copied onto the opposite side's chain, which is added if it doesn't exist yet. The Around Z limit and the bounce's X range are mirrored; the rest is copied as is. |
| Start bone, **Preset** | The chain's first bone, and a preset to start from: Hair, Ponytail, Ears, Tail, Cloth, Breasts, Dangling (earrings, straps). A preset replaces all of the chain's values. |
| Copy / Paste (beside **Preset**) | Copy the selected chain's values, then select another chain and paste them (its start bone stays). In Pose Mode, Paste also reaches every chain with a selected bone. |
| Reset to Preset (under the list, right) | Put every value of the selected chain back to the preset it last had. |
| The line below | Which bones jiggle, and where the chain stopped at a split. Selecting a chain's bone in the viewport selects its chain here. |
| **Spring / Swing / Off** | Spring: the bone swings and springs back to its pose. Swing: the tip stays where it is and the bone turns to follow it, held only by its limits (SFM gives it no weight and no swing). Off: only Bounce moves it. |
| **Bounce** | The root of the chain's first bone bounces on a spring of its own (breasts, bellies). |
| **Stiffness**, **Damping** | How hard the bone springs back, and how fast the swinging dies down: Around Z swings it toward its X axis, Around X toward its Z axis (the bone's own axes, as Blender shows them). |
| **Weight** | How much gravity pulls the tip down (Spring only; SFM ignores it on Swing). |
| **Looser Tip** | The chain gets softer toward its end (0: every bone alike). |
| **Limits**, **Stretch**, **Bounce** (drop-downs) | How far it may bend or turn around its Z and X axes (in degrees, as Blender rotates the bone), whether it may stretch, and the bounce settings (how far its root may move along its X, Y and Z). |

Each control's tooltip names the QC setting it writes. With **Preview
Compiled Model** on in SourceIO, changes show on the compiled model as you
make them; a new chain needs **Build Nodes** and a compile first.

### Build

Makes the model.

![Build panel](docs/images/build.png)

| Button | What it does |
|---|---|
| **Build Nodes** | Sets everything up for SourceIO, with SFM's ambient occlusion on in the compiled model previews and the weights fitted on 128 poses. After that, material and Model Setup changes reach the nodes by themselves; press it again when the line below turns red. If you've changed things in the nodes that the panels don't hold, it asks first: Build Nodes replaces those edits. Meshes parented to (or deformed by) another armature than Model Setup's **Rig**, such as Rigify's control rig when the Rig is its game copy, still export with the Rig, by their vertex group names; a line under the button says how many. |
| **Open Node Tree** | Shows what was built, if you're curious. You don't need to edit anything there. |
| **Preview** | Shows the compile script without writing any files. |
| **Export** | Writes the files without compiling. |
| **Compile** | Writes the files and compiles the model for SFM. This is the one you want. |

### Source Materials (its own tab)

A second sidebar tab, **Source Materials**, edits the materials of a SourceIO
node tree directly: the one Build made, or any SourceIO model tree you pick in
**Tree** (one you wired yourself or imported). Pick a material in the list:

| Section | What you can change |
|---|---|
| **Textures** | Each linked texture: its image, solid color or PBR to Phong settings. Textures made from other nodes (math, mixing, …) are only named here: edit them in the node tree. |
| **Phong** / **Rim Light** | The VMT values, with the material on the HLMV sphere when SFM's shaders are next to the game root. |
| **Light Warp** / **Phong Warp** | Tick to add the ramps (as nodes in the tree), untick to remove them; edit the ramps, add or remove phong warp ramps. |
| **Surface** | `$color2`, `$blendtintbybasealpha`, `$halflambert`, transparency and culling. |

Copy and paste (the buttons by the material) carry the values and warp ramps
to another material. **Preview Compiled Model** shows the compiled model with
the edits live, ramps included, without compiling again.

### Panel and nodes stay in sync

Once you've pressed **Build Nodes**, the panels and the node tree stay one
thing, live: change a setting in a panel and the nodes follow; change a node
(in the node editor or the **Source Materials** tab) and the panel follows.
This covers the Materials panel, eye materials, Model Setup (paths, scale,
compiler, **Material Folder**) and the eye settings (eye position, range, iris
size, diameter).

- Some values take a moment to work out (from textures): the panel shows
  **Updating Nodes…** while they're done in the background.
- A node value with no panel field you change is kept: the panel shows
  **{Part}: Set in Nodes** with **Reset to Panel** to go back. A chain you've
  rewired by hand shows **Built from Nodes, Edit It in the Graph** and is left
  alone.
- If the panel and the nodes change at the same moment, the panel wins (a
  Blender material edit at the same moment counts as the panel).
- Changing a material's shader builds that material's nodes again (edits made
  in its nodes go). Switching to or from an eye shader needs **Build Nodes**.
- Models, Bodygroups, Flexes and Procedural Bones aren't synced: when they
  change after a Build, the line under **Build Nodes** turns red and names
  them ("Models, Flexes Changed since Build: Build Nodes Again"). Jiggle
  Bones values are synced, but adding, removing or re-rooting a chain needs
  **Build Nodes** too.
- Editing a jiggle bone node by hand marks its chain *Edited in nodes*: the
  panel stops writing into it until you press **Reset to Panel** or **Build
  Nodes**.
- A tree built before this version doesn't sync until you press **Build
  Nodes** once; the Materials panel says so.
- Painting an image (after the first stroke) or editing inside a node group a
  material uses doesn't start a sync by itself.
- A VTF Output's folder changed on its own in the nodes isn't read back: it
  goes back to the **Material Folder** the next time that changes.

## If Build says no

Build changes nothing and tells you why. The usual reasons:

| Message is about… | Fix |
|---|---|
| No `$model` | Set at least one mesh (the body) to **$model** in Models. |
| New materials | Press **Scan Scene** again. |
| Two meshes or materials with the same file name | Rename one of them in Blender. |
| Both eyes in one mesh | Split them: Edit Mode › **P** › *By Loose Parts*. |
| Both eyes use the same material | Give each eye its own material. |
| An eye with no iris texture | Materials › select the eye material › **Bake from Material**, or pick a texture. |
| Bone Renames | Fix the line it names in the **Bone Renames** text. |
| A helper bone (Procedural Bones) | The bone is missing from the rig, has no triggers, or has a dot in its name: see [Procedural Bones](#procedural-bones). |
| Jiggle Bones | A chain's start bone is missing, it's set to Off without Bounce, two chains share a bone, or a jiggle bone is also a helper bone. |

Over 128 flexes doesn't stop Build. With Direct Export the model
works in SFM (not in HLMV); with the other compilers studiomdl fails. See
[Flexes](#flexes).

## Not supported yet

Eyelid flexes, extra attachments, hitboxes, skins and LODs. You
can add them with SourceIO's own nodes after building, but the next
**Build Nodes** replaces them.

## For developers

Tests, the full rules and the design notes are in
[How it works](docs/how-it-works.md#development) and `docs/superpowers/`.

## License

MIT, like SourceIO.
