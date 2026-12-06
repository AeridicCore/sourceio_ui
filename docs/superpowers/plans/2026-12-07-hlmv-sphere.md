# HLMV Material Sphere Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Beside the numpy material sphere, the same material rendered by SFM's VertexLitGeneric through SourceIO's HLMV offscreen viewer, live.

**Architecture:** `hlmv_preview.py` owns one lazily made `OffscreenViewer` with a UV sphere and one in-memory `Material` whose `Texture`s and params are rebuilt from `phong_preview.look(row)` plus the row's warp textures; renders synchronously on a cache miss into the same icon cache as the numpy sphere.

**Tech Stack:** Blender 5.2, SourceIO master ≥ 7ddf7396 (`pylib.studiomdl.Material`, `Texture`, `OffscreenViewer.set_material`), numpy.

**Spec:** approved in conversation 2026-12-07 (design in `docs/backlog.md`, *Material sphere rendered by HLMV*).

## Global Constraints

- Same inputs as the numpy sphere (`look`), same head-on view, lights `phong_preview.LIGHTS` and `AMBIENT`.
- No files written; nothing when HLMV can't run (no game root, no `<game_root>/../platform/shaders/fxc/vertexlit_and_unlit_generic_vs30.vcs`, SourceIO without `Material`): the panel shows only the numpy sphere.
- The numpy sphere stays unchanged as the reference.

## Review Focus

- Game root changed or cleared mid-session: the viewer is remade for the new shaders or dropped.
- Material with Phong off or non-VERTEXLIT: no HLMV sphere is requested.
- Unregister/reload: the viewer is released.

---

### Task 1: HLMV sphere

**Files:** Create `hlmv_preview.py`; Modify `phong_preview.py` (shared mask/exponent helper, icon cache helper), `ui.py` (`_draw_phong`), `__init__.py` (unregister); Test `tests/test_build.py`.

**Interfaces:**
- `phong_preview.phong_terms(look) -> (mask: float, written: float)`: the mask in the normal map alpha and the exponent Source reads (exponent > 0: itself; 0: the lowered n′ ≥ 1), as `sphere` uses them.
- `hlmv_preview.icon(row) -> int | None`: icon id of the HLMV sphere (cached by `look`), `None` when HLMV can't run.
- `hlmv_preview.unregister()`.

- [ ] Step 1: failing test `test_hlmv_sphere_follows_the_material` (skipped without the owner's SFM shaders): gold, `settings.game_root` = the SFM usermod; `hlmv_preview.icon(row)` is an int; the rendered pixels' highlight brightens with `$phongboost` 40 vs 5; a cleared game root gives `None`.
- [ ] Step 2: run, expect ImportError.
- [ ] Step 3: implement; VMT params as Build writes them (`$phong`, `$phongboost`, `$phongexponent` or `$phongexponenttexture` (R = (n′ − 1) / 149, G = metal), `$phongtint` or `$phongalbedotint`, `$phongfresnelranges`, rim values, `$blendtintbybasealpha` + `$color2` 0.3 on metal, `$phongwarptexture` (`build.phong_warp_texels`), `$lightwarptexture` (ramp × 0.5)); orthographic head-on camera; alpha from depth.
- [ ] Step 4: full suite green; live check in Blender after restart.
- [ ] Step 5: commit; README/how-it-works lines; backlog entry closed.
