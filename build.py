"""Scan rows → a complete SourceIO "model definition" node tree.

The generated tree belongs to the add-on: every Build replaces it, so the
panel, not the nodes, is where the user edits the setup.
"""

import functools
import itertools
import re
from contextlib import contextmanager, nullcontext
from pathlib import PurePosixPath

import bpy
import numpy as np
from mathutils import Vector

from . import chains
from .eyes import (eye_centre, eye_side, eyes_centred_pupil_angle, holds_both_eyes, pupil_pivot,
                   temporal_axis)
from .flex_plan import (CorrectiveRule, PlanError, ShapeRule, SidedRule,
                        StereoRule, plan_flex)
from .model_plan import MeshRow, material_file_name, resolve_parts, vmt_path, vtf_path
from .procedural import bone_names, helper_recipe, rest_bones
from .properties import SHADER_NODE
from .scan import (drop_warp_rows, init_phong, mesh_shapes, phong_sources, shifted, trace_base,
                   trace_specular)
from .sourceio_api import sourceio_module

TREE_TYPE = 'sourceio.model_definition'
TREE_PREFIX = 'SFM character - '
OUTPUT_NODE_NAME = 'SFM character output'
#: Custom property marking images this add-on generated (safe to delete).
IMAGE_TAG = 'sio_character'


def sourceio_available() -> bool:
    """SourceIO's export nodes are registered."""
    return bpy.types.Node.bl_rna_get_subclass_py('SourceIOPropModelNode') is not None


def sourceio_current() -> bool:
    """The installed SourceIO has what Build relies on: the eye position patch (86b0440,
    ``ModelRecipe.eye_range``, with 9b9a0ac's eyeballs and eye controllers and 44e2cf0's muted
    shape keys) and the generated-texture nodes (87bdbc42: Solid Color, Color Ramp, Phong Warp)."""
    module = sourceio_module('source1.model_export.prop_qc')
    recipe = getattr(module, 'ModelRecipe', None)
    return ('eye_range' in getattr(recipe, '__dataclass_fields__', {})
            and bpy.types.Node.bl_rna_get_subclass_py('SourceIOPhongWarpNode') is not None)


def flex_controller_count(settings, plan) -> int:
    """Flex controllers the compiled model gets: the planned shape-key ones plus
    the eye controllers SourceIO declares when an Eye mesh is exported (they
    count toward the same 128 limit; an older SourceIO declares none)."""
    has_eyes = any(row.obj is not None and row.role == 'EYE' for row in settings.meshes)
    prop_qc = sourceio_module('source1.model_export.prop_qc')
    eye_controllers = getattr(prop_qc, 'EYE_FLEX_CONTROLLERS', ()) if has_eyes else ()
    return plan.mdl_count + len(eye_controllers)


@contextmanager
def _flex_sync_paused(tree):
    """Pause SourceIO's flex re-sync of ``tree`` while nodes are created.

    SourceIO re-syncs a flex graph against every mesh on each new node and
    link, which makes large graphs quadratic. Its own *Generate flex rule
    graph* operator pauses it the same way, through ``flex_sync.sync_paused``.
    A SourceIO without it only builds slower.
    """
    paused = getattr(sourceio_module('source1.export_graph.flex_sync'), 'sync_paused', None)
    if paused is None:
        yield
        return
    with paused(tree):
        yield


def _updates_paused(tree):
    """SourceIO's ``paused_updates(tree)``: its tree update (which checks the whole tree) runs
    once when the block ends instead of after every node, link and property. A SourceIO without
    it updates as before, only slower."""
    module = sourceio_module('ui.export_nodes.model_tree_nodes')
    return getattr(module, 'paused_updates', lambda _tree: nullcontext())(tree)


def linear_to_srgb(value: float) -> float:
    """Scene-linear color channel → sRGB-encoded, as 8-bit textures store it."""
    if value <= 0.0031308:
        return max(value, 0.0) * 12.92
    return min(1.055 * value ** (1 / 2.4) - 0.055, 1.0)


def srgb_to_linear(value: float) -> float:
    """sRGB-encoded channel → scene-linear: the inverse of :func:`linear_to_srgb`."""
    if value <= 0.0031308 * 12.92:
        return max(value, 0.0) / 12.92
    return min(((value + 0.055) / 1.055) ** 2.4, 1.0)


def _link_in_order(tree, sources, target):
    """Link ``sources`` to multi-input ``target`` so they read top to bottom.

    SourceIO reads multi-inputs newest link first, so link in reverse.
    """
    for socket in reversed(sources):
        tree.links.new(socket, target)


def _node(tree, bl_idname, location, **props):
    node = tree.nodes.new(bl_idname)
    node.location = location
    for name, value in props.items():
        setattr(node, name, value)
    return node


def _untagged(node, _role):
    """The ``tag`` of nodes made outside Build (the material editor's)."""
    return node


def _tagger(row):
    """``tag(node, role)`` marking ``row``'s material's nodes (:func:`chains.tag`)."""
    material_name = row.mat.name
    return lambda node, role: chains.tag(node, material_name, role)


def _solid(tree, rgba, location, tag, role):
    """SourceIO Solid Color texture of ``rgba`` (stored as given); it takes the size of the
    textures it meets, or 8×8 straight into a VTF Output."""
    return tag(_node(tree, 'SourceIOSolidColorNode', location, color=tuple(rgba)), role).outputs['texture']


def _base_texture(tree, row, location, tag, size=None):
    """The row's base image, or a Solid Color of its base color (sRGB, as an 8-bit image holds
    it) at ``size`` when given."""
    if row.base_image is not None:
        return _image_texture(tree, row.base_image, location, tag, 'base_image')
    r, g, b, a = row.base_color
    texture = _solid(tree, (linear_to_srgb(r), linear_to_srgb(g), linear_to_srgb(b), a), location, tag,
                     'base_solid')
    return _resized(tree, texture, size, (location[0] + 300, location[1]), tag, 'base_resize') if size else texture


def _color_ramp(tree, ramp, size, location, scale=1.0):
    """SourceIO Color Ramp node, ``size`` (width, height), linear values times ``scale``, on the
    Blend texture ``ramp`` itself (edits to it show in the tree without a rebuild), or on its
    own ramp when ``ramp`` is ``None``."""
    node = _node(tree, 'SourceIOColorRampNode', location, texture_width=size[0], texture_height=size[1],
                 color_space='LINEAR', scale=scale)
    if ramp is not None:
        own = node.ramp
        node.ramp = ramp
        if own is not None and own.users == 0:  # the hidden ramp the node made for itself
            bpy.data.textures.remove(own)
    return node


def _remove_previous(settings):
    tree = settings.tree
    if tree is not None:
        inner = [node.node_tree for node in tree.nodes
                 if node.bl_idname == 'SourceIOFlexGroupNode' and node.node_tree]
        # Outer first: SourceIO re-creates a group's inner tree if it vanishes.
        bpy.data.node_groups.remove(tree)
        for group_tree in inner:
            bpy.data.node_groups.remove(group_tree)
        settings.tree = None
    for image in [i for i in bpy.data.images if i.get(IMAGE_TAG) and i.users == 0]:
        bpy.data.images.remove(image)  # left by earlier versions, which generated images
    _drop_unused_ramps()


def _drop_unused_ramps():
    """Delete the own ramps of removed SourceIO Color Ramp nodes."""
    for texture in [t for t in bpy.data.textures if t.name.startswith('.SourceIO color ramp') and t.users == 0]:
        bpy.data.textures.remove(texture)


def _image_texture(tree, image, location, tag, role, flip_green=False):
    """Image Source (→ flip green) for ``image``; returns the texture output."""
    x, y = location
    texture = tag(_node(tree, 'SourceIOImageSourceNode', (x, y), image=image), role).outputs['Texture']
    if flip_green:
        ops = tag(_node(tree, 'SourceIONormalOpsNode', (x + 300, y), flip_green=True), 'flip_green')
        tree.links.new(texture, ops.inputs['texture'])
        texture = ops.outputs['texture']
    return texture


def _vtf_output(tree, texture, vtf_name, target, y, tag, role, is_normal=False, **settings):
    """VTF output for ``texture`` linked to the ``target`` VMT input; ``settings`` are extra VTF
    Output properties (format, mipmaps)."""
    vtf = tag(_node(tree, 'SourceIOVTFOutputNode', (600, y), vtf_name=vtf_name, is_normal=is_normal,
                    **settings), role)
    tree.links.new(texture, vtf.inputs['Texture'])
    tree.links.new(vtf.outputs['VTF'], target)


def _texture_chain(tree, image, vtf_name, target, y, tag, prefix, flip_green=False, is_normal=False):
    """Image → (flip green) → VTF output → the ``target`` VMT input, as roles ``<prefix>_image``
    and ``<prefix>_vtf``."""
    _vtf_output(tree, _image_texture(tree, image, (0, y), tag, f'{prefix}_image', flip_green), vtf_name,
                target, y, tag, f'{prefix}_vtf', is_normal)


def _resized(tree, socket, size, location, tag, role):
    """``socket`` (a texture or channel output) resampled to ``size`` (width, height)."""
    resize = tag(_node(tree, 'SourceIOTextureResizeNode', location), role)
    tree.links.new(socket, resize.inputs['Input'])
    resize.inputs['Width'].default_value, resize.inputs['Height'].default_value = size
    return resize.outputs['Result']


#: Pixels per side :func:`mean_f0` samples.
F0_SAMPLES = 64


def _thumbnail(image):
    """``image``'s pixels as an (F0_SAMPLES, F0_SAMPLES, 4) float array, nearest-sampled at
    evenly spaced points (so every pixel of a small image weighs the same in a mean).
    Reads the pixels themselves: a copy of a generated or unsaved image loses its edits."""
    width, height = image.size
    pixels = np.empty(width * height * 4, np.float32)
    image.pixels.foreach_get(pixels)
    rows = ((np.arange(F0_SAMPLES) + 0.5) * height / F0_SAMPLES).astype(int)
    columns = ((np.arange(F0_SAMPLES) + 0.5) * width / F0_SAMPLES).astype(int)
    return pixels.reshape(height, width, 4)[np.ix_(rows, columns)], image.is_float


def mean_f0(row, base, metal):
    """Average reflectance of the material facing the camera: Schlick F0 per pixel, the
    material's non-metal F0 (:func:`scan.trace_specular`) and the base color's linear
    luminance for metal, mixed by the metalness. ``base`` is the exported base image; ``None``
    uses the color Blender renders (the Principled Base Color), not the row's Solid color,
    which only overrides the export. ``metal`` is the metalness :class:`scan.Source` (its
    offset applied)."""
    if base is None:
        rgb = np.array(trace_base(row.mat)[1][:3], np.float32)
    else:
        pixels, is_float = _thumbnail(base)
        rgb = pixels[..., :3]
        if not is_float:  # 8-bit color images hold sRGB values
            rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    albedo = rgb @ np.array((0.2126, 0.7152, 0.0722), np.float32)
    metalness = _samples(metal)
    dielectric = trace_specular(row.mat)[0]
    return float(np.mean(dielectric + (albedo - dielectric) * np.clip(metalness, 0.0, 1.0)))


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


def _samples(source):
    """A :class:`scan.Source` as a sample array (an image's channel, nearest sampled to
    F0_SAMPLES², with the row's offset), or its value."""
    image, channel, value, offset = source
    if image is None:
        return shifted(value, offset)
    return shifted(_thumbnail(image)[0][..., 'RGBA'.index(channel)], offset)


#: How many times wider than the roughness alone the soft (exponent texture) highlight is: it
#: stands in for the large lights and environment metal reflects in Blender. Calibrated with
#: the owner's gold in SFM.
SPREAD = 3.0
#: Energy of the owner's reference gold (roughness 0.25: exponent 127.5, mask 1): the mask is
#: mask × (n + 2) / this, so $phongboost 40 means that gold at any roughness or metalness.
REFERENCE_PEAK = 129.5


def dielectric_mask(row):
    """Phong mask of non-metal texels on the exponent texture path: its F0
    (:func:`scan.trace_specular`) over SPREAD², because there the same light spreads over
    SPREAD² the area. Metal keeps mask 1."""
    return trace_specular(row.mat)[0] / SPREAD ** 2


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


#: Light warp texture size; TF2's are 256 wide, a few rows tall.
LIGHTWARP_SIZE = (256, 16)


def new_lightwarp(name):
    """A Blend texture whose color ramp starts as Source's own falloff (no visible change)."""
    texture = bpy.data.textures.new(name, 'BLEND')
    texture.use_color_ramp = True
    elements = texture.color_ramp.elements
    # Without a warp Source shades with half-Lambert squared: ((N·L + 1) / 2)².
    elements[0].color, elements[1].color = (0.0, 0.0, 0.0, 1.0), (1.0, 1.0, 1.0, 1.0)
    elements.new(0.5).color = (0.25, 0.25, 0.25, 1.0)
    return texture


def lightwarp_ramp(row, width):
    """The row's light warp ramp sampled at ``width`` points across (N·L + 1) / 2, as the linear
    RGB light it gives (white = full light)."""
    ramp = row.lightwarp.color_ramp
    return np.array([ramp.evaluate((i + 0.5) / width)[:3] for i in range(width)], np.float32)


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


def full_metal(sources):
    """The material is metal throughout: its Metalness (value or image channel) averages 1."""
    return float(np.mean(_samples(sources['Metalness']))) >= FULL_METAL


def soft_tail(sources):
    """K for this material: :data:`SOFT_TAIL`, or less when its roughest texel's n / SPREAD²
    is below it, so that texel still gets exponent n' = 1 instead of clamping to 1 with a lobe
    narrower than SPREAD asks (the lobe 1 / (1 - (n / SPREAD²) ln R·L)² is the same either way).
    Full metal keeps SOFT_TAIL, to match the reference gold's warp it gets."""
    if full_metal(sources):
        return SOFT_TAIL
    texture_ops = sourceio_module('ui.export_nodes.nodes.textures.texture_ops')
    roughness = np.clip(_samples(sources['Roughness']), 0.0, 1.0)
    lowest = float(np.min(texture_ops.phong_exponent(roughness)))
    return min(SOFT_TAIL, lowest / SPREAD ** 2)


def warp_ranges(row, base, sources):
    """The Fresnel curve in the warp's rows: :data:`REFERENCE_RANGES` on full metal, else the
    material's own Schlick curve (:func:`fresnel_ranges` of :func:`mean_f0`)."""
    if full_metal(sources):
        return REFERENCE_RANGES
    return fresnel_ranges(mean_f0(row, base, sources['Metalness']))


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


def new_warp_ramp(name):
    """A Blend texture whose color ramp is white end to end."""
    texture = bpy.data.textures.new(name, 'BLEND')
    texture.use_color_ramp = True
    for element in texture.color_ramp.elements:
        element.color = (1.0, 1.0, 1.0, 1.0)
    return texture


#: The full-metal default ramp: 4 B-spline stops ``(positions, values)`` for the reference
#: gold's soft highlight (values per unit Fresnel, × the row's), found by searching stop
#: positions and values against the preview sphere of the exact warp: within 13 of 255 there
#: (1 on average). Linear or ease interpolation with 4 stops reached 31 at best.
REFERENCE_STOPS = ((0.0, 0.0163, 0.699, 1.0), (0.3093, 0.0001, 0.06, 0.3255))
#: Candidate positions of the two inner stops in :func:`_fit_lobe`: denser near the edge,
#: where the soft highlight's curve turns sharply.
_INNER_STOPS = np.geomspace(0.002, 0.99, 22)


@functools.cache
def _bspline_basis(positions):
    """Blender's B-spline color ramp through ``positions`` with each stop 1 in turn, sampled at
    the warp's texel centres: the ramp is linear in its stop values, so any ramp is
    ``basis @ values``. Cached: it only depends on the positions, and evaluating is the slow part."""
    width = PHONG_WARP_SIZE[0]
    texture = bpy.data.textures.new('_sio_ramp_fit', 'BLEND')
    try:
        texture.use_color_ramp = True
        ramp = texture.color_ramp
        ramp.interpolation = 'B_SPLINE'
        while len(ramp.elements) < len(positions):
            ramp.elements.new(0.5)
        for element, position in zip(ramp.elements, positions):
            element.position = position
        for element, position in zip(ramp.elements, positions):  # positions re-sort as set
            element.position = position
        columns = []
        for stop in range(len(positions)):
            for index, element in enumerate(ramp.elements):
                element.color = (1.0,) * 3 + (1.0,) if index == stop else (0.0, 0.0, 0.0, 1.0)
            columns.append([ramp.evaluate((i + 0.5) / width)[0] for i in range(width)])
        return np.array(columns).T
    finally:
        bpy.data.textures.remove(texture)


@functools.cache
def _fit_lobe(tail):
    """4 B-spline stops ``(positions, values)`` for :func:`_lobe` / WARP_SCALE with ``tail``:
    ends at 0 and 1, the inner two the pair of :data:`_INNER_STOPS` whose values, fitted
    minimax relative to the curve (Lawson's reweighted least squares, so the faint wide tail
    counts as much as the core), miss it least. Used where :data:`REFERENCE_STOPS` don't apply.
    Cached per tail: the previews ask on every redraw."""
    width = PHONG_WARP_SIZE[0]
    centres = (np.arange(width) + 0.5) / width
    target = _lobe(centres, tail) / WARP_SCALE
    best = (None, None, np.inf)
    for first, second in itertools.combinations(_INNER_STOPS, 2):
        positions = (0.0, float(first), float(second), 1.0)
        relative = _bspline_basis(positions) / target[:, None]
        weights = np.full(width, 1.0 / width)
        for _ in range(30):
            root = np.sqrt(weights)
            values = np.linalg.lstsq(relative * root[:, None], root, rcond=None)[0]
            error = np.abs(relative @ values - 1.0)
            if error.max() < best[2]:
                best = (positions, values, error.max())
            weights = weights * error + 1e-12
            weights /= weights.sum()
    return best[0], tuple(np.maximum(best[1], 0.0).tolist())


#: Fresnel values the default warp's ramps sit at: its Fresnel curve bends only there.
DEFAULT_WARP_ROWS = (0.0, 0.5, 1.0)


def default_warp(ranges, tail, full):
    """The soft-highlight warp of a ``$phongexponent`` 0 material as ramps: ``[(fresnel, positions,
    values)]``, 4 B-spline stops at each of :data:`DEFAULT_WARP_ROWS` (values above 1 kept: the
    rows blend exactly, the export clips). :data:`REFERENCE_STOPS` on full metal (``full``),
    else :func:`_fit_lobe` of ``tail``; times the Fresnel curve ``ranges`` at the row."""
    positions, lobe = REFERENCE_STOPS if full else _fit_lobe(round(float(tail), 4))
    return [(fresnel, positions, tuple(float(fresnel_at(ranges, fresnel)) * value for value in lobe))
            for fresnel in DEFAULT_WARP_ROWS]


def _fill_ramp(ramp, positions, values, interpolation):
    """Make color ramp ``ramp`` grey ``values`` at ``positions`` with ``interpolation``."""
    ramp.interpolation = interpolation
    elements = ramp.elements
    while len(elements) > 2:
        elements.remove(elements[-1])
    grey = [(value, value, value, 1.0) for value in values]
    elements[0].position, elements[0].color = positions[0], grey[0]
    elements[1].position, elements[1].color = positions[-1], grey[-1]
    for position, color in zip(positions[1:-1], grey[1:-1]):
        elements.new(position).color = color


def set_default_warp(row):
    """Replace the row's phong warp ramps with the warp its values call for: ``$phongexponent``
    0, the soft highlight Build writes unticked (:func:`default_warp`); above 0, Source's own
    Fresnel multiply, which a warp replaces: black at 0, white at 1, linear."""
    drop_warp_rows(row)
    if row.phong_exponent <= 0.0:
        sources = phong_sources(row)
        rows = default_warp(warp_ranges(row, row.base_image, sources), soft_tail(sources), full_metal(sources))
        interpolation = 'B_SPLINE'
    else:
        rows, interpolation = [(0.0, (0.0, 1.0), (0.0, 0.0)), (1.0, (0.0, 1.0), (1.0, 1.0))], 'LINEAR'
    for fresnel, positions, values in rows:
        warp_row = row.phong_warp_rows.add()
        warp_row.fresnel, warp_row.ramp = fresnel, new_warp_ramp(f'{row.mat.name}_phongwarp')
        _fill_ramp(warp_row.ramp.color_ramp, positions, values, interpolation)


def warp_rows(row, width):
    """The row's phong warp ramps as ``(positions, ramps)``: Fresnel values ``(k,)`` ascending,
    and each ramp sampled at ``width`` points across the highlight, ``(k, width, 3)``."""
    rows = sorted((r for r in row.phong_warp_rows if r.ramp is not None), key=lambda r: r.fresnel)
    ramps = np.array([[r.ramp.color_ramp.evaluate((i + 0.5) / width)[:3] for i in range(width)]
                      for r in rows], np.float32).reshape(len(rows), width, 3)
    return np.array([r.fresnel for r in rows], np.float32), ramps


def warp_at(positions, ramps, u, v):
    """The ramps at highlight strength ``u`` (0 the faint edge, 1 the centre) and Fresnel ``v``:
    linear between the ramps' samples (texel centres, as Source filters the texture; exact at
    the centres) and between the rows around ``v``, clamped past the ends; white without rows.
    ``u`` and ``v`` are same-shape arrays; returns ``(*shape, 3)``."""
    u, v = np.asarray(u), np.asarray(v)
    count, width = ramps.shape[:2]
    if count == 0:
        return np.ones(u.shape + (3,), np.float32)
    x = np.clip(u * width - 0.5, 0.0, width - 1)
    left = np.minimum(x.astype(int), max(width - 2, 0))
    right = np.minimum(left + 1, width - 1)
    across = (x - left)[..., None]

    def sample(index):
        return ramps[index, left] + (ramps[index, right] - ramps[index, left]) * across

    if count == 1:
        return sample(np.zeros(u.shape, int))
    # The row past v: with equal positions searchsorted's 'right' takes the later one.
    after = np.clip(np.searchsorted(positions, v, side='right'), 1, count - 1)
    before = after - 1
    span = positions[after] - positions[before]
    t = np.clip(np.where(span > 0.0, (v - positions[before]) / np.where(span > 0.0, span, 1.0),
                         (v >= positions[after]).astype(np.float32)), 0.0, 1.0)
    return sample(before) + (sample(after) - sample(before)) * t[..., None]


def warp_layers(row, ranges, tail, full, width):
    """``(positions, ramps (k, width, 3))`` of the ``$phongwarptexture`` Build writes: the row's
    ramps when Phong warp is ticked (:func:`warp_rows`), else at ``$phongexponent`` 0 the default
    ones (:func:`default_warp` of ``ranges``, ``tail``, ``full``); ``None`` without a warp."""
    if row.use_phong_warp:
        return warp_rows(row, width)
    if row.phong_exponent > 0.0:
        return None
    if width != PHONG_WARP_SIZE[0]:
        raise ValueError(f'default warp ramps are sampled at {PHONG_WARP_SIZE[0]} columns')
    rows = default_warp(ranges, tail, full)
    ramps = np.stack([_bspline_basis(positions) @ np.array(values) for _, positions, values in rows])
    return (np.array([fresnel for fresnel, _, _ in rows], np.float32),
            np.repeat(ramps[..., None], 3, axis=2).astype(np.float32))


def phong_warp_texels(row, ranges, tail, full):
    """The ``$phongwarptexture`` Build writes (:func:`warp_layers`) as ``(height, width, 3)``, top
    row Fresnel 0, clipped to 0..1 as the VTF holds it; ``None`` without a warp."""
    width, height = PHONG_WARP_SIZE
    layers = warp_layers(row, ranges, tail, full, width)
    if layers is None:
        return None
    u, v = np.meshgrid((np.arange(width) + 0.5) / width, (np.arange(height) + 0.5) / height)
    return np.clip(warp_at(*layers, u, v), 0.0, 1.0)


def _channel(tree, image, channel, size, location, tag, roles, offset=0.0):
    """``channel`` of ``image`` through Split Channels, plus the row's ``offset`` (clamped to
    0..1, through a Math node) when it has one, resized to ``size`` when it differs. ``roles``
    are those of its (image, split, offset, resize) nodes."""
    image_role, split_role, offset_role, resize_role = roles
    x, y = location
    split = tag(_node(tree, 'SourceIOTextureSplitChannelsNode', (x, y)), split_role)
    tree.links.new(_image_texture(tree, image, (x - 300, y), tag, image_role), split.inputs['texture'])
    output = split.outputs[channel]
    if offset:
        add = tag(_node(tree, 'SourceIOTextureMathNode', (x + 150, y), operation='ADD', clamp_result=True),
                  offset_role)
        tree.links.new(output, add.inputs['A'])
        add.inputs['B'].default_value = offset
        output = add.outputs['Result']
    if tuple(image.size) != size:
        output = _resized(tree, output, size, (x + 300, y), tag, resize_role)
    return output


def _metal_base(tree, row, metal, vtf_name, target, y, tag):
    """The base texture with the metalness in its alpha (for ``$blendtintbybasealpha``). A solid
    base color renders at the metalness image's size."""
    image, channel, value, offset = metal
    base = row.base_image
    size = tuple(base.size) if base is not None else (tuple(image.size) if image is not None else None)
    split = tag(_node(tree, 'SourceIOTextureSplitChannelsNode', (-300, y)), 'base_split')
    tree.links.new(_base_texture(tree, row, (-900, y), tag, size), split.inputs['texture'])
    combine = tag(_node(tree, 'SourceIOTextureCombineChannelsNode', (300, y)), 'metal_combine')
    for name in 'RGB':
        tree.links.new(split.outputs[name], combine.inputs[name])
    if image is None:
        combine.inputs['A'].default_value = float(shifted(value, offset))
    else:
        tree.links.new(_channel(tree, image, channel, size, (-300, y + 250), tag,
                                ('metal_image', 'metal_split', 'metal_offset', 'metal_resize'), offset),
                       combine.inputs['A'])
    _vtf_output(tree, combine.outputs['texture'], vtf_name, target, y, tag, 'base_vtf')


def _phong_warp(tree, ramps, location, tag=_untagged):
    """SourceIO Phong Warp of ``ramps``, ``[(fresnel, ramp)]``, through Color Ramp nodes: ``ramp``
    a Blend texture (a row's own) or ``(positions, values)`` grey B-spline stops; white
    without ramps."""
    if not ramps:
        return _solid(tree, (1.0, 1.0, 1.0, 1.0), location, tag, 'phongwarp_solid')
    x, y = location
    warp = tag(_node(tree, 'SourceIOPhongWarpNode', location, ramp_count=len(ramps),
                     texture_width=PHONG_WARP_SIZE[0], texture_height=PHONG_WARP_SIZE[1]), 'phongwarp')
    for index, (fresnel, ramp) in enumerate(ramps, 1):
        texture = ramp if isinstance(ramp, bpy.types.Texture) else None
        node = tag(_color_ramp(tree, texture, (PHONG_WARP_SIZE[0], 1), (x - 300, y - 260 * (index - 1))),
                   'phongwarp_ramp')
        if texture is None:
            _fill_ramp(node.ramp.color_ramp, *ramp, 'B_SPLINE')
        tree.links.new(node.outputs['texture'], warp.inputs[f'Ramp {index}'])
        warp.inputs[f'Fresnel {index}'].default_value = fresnel
    return warp.outputs['texture']


#: ``$color2`` of metal: how much diffuse light it keeps, through the metalness in the base
#: alpha (``$blendtintbybasealpha``). From the owner's gold tuned in SFM.
METAL_DIFFUSE = 0.3


EYE_SHADERS = ('EYES', 'EYEREFRACT')
#: File names of the eye materials, whatever the Blender materials are called: SFM models use these.
EYE_FILE_NAMES = {'lefteye': 'eyeball_l', 'righteye': 'eyeball_r'}


def material_sources(row):
    """What the chain functions take as ``sources``: :func:`scan.phong_sources` of a phong
    material (its phong values set from the material first, if a rescan hasn't), else ``None``."""
    if row.shader != 'VERTEXLIT' or not row.phong:
        return None
    if not row.phong_initialized:  # built before a rescan set its values
        init_phong(row)
    return phong_sources(row)


def _is_metal(sources):
    """Any metalness: an image, or a value above 0."""
    metal = sources['Metalness']
    return metal.image is not None or float(shifted(metal.value, metal.offset)) > 0.0


def _exponent_textured(row):
    """``$phongexponent`` 0: the exponent comes from the roughness, through the exponent texture."""
    return row.phong_exponent <= 0.0


def _channel_size(row, sources):
    """Size PBR to Phong's channels are resized to: the normal map's, or the largest channel
    image's (Metalness too with the exponent texture)."""
    if row.normal_image is not None:
        return tuple(row.normal_image.size)
    linked = ('Roughness', 'Metalness') if _exponent_textured(row) else ('Roughness',)
    images = [sources[label].image for label in linked if sources[label].image is not None]
    return max((tuple(i.size) for i in images), key=lambda s: s[0] * s[1], default=None)


def _phong_input(tree, row, sources, phong, label, index, y, tag, roles):
    """PBR to Phong's ``label`` input: the source's value, or its image channel (``roles``, see
    :func:`_channel`) at row ``index`` below the node."""
    image, channel, value, offset = sources[label]
    phong.inputs[label].default_value = float(shifted(value, offset))
    if image is not None:
        tree.links.new(_channel(tree, image, channel, _channel_size(row, sources),
                                (-300, y - 450 - index * 200), tag, roles, offset), phong.inputs[label])


# The chains of a material (chains.CHAINS): each makes and tags its nodes for the row as it is
# now, linked into ``vmt``, and does nothing when the row has no such chain. ``sources`` is
# material_sources(row). Generated textures are SourceIO nodes: Solid Color for a base without
# an image and the flat normal, Color Ramp for the light warp, Phong Warp over Color Ramps for
# the phong warp.

def _chain_base(tree, row, vmt, name, material_dir, y, sources):
    """``<name>.vtf`` into Base texture: the base image or color. Phong metal (any metalness)
    goes into its alpha with ``$blendtintbybasealpha`` and ``$color2`` :data:`METAL_DIFFUSE`, so
    only its diffuse darkens. EYEREFRACT has no base texture."""
    if row.shader == 'EYEREFRACT':
        return
    tag = _tagger(row)
    target, vtf_name = vmt.inputs['Base texture'], vtf_path(material_dir, name)
    if sources is not None and _is_metal(sources):
        _metal_base(tree, row, sources['Metalness'], vtf_name, target, y, tag)
        vmt.blend_tint_by_base_alpha = True
        vmt.color = (METAL_DIFFUSE,) * 3
    else:
        _vtf_output(tree, _base_texture(tree, row, (0, y), tag), vtf_name, target, y, tag, 'base_vtf')


def _chain_normal(tree, row, vmt, name, material_dir, y, sources):
    """``<name>_n.vtf`` into Normal texture. Phong: SourceIO's PBR to Phong over the normal map
    (without one, a flat Solid Color of the row's normal color) and the roughness; its normal
    output carries the phong mask in alpha. Otherwise the normal map, when the shader takes one."""
    if row.shader == 'EYEREFRACT':
        return
    tag = _tagger(row)
    target, vtf_name = vmt.inputs.get('Normal texture'), vtf_path(material_dir, name, '_n')
    if sources is None:
        if row.normal_image is not None and target is not None:
            _texture_chain(tree, row.normal_image, vtf_name, target, y - 220, tag, 'normal',
                           flip_green=row.flip_green, is_normal=True)
        return
    if row.normal_image is not None:
        normal = _image_texture(tree, row.normal_image, (-600, y - 220), tag, 'normal_image', row.flip_green)
    else:  # PBR to Phong renders it at the channels' size, else 8×8
        normal = _solid(tree, (*row.normal_color, 1.0), (-600, y - 220), tag, 'flat_normal')
    phong = tag(_node(tree, 'SourceIOPBRToPhongNode', (300, y - 330)), 'pbr_to_phong')
    tree.links.new(normal, phong.inputs['Normal'])
    _phong_input(tree, row, sources, phong, 'Roughness', 0, y, tag,
                 ('roughness_image', 'roughness_split', 'roughness_offset', 'roughness_resize'))
    _vtf_output(tree, phong.outputs['Normal'], vtf_name, target, y - 220, tag, 'normal_vtf', is_normal=True)


def _chain_exponent(tree, row, vmt, name, material_dir, y, sources):
    """The phong mask settings on the normal chain's PBR to Phong. ``$phongexponent`` above 0 is
    written as is and the mask follows the roughness (:func:`roughness_mask`). At 0 the exponent
    comes from the roughness: the metalness goes into PBR to Phong too, ``<name>_phong.vtf``
    (Phong exponent texture) holds the exponent lowered for a SPREAD-times wider lobe, the mask
    is energy-scaled against the reference gold, and white ``$phongtint`` means
    ``$phongalbedotint`` on metal."""
    if sources is None:
        return
    tag = _tagger(row)
    phong = chains.material_nodes(tree, row.mat)['pbr_to_phong'][0]
    textured = _exponent_textured(row)
    if textured:
        mask = {'dielectric_mask': dielectric_mask(row), 'mask_gloss_power': 0.0,
                'energy_peak': REFERENCE_PEAK, 'exponent_scale': 1.0 / (soft_tail(sources) * SPREAD ** 2)}
    else:  # roughness_mask, as the node computes it
        mask = {'dielectric_mask': 1.0, 'mask_gloss_power': MASK_POWER,
                'mask_gloss_reference': 1.0 - MASK_FULL_ROUGHNESS}
    for prop, value in mask.items():
        setattr(phong, prop, value)
    if not textured:
        return
    _phong_input(tree, row, sources, phong, 'Metalness', 1, y, tag,
                 ('metal_image_exp', 'metal_split_exp', 'metal_offset_exp', 'metal_resize_exp'))
    _vtf_output(tree, phong.outputs['Phong exponent'], vtf_path(material_dir, name, '_phong'),
                vmt.inputs['Phong exponent texture'], y - 440, tag, 'exponent_vtf',
                # Lowered exponents sit in R 0..6/255 on smooth metal: DXT's 5-bit red rounds them away.
                img_format='RGBA8888')
    # The exponent texture's G is the metalness; $phongtint, when set, overrides it.
    vmt.phong_albedo_tint = _is_metal(sources) and tuple(row.phong_tint) == (1.0, 1.0, 1.0)


def _chain_lightwarp(tree, row, vmt, name, material_dir, y, sources):
    """``<name>_lightwarp.vtf`` into Light warp texture: a Color Ramp on the row's light warp."""
    if sources is None or row.lightwarp is None:
        return
    tag = _tagger(row)
    ramp = tag(_color_ramp(tree, row.lightwarp, LIGHTWARP_SIZE, (0, y - 660), scale=0.5), 'lightwarp_ramp')
    _vtf_output(tree, ramp.outputs['texture'], vtf_path(material_dir, name, '_lightwarp'),
                vmt.inputs['Light warp texture'], y - 660, tag, 'lightwarp_vtf',
                img_format='BGR888', generate_mipmaps=False, clamp_s=True, clamp_t=True)


def _chain_phongwarp(tree, row, vmt, name, material_dir, y, sources):
    """``<name>_phongwarp.vtf`` into Phong warp texture: the ticked rows' ramps, else at
    ``$phongexponent`` 0 the default ones (:func:`default_warp`) the rows would start as, which
    shape the lobe back and carry the material's Schlick Fresnel curve (full metal: the
    reference gold's warp, :func:`warp_ranges`)."""
    if sources is None:
        return
    if row.use_phong_warp:
        ramps = [(r.fresnel, r.ramp) for r in row.phong_warp_rows if r.ramp is not None]
    elif _exponent_textured(row):
        rows = default_warp(warp_ranges(row, row.base_image, sources), soft_tail(sources), full_metal(sources))
        ramps = [(fresnel, (positions, values)) for fresnel, positions, values in rows]
    else:
        return
    tag = _tagger(row)
    _vtf_output(tree, _phong_warp(tree, ramps, (0, y - 880), tag), vtf_path(material_dir, name, '_phongwarp'),
                vmt.inputs['Phong warp texture'], y - 880, tag, 'phongwarp_vtf',
                img_format='BGR888', generate_mipmaps=False, clamp_s=True, clamp_t=True)


def _chain_iris(tree, row, vmt, name, material_dir, y, sources):
    """``<name>_iris.vtf`` into Iris texture, on eye shaders."""
    if row.shader in EYE_SHADERS:
        _texture_chain(tree, row.iris_image, vtf_path(material_dir, name, '_iris'),
                       vmt.inputs['Iris texture'], y - 220, _tagger(row), 'iris')


def write_phong(vmt, row, phong):
    """``vmt``'s phong switch and, when ``phong``, the row's phong and rim values."""
    vmt.phong = vmt.phong_fresnel_enabled = phong
    if phong:
        vmt.phong_boost, vmt.phong_exponent = row.phong_boost, row.phong_exponent
        vmt.phong_fresnel_ranges = row.phong_fresnel_ranges
        vmt.phong_tint = row.phong_tint
        vmt.rimlight, vmt.rimlight_boost = row.rimlight, row.rimlight_boost
        vmt.rimlight_exponent = row.rimlight_exponent


def _build_material(tree, row, name, material_dir, y):
    """The VMT node for ``row`` and its chains, exported as ``<material_dir>/<name>``. Phong
    takes the row's values (set from the material by :func:`scan.init_phong`)."""
    vmt = _tagger(row)(_node(tree, SHADER_NODE[row.shader], (900, y), vmt_path=vmt_path(material_dir, name)),
                       'vmt')
    vmt.mat = row.mat
    if row.shader == 'VERTEXLIT':  # SFM's screen space AO works with or without phong
        if row.use_ambient_occlusion:
            vmt.ambient_occlusion, vmt.ambient_occlusion_tint = row.ambient_occlusion, row.ambient_occlusion_tint
        else:
            vmt.ambient_occlusion = 0.0
    sources = material_sources(row)
    write_phong(vmt, row, sources is not None)
    for chain in (_chain_iris, _chain_base, _chain_normal, _chain_exponent, _chain_phongwarp, _chain_lightwarp):
        chain(tree, row, vmt, name, material_dir, y, sources)
    return vmt


def material_vmt(tree, material):
    """The generated tree's VMT node of Blender material ``material``, or ``None``."""
    return next((node for node in tree.nodes if getattr(node, 'mat', None) == material
                 and node.bl_idname in SHADER_NODE.values()), None)


def _upstream(node):
    """Every node feeding ``node``, directly or not (a material's own: they feed nothing else)."""
    found, stack = [], [node]
    while stack:
        for socket in stack.pop().inputs:
            for link in socket.links:
                if link.from_node not in found:
                    found.append(link.from_node)
                    stack.append(link.from_node)
    return found


def rebuild_material(settings, row):
    """Replace the generated tree's nodes of ``row``'s material with ones made from its values now,
    keeping its file name and place; returns the new VMT node, or ``None`` when the tree doesn't
    have the material, or for eye materials (the model's eye settings also set those nodes)."""
    tree = settings.tree
    output = tree.nodes.get(OUTPUT_NODE_NAME) if tree is not None else None
    if output is None or row.mat is None or row.shader in EYE_SHADERS:
        return None
    vmt = material_vmt(tree, row.mat)
    if vmt is None:
        return None
    name, y = PurePosixPath(vmt.vmt_path).stem, vmt.location.y
    with _updates_paused(tree):
        for node in [vmt, *_upstream(vmt)]:
            tree.nodes.remove(node)
        vmt = _build_material(tree, row, name, settings.material_dir, y)
        tree.links.new(vmt.outputs['Material'], output.inputs['Materials'])
    _drop_unused_ramps()
    return vmt


def _plan_eyes(rows, material_rows, rig):
    """``(row, material, centre, side)`` per Eye row; raises :class:`PlanError`."""
    eyes, sides = [], {}
    for row in rows:
        if row.role != 'EYE':
            continue
        obj = row.obj
        material = next((slot.material for slot in obj.material_slots if slot.material), None)
        if material is None:
            raise PlanError(f'{obj.name}: an eye needs a material')
        material_row = material_rows[material]
        if material_row.shader not in EYE_SHADERS:
            raise PlanError(f'{obj.name}: set material {material.name} to Eyes or EyeRefract')
        if material_row.iris_image is None:
            raise PlanError(f'{obj.name}: no iris texture for {material.name}; pick one or '
                            'press Bake from Material in Materials')
        if rig is None or row.eye_bone not in rig.data.bones:
            raise PlanError(f'{obj.name}: bone {row.eye_bone!r} is not in the rig')
        if row.eye_diameter <= 0 or row.iris_size <= 0:
            raise PlanError(f'{obj.name}: {"Diameter" if row.eye_diameter <= 0 else "Iris Size"} '
                            'must be greater than 0')
        if holds_both_eyes(obj):
            raise PlanError(f'{obj.name} holds both eyes: separate them into one mesh per eye '
                            '(Edit Mode > Separate > By Loose Parts)')
        centre = eye_centre(obj)
        side = eye_side(obj, centre)
        if side in sides:
            raise PlanError(f'{sides[side]} and {obj.name} are both the {side}')
        sides[side] = obj.name
        eyes.append((row, material, centre, side))
    return eyes


def _build_flex(inner, plan, objects):
    collector = next(n for n in inner.nodes if n.bl_idname == 'SourceIOFlexRulesNode')
    collector.location = (1300, 0)
    group_id = collector.group_id
    controllers = {}
    for index, controller in enumerate(plan.controllers):
        node = _node(inner, 'SourceIOFlexControllerNode', (0, -index * 160),
                     control_name=controller.name, stereo=controller.stereo,
                     group_id=group_id)
        inner.links.new(node.outputs['Controller'], collector.inputs['Controllers'])
        controllers[controller.name] = node.outputs['Value']

    for index, rule in enumerate(plan.rules):
        y = -index * 200
        obj = objects[rule.object_name]
        if isinstance(rule, ShapeRule):
            node = _node(inner, 'SourceIOFlexShapeRuleNode', (900, y),
                         obj=obj, shape_name=rule.shape, group_id=group_id)
            inner.links.new(controllers[rule.controller], node.inputs['Value'])
        elif isinstance(rule, StereoRule):
            node = _node(inner, 'SourceIOFlexStereoRuleNode', (900, y), obj=obj,
                         right_shape=rule.right, left_shape=rule.left,
                         group_id=group_id)
            inner.links.new(controllers[rule.controller], node.inputs['Value'])
        elif isinstance(rule, CorrectiveRule):
            node = _node(inner, 'SourceIOFlexCorrectiveRuleNode', (900, y),
                         obj=obj, shape_name=rule.shape, group_id=group_id)
            _link_in_order(inner, [controllers[d] for d in rule.drivers],
                           node.inputs['Drivers'])
        elif isinstance(rule, SidedRule):
            # left_/right_ names exist once SourceIO splits the stereo controllers.
            expression = _node(inner, 'SourceIOFlexRawExpressionNode', (450, y),
                               expression=' * '.join(rule.factors))
            node = _node(inner, 'SourceIOFlexShapeRuleNode', (900, y),
                         obj=obj, shape_name=rule.shape, group_id=group_id)
            inner.links.new(expression.outputs['Value'], node.inputs['Value'])
        inner.links.new(node.outputs['Rule'], collector.inputs['Rules'])


def apply_output_settings(output, settings):
    """Copy paths, scale, compiler and eye settings onto the model output node, and
    the Eyes panel's iris size and the scale-dependent EyeRefract radius onto
    the eye nodes, so edits made after Build reach the export (Run calls this)."""
    output.model_path = settings.model_path
    output.content_root = settings.content_root
    output.game_root = settings.game_root
    output.keep_existing_vmts = settings.keep_vmts
    output.model_scale = settings.model_scale
    output.compiler_backend = settings.compiler
    output.compiler_command = settings.compiler_command
    output.bst_engine_root = settings.bst_engine_root
    # Unplaced: SourceIO puts the eyes attachment between the eyes and warns. The Eyes panel owns
    # the eye position: an empty left by the node's own Place button would override it.
    output.use_eye_position = settings.use_eye_position
    output.eye_position = settings.eye_position
    output.eye_position_empty = None
    output.eye_range = settings.eye_range
    eyes = [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']
    for node in output.id_data.nodes:
        eyeball = node.bl_idname == 'SourceIOEyeballNode'
        if not eyeball and node.bl_idname != 'SourceIOEyeRefractVMTNode':
            continue
        material = node.material if eyeball else node.mat
        row = next((r for r in eyes if material is not None
                    and any(slot.material == material for slot in r.obj.material_slots)), None)
        if row is None:
            continue
        if eyeball:
            if node.diameter > 0:
                node.iris_size = row.iris_size * settings.iris_scale / 100 / node.diameter
        else:
            node.eyeball_radius = row.eye_diameter * settings.model_scale / 2


def _check_bone_table(table):
    """Raise :class:`PlanError` when SourceIO would reject the rename table."""
    prop_qc = sourceio_module('source1.model_export.prop_qc')
    if table is None or prop_qc is None:
        return
    try:
        prop_qc.parse_bone_table(table.as_string())
    except ValueError as exc:
        raise PlanError(f'Bone rename table {table.name}: {exc}') from exc


def _plan_helpers(settings):
    """SourceIO recipes of the helper rows; raises :class:`PlanError` when SourceIO would reject
    them (missing or dotted bone names, no triggers, a control inside its helper)."""
    if not settings.helpers:
        return ()
    if settings.rig is None:
        raise PlanError('Procedural bones need the rig; pick it in Model Setup')
    try:
        recipes = tuple(helper_recipe(row, settings.rig) for row in settings.helpers)
        sourceio_module('source1.model_export.procedural_bones').helper_rows(
            recipes, rest_bones(settings.rig), bone_names(settings), settings.model_scale)
    except ValueError as exc:
        raise PlanError(f'Procedural bones: {exc}') from exc
    return recipes


def _build_helpers(tree, rig, recipes, target):
    """One SourceIO Helper bone node per recipe, linked to ``target`` in order."""
    sockets = []
    for index, recipe in enumerate(recipes):
        node = _node(tree, 'SourceIOHelperBoneNode', (1200, -800 - 300 * index), armature=rig,
                     bone=recipe.bone, control_bone=recipe.control, label=recipe.bone)
        for source in recipe.triggers:
            trigger = node.triggers.add()
            for name in ('tolerance', 'control_rotation', 'helper_rotation', 'helper_location'):
                setattr(trigger, name, getattr(source, name))
        sockets.append(node.outputs['Helper bone'])
    _link_in_order(tree, sockets, target)


def sfm_rig_name(model_path):
    """SFM rig script name of a model: its .mdl file name plus ``_rig``, with everything but
    letters, digits and underscores (which SourceIO allows) turned into ``_``."""
    stem = PurePosixPath(model_path.replace('\\', '/')).stem
    return (re.sub(r'[^A-Za-z0-9_]+', '_', stem).strip('_') or 'model') + '_rig'


def _plan_sfm_rig(settings):
    """Script name of the SFM IK rig, or ``None`` when it is off; raises :class:`PlanError` when
    SourceIO's bone detection finds no pelvis, which every SFM IK rig needs."""
    if not settings.sfm_rig:
        return None
    rig = settings.rig
    if rig is None:
        raise PlanError('The SFM IK rig needs the rig; pick it in Model Setup')
    detect = sourceio_module('source1.model_export.sfm_rig').detect_biped
    if not detect({bone.name: bone.parent.name if bone.parent else None for bone in rig.data.bones})['pelvis']:
        raise PlanError(f'SFM IK rig: no pelvis found in {rig.name} (the common parent of the thighs, '
                        'or a bone named pelvis or hips); turn the SFM IK rig off in Model Setup')
    return sfm_rig_name(settings.model_path)


def _build_sfm_rig(tree, rig, name, target, y):
    """SourceIO's SFM IK rig node, its bones found by SourceIO's Detect bones, linked to ``target``."""
    node = _node(tree, 'SourceIOSfmIkRigNode', (1200, y), script_name=name)
    sourceio_module('source1.export_graph.rig_graph').detect_rig_bones(tree, node, rig)
    tree.links.new(node.outputs['SFM rig'], target)


def build_tree(scene):
    """Replace the scene's generated SourceIO tree; returns the new tree.

    Raises :class:`PlanError` before changing anything if the rows are not
    consistent.
    """
    settings = scene.sio_character
    rows = [row for row in settings.meshes if row.obj is not None]
    parts = resolve_parts(
        [MeshRow(r.obj.name, r.entry_name, r.role) for r in rows],
        [(group.name, tuple(c.obj.name for c in group.choices if c.obj), group.blank)
         for group in settings.bodygroups])
    if not parts.models:
        raise PlanError('Set at least one mesh to $model')
    flex = plan_flex(mesh_shapes(rows))
    exported = [row.obj for row in rows if row.role != 'SKIP']
    used = list(dict.fromkeys(slot.material for obj in exported
                              for slot in obj.material_slots if slot.material))
    material_rows = {row.mat: row for row in settings.materials if row.mat}
    unscanned = [m.name for m in used if m not in material_rows]
    if unscanned:
        raise PlanError(f'Scan again: new materials {", ".join(unscanned)}')
    eyes = _plan_eyes(rows, material_rows, settings.rig)
    file_names = {m: material_file_name(m.name) for m in used}
    eye_names = {}
    for _row, material, _centre, side in eyes:
        if eye_names.setdefault(material, EYE_FILE_NAMES[side]) != EYE_FILE_NAMES[side]:
            raise PlanError(f'{material.name}: both eyes use it; give each eye its own material '
                            '(they export as eyeball_l and eyeball_r)')
    file_names.update(eye_names)
    by_file = {}
    for material, name in file_names.items():  # Source file names ignore case
        by_file.setdefault(name.casefold(), []).append(material.name)
    clashes = '; '.join(' and '.join(names) for names in by_file.values() if len(names) > 1)
    if clashes:
        raise PlanError(f'{clashes}: these materials export to the same file (dots become '
                        'underscores, eye materials become eyeball_l and eyeball_r); rename one')
    no_iris = [m.name for m in used
               if material_rows[m].shader in EYE_SHADERS and material_rows[m].iris_image is None]
    if no_iris:
        raise PlanError(f'{", ".join(no_iris)}: eye shaders need an iris texture; pick one '
                        'in Materials, or use another shader')
    _check_bone_table(settings.bone_table)
    helpers = _plan_helpers(settings)
    sfm_rig = _plan_sfm_rig(settings)

    # Planning succeeded: from here on data is written.
    objects = {obj.name: obj for obj in exported}
    if len(eyes) == 2 and not settings.use_eye_position and settings.eye_position_empty is None:
        # Never placed: store the default spot between the eyes (where Place eye position starts).
        # Pupils get centred on the visible eye as on a first Store, unless Pupil Angle was set.
        if settings.pupil_angle == 0.0:
            settings.pupil_angle = eyes_centred_pupil_angle(settings)
        settings.eye_position = sum((centre for _, _, centre, _ in eyes), Vector()) / 2
        settings.use_eye_position = True
    for object_name, shape in flex.to_mute:
        objects[object_name].data.shape_keys.key_blocks[shape].mute = True
    _remove_previous(settings)
    tree = bpy.data.node_groups.new(TREE_PREFIX + scene.name, TREE_TYPE)
    settings.tree = tree
    with _updates_paused(tree):
        tree[chains.TREE_TAG] = 1  # its material nodes are tagged
        output = _node(tree, 'SourceIOPropModelNode', (1500, 0),
                       name=OUTPUT_NODE_NAME, geometry_format='DMX')
        if settings.bone_table is not None:
            renames = _node(tree, 'SourceIOBoneRenameNode', (1200, -500), table=settings.bone_table)
            tree.links.new(renames.outputs['Bone names'], output.inputs['Bone names'])

        def geometry(row, y):
            node = _node(tree, 'SourceIOPropGeometryNode', (0, y), obj=objects[row.key],
                         basename=row.file)
            node.rig = settings.rig
            return node.outputs['Geometry']

        y = 0
        entries = []
        for row in parts.models:
            entry = _node(tree, 'SourceIOModelEntryNode', (300, y), entry_name=row.name,
                          directive='MODEL')
            tree.links.new(geometry(row, y), entry.inputs['Geometry'])
            entries.append(entry.outputs['Model'])
            y -= 250
        for row, material, centre, side in eyes:
            entry = _node(tree, 'SourceIOModelEntryNode', (300, y), entry_name=row.entry_name,
                          directive='MODEL')
            tree.links.new(geometry(MeshRow(row.obj.name, row.entry_name, 'EYE'), y),
                           entry.inputs['Geometry'])
            # SourceIO takes QC angles (toward the model's right): outward is negative on the left.
            # Pupil Angle moves the origin sideways; the mesh stays where it is.
            origin = pupil_pivot(centre, row.eye_diameter / 2,
                                 temporal_axis(settings.rig, row.eye_bone, centre), settings.pupil_angle)
            eyeball = _node(tree, 'SourceIOEyeballNode', (0, y - 150), eyeball_name=side,
                            bone=row.eye_bone, position=origin, diameter=row.eye_diameter,
                            z_angle=-row.iris_angle if side == 'lefteye' else row.iris_angle,
                            iris_size=row.iris_size * settings.iris_scale / 100 / row.eye_diameter)
            eyeball.armature, eyeball.material = settings.rig, material
            tree.links.new(eyeball.outputs['Eyeball'], entry.inputs['Eyeballs'])
            entries.append(entry.outputs['Model'])
            y -= 400
        _link_in_order(tree, entries, output.inputs['Models'])

        groups = []
        for name, choices, blank in parts.bodygroups:
            group = _node(tree, 'SourceIOPropBodygroupNode', (300, y), bodygroup_name=name)
            sockets = [geometry(row, y - 200 * index) for index, row in enumerate(choices)]
            if blank:
                sockets.append(_node(tree, 'SourceIOPropBlankNode',
                                     (0, y - 200 * len(choices))).outputs['Blank'])
            _link_in_order(tree, sockets, group.inputs['Choices'])
            groups.append(group.outputs['Bodygroup'])
            y -= 200 * (len(choices) + 1) + 50
        _link_in_order(tree, groups, output.inputs['Bodygroups'])

        # Materials in a band below the geometry.
        vmts = [_build_material(tree, material_rows[material], file_names[material],
                                settings.material_dir, y - 400 - index * 900).outputs['Material']
                for index, material in enumerate(used)]
        _link_in_order(tree, vmts, output.inputs['Materials'])

        if flex.rules:
            group = _node(tree, 'SourceIOFlexGroupNode', (1200, 300))
            # The inner graph's own update skips the flex sync; the model tree's, when the
            # outer block ends, syncs it against the meshes once.
            with _flex_sync_paused(group.node_tree), _updates_paused(group.node_tree):
                _build_flex(group.node_tree, flex, objects)
            tree.links.new(group.outputs['Flex Rules'], output.inputs['Flex Rules'])
        _build_helpers(tree, settings.rig, helpers, output.inputs['Procedural bones'])
        if sfm_rig:  # below the helper nodes; its chain nodes go to its left
            _build_sfm_rig(tree, settings.rig, sfm_rig, output.inputs['SFM rig'], -800 - 300 * len(helpers))
        apply_output_settings(output, settings)  # last: sets values on the eye nodes too
    return tree


class SCB_OT_Build(bpy.types.Operator):
    """Create (or replace) the SourceIO node tree from the lists above"""
    bl_idname = 'sio_character.build'
    bl_label = 'Build Nodes'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return sourceio_available() and sourceio_current()

    def execute(self, context):
        try:
            build_tree(context.scene)
        except PlanError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        settings = context.scene.sio_character
        plan = plan_flex(mesh_shapes(settings.meshes))
        self.report({'INFO'}, f'Built: {plan.slider_count} sliders, '
                              f'{flex_controller_count(settings, plan)} flex controllers')
        return {'FINISHED'}


classes = (SCB_OT_Build,)
