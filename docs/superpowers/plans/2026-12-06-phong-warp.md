# Phong Warp Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A procedural `$phongwarptexture` per material: rows of colour ramps blended by Fresnel, exported by Build and drawn live on the material sphere and a texture icon.

**Architecture:** One pure numpy function `build.warp_at(rows, u, v)` evaluates the user's ramps; Build multiplies it into the warp base (soft highlight at exponent 0, `v` otherwise); `phong_preview` samples the same function per pixel and draws the texture as a second icon. Ramps are Blend textures like the light warp.

**Tech Stack:** Blender 5.2 Python (bpy, numpy), SourceIO nodes; tests run headless with `tests/run.py`.

**Spec:** `docs/superpowers/specs/2026-12-06-phong-warp-design.md`

## Global Constraints

- `$phongfresnelranges` is always written as the user set it.
- Warp off: exports exactly as today (existing tests stay green unchanged).
- Warp texture: 256 × 32 (`PHONG_WARP_SIZE`), BGR888, no mipmaps, clamped, rows top = v 0.
- Ramps start white: ticking the warp changes nothing (up to Source capping v at 1).
- No images as a warp source.

## Review Focus

- All rows removed while ticked: the user layer is white, Build still writes the base warp.
- Two rows at the same Fresnel value: no division by zero; the later row wins past it.
- Exponent > 0 with ranges above 1 (default edge-on 8): rows cap at 1; the sphere shows the same cap.
- Renaming a material after ticking: rows keep their textures (pointers, not names).
- Pasting onto a material that had its own rows: its old ramps are removed, not leaked.

---

### Task 1: Ramps, data and export

**Files:**
- Modify: `build.py` (next to `new_lightwarp`, `phong_warp_image`, `_build_phong`)
- Modify: `properties.py` (new `SCB_PhongWarpRow`, fields on `SCB_MaterialRow`, `classes`)
- Test: `tests/test_build.py` (`BuildTest`)

**Interfaces:**
- Produces: `build.new_warp_ramp(name: str) -> bpy.types.Texture` (Blend, colour ramp, both stops white).
- Produces: `build.warp_rows(row, width: int) -> tuple[np.ndarray, np.ndarray]`: sorted Fresnel positions `(k,)` and ramps sampled at `(i + 0.5) / width`, `(k, width, 3)`.
- Produces: `build.warp_at(positions, ramps, u, v) -> np.ndarray`: `u`, `v` same-shape arrays in 0..1 → `(*shape, 3)`. Column `min(int(u × width), width − 1)`; linear blend between the rows around `v`, clamped past the ends; equal positions take the later row; `k == 0` → ones.
- Produces: `build.phong_warp_texels(row, ranges, tail) -> np.ndarray (32, 256, 3)`, top row v = 0: base (`tail` given: `_warp_texels(ranges, tail) / WARP_SCALE` clipped to 1; `tail is None`: v) × `warp_at` when `row.use_phong_warp`.
- Produces: `build.phong_warp_image(row, texels)` (replaces the `(row, ranges, tail)` signature).
- Produces: `SCB_PhongWarpRow.fresnel` (Float 0–1, FACTOR), `.ramp` (Texture pointer); `SCB_MaterialRow.use_phong_warp` (Bool, update adds rows at 0 and 1 with `new_warp_ramp(f'{mat.name}_phongwarp')` when there are none), `SCB_MaterialRow.phong_warp_rows` (Collection).

- [ ] **Step 1: Write the failing tests**

```python
def test_warp_at_blends_rows_by_fresnel(self):
    positions = np.array([0.0, 1.0])
    ramps = np.stack([np.zeros((4, 3)), np.ones((4, 3))])
    got = warp_at(positions, ramps, np.array([0.1, 0.9]), np.array([0.25, 2.0]))
    np.testing.assert_allclose(got, [[0.25] * 3, [1.0] * 3])  # blended; clamped past the end
    np.testing.assert_allclose(warp_at(np.array([]), np.zeros((0, 4, 3)), np.array([0.5]), np.array([0.5])), [[1, 1, 1]])
    same = warp_at(np.array([0.5, 0.5]), ramps, np.array([0.5]), np.array([0.6]))
    np.testing.assert_allclose(same, [[1, 1, 1]])  # equal positions: the later row past them

def test_phong_warp_on_a_one_exponent_material_carries_fresnel_and_ramps(self):
    row = self.material_row('body_female')  # exponent 1, ranges [0 0.5 8]
    row.use_phong_warp = True
    self.assertEqual([r.fresnel for r in row.phong_warp_rows], [0.0, 1.0])
    row.phong_warp_rows[1].ramp.color_ramp.elements[-1].color = (1, 0, 0, 1)  # edge-on centre red
    plan, text = self.export()
    self.assertIn('"$phongwarptexture" "models/test/body_female_phongwarp"', text)
    self.assertIn('"$phongfresnelranges" "[0 0.5 8]"', text)
    pixels, width, height, _ = load_vtf_texture(self.asset(plan, 'body_female_phongwarp.vtf'))
    self.assertEqual((width, height), (256, 32))
    texel = lambda r, c: tuple(int(p) for p in pixels[(r * width + c) * 4:(r * width + c) * 4 + 3])
    # row v = (r + 0.5) / 32 times the blend of white (v 0) and red-at-centre (v 1)
    self.assertEqual(texel(0, 255), (4, 4, 4))  # v 1/64 ≈ 0.016 → 4
    for got, want in zip(texel(31, 255), (251, 4, 4)):
        self.assertAlmostEqual(got, want, delta=2)

def test_phong_warp_ramps_multiply_the_soft_highlight(self):
    self.make_gold()
    before = self.warp_edges(self.export()[0])
    row = self.material_row('body_female')
    row.use_phong_warp = True
    self.assertEqual(self.warp_edges(self.export()[0]), before)  # white ramps: unchanged
    for warp_row in row.phong_warp_rows:
        warp_row.ramp.color_ramp.elements[-1].color = (0.5, 0.5, 0.5, 1)
    self.assertEqual(self.warp_edges(self.export()[0]), tuple(round(v * 0.5) for v in before))

def test_unticking_phong_warp_stops_exporting_it_and_keeps_the_rows(self):
    row = self.material_row('body_female')
    row.use_phong_warp = True
    row.phong_warp_rows[0].fresnel = 0.3
    row.use_phong_warp = False
    self.assertNotIn('$phongwarptexture', self.export()[1])
    row.use_phong_warp = True
    self.assertEqual([round(r.fresnel, 4) for r in row.phong_warp_rows], [0.3, 1.0])
```

- [ ] **Step 2: Run, expect failures** (`ImportError: warp_at`, `AttributeError: use_phong_warp`).

Run: `"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" -b --factory-startup --python-exit-code 1 --python tests/run.py -- C:/Users/aerid/AppData/Local/Temp/scb_sandbox`

- [ ] **Step 3: Implement** the Interfaces above. In `_build_phong`: exponent 0 writes `phong_warp_image(row, phong_warp_texels(row, fresnel_ranges(mean_f0(...)), tail))`; exponent > 0 with `use_phong_warp` writes `phong_warp_texels(row, None, None)` the same way (same `_vtf_output` call and arguments as today's warp). Rounding tolerance: `round(v * 0.5)` may be off by one; use `assertAlmostEqual(delta=1)` per value if needed.

- [ ] **Step 4: Run the suite, expect all pass.**

- [ ] **Step 5: Commit** `feat: procedural phong warp rows, exported by Build`.

### Task 2: Live preview

**Files:**
- Modify: `phong_preview.py` (`look`, `sphere`, new `warp_icon`)
- Test: `tests/test_build.py` (`BuildTest`)

**Interfaces:**
- Consumes: `build.warp_rows`, `build.warp_at`, `build._warp_texels`, `build.WARP_SCALE`, `build.SOFT_TAIL`, `build.SPREAD`.
- Produces: `look(row)` appends `warp`: `None` when off, else `(positions tuple, ramps as nested tuples at 64 columns)`. `sphere(look)` per light: `s = r_dot_l ** n_written` (exponent > 0: `exponent`; exponent 0: `n / (K × SPREAD²)`, `K = min(SOFT_TAIL, n / SPREAD²)`), specular term × `warp_at(..., s, v)` with `v = clip(fresnel_at(ranges, (1 − N·V)²), 0, 1)`; exponent > 0 with a warp uses `strength = v` instead of the unclamped Fresnel. `warp_icon(row) -> int` icon id of the full texture (base × ramps) at 128 × 128, cached by `look`.

- [ ] **Step 1: Write the failing test**

```python
def test_phong_warp_shows_on_the_sphere(self):
    row = self.material_row('body_female')
    row.phong_fresnel_ranges = (0.2, 0.5, 1.0)  # ≤ 1: a white warp changes nothing
    plain = phong_preview.sphere(phong_preview.look(row))
    row.use_phong_warp = True
    np.testing.assert_allclose(phong_preview.sphere(phong_preview.look(row)), plain, atol=2e-3)
    for warp_row in row.phong_warp_rows:
        warp_row.ramp.color_ramp.elements[-1].color = (1, 0, 0, 1)
    red = phong_preview.sphere(phong_preview.look(row))
    highlight = np.unravel_index(np.argmax(plain[..., 1]), plain.shape[:2])
    self.assertLess(red[highlight][1], plain[highlight][1] - 0.05)  # its green drops
```

- [ ] **Step 2: Run, expect failure** (sphere ignores the warp: `assertLess` fails).
- [ ] **Step 3: Implement** the Interfaces above; `warp_icon` reuses the module's `_previews` collection with key `'warp' + str(hash(look))`.
- [ ] **Step 4: Run the suite, expect all pass.**
- [ ] **Step 5: Commit** `feat: phong warp on the material sphere`.

### Task 3: Panel, add/remove, copy/paste, docs

**Files:**
- Modify: `ui.py` (`_draw_phong`, copy/paste operators, new operators, registration)
- Modify: `README.md` (Source Material Settings), `docs/how-it-works.md` (phong section)
- Test: `tests/test_build.py` (`BuildTest`)

**Interfaces:**
- Consumes: `build.new_warp_ramp`, `phong_preview.warp_icon`, `SCB_MaterialRow.phong_warp_rows`.
- Produces: `sio_character.phong_warp_add(material_name)`: new row at the middle of the widest gap in `[0] + positions + [1]`, ramp copied from the nearest row (white when none). `sio_character.phong_warp_remove(material_name, index)`: removes the row and its texture when nothing else uses it. `_ramp_data(color_ramp) -> dict` and `_set_ramp(color_ramp, data)`, factored out of the light warp copy/paste and used for both.
- Panel: subpanel `sio_phongwarp_<mat>` after Light warp, header `use_phong_warp` (text "Phong warp"), greyed without Phong; body: `template_icon(warp_icon(row), scale=6)`, label "Across: highlight edge → centre · down: Fresnel 0 → 1", per row a `fresnel` slider + remove (X) + `template_color_ramp(ramp, 'color_ramp', expand=True)`, then **Add ramp**.

- [ ] **Step 1: Write the failing tests**

```python
def test_phong_warp_rows_add_remove_and_paste(self):
    body, head = self.material_row('body_female'), self.material_row('head')
    body.use_phong_warp = True
    body.phong_warp_rows[1].ramp.color_ramp.elements[0].color = (0, 0, 1, 1)
    bpy.ops.sio_character.phong_warp_add(material_name='body_female')
    added = body.phong_warp_rows[-1]
    self.assertEqual(round(added.fresnel, 4), 0.5)
    bpy.ops.sio_character.phong_warp_remove(material_name='body_female', index=0)
    self.assertEqual([round(r.fresnel, 4) for r in body.phong_warp_rows], [1.0, 0.5])
    head.use_phong_warp = True
    old = [r.ramp for r in head.phong_warp_rows]
    bpy.ops.sio_character.copy_material_settings(material_name='body_female')
    bpy.ops.sio_character.paste_material_settings(material_name='head')
    self.assertTrue(head.use_phong_warp)
    self.assertEqual([round(r.fresnel, 4) for r in head.phong_warp_rows], [1.0, 0.5])
    self.assertEqual(tuple(head.phong_warp_rows[0].ramp.color_ramp.elements[0].color), (0, 0, 1, 1))
    self.assertNotEqual(head.phong_warp_rows[0].ramp, body.phong_warp_rows[0].ramp)  # its own
    self.assertTrue(all(t.name not in bpy.data.textures for t in old))  # replaced, not leaked
```

(Hold `old` as names before pasting: removed IDs can't be read afterwards.)

- [ ] **Step 2: Run, expect failure** (unknown operator).
- [ ] **Step 3: Implement** the Interfaces and panel; docs: one README row group for the Phong warp subpanel, one how-it-works paragraph (axes, rows, multiply over the soft highlight / Fresnel, ranges untouched, Source caps v at 1).
- [ ] **Step 4: Run the suite, expect all pass; open the Materials tab in the live Blender (restart first) and check the panel, sphere and icon redraw while dragging a ramp stop.**
- [ ] **Step 5: Commit** `feat: Phong warp panel with ramp rows, copy/paste`.
