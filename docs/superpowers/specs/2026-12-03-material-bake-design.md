# Bake layered material textures

## Intent
Materials built from layers (Ucupaint and other node setups) get the
"Several images or color changes" warning, and the export takes the first
image it finds: a curvature or AO layer, or a mask picked as the normal map.
The owner wants those materials baked so SFM shows what Blender shows.

## Decisions (owner)
- A Bake button on the material, not a re-bake on every Build: Build stays
  fast, and the button is pressed again after editing layers.
- The button only appears when the material shows the several-images warning.

## Approaches
- Bake button (chosen): one Cycles bake, images stored like the iris bake.
- Re-bake on every Build (rejected by the owner): always current, but adds
  tens of seconds per Build at 4K.

## Design (my calls)
- Warning: also raised when the normal is layered (several images, color
  or Bump nodes, or a linked normal with no image). Found on Sekhmet:
  `body_female` and `hair` exported a mask as their normal map.
- Channels: Base Color when it is layered (Emission bake of a copy of the
  material rewired to emit Base Color, as the iris bake does); normal when it
  is layered (tangent-space Normal bake of an unchanged copy; OpenGL, so
  Flip green is turned on).
- Meshes: only exported meshes (role not Skip) that use the material, at rest
  pose with modifiers applied, reduced to that material's faces, in a
  temporary scene. The user's objects, materials and scene are not changed.
  Active UV map (what SourceIO exports).
- Size: the largest image feeding that channel; 1024 when there is none.
- Result: packed images `<material>_baked` / `<material>_baked_n`, reused on
  the next bake (never a user's image), set as the row's Base texture / Normal
  map. Saves the .blend first.
- Panel: warning + *Bake textures* before; *Baked from the material's layers*
  + *Bake again* after.
