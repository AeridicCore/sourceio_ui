"""Scan rows → a complete SourceIO "model definition" node tree.

The generated tree belongs to the add-on: every Build replaces it, so the
panel, not the nodes, is where the user edits the setup.
"""

import re
from contextlib import contextmanager, nullcontext
from pathlib import PurePosixPath

import bpy
import numpy as np
from mathutils import Vector

from .eyes import (eye_centre, eye_side, eyes_centred_pupil_angle, holds_both_eyes, pupil_pivot,
                   temporal_axis)
from .flex_plan import (CorrectiveRule, PlanError, ShapeRule, SidedRule,
                        StereoRule, plan_flex)
from .model_plan import MeshRow, material_file_name, resolve_parts, vmt_path, vtf_path
from .procedural import bone_names, helper_recipe, rest_bones
from .properties import SHADER_NODE
from .scan import mesh_shapes, trace_base, trace_scalar, trace_specular
from .sourceio_api import sourceio_module

TREE_TYPE = 'sourceio.model_definition'
TREE_PREFIX = 'SFM character - '
OUTPUT_NODE_NAME = 'SFM character output'
SOLID_SIZE = 32
#: Custom property marking images this add-on generated (safe to delete).
IMAGE_TAG = 'sio_character'


def sourceio_available() -> bool:
    """SourceIO's export nodes are registered."""
    return bpy.types.Node.bl_rna_get_subclass_py('SourceIOPropModelNode') is not None


def sourceio_current() -> bool:
    """The installed SourceIO has the eye support Build relies on.

    Feature probe for the eye position patch on SourceIO 86b0440 (``ModelRecipe.eye_range``: the
    eye range, the eyes attachment facing the eye position, $eyeposition landing on it), which
    also has 9b9a0ac's eyeballs and eye controllers and 44e2cf0's muted shape keys.
    """
    module = sourceio_module('source1.model_export.prop_qc')
    recipe = getattr(module, 'ModelRecipe', None)
    return 'eye_range' in getattr(recipe, '__dataclass_fields__', {})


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
    graph* operator pauses it the same way, through ``flex_graph._syncing``.
    shortcut: private SourceIO set, upgrade to a public context manager once
    SourceIO offers one; without the set the build is only slower.
    """
    flex_graph = sourceio_module('ui.export_nodes.flex_graph')
    paused = getattr(flex_graph, '_syncing', None)
    if not isinstance(paused, set):
        yield
        return
    key = tree.as_pointer()
    paused.add(key)
    try:
        yield
    finally:
        paused.discard(key)


def _updates_paused(tree):
    """SourceIO's ``paused_updates(tree)``: its tree update (which checks the whole tree) runs
    once when the block ends instead of after every node, link and property. A SourceIO without
    it updates as before, only slower."""
    module = sourceio_module('ui.export_nodes.model_tree_nodes')
    return getattr(module, 'paused_updates', lambda _tree: nullcontext())(tree)


def linear_to_srgb(value: float) -> float:
    """Scene-linear colour channel → sRGB-encoded, as 8-bit textures store it."""
    if value <= 0.0031308:
        return max(value, 0.0) * 12.92
    return min(1.055 * value ** (1 / 2.4) - 0.055, 1.0)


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


def _solid_image(material_row):
    """32×32 packed image filled with the row's base colour."""
    name = f'{material_row.mat.name}_solid'
    image = bpy.data.images.new(name, SOLID_SIZE, SOLID_SIZE, alpha=True)
    image[IMAGE_TAG] = True
    r, g, b, a = material_row.base_color
    pixel = [linear_to_srgb(r), linear_to_srgb(g), linear_to_srgb(b), a]
    image.pixels.foreach_set(pixel * (SOLID_SIZE * SOLID_SIZE))
    image.pack()  # generated pixels are lost on reload unless packed
    return image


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
        bpy.data.images.remove(image)


def _image_texture(tree, image, location, flip_green=False):
    """Image Source (→ flip green) for ``image``; returns the texture output."""
    x, y = location
    texture = _node(tree, 'SourceIOImageSourceNode', (x, y), image=image).outputs['Texture']
    if flip_green:
        ops = _node(tree, 'SourceIONormalOpsNode', (x + 300, y), flip_green=True)
        tree.links.new(texture, ops.inputs['texture'])
        texture = ops.outputs['texture']
    return texture


def _vtf_output(tree, texture, vtf_name, target, y, is_normal=False, **settings):
    """VTF output for ``texture`` linked to the ``target`` VMT input; ``settings`` are extra VTF
    Output properties (format, mipmaps)."""
    vtf = _node(tree, 'SourceIOVTFOutputNode', (600, y), vtf_name=vtf_name, is_normal=is_normal,
                **settings)
    tree.links.new(texture, vtf.inputs['Texture'])
    tree.links.new(vtf.outputs['VTF'], target)


def _texture_chain(tree, image, vtf_name, target, y, flip_green=False, is_normal=False):
    """Image → (flip green) → VTF output → the ``target`` VMT input."""
    _vtf_output(tree, _image_texture(tree, image, (0, y), flip_green), vtf_name, target, y,
                is_normal)


def _flat_normal():
    """32×32 packed flat tangent-space normal, for phong on a material without a normal map."""
    image = bpy.data.images.get('sio_flat_normal')
    if image is None or not image.get(IMAGE_TAG):
        image = bpy.data.images.new('sio_flat_normal', SOLID_SIZE, SOLID_SIZE)
        image[IMAGE_TAG] = True
        image.colorspace_settings.name = 'Non-Color'
        image.pixels.foreach_set([0.5, 0.5, 1.0, 1.0] * (SOLID_SIZE * SOLID_SIZE))
        image.pack()  # generated pixels are lost on reload unless packed
    return image


def _resized(tree, socket, kind, size, location):
    """``socket`` (a texture or channel output) resampled to ``size`` (width, height)."""
    resize = _node(tree, 'SourceIOTextureResizeNode', location)
    tree.links.new(socket, resize.inputs[kind])
    resize.inputs['Width'].default_value, resize.inputs['Height'].default_value = size
    return resize.outputs[kind]


def phong_sources(row):
    """``{'Roughness': (image, channel, value), 'Metalness': …}`` feeding PBR to Phong: the
    row's baked image while the input is still layered, else what :func:`scan.trace_scalar`
    finds (an image channel or a value). A bake left over from before the input was flattened
    is ignored."""
    sources = {}
    for label, name, baked in (('Roughness', 'Roughness', row.roughness_image),
                               ('Metalness', 'Metallic', row.metallic_image)):
        image, channel, value, layered = trace_scalar(row.mat, name)
        sources[label] = (baked, 'R', value) if baked is not None and layered else (image, channel, value)
    return sources


#: Pixels per side :func:`mean_f0` samples.
F0_SAMPLES = 64


def _thumbnail(image):
    """``image``'s pixels as an (F0_SAMPLES, F0_SAMPLES, 4) float array, nearest-sampled.
    Reads the pixels themselves: a copy of a generated or unsaved image loses its edits."""
    width, height = image.size
    pixels = np.empty(width * height * 4, np.float32)
    image.pixels.foreach_get(pixels)
    rows = np.linspace(0, height - 1, F0_SAMPLES).astype(int)
    columns = np.linspace(0, width - 1, F0_SAMPLES).astype(int)
    return pixels.reshape(height, width, 4)[np.ix_(rows, columns)], image.is_float


def mean_f0(row, base, metal):
    """Average reflectance of the material facing the camera: Schlick F0 per pixel, the
    material's non-metal F0 (:func:`scan.trace_specular`) and the base colour's linear
    luminance for metal, mixed by the metalness. ``base`` is the exported base image; ``None``
    uses the colour Blender renders (the Principled Base Color), not the row's Solid colour,
    which only overrides the export. ``metal`` is the ``(image, channel, value)`` metalness
    source."""
    if base is None:
        rgb = np.array(trace_base(row.mat)[1][:3], np.float32)
    else:
        pixels, is_float = _thumbnail(base)
        rgb = pixels[..., :3]
        if not is_float:  # 8-bit colour images hold sRGB values
            rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    albedo = rgb @ np.array((0.2126, 0.7152, 0.0722), np.float32)
    image, channel, value = metal
    metalness = value if image is None else _thumbnail(image)[0][..., 'RGBA'.index(channel)]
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


def custom_fresnel_ranges(facing, edge, width):
    """``$phongfresnelranges`` from the panel's Facing, Edge and Width: low is Facing, high is
    Edge, mid (at 73° from facing, where (1 - N·V)² = 0.5) is ``width`` of the way up.
    Schlick's curve has width 0.177 whatever the material."""
    return (facing, facing + width * (edge - facing), edge)


def _fresnel_at(ranges, f):
    """Source's Fresnel multiplier at f = (1 - N·V)²: linear from low (f 0) through mid
    (f 0.5) to high (f 1)."""
    low, mid, high = ranges
    return np.where(f < 0.5, low + (mid - low) * 2.0 * f, mid + (high - mid) * (2.0 * f - 1.0))


def source_fresnel(ranges, degrees):
    """Source's Fresnel multiplier at ``degrees`` from facing the camera (array)."""
    return _fresnel_at(ranges, (1.0 - np.cos(np.radians(degrees))) ** 2)


def _samples(source):
    """An ``(image, channel, value)`` source as a sample array (an image's channel, nearest
    sampled to F0_SAMPLES², or the value)."""
    image, channel, value = source
    if image is None:
        return np.float32(value)
    return _thumbnail(image)[0][..., 'RGBA'.index(channel)]


def dielectric_mask(row):
    """Phong mask of non-metal: its F0 (:func:`scan.trace_specular`) over Spread², because on
    non-metal Spread spreads the same light over spread² the area, wider and dimmer, the way
    Blender's large lights soften skin. Metal keeps mask 1 at any spread (calibrated in SFM)."""
    return trace_specular(row.mat)[0] / row.phong_spread ** 2


def energy_peak(row, sources):
    """The largest mask × (exponent + 2) over the material: PBR to Phong divides the mask by it
    so that texel lands on mask 1, and ``$phongboost`` carries it (:data:`SOFT_BOOST`). Source's
    pow(R·L, n) peaks at 1 whatever the exponent, so sharp highlights lose energy; an
    energy-conserving lobe scales with n + 2.
    shortcut: sampled at F0_SAMPLES², so a glossier spot smaller than a sample clips to mask 1;
    sample every texel if small highlights look flat."""
    texture_ops = sourceio_module('ui.export_nodes.nodes.textures.texture_ops')
    roughness = np.clip(_samples(sources['Roughness']), 0.0, 1.0)
    metal = np.clip(_samples(sources['Metalness']), 0.0, 1.0)
    dielectric = dielectric_mask(row)
    mask = dielectric + (1.0 - dielectric) * metal
    return max(float(np.max(mask * (texture_ops.phong_exponent(roughness) + 2.0))), 1e-3)


#: Light warp texture size; TF2's are 256 wide, a few rows tall.
LIGHTWARP_SIZE = (256, 16)


def new_lightwarp(name):
    """A Blend texture whose colour ramp starts as Source's own falloff (no visible change)."""
    texture = bpy.data.textures.new(name, 'BLEND')
    texture.use_color_ramp = True
    elements = texture.color_ramp.elements
    # Without a warp Source shades with half-Lambert squared: ((N·L + 1) / 2)².
    elements[0].color, elements[1].color = (0.0, 0.0, 0.0, 1.0), (1.0, 1.0, 1.0, 1.0)
    elements.new(0.5).color = (0.25, 0.25, 0.25, 1.0)
    return texture


def lightwarp_image(row):
    """The row's light warp ramp as a packed LIGHTWARP_SIZE image. The shader looks it up at
    (N·L + 1) / 2 and doubles the texel, so the ramp's colours are stored at half value
    (white = full light) and linear (Source reads light warps without sRGB decoding)."""
    width, height = LIGHTWARP_SIZE
    ramp = row.lightwarp.color_ramp
    line = np.array([ramp.evaluate((i + 0.5) / width) for i in range(width)], np.float32)
    line[:, :3] = np.clip(line[:, :3] * 0.5, 0.0, 1.0)
    line[:, 3] = 1.0
    image = bpy.data.images.new(f'{row.mat.name}_lightwarp', width, height)
    image[IMAGE_TAG] = True
    image.colorspace_settings.name = 'Non-Color'
    image.pixels.foreach_set(np.tile(line, (height, 1)).ravel())
    image.pack()  # generated pixels are lost on reload unless packed
    return image


#: Phong warp texture size: columns are pow(R·L, n), rows the Fresnel value.
PHONG_WARP_SIZE = (256, 32)
#: Tail of the soft highlight: the shader's pow(R·L, n') × texel becomes 1 / (1 - K ln s)²,
#: a GGX-like lobe with a long tail. n' = n / (K × Spread²) makes it Spread times wider than
#: the roughness's own lobe. Rough materials use a smaller K (:func:`soft_tail`).
SOFT_TAIL = 3.5


def soft_tail(row, sources):
    """K for this material: :data:`SOFT_TAIL`, or less when its roughest texel's n / Spread²
    is below it, so that texel still gets exponent n' = 1 instead of clamping to 1 with a lobe
    narrower than Spread asks (the lobe 1 / (1 - (n / Spread²) ln R·L)² is the same either way)."""
    texture_ops = sourceio_module('ui.export_nodes.nodes.textures.texture_ops')
    roughness = np.clip(_samples(sources['Roughness']), 0.0, 1.0)
    lowest = float(np.min(texture_ops.phong_exponent(roughness)))
    return min(SOFT_TAIL, lowest / row.phong_spread ** 2)


def _warp_fresnel(ranges):
    """Fresnel multiplier per phong warp row, top (facing the camera) to bottom (edge-on):
    with ``$phongfresnelranges [0 0.5 1]`` the shader looks rows up at f = (1 - N·V)²."""
    height = PHONG_WARP_SIZE[1]
    return _fresnel_at(ranges, (np.arange(height) + 0.5) / height)


def _warp_texels(ranges, tail):
    """``(texels, scale)``: the phong warp, F × 1 / ((1 - K ln s)² s) at column s =
    pow(R·L, n') and row Fresnel F, divided by ``scale`` (its largest value) so the peak keeps
    full 8-bit precision. The lobe term is capped at 1: with a small K it grows without bound
    towards s = 0, where the highlight is a few percent of its peak."""
    width = PHONG_WARP_SIZE[0]
    s = (np.arange(width) + 0.5) / width
    lobe = np.minimum(1.0 / ((1.0 - tail * np.log(s)) ** 2 * s), 1.0)
    fresnel = _warp_fresnel(ranges)
    scale = max(float(fresnel.max()) * float(lobe.max()), 1e-6)
    return fresnel[:, None] * lobe[None, :] / scale, scale


#: ``$phongboost`` per unit of energy peak × warp scale: the owner's reference gold (metal 1
#: at roughness 0.25, peak 129.5, Fresnel [1 1.334 2.89], Spread 3) tuned in SFM to 40.
SOFT_BOOST = 40.0 / (129.5 * _warp_texels((1.0, 1.334, 2.89), SOFT_TAIL)[1])


def phong_warp_image(row, ranges, tail):
    """The soft highlight as a packed PHONG_WARP_SIZE ``$phongwarptexture``
    (:func:`_warp_texels`; the shader then skips the Fresnel ranges) and its scale, which
    ``$phongboost`` carries back."""
    texels, scale = _warp_texels(ranges, tail)
    width, height = PHONG_WARP_SIZE
    pixels = np.ones((height, width, 4), np.float32)
    pixels[..., :3] = texels[::-1, :, None]  # Blender images run bottom to top
    image = bpy.data.images.new(f'{row.mat.name}_phongwarp', width, height)
    image[IMAGE_TAG] = True
    image.colorspace_settings.name = 'Non-Color'
    image.pixels.foreach_set(pixels.ravel())
    image.pack()  # generated pixels are lost on reload unless packed
    return image, scale


#: Metal highlight tint from a solid base colour: base ** this (linear). The owner's reference
#: gold, base #FFD67A, was tuned to $phongtint [1 0.57 0.14]; 1.2 gives [1 0.62 0.14].
METAL_TINT_POWER = 1.2


def _phong_tint(row, base, metal, vmt):
    """``$phongtint`` / ``$phongalbedotint``: the row's $phongtint when not white; a deepened
    solid base colour on uniform metal; the Principled Specular Tint on non-metal; else the
    base texture itself through ``$phongalbedotint`` (harmless on non-metal: the exponent
    texture's G is the metalness).
    shortcut: textured base or metal keeps the plain base colour as tint; bake a separate tint
    texture if those highlights look washed out."""
    image, _, value = metal
    specular_tint = trace_specular(row.mat)[1]
    if tuple(row.phong_tint) != (1.0, 1.0, 1.0):
        vmt.phong_tint, vmt.phong_albedo_tint = row.phong_tint, False
    elif base is None and image is None and value > 0.0:
        tint = np.array(row.base_color[:3]) ** METAL_TINT_POWER
        vmt.phong_tint, vmt.phong_albedo_tint = tuple(1.0 + (tint - 1.0) * value), False
    elif image is None and value <= 0.0 and specular_tint != (1.0, 1.0, 1.0):
        vmt.phong_tint, vmt.phong_albedo_tint = specular_tint, False
    else:
        vmt.phong_tint, vmt.phong_albedo_tint = (1.0, 1.0, 1.0), True


def _channel(tree, image, channel, size, location):
    """``channel`` of ``image`` through Split Channels, resized to ``size`` when it differs."""
    x, y = location
    split = _node(tree, 'SourceIOTextureSplitChannelsNode', (x, y))
    tree.links.new(_image_texture(tree, image, (x - 300, y)), split.inputs['texture'])
    output = split.outputs[channel]
    if tuple(image.size) != size:
        output = _resized(tree, output, 'channel', size, (x + 300, y))
    return output


def _metal_base(tree, base, metal, vtf_name, target, y):
    """The base texture with the metalness in its alpha (for ``$blendtintbybasealpha``)."""
    split = _node(tree, 'SourceIOTextureSplitChannelsNode', (-300, y))
    tree.links.new(_image_texture(tree, base, (-600, y)), split.inputs['texture'])
    combine = _node(tree, 'SourceIOTextureCombineChannelsNode', (300, y))
    for name in 'RGB':
        tree.links.new(split.outputs[name], combine.inputs[name])
    image, channel, value = metal
    if image is None:
        combine.inputs['A'].default_value = value
    else:
        tree.links.new(_channel(tree, image, channel, tuple(base.size), (-300, y + 250)),
                       combine.inputs['A'])
    _vtf_output(tree, combine.outputs['texture'], vtf_name, target, y)


def _rim(tree, row, phong, metal, metal_channel, vmt, y):
    """``$rimlight`` with separate non-metal and metal strength: ``$rimlightboost`` is the
    larger, and the rim mask (exponent texture alpha, ``$rimmask``) scales it per texel by the
    metalness. SFM's rim takes no tint from the base colour or ``$phongtint``."""
    vmt.rimlight, vmt.rimlight_exponent = row.rimlight, row.rimlight_exponent
    image, _, value = metal
    if image is None and value <= 0.0:
        vmt.rimlight_boost = row.rimlight_boost
        return
    boost = max(row.rimlight_boost, row.rim_metal_boost)
    vmt.rimlight_boost, vmt.rim_mask = boost, True
    low, high = (row.rimlight_boost / boost, row.rim_metal_boost / boost) if boost else (1.0, 1.0)
    socket = phong.inputs['Rim mask']
    if metal_channel is None:
        socket.default_value = low + (high - low) * value
        return
    remap = _node(tree, 'SourceIOChannelRemapNode', (0, y - 850), out_min=low, out_max=high)
    tree.links.new(metal_channel, remap.inputs['channel'])
    tree.links.new(remap.outputs['channel'], socket)


def _build_phong(tree, row, name, material_dir, vmt, base, y):
    """SourceIO's PBR to Phong between the material's roughness, metallic and normal map and the
    VMT: its exponent texture becomes ``<name>_phong.vtf``, its normal (phong mask in alpha)
    ``<name>_n.vtf``. Channels are resized to the normal map; without one a flat normal is
    resized to the largest channel image (32×32 when the material has none).

    Metal (any metalness) also goes into the base alpha with ``$blendtintbybasealpha``, so
    ``$color2`` darkens only its diffuse; its highlight is tinted by :func:`_phong_tint`. The
    mask is energy-normalised (:func:`energy_peak`). The written exponent is lowered by
    Spread and ``<name>_phongwarp.vtf`` (:func:`phong_warp_image`) shapes it back into a soft
    lobe and carries the Fresnel curve (the material's mean F0 unless set by hand). A light
    warp ramp becomes ``<name>_lightwarp.vtf``."""
    sources = phong_sources(row)
    base_image = base or _solid_image(row)
    base_vtf = vtf_path(material_dir, name)
    metal = sources['Metalness']
    if metal[0] is not None or metal[2] > 0.0:
        _metal_base(tree, base_image, metal, base_vtf, vmt.inputs['Base texture'], y)
        vmt.blend_tint_by_base_alpha = True
        vmt.color = (row.phong_metal_diffuse,) * 3
    else:
        _texture_chain(tree, base_image, base_vtf, vmt.inputs['Base texture'], y)
    images = [image for image, _, _ in sources.values() if image is not None]
    size = (tuple(row.normal_image.size) if row.normal_image is not None
            else max((tuple(i.size) for i in images), key=lambda s: s[0] * s[1],
                     default=(SOLID_SIZE, SOLID_SIZE)))
    if row.normal_image is not None:
        normal = _image_texture(tree, row.normal_image, (-600, y - 220), row.flip_green)
    else:
        normal = _image_texture(tree, _flat_normal(), (-600, y - 220))
        if size != (SOLID_SIZE, SOLID_SIZE):
            normal = _resized(tree, normal, 'texture', size, (-300, y - 220))
    peak, tail = energy_peak(row, sources), soft_tail(row, sources)
    phong = _node(tree, 'SourceIOPBRToPhongNode', (300, y - 330),
                  dielectric_mask=dielectric_mask(row), mask_gloss_power=0.0, energy_peak=peak,
                  exponent_scale=1.0 / (tail * row.phong_spread ** 2))
    tree.links.new(normal, phong.inputs['Normal'])
    channels = {}
    for index, (label, (image, channel, value)) in enumerate(sources.items()):
        socket = phong.inputs[label]
        socket.default_value = value
        if image is not None:
            channels[label] = _channel(tree, image, channel, size, (-300, y - 450 - index * 200))
            tree.links.new(channels[label], socket)
    _vtf_output(tree, phong.outputs['Normal'], vtf_path(material_dir, name, '_n'),
                vmt.inputs['Normal texture'], y - 220, is_normal=True)
    _vtf_output(tree, phong.outputs['Phong exponent'], vtf_path(material_dir, name, '_phong'),
                vmt.inputs['Phong exponent texture'], y - 440,
                # Soft exponents sit in R 0..6/255 on smooth metal: DXT's 5-bit red rounds them away.
                img_format='RGBA8888')
    ranges = (custom_fresnel_ranges(row.fresnel_facing, row.fresnel_edge, row.fresnel_width)
              if row.phong_fresnel else fresnel_ranges(mean_f0(row, base, metal)))
    vmt.phong = vmt.phong_fresnel_enabled = True
    _phong_tint(row, base, metal, vmt)
    warp, scale = phong_warp_image(row, ranges, tail)
    row.phong_boost_built = SOFT_BOOST * peak * scale
    vmt.phong_boost = row.phong_boost_built if row.phong_boost_auto else row.phong_boost
    vmt.phong_fresnel_ranges = (0.0, 0.5, 1.0)  # rows look up (1 - N·V)²; the warp holds F
    _vtf_output(tree, _image_texture(tree, warp, (0, y - 880)),
                vtf_path(material_dir, name, '_phongwarp'), vmt.inputs['Phong warp texture'],
                y - 880, img_format='BGR888', generate_mipmaps=False)
    _rim(tree, row, phong, metal, channels.get('Metalness'), vmt, y)
    if row.lightwarp is not None:
        _vtf_output(tree, _image_texture(tree, lightwarp_image(row), (0, y - 660)),
                    vtf_path(material_dir, name, '_lightwarp'), vmt.inputs['Light warp texture'],
                    y - 660, img_format='BGR888', generate_mipmaps=False)


EYE_SHADERS = ('EYES', 'EYEREFRACT')
#: File names of the eye materials, whatever the Blender materials are called: SFM models use these.
EYE_FILE_NAMES = {'lefteye': 'eyeball_l', 'righteye': 'eyeball_r'}


def _build_material(tree, row, name, material_dir, y):
    """The VMT node for ``row`` and its VTF chains, exported as ``<material_dir>/<name>``."""
    vmt = _node(tree, SHADER_NODE[row.shader], (900, y), vmt_path=vmt_path(material_dir, name))
    vmt.mat = row.mat
    if row.shader in EYE_SHADERS:
        _texture_chain(tree, row.iris_image, vtf_path(material_dir, name, '_iris'),
                       vmt.inputs['Iris texture'], y - 220)
    if row.shader == 'EYEREFRACT':
        return vmt  # iris, cornea and occlusion maps only; there is no base texture
    if row.shader == 'VERTEXLIT' and row.phong:
        _build_phong(tree, row, name, material_dir, vmt, row.base_image, y)
        return vmt
    _texture_chain(tree, row.base_image or _solid_image(row), vtf_path(material_dir, name),
                   vmt.inputs['Base texture'], y)
    normal_input = vmt.inputs.get('Normal texture')
    if row.normal_image is not None and normal_input is not None:
        _texture_chain(tree, row.normal_image, vtf_path(material_dir, name, '_n'),
                       normal_input, y - 220, flip_green=row.flip_green, is_normal=True)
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
                            'press Bake from material in the Eyes panel')
        if rig is None or row.eye_bone not in rig.data.bones:
            raise PlanError(f'{obj.name}: bone {row.eye_bone!r} is not in the rig')
        if row.eye_diameter <= 0 or row.iris_size <= 0:
            raise PlanError(f'{obj.name}: {"Diameter" if row.eye_diameter <= 0 else "Iris size"} '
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
    sourceio_module('ui.export_nodes.nodes.sfm_rig_nodes').detect_rig_bones(tree, node, rig)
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
    bl_label = 'Build nodes'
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
