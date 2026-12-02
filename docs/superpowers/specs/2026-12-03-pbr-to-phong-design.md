# PBR to Phong per material: design

Intent: SFM characters look flat without phong. SourceIO has a **PBR to Phong** texture node that
turns roughness/metalness + a normal map into VertexLitGeneric's `$phongexponenttexture` and a
normal map whose alpha is the phong mask. SourceIO UI should wire it for every material, on by
default, with the settings editable per material in the Materials panel.

## Decisions (approved)

- **Scope**: VertexLitGeneric material rows only (eyes and UnlitGeneric don't use phong).
- **Per-material settings, phong on by default**: the PBR to Phong node settings (Exponent mode,
  Max exponent, Dielectric specular, Mask gloss power) and the VMT settings (`$phongboost`,
  `$phongtint`, `$phongalbedotint`, `$phongfresnelranges`, `$rimlight` with boost/exponent).
  Defaults match SourceIO's nodes, except **rim light is on**.
- **Inputs** come from the Principled BSDF, traced at Build: Roughness and Metallic are an image
  (directly or through Separate Color: that channel) or the socket's value. Rim mask is 1. A
  channel image whose size differs from the normal map gets a Resize node. A material with no
  normal map gets a generated flat normal (sized like the largest channel image, else 32×32).
- **Layered Roughness/Metallic** (node groups, math, several images) flag the material like layered
  colour does. **Bake textures** / **Bake all layered** also bake them into packed Non-Color
  images `<material>_baked_rough` / `<material>_baked_metal`, which then feed the node.
- **Outputs**: `<material>_phong.vtf` → `$phongexponenttexture`; the normal map `<material>_n.vtf`
  carries the specular mask in alpha.
- Existing .blend files get phong at their next Build (the new settings' defaults).

## Approaches

1. **Trace roughness/metallic at Build, store only bake results and settings on the row (picked).**
   Works for rows scanned by older versions without a rescan; the settings are the only new UI.
2. Store traced images on the row at Scan, like the base texture. Rows from older files would need a
   rescan to get phong inputs.
3. Leave it to SourceIO's node graph and let users add the node by hand: rebuilding would delete it.
