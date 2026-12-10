# Faster defaults: design

Intent: fewer clicks between Scan and Compile for the usual ReVAmped → SFM setup.

- **Rig on Scan** (only when the Rig field is empty): an armature named `rig_deform` wins, else the
  armature with the most meshes, where a mesh counts for its armature parent and for every rig in its
  Armature modifiers.
- **Model path → Material folder**: editing Model path sets Material folder to the model path
  without `.mdl` (`models/x/sekhmet.mdl` → `models/x/sekhmet`). Editing Material folder changes
  nothing else.
- **Game root above Content root**: picking a game root `…/SourceFilmmaker/game/<mod>` sets Content
  root to `…/SourceFilmmaker/content/<mod>` (the last `game` folder in the path becomes `content`)
  and creates the folder. If the path has no `game` folder, Content root is left alone.
- **Compiler**: Direct export by default. Scenes that already store a compiler keep it.
- **Materials**: **Bake all layered** bakes every flagged, non-eye material used by an exported
  mesh. Materials no exported mesh uses are skipped and listed. Every material bake fills the area
  outside the UVs with the nearest baked color (the eye bake's `fill_outside`) instead of a margin.
- **Eye position**: with two Eye rows and no stored eye position, Build stores the default one
  (between the eyes, where Place eye position starts). Pupil Angle is set to the centred value,
  as a first Store does, only while it is still 0, so a value the user set survives Build. If an
  empty is being placed at the time, Build leaves it alone. With one eye there is no "between the
  eyes", so nothing is stored (SourceIO's fallback, as before).

Approaches: these are small, independent changes to existing settings and operators, so they use
property update callbacks and the existing bake and build code. A separate "setup wizard" was not
considered: nothing asked for one.
