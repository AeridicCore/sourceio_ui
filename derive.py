"""Derived node values: what Build works out from the material rather than copies from a panel
field (``links.DERIVED_ONLY``): the PBR to Phong mask settings, the metal base's VMT values and
the default phong warp's ramp stops.

:func:`gather` reads what they come from out of Blender (main thread only); :func:`compute`
works them out with numpy alone, so it may run on the worker (:func:`submit`, :func:`ready`);
:func:`apply` writes them into the nodes (main thread). Build runs the three in sequence.

This module imports neither ``bpy`` nor :mod:`build` at the top: whatever :func:`compute`
reaches must be safe off the main thread. :func:`gather` and :func:`apply` import them inside.
"""

import itertools
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields

import numpy as np

#: How many times wider than the roughness alone the soft (exponent texture) highlight is: it
#: stands in for the large lights and environment metal reflects in Blender. Calibrated with
#: the owner's gold in SFM.
SPREAD = 3.0
#: Energy of the owner's reference gold (roughness 0.25: exponent 127.5, mask 1): the mask is
#: mask × (n + 2) / this, so $phongboost 40 means that gold at any roughness or metalness.
REFERENCE_PEAK = 129.5

#: The phong mask with ``$phongexponent`` set, the same rule in every material so equal
#: roughness meets without a seam: full at MASK_FULL_ROUGHNESS and smoother, half at
#: roughness 0.5, none at 1, as ((1 - r) / (1 - MASK_FULL_ROUGHNESS)) ** MASK_POWER. Both
#: points are the owner's calls in SFM (the body's glossiest skin at full mask, a single
#: roughness 0.5 at half); picked there over a linear and a steeper curve.
MASK_FULL_ROUGHNESS = 0.3
MASK_POWER = float(np.log(0.5) / np.log(0.5 / (1.0 - MASK_FULL_ROUGHNESS)))  # 2.06


def roughness_mask(roughness):
    """The phong mask for ``roughness`` (a value or an array) with ``$phongexponent`` set."""
    gloss = 1.0 - np.clip(roughness, 0.0, 1.0)
    return np.minimum((gloss / (1.0 - MASK_FULL_ROUGHNESS)) ** MASK_POWER, 1.0)


#: Lowest F0 the Fresnel curve uses: below it the edge would be over 100× the facing strength.
MIN_F0 = 0.01


def fresnel_ranges(f0):
    """``$phongfresnelranges`` for a material of reflectance ``f0``: Schlick's curve relative to
    facing the camera. Source's low/mid/high sit where (1 - N·V)² is 0, 0.5 and 1, so the mid
    value uses (1 - N·V)^5 = 0.5^2.5; the phong mask already carries F0 itself."""
    f0 = min(max(f0, MIN_F0), 1.0)
    return (1.0, round((f0 + (1.0 - f0) * 0.5 ** 2.5) / f0, 3), round(1.0 / f0, 3))


def fresnel_at(ranges, f):
    """Source's Fresnel multiplier at f = (1 - N·V)²: linear from low (f 0) through mid
    (f 0.5) to high (f 1)."""
    low, mid, high = ranges
    return np.where(f < 0.5, low + (mid - low) * 2.0 * f, mid + (high - mid) * (2.0 * f - 1.0))


#: Phong warp texture size: columns are pow(R·L, n), rows the Fresnel value.
PHONG_WARP_SIZE = (256, 32)
#: Tail of the soft highlight: the shader's pow(R·L, n') × texel becomes 1 / (1 - K ln s)²,
#: a GGX-like lobe with a long tail. n' = n / (K × SPREAD²) makes it SPREAD times wider than
#: the roughness's own lobe. Rough materials use a smaller K (:func:`soft_tail`).
SOFT_TAIL = 3.5
#: Fresnel curve of the owner's reference gold (F0 0.346): its warp, ``gold_phongwarp.vtf``
#: tuned in SFM, is every full metal's.
REFERENCE_RANGES = (1.0, 1.334, 2.89)
#: Metalness at and above which a material is full metal (255 of 255, less half a step).
FULL_METAL = 1.0 - 0.5 / 255
#: ``$color2`` of metal: how much diffuse light it keeps, through the metalness in the base
#: alpha (``$blendtintbybasealpha``). From the owner's gold tuned in SFM.
METAL_DIFFUSE = 0.3
#: ``$color2`` of everything else: SourceIO writes no ``$color2`` line for white.
NO_COLOR2 = (1.0, 1.0, 1.0)
#: The VMT's derived values without phong: what a new VMT node holds (no ``$color2``, no metal
#: in the base alpha, no albedo tint).
PLAIN = {('vmt', 'color'): NO_COLOR2, ('vmt', 'blend_tint_by_base_alpha'): False,
         ('vmt', 'phong_albedo_tint'): False}


def full_metal(metalness):
    """The material is metal throughout: its metalness samples average 1."""
    return float(np.mean(metalness)) >= FULL_METAL


def soft_tail(full, exponents):
    """K for a material: :data:`SOFT_TAIL`, or less when its roughest texel's n / SPREAD² is
    below it, so that texel still gets exponent n' = 1 instead of clamping to 1 with a lobe
    narrower than SPREAD asks (the lobe 1 / (1 - (n / SPREAD²) ln R·L)² is the same either way).
    ``exponents``: the roughness samples as PBR to Phong's exponents. Full metal (``full``) keeps
    SOFT_TAIL, to match the reference gold's warp it gets."""
    if full:
        return SOFT_TAIL
    return min(SOFT_TAIL, float(np.min(exponents)) / SPREAD ** 2)


def mean_f0(base, srgb, metalness, dielectric):
    """Average reflectance of the material facing the camera: Schlick F0 per sample, the
    material's non-metal F0 ``dielectric`` and the base color's linear luminance for metal,
    mixed by the ``metalness`` samples. ``base``: RGB samples (or one color), sRGB when ``srgb``."""
    rgb = base
    if srgb:  # 8-bit color images hold sRGB values
        rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    albedo = rgb @ np.array((0.2126, 0.7152, 0.0722), np.float32)
    return float(np.mean(dielectric + (albedo - dielectric) * np.clip(metalness, 0.0, 1.0)))


def _warp_fresnel(ranges):
    """Fresnel multiplier per phong warp row, top (facing the camera) to bottom (edge-on), for
    rows looked up at f = (1 - N·V)² (``$phongfresnelranges [0 0.5 1]``)."""
    height = PHONG_WARP_SIZE[1]
    return fresnel_at(ranges, (np.arange(height) + 0.5) / height)


def _lobe(s, tail):
    """The warp's lobe term at column s = pow(R·L, n'): 1 / ((1 - K ln s)² s), capped at 1
    (with a small K it grows without bound towards s = 0, a few percent of the peak)."""
    s = np.maximum(s, 1e-9)
    return np.minimum(1.0 / ((1.0 - tail * np.log(s)) ** 2 * s), 1.0)


def _warp_texels(ranges, tail):
    """The phong warp before scaling: F × :func:`_lobe` at column s and row Fresnel F."""
    width = PHONG_WARP_SIZE[0]
    return _warp_fresnel(ranges)[:, None] * _lobe((np.arange(width) + 0.5) / width, tail)[None, :]


#: The phong warp's scale: the owner's reference gold (Fresnel [1 1.334 2.89], K 3.5) peaks at
#: 1, so $phongboost means the same on every material (brighter-edged ones clip at 1).
WARP_SCALE = float(_warp_texels(REFERENCE_RANGES, SOFT_TAIL).max())

#: The full-metal default ramp: 4 B-spline stops ``(positions, values)`` for the reference
#: gold's soft highlight (values per unit Fresnel, × the row's), found by searching stop
#: positions and values against the preview sphere of the exact warp: within 13 of 255 there
#: (1 on average). Linear or ease interpolation with 4 stops reached 31 at best.
REFERENCE_STOPS = ((0.0, 0.0163, 0.699, 1.0), (0.3093, 0.0001, 0.06, 0.3255))
#: Candidate positions of the two inner stops in :func:`_fit_lobe`: denser near the edge,
#: where the soft highlight's curve turns sharply.
_INNER_STOPS = np.geomspace(0.002, 0.99, 22)
#: The stop positions :func:`_fit_lobe` tries: ends at 0 and 1, every pair of :data:`_INNER_STOPS`
#: inside. ``build.fit_bases`` evaluates Blender's B-spline ramp at each.
FIT_POSITIONS = tuple((0.0, float(first), float(second), 1.0)
                      for first, second in itertools.combinations(_INNER_STOPS, 2))
#: :func:`_fit_lobe`'s results per tail: the previews ask on every redraw.
_lobes = {}


def _fit_lobe(tail, bases):
    """4 B-spline stops ``(positions, values)`` for :func:`_lobe` / WARP_SCALE with ``tail``:
    the :data:`FIT_POSITIONS` whose values, fitted minimax relative to the curve (Lawson's
    reweighted least squares, so the faint wide tail counts as much as the core), miss it
    least. ``bases``: ``build.fit_bases()``, the ramp at each of FIT_POSITIONS with each stop 1
    in turn, ``(len(FIT_POSITIONS), width, 4)``. Used where :data:`REFERENCE_STOPS` don't apply."""
    if tail in _lobes:
        return _lobes[tail]
    width = PHONG_WARP_SIZE[0]
    centres = (np.arange(width) + 0.5) / width
    target = _lobe(centres, tail) / WARP_SCALE
    best = (None, None, np.inf)
    for positions, basis in zip(FIT_POSITIONS, bases):
        relative = basis / target[:, None]
        weights = np.full(width, 1.0 / width)
        for _ in range(30):
            root = np.sqrt(weights)
            values = np.linalg.lstsq(relative * root[:, None], root, rcond=None)[0]
            error = np.abs(relative @ values - 1.0)
            if error.max() < best[2]:
                best = (positions, values, error.max())
            weights = weights * error + 1e-12
            weights /= weights.sum()
    _lobes[tail] = best[0], tuple(np.maximum(best[1], 0.0).tolist())
    return _lobes[tail]


#: Fresnel values the default warp's ramps sit at: its Fresnel curve bends only there.
DEFAULT_WARP_ROWS = (0.0, 0.5, 1.0)


def default_warp(ranges, tail, full, bases):
    """The soft-highlight warp of a ``$phongexponent`` 0 material as ramps: ``[(fresnel, positions,
    values)]``, 4 B-spline stops at each of :data:`DEFAULT_WARP_ROWS` (values above 1 kept: the
    rows blend exactly, the export clips). :data:`REFERENCE_STOPS` on full metal (``full``),
    else :func:`_fit_lobe` of ``tail`` over ``bases``; times the Fresnel curve ``ranges`` at the row."""
    positions, lobe = REFERENCE_STOPS if full else _fit_lobe(round(float(tail), 4), bases)
    return [(fresnel, positions, tuple(float(fresnel_at(ranges, fresnel)) * value for value in lobe))
            for fresnel in DEFAULT_WARP_ROWS]


def _same(a, b):
    """``a`` and ``b`` hold the same value (arrays compared element by element)."""
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return a is not None and b is not None and np.array_equal(a, b)
    return a == b


@dataclass(frozen=True, eq=False)
class Inputs:
    """What the derived values of a material row come from, read on the main thread: plain
    values and numpy arrays. Equal when every field is (arrays element by element)."""
    #: ``VERTEXLIT`` with phong: the VMT values follow the metal.
    phong: bool
    phong_exponent: float
    phong_tint: tuple
    #: The metalness comes from an image (any metalness then counts as metal).
    metal_textured: bool
    #: The metalness samples, offset applied (``build._samples``); ``None`` for an image above
    #: ``$phongexponent`` 0, where only that it is an image counts.
    metalness: np.ndarray
    #: The material's non-metal F0 (``scan.trace_specular``).
    dielectric: float
    # Only with ``$phongexponent`` 0 short of full metal (else ``None``): the roughness samples
    # as PBR to Phong's exponents (SourceIO's function, on the main thread), the base color's RGB
    # samples (or the color Blender renders), sRGB or not, and ``build.fit_bases()``.
    exponents: np.ndarray = None
    base: np.ndarray = None
    base_srgb: bool = False
    bases: np.ndarray = None

    def __eq__(self, other):
        if not isinstance(other, Inputs):
            return NotImplemented
        return all(_same(getattr(self, f.name), getattr(other, f.name)) for f in fields(self))


@dataclass(frozen=True)
class Values:
    """A material row's derived node values (:func:`compute`); each case's values in every
    case, so applying them leaves nothing of another case."""
    #: PBR to Phong's non-metal mask and exponent scale.
    dielectric_mask: float
    exponent_scale: float
    #: PBR to Phong's ``mask_gloss_power``, ``mask_gloss_reference`` and ``energy_peak``.
    mask_settings: dict
    #: Any metalness (an image, or a value above 0).
    is_metal: bool
    #: The VMT's ``color`` ($color2): :data:`METAL_DIFFUSE` on phong metal, else :data:`NO_COLOR2`.
    metal_color2: tuple
    blend_tint_by_base_alpha: bool
    phong_albedo_tint: bool
    #: :func:`default_warp` at ``$phongexponent`` 0 (the ramps Build writes with Phong Warp
    #: unticked, and the rows ticking starts from), else ``None``.
    default_warp_rows: list = None


#: The row fields :func:`gather` reads (``mat``: its material's base color, specular, roughness
#: and metalness) and :func:`apply` goes by.
ROW_FIELDS = frozenset({'mat', 'shader', 'phong', 'phong_exponent', 'phong_tint', 'base_image', 'roughness_image',
                        'metallic_image', 'roughness_offset', 'metallic_offset', 'use_phong_warp'})


def gather(row) -> Inputs:
    """The :class:`Inputs` of material row ``row`` (main thread: reads Blender data). Reads
    every image it needs again, so an edit to its pixels shows."""
    from . import build  # build imports this module
    from .scan import phong_sources, trace_base, trace_specular
    sources = phong_sources(row)
    metal = sources['Metalness']
    metalness = build._samples(metal) if metal.image is None or row.phong_exponent <= 0.0 else None
    exponents = base = bases = None
    base_srgb = False
    if row.phong_exponent <= 0.0 and not full_metal(metalness):
        exponents = build.roughness_exponents(build._samples(sources['Roughness']))
        if row.base_image is None:  # the color Blender renders, not the row's Solid color
            base = np.array(trace_base(row.mat)[1][:3], np.float32)
        else:
            pixels, is_float = build._thumbnail(row.base_image)
            base, base_srgb = pixels[..., :3], not is_float
        bases = build.fit_bases()
    return Inputs(phong=row.shader == 'VERTEXLIT' and row.phong, phong_exponent=float(row.phong_exponent),
                  phong_tint=tuple(row.phong_tint), metal_textured=metal.image is not None,
                  metalness=metalness, dielectric=trace_specular(row.mat)[0], exponents=exponents,
                  base=base, base_srgb=base_srgb, bases=bases)


def compute(inputs: Inputs) -> Values:
    """The derived values of ``inputs``, with numpy alone. ``$phongexponent`` above 0 is
    written as is and the mask follows the roughness (:func:`roughness_mask`, as PBR to Phong
    computes it). At 0 the exponent comes from the roughness through the exponent texture,
    lowered for a SPREAD-times wider lobe (:func:`soft_tail`), the non-metal mask is its F0 over
    SPREAD² (the same light spreads over SPREAD² the area; metal keeps 1), the mask is
    energy-scaled against the reference gold, white ``$phongtint`` means ``$phongalbedotint`` on
    metal, and the default warp shapes the lobe back with the material's Schlick Fresnel curve
    (full metal: the reference gold's). Phong metal goes into the base alpha with
    ``$blendtintbybasealpha`` and ``$color2`` :data:`METAL_DIFFUSE`, so only its diffuse darkens."""
    textured = inputs.phong_exponent <= 0.0
    is_metal = inputs.metal_textured or float(np.max(inputs.metalness)) > 0.0
    phong_metal = inputs.phong and is_metal
    if textured:
        full = full_metal(inputs.metalness)
        tail = soft_tail(full, inputs.exponents)
        ranges = (REFERENCE_RANGES if full else
                  fresnel_ranges(mean_f0(inputs.base, inputs.base_srgb, inputs.metalness, inputs.dielectric)))
        dielectric_mask, exponent_scale = inputs.dielectric / SPREAD ** 2, 1.0 / (tail * SPREAD ** 2)
        mask = {'mask_gloss_power': 0.0, 'mask_gloss_reference': 1.0, 'energy_peak': REFERENCE_PEAK}
        rows = default_warp(ranges, tail, full, inputs.bases)
    else:  # energy_peak 0 is off, exponent_scale 1 writes the exponent as is
        dielectric_mask, exponent_scale = 1.0, 1.0
        mask = {'mask_gloss_power': MASK_POWER, 'mask_gloss_reference': 1.0 - MASK_FULL_ROUGHNESS,
                'energy_peak': 0.0}
        rows = None
    return Values(dielectric_mask=dielectric_mask, exponent_scale=exponent_scale, mask_settings=mask,
                  is_metal=is_metal, metal_color2=(METAL_DIFFUSE,) * 3 if phong_metal else NO_COLOR2,
                  blend_tint_by_base_alpha=phong_metal,
                  phong_albedo_tint=phong_metal and textured and inputs.phong_tint == (1.0, 1.0, 1.0),
                  default_warp_rows=rows)


def node_values(values) -> dict:
    """``{(role, property): value}`` of ``values`` (:class:`Values`, or ``None`` without phong:
    :data:`PLAIN`) but the default warp's ramp stops."""
    if values is None:
        return dict(PLAIN)
    return {('vmt', 'color'): values.metal_color2,
            ('vmt', 'blend_tint_by_base_alpha'): values.blend_tint_by_base_alpha,
            ('vmt', 'phong_albedo_tint'): values.phong_albedo_tint,
            ('pbr_to_phong', 'dielectric_mask'): values.dielectric_mask,
            ('pbr_to_phong', 'exponent_scale'): values.exponent_scale,
            **{('pbr_to_phong', prop): value for prop, value in values.mask_settings.items()}}


def apply(row, nodes, values, respect_overrides=True) -> None:
    """Write ``values`` (:class:`Values`, or ``None`` without phong) into ``nodes`` (``{role:
    [node]}``: ``chains.material_nodes`` of ``row``'s material, or a chain's own): each of
    :func:`node_values` into the nodes of its role, and with Phong Warp unticked the default
    warp's stops into the ``phongwarp_ramp`` nodes, when there is one for each row (main thread).
    Values set in the nodes (``links.is_overridden``) stay, unless ``respect_overrides`` is off:
    new nodes (Build) hold no edit, so they get the derived values whatever the overrides."""
    from .build import _fill_ramp  # build imports this module
    from .links import is_overridden  # links imports build
    for (role, prop), value in node_values(values).items():
        if respect_overrides and is_overridden(row, role, prop):
            continue
        for node in nodes.get(role, ()):
            setattr(node, prop, value)
    ramps, rows = nodes.get('phongwarp_ramp', ()), None if values is None else values.default_warp_rows
    if rows is not None and not row.use_phong_warp and len(ramps) == len(rows):
        for node, (_, positions, stops) in zip(ramps, rows):
            _fill_ramp(node.ramp.color_ramp, positions, stops, 'B_SPLINE')


_pool = None
#: Material name → the generation :func:`submit` gave its latest inputs.
_generations = {}
#: ``(material name, generation, future)`` of the computes not yet collected by :func:`ready`.
_jobs = []


def submit(material_name: str, inputs: Inputs) -> None:
    """Compute ``inputs`` on the worker as the material's next generation; a pending compute
    of an older one is cancelled (its result would be dropped anyway)."""
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sio_sync')
    for name, _, future in _jobs:
        if name == material_name:
            future.cancel()
    generation = _generations.get(material_name, 0) + 1
    _generations[material_name] = generation
    _jobs.append((material_name, generation, _pool.submit(compute, inputs)))


def ready() -> list:
    """``[(material name, generation, Values)]`` of the computes finished since the last call,
    each material's latest generation only: older ones are dropped. A failed compute is
    reported and dropped."""
    finished = [job for job in _jobs if job[2].done()]
    results = []
    for job in finished:
        _jobs.remove(job)
        name, generation, future = job
        if generation != _generations.get(name) or future.cancelled():
            continue
        try:
            results.append((name, generation, future.result()))
        except Exception as exc:  # one material's bad value must not stop the others
            print(f'SourceIO UI: derived values of {name}: {exc}')
    return results


def pending(material_name: str | None = None) -> bool:
    """Whether a compute of material ``material_name`` (any material when ``None``) is waiting
    to be collected by :func:`ready`."""
    return any(material_name is None or name == material_name for name, _, _ in _jobs)


def cancel(material_name: str | None = None) -> None:
    """Drop the computes of material ``material_name`` (every material when ``None``) not yet
    collected: their results won't come (undo, a load or a Build made the nodes again).
    Generations keep counting."""
    for job in [job for job in _jobs if material_name is None or job[0] == material_name]:
        job[2].cancel()
        _jobs.remove(job)


def unregister():
    """Stop the worker and forget its jobs: a running compute isn't waited for (its result would
    be dropped)."""
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
    _jobs.clear()
    _generations.clear()
