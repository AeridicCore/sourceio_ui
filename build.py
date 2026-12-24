"""Scan rows → a complete SourceIO "model definition" node tree.

The generated tree belongs to the add-on: every Build replaces it, so the
panel, not the nodes, is where the user edits the setup.
"""

import functools
import json
import re
import shutil
from collections import Counter
from contextlib import contextmanager, nullcontext
from math import isclose
from pathlib import PurePosixPath

import bpy
import numpy as np
from mathutils import Vector

from . import chains, derive, jiggle
from .eyes import (eye_side, eyeball_centre, eyes_centred_pupil_angle, holds_both_eyes, pupil_pivot,
                   temporal_axis)
from .flex_plan import (HLMV_FLEX_CONTROLLER_LIMIT, CorrectiveRule, MeshShapes, PlanError, ShapeRule, SidedRule,
                        StereoRule, plan_flex)
from .flex_rows import muted_names, rule_targets, scene_flex_plan, skip_static_flexes, static_keys
from .model_plan import MeshRow, default_entry_name, material_file_name, resolve_parts, vmt_path, vtf_path
from .procedural import bone_names, helper_recipe, rest_bones
from .properties import SHADER_NODE
from .scan import drop_warp_rows, init_phong, mesh_shapes, phong_sources, shifted
from .sourceio_api import sourceio_module
from .stale import STALE_TAG, part_signatures
from .weights import weighted_bones
from . import layout

TREE_TYPE = 'sourceio.model_definition'
TREE_PREFIX = 'SFM character - '
OUTPUT_NODE_NAME = 'SFM character output'
#: Custom property of a bonemergeable piece's model output: the object it is made of.
PIECE_TAG = 'sio_piece'
#: The main output's settings a piece output copies (its model path is its own).
_PIECE_PROPS = ('content_root', 'game_root', 'keep_existing_vmts', 'model_scale', 'compiler_backend',
                'compiler_command', 'bst_engine_root')
#: Custom property marking images this add-on generated (safe to delete).
IMAGE_TAG = 'sio_character'


def sourceio_available() -> bool:
    """SourceIO's export nodes are registered."""
    return bpy.types.Node.bl_rna_get_subclass_py('SourceIOPropModelNode') is not None


def sourceio_current() -> bool:
    """The installed SourceIO has what Build relies on: the eye position patch (86b0440,
    ``ModelRecipe.eye_range``, with 9b9a0ac's eyeballs and eye controllers and 44e2cf0's muted
    shape keys), the generated-texture nodes (87bdbc42: Solid Color, Color Ramp, Phong Warp) and
    the previews' ambient occlusion toggle (55450520), the rig jiggle toggle Simulate turns off
    (8f1afa5e, ``simulate_rig_jiggle``), jiggle bones along the bone (the Jiggle bone node's
    ``y_forward``, 54ed1bca) and VertexLitGeneric's ``$ambientocclusiontint`` (2e7a2294)."""
    module = sourceio_module('source1.model_export.prop_qc')
    recipe = getattr(module, 'ModelRecipe', None)
    output = bpy.types.Node.bl_rna_get_subclass_py('SourceIOPropModelNode')
    jiggle = bpy.types.Node.bl_rna_get_subclass_py('SourceIOJiggleBoneNode')
    vertexlit = bpy.types.Node.bl_rna_get_subclass_py('SourceIOVertexLitGenericVMTNode')
    return ('eye_range' in getattr(recipe, '__dataclass_fields__', {})
            and bpy.types.Node.bl_rna_get_subclass_py('SourceIOPhongWarpNode') is not None
            and output is not None and all(name in output.bl_rna.properties
                                           for name in ('compiled_preview_ambient_occlusion', 'simulate_rig_jiggle'))
            and jiggle is not None and 'y_forward' in jiggle.bl_rna.properties
            and vertexlit is not None and 'ambient_occlusion_tint' in vertexlit.bl_rna.properties)


def set_ambient_occlusion(vmt, row) -> None:
    """The row's ambient occlusion onto its VMT node (0 when unticked)."""
    vmt.ambient_occlusion = row.ambient_occlusion if row.use_ambient_occlusion else 0.0
    if row.use_ambient_occlusion:
        vmt.ambient_occlusion_tint = row.ambient_occlusion_tint


def other_armatures(settings) -> dict:
    """``{armature name: [mesh names]}`` of exported meshes parented to or deformed by an armature
    other than Model Setup's rig (a Rigify control rig, the rig being its game copy). SourceIO
    exports them with the rig anyway, weighted by bone name; empty without a rig."""
    found = {}
    if settings.rig is None:
        return found
    for row in settings.meshes:
        obj = row.obj
        if obj is None or obj.type != 'MESH' or row.role == 'SKIP':
            continue
        armatures = {modifier.object for modifier in obj.modifiers
                     if modifier.type == 'ARMATURE' and modifier.object is not None}
        if obj.parent is not None and obj.parent.type == 'ARMATURE':
            armatures.add(obj.parent)
        for armature in sorted(armatures - {settings.rig}, key=lambda item: item.name):
            found.setdefault(armature.name, []).append(obj.name)
    return found


def flex_controller_count(settings, plan) -> int:
    """Flex controllers the compiled model gets: the planned shape-key ones plus
    the eye controllers SourceIO declares when an Eye mesh is exported (they
    count toward the same 128 limit; an older SourceIO declares none)."""
    has_eyes = any(row.obj is not None and row.role == 'EYE' for row in settings.meshes)
    prop_qc = sourceio_module('source1.model_export.prop_qc')
    eye_controllers = getattr(prop_qc, 'EYE_FLEX_CONTROLLERS', ()) if has_eyes else ()
    return plan.mdl_count + len(eye_controllers)


#: Flex keys (one per shape key per exported mesh) SourceIO's own studiomdl takes, behind its Built-in
#: and Direct Export compilers. SFM's studiomdl.exe compiles more.
FLEX_KEY_LIMIT = 512
_BUILT_IN_COMPILERS = ('BUILTIN', 'DIRECT')


def sourceio_drops_static_keys() -> bool:
    """The installed SourceIO leaves shape keys that move nothing out of the compile (its
    ``dmx_builder._drop_static_shapes``); an older one sends them, and they count."""
    return hasattr(sourceio_module('source1.model_export.dmx_builder'), '_drop_static_shapes')


def flex_key_problem(settings) -> str:
    """Why SourceIO's own studiomdl would refuse the model's flex keys, else ''. Compile checks this
    first: the compiler reports it only after every mesh is captured, minutes into the run."""
    if settings.compiler not in _BUILT_IN_COMPILERS:
        return ''
    try:
        plan = scene_flex_plan(settings)
    except PlanError:
        return ''  # SourceIO reports what's wrong
    targets = [target for rule in plan.rules for target in rule_targets(rule)]
    static = static_keys(settings, targets)
    dropped = sourceio_drops_static_keys()
    count = len(targets) - (len(static) if dropped else 0)
    if count <= FLEX_KEY_LIMIT:
        return ''
    compiler = settings.bl_rna.properties['compiler'].enum_items[settings.compiler].name
    message = f'{count} flex keys (shape keys across the exported meshes): {compiler} takes {FLEX_KEY_LIMIT}. '
    if static and not dropped:
        meshes = Counter(name for name, _ in static).most_common(3)
        message += (f'{len(static)} of them move nothing ({", ".join(f"{name}: {n}" for name, n in meshes)}): '
                    'mute those shape keys or update SourceIO, or ')
    return message + ("untick flexes, or compile with Blender Source Tools or a Custom Command "
                      "(SFM's studiomdl takes more)")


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


#: Pixels per side :func:`_thumbnail` samples.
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


def _samples(source):
    """A :class:`scan.Source` as a sample array (an image's channel, nearest sampled to
    F0_SAMPLES², with the row's offset), or its value."""
    image, channel, value, offset = source
    if image is None:
        return shifted(value, offset)
    return shifted(_thumbnail(image)[0][..., 'RGBA'.index(channel)], offset)


def roughness_exponents(roughness):
    """Roughness samples as PBR to Phong's exponents: SourceIO's function, whose module needs
    Blender, so this runs on the main thread (``derive.gather``)."""
    texture_ops = sourceio_module('ui.export_nodes.nodes.textures.texture_ops')
    return texture_ops.phong_exponent(np.clip(roughness, 0.0, 1.0))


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


def soft_tail(sources):
    """:func:`derive.soft_tail` of the ``phong_sources``' samples (main thread)."""
    full = derive.full_metal(_samples(sources['Metalness']))
    return derive.soft_tail(full, None if full else roughness_exponents(_samples(sources['Roughness'])))


def new_warp_ramp(name):
    """A Blend texture whose color ramp is white end to end."""
    texture = bpy.data.textures.new(name, 'BLEND')
    texture.use_color_ramp = True
    for element in texture.color_ramp.elements:
        element.color = (1.0, 1.0, 1.0, 1.0)
    return texture


@functools.cache
def _bspline_basis(positions):
    """Blender's B-spline color ramp through ``positions`` with each stop 1 in turn, sampled at
    the warp's texel centres: the ramp is linear in its stop values, so any ramp is
    ``basis @ values``. Cached: it only depends on the positions, and evaluating is the slow part."""
    width = derive.PHONG_WARP_SIZE[0]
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
def fit_bases():
    """:func:`_bspline_basis` at each of ``derive.FIT_POSITIONS``, ``(positions, width, 4)``:
    what ``derive._fit_lobe`` fits over. Cached, as the bases are."""
    return np.stack([_bspline_basis(positions) for positions in derive.FIT_POSITIONS])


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
    0, the soft highlight Build writes unticked (``derive.default_warp``); above 0, Source's own
    Fresnel multiply, which a warp replaces: black at 0, white at 1, linear."""
    drop_warp_rows(row)
    if row.phong_exponent <= 0.0:
        rows = derive.compute(derive.gather(row)).default_warp_rows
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
    ones (``derive.default_warp`` of ``ranges``, ``tail``, ``full``); ``None`` without a warp."""
    if row.use_phong_warp:
        return warp_rows(row, width)
    if row.phong_exponent > 0.0:
        return None
    if width != derive.PHONG_WARP_SIZE[0]:
        raise ValueError(f'default warp ramps are sampled at {derive.PHONG_WARP_SIZE[0]} columns')
    rows = derive.default_warp(ranges, tail, full, None if full else fit_bases())
    ramps = np.stack([_bspline_basis(positions) @ np.array(values) for _, positions, values in rows])
    return (np.array([fresnel for fresnel, _, _ in rows], np.float32),
            np.repeat(ramps[..., None], 3, axis=2).astype(np.float32))


def phong_warp_texels(row, ranges, tail, full):
    """The ``$phongwarptexture`` Build writes (:func:`warp_layers`) as ``(height, width, 3)``, top
    row Fresnel 0, clipped to 0..1 as the VTF holds it; ``None`` without a warp."""
    width, height = derive.PHONG_WARP_SIZE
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


def warp_ramp_location(warp_location, index):
    """Where Phong Warp ramp ``index`` (from 1) goes for a Phong Warp node at ``warp_location``: rows
    of three to its left, the first nearest to it."""
    x, y = warp_location
    return x - 300 * ((index - 1) % 3 + 1), y - 260 * ((index - 1) // 3)


def _phong_warp(tree, ramps, location, tag=_untagged):
    """SourceIO Phong Warp of ``ramps``, ``[(fresnel, ramp)]``, through Color Ramp nodes: ``ramp``
    a Blend texture (a row's own) or ``None``, the node's own ramp, left for the caller to fill;
    white without ramps."""
    if not ramps:
        return _solid(tree, (1.0, 1.0, 1.0, 1.0), location, tag, 'phongwarp_solid')
    x, y = location
    width, height = derive.PHONG_WARP_SIZE
    warp = tag(_node(tree, 'SourceIOPhongWarpNode', location, ramp_count=len(ramps),
                     texture_width=width, texture_height=height), 'phongwarp')
    for index, (fresnel, ramp) in enumerate(ramps, 1):
        node = tag(_color_ramp(tree, ramp, (width, 1), warp_ramp_location(location, index)), 'phongwarp_ramp')
        tree.links.new(node.outputs['texture'], warp.inputs[f'Ramp {index}'])
        warp.inputs[f'Fresnel {index}'].default_value = fresnel
    return warp.outputs['texture']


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
# material_sources(row); ``values``, when it isn't ``None``, its derived values
# (``derive.compute(derive.gather(row))``), which each chain writes into its nodes
# (``derive.apply``). Generated textures are SourceIO nodes: Solid Color for a base without an
# image and the flat normal, Color Ramp for the light warp, Phong Warp over Color Ramps for the
# phong warp.

def _chain_base(tree, row, vmt, name, material_dir, y, sources, values):
    """``<name>.vtf`` into Base texture: the base image or color. Phong metal (any metalness)
    goes into its alpha with ``$blendtintbybasealpha`` and ``$color2`` (``derive.compute``);
    without phong the VMT gets neither (``derive.PLAIN``). EYEREFRACT has no base texture."""
    if row.shader == 'EYEREFRACT':
        return
    tag = _tagger(row)
    target, vtf_name = vmt.inputs['Base texture'], vtf_path(material_dir, name)
    if values is not None and values.is_metal:
        _metal_base(tree, row, sources['Metalness'], vtf_name, target, y, tag)
    else:
        _vtf_output(tree, _base_texture(tree, row, (0, y), tag), vtf_name, target, y, tag, 'base_vtf')
    derive.apply(row, {'vmt': [vmt]}, values)


def _chain_normal(tree, row, vmt, name, material_dir, y, sources, values):
    """``<name>_n.vtf`` into Normal texture. Phong: SourceIO's PBR to Phong over the normal map
    (without one, a flat Solid Color of the row's normal color) and the roughness; its normal
    output carries the phong mask in alpha. Otherwise the normal map, when the shader takes one."""
    if row.shader == 'EYEREFRACT':
        return
    tag = _tagger(row)
    target, vtf_name = vmt.inputs.get('Normal texture'), vtf_path(material_dir, name, '_n')
    if sources is None:
        if row.normal_image is not None and target is not None:
            _texture_chain(tree, row.normal_image, vtf_name, target, y - 280, tag, 'normal',
                           flip_green=row.flip_green, is_normal=True)
        return
    if row.normal_image is not None:
        normal = _image_texture(tree, row.normal_image, (-600, y - 280), tag, 'normal_image', row.flip_green)
    else:  # PBR to Phong renders it at the channels' size, else 8×8
        normal = _solid(tree, (*row.normal_color, 1.0), (-600, y - 280), tag, 'flat_normal')
    phong = tag(_node(tree, 'SourceIOPBRToPhongNode', (300, y - 330)), 'pbr_to_phong')
    tree.links.new(normal, phong.inputs['Normal'])
    _phong_input(tree, row, sources, phong, 'Roughness', 0, y, tag,
                 ('roughness_image', 'roughness_split', 'roughness_offset', 'roughness_resize'))
    _vtf_output(tree, phong.outputs['Normal'], vtf_name, target, y - 280, tag, 'normal_vtf', is_normal=True)


def _chain_exponent(tree, row, vmt, name, material_dir, y, sources, values):
    """The phong mask settings on the normal chain's PBR to Phong (``derive.compute``). At
    ``$phongexponent`` 0 the exponent comes from the roughness: the metalness goes into PBR to
    Phong too and ``<name>_phong.vtf`` (Phong exponent texture) holds the exponent."""
    if sources is None:
        return
    tag = _tagger(row)
    phong = chains.material_nodes(tree, row.mat)['pbr_to_phong'][0]
    derive.apply(row, {'vmt': [vmt], 'pbr_to_phong': [phong]}, values)
    if not _exponent_textured(row):
        return
    _phong_input(tree, row, sources, phong, 'Metalness', 1, y, tag,
                 ('metal_image_exp', 'metal_split_exp', 'metal_offset_exp', 'metal_resize_exp'))
    _vtf_output(tree, phong.outputs['Phong exponent'], vtf_path(material_dir, name, '_phong'),
                vmt.inputs['Phong exponent texture'], y - 560, tag, 'exponent_vtf',
                # Lowered exponents sit in R 0..6/255 on smooth metal: DXT's 5-bit red rounds them away.
                img_format='RGBA8888')


def _chain_lightwarp(tree, row, vmt, name, material_dir, y, sources, values):
    """``<name>_lightwarp.vtf`` into Light warp texture: a Color Ramp on the row's light warp."""
    if sources is None or row.lightwarp is None:
        return
    tag = _tagger(row)
    ramp = tag(_color_ramp(tree, row.lightwarp, LIGHTWARP_SIZE, (0, y - 840), scale=0.5), 'lightwarp_ramp')
    _vtf_output(tree, ramp.outputs['texture'], vtf_path(material_dir, name, '_lightwarp'),
                vmt.inputs['Light warp texture'], y - 840, tag, 'lightwarp_vtf',
                img_format='BGR888', generate_mipmaps=False, clamp_s=True, clamp_t=True)


def _chain_phongwarp(tree, row, vmt, name, material_dir, y, sources, values):
    """``<name>_phongwarp.vtf`` into Phong warp texture: the ticked rows' ramps, else at
    ``$phongexponent`` 0 the default ones (``derive.default_warp``) the rows would start as, which
    shape the lobe back and carry the material's Schlick Fresnel curve (full metal: the
    reference gold's warp)."""
    if sources is None:
        return
    if row.use_phong_warp:
        ramps = [(r.fresnel, r.ramp) for r in row.phong_warp_rows if r.ramp is not None]
    elif _exponent_textured(row):
        ramps = [(fresnel, None) for fresnel, _, _ in values.default_warp_rows]
    else:
        return
    tag = _tagger(row)
    _vtf_output(tree, _phong_warp(tree, ramps, (0, y - 1120), tag), vtf_path(material_dir, name, '_phongwarp'),
                vmt.inputs['Phong warp texture'], y - 1120, tag, 'phongwarp_vtf',
                img_format='BGR888', generate_mipmaps=False, clamp_s=True, clamp_t=True)
    if not row.use_phong_warp:
        derive.apply(row, {'phongwarp_ramp': chains.material_nodes(tree, row.mat)['phongwarp_ramp']}, values)


def _chain_iris(tree, row, vmt, name, material_dir, y, sources, values):
    """``<name>_iris.vtf`` into Iris texture, on eye shaders."""
    if row.shader in EYE_SHADERS:
        _texture_chain(tree, row.iris_image, vtf_path(material_dir, name, '_iris'),
                       vmt.inputs['Iris texture'], y - 280, _tagger(row), 'iris')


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
    vmt = _tagger(row)(_node(tree, SHADER_NODE[row.shader], (VMT_X, y), vmt_path=vmt_path(material_dir, name)),
                       'vmt')
    vmt.mat = row.mat
    if row.shader == 'VERTEXLIT':  # SFM's screen space AO works with or without phong
        set_ambient_occlusion(vmt, row)
    sources = material_sources(row)
    values = derive.compute(derive.gather(row)) if sources is not None else None
    write_phong(vmt, row, sources is not None)
    for chain in (_chain_iris, _chain_base, _chain_normal, _chain_exponent, _chain_phongwarp, _chain_lightwarp):
        chain(tree, row, vmt, name, material_dir, y, sources, values)
    nodes = chains.material_nodes(tree, row.mat)
    if row.node_overrides:  # the chains kept them, but these nodes are new: none holds the edit
        derive.apply(row, nodes, values, respect_overrides=False)
    chains.record_links(nodes)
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


#: Where :func:`_build_material` puts the VMT node; the layout may move the block sideways.
VMT_X = 900


@contextmanager
def follow(tree, vmt_x):
    """Shift the nodes made inside to a material block whose VMT the layout moved to ``vmt_x``
    (they are built at the block's unmoved x, from :data:`VMT_X`)."""
    before = {node.name for node in tree.nodes}
    yield
    for node in tree.nodes:
        if node.name not in before:
            node.location.x += vmt_x - VMT_X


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
    name, (x, y) = PurePosixPath(vmt.vmt_path).stem, vmt.location
    targets = [link.to_socket for link in vmt.outputs['Material'].links]  # the main output and its pieces
    with _updates_paused(tree):
        for node in [vmt, *_upstream(vmt)]:
            tree.nodes.remove(node)
        with follow(tree, x):
            vmt = _build_material(tree, row, name, settings.material_dir, y)
        for target in targets:
            tree.links.new(vmt.outputs['Material'], target)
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
            raise PlanError(f'{obj.name} holds both eyes: select it in Models and press Split Eye Mesh')
        centre = eyeball_centre(row)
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


def flag_flex_limit(qc_path, count: int) -> None:
    """Put a warning comment on the first line of the QC at ``qc_path`` when ``count`` flex
    controllers exceed what stock studiomdl compiles, naming the compiler that builds the model
    (a comment, so the QC compiles as written)."""
    if count <= HLMV_FLEX_CONTROLLER_LIMIT:
        return
    warning = (f'// WARNING: this model has {count} flex controllers, over the {HLMV_FLEX_CONTROLLER_LIMIT} '
               "stock studiomdl compiles. Compile it with REDxEYE's studiomdl_v2 "
               '(https://github.com/REDxEYE/studiomdl_v2).\n')
    qc_path.write_bytes(warning.encode('utf-8') + qc_path.read_bytes())  # bytes: keep SourceIO's LF endings


def feeding(socket) -> list:
    """The nodes linked into input ``socket``, in its link order, looking through reroutes (Build
    routes the links into the model outputs through them)."""
    nodes = []
    for link in socket.links:
        node = link.from_node
        while node.type == 'REROUTE' and node.inputs[0].links:
            node = node.inputs[0].links[0].from_node
        nodes.append(node)
    return nodes


def package_rig_script(output):
    """Copy the SFM IK rig script of ``output``'s graph from the game root into the content root, at
    the same place under it (``scripts/sfm/animset/<name>.py``); returns the copy, or ``None`` when
    the graph has no IK rig. Raises ``FileNotFoundError`` when the compile left no script."""
    rigs = feeding(output.inputs['SFM rig'])
    if not rigs:
        return None
    plan = sourceio_module('source1.export_graph.plan')
    relative = PurePosixPath(sourceio_module('source1.model_export.sfm_rig').SCRIPT_DIRECTORY,
                             f'{rigs[0].script_name}.py')
    source = plan.root(output.game_root, 'game root').joinpath(*relative.parts)
    if not source.is_file():
        raise FileNotFoundError(f'No rig script at {source}: compile first')
    target = plan.root(output.content_root, 'content root').joinpath(*relative.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def piece_outputs(tree) -> list:
    """The bonemergeable pieces' model outputs of ``tree``, in the order Build made them."""
    return [node for node in tree.nodes if node.get(PIECE_TAG)]


def piece_model_path(model_path: str, file: str) -> str:
    """``<file>.mdl`` in the folder of the main model's ``model_path``."""
    return str(PurePosixPath(model_path).with_name(f'{file}.mdl'))


def piece_flex_plan(settings, row):
    """Flex plan of mesh ``row`` alone: only flexes with shape keys on it, the panel mutes, and the
    shape keys skipped on the character (muted on some mesh, dividers) skipped here too."""
    skipped = scene_flex_plan(settings).skipped_names
    meshes = [MeshShapes(mesh.object_name, tuple((name, mute or name in skipped) for name, mute in mesh.shapes))
              for mesh in mesh_shapes([row])]
    return plan_flex(meshes, muted_names(settings))


def apply_piece_settings(piece, output):
    """Copy main model output ``output``'s settings into ``piece``, with the piece's own model path
    (Build and Run call this after :func:`apply_output_settings`)."""
    for prop in _PIECE_PROPS:
        setattr(piece, prop, getattr(output, prop))
    piece.model_path = piece_model_path(output.model_path, default_entry_name(piece[PIECE_TAG]))


def apply_output_settings(output, settings):
    """Write Model Setup and the eye settings into the tree of model output ``output``: every
    model link's forward (:data:`links.MODEL_LINKS`: paths, Material Folder, scale, compiler, eye
    position and range, iris size, EyeRefract radius), so edits made after Build reach the export
    (Build, Run and Preview call this)."""
    from . import links  # links imports this module
    for link in links.MODEL_LINKS:
        link.forward(settings, output)


def _plan_pieces(settings, parts):
    """``[(mesh row, flex plan)]`` of every mesh choice of a ticked bodygroup; raises
    :class:`PlanError` when two models would get the same file name."""
    ticked = {group.name for group in settings.bodygroups if group.bonemerge}
    rows = {row.obj.name: row for row in settings.meshes if row.obj is not None}
    files = {PurePosixPath(settings.model_path).stem.casefold(): f'the model ({settings.model_path})'}
    planned = []
    for name, choices, _blank in parts.bodygroups:
        if name not in ticked:
            continue
        for choice in choices:
            owner = files.setdefault(choice.file.casefold(), choice.key)
            if owner != choice.key:
                raise PlanError(f'Bonemergeable {choice.file}.mdl: {choice.key} and {owner} get the same '
                                'file name; rename one')
            planned.append((rows[choice.key], piece_flex_plan(settings, rows[choice.key])))
    return planned


def eyeball_values(settings, row, centre, side):
    """``(origin, diameter, z_angle, iris width)`` of an eye's eyeball as Build gives SourceIO, in
    Blender units. The Eyes Convergence Offset moves the origin sideways (the mesh stays); SourceIO
    takes QC angles, toward the model's right, so outward is negative on the left eye."""
    origin = pupil_pivot(centre, row.eye_diameter / 2, temporal_axis(settings.rig, row.eye_bone, centre),
                         settings.pupil_angle)
    z_angle = -row.iris_angle if side == 'lefteye' else row.iris_angle
    return origin, row.eye_diameter, z_angle, row.iris_size * settings.iris_scale / 100


def eyeball_qc_lines(settings) -> list[str]:
    """The QC eyeball numbers of the Eye rows as Build writes them (``X: … Y: … Z: … | diameter angle
    iris``): one ``X: ±…`` line when the eyes are mirror images, else one line per eye."""
    rig = settings.rig
    output = settings.tree.nodes.get(OUTPUT_NODE_NAME) if settings.tree is not None else None
    up_axis = getattr(output, 'dmx_up_axis', 'Z')
    origin_of = sourceio_module('source1.model_export.prop_qc').eyeball_origin
    f32 = lambda value: float(np.float32(value))  # noqa: E731 - the Eyeball node stores float32
    values = {}
    for row in settings.meshes:
        if (row.obj is None or row.role != 'EYE' or rig is None or row.eye_bone not in rig.data.bones
                or row.eye_diameter <= 0):
            continue
        centre = eyeball_centre(row)
        side = eye_side(row.obj, centre)
        origin, diameter, z_angle, iris = eyeball_values(settings, row, centre, side)
        x, y, z = origin_of(tuple(map(f32, origin)), settings.model_scale, up_axis)
        iris = f32(iris / diameter) * diameter
        values[side] = (x, y, z, diameter * settings.model_scale, f32(z_angle), iris * settings.model_scale)
    text = {side: [format(value, '.9g') for value in numbers] for side, numbers in values.items()}
    left, right = values.get('lefteye'), values.get('righteye')
    mirror = (-1, 1, 1, 1, -1, 1)  # X and the iris angle flip sides
    if left and right and all(isclose(a, sign * b, rel_tol=1e-6, abs_tol=1e-9)
                              for a, b, sign in zip(left, right, mirror)):
        x, y, z, diameter, angle, iris = text['lefteye']
        return [f'X: ±{x.lstrip("-")} Y: {y} Z: {z} | {diameter} {angle}  {iris}']
    return [f'{side} X: {v[0]} Y: {v[1]} Z: {v[2]} | {v[3]} {v[4]}  {v[5]}' for side, v in sorted(text.items())]


def _check_bone_table(table, rig):
    """Raise :class:`PlanError` when SourceIO would reject the rename table: unreadable, or two of
    ``rig``'s bones exporting under one name (SourceIO only finds that once every mesh is captured)."""
    prop_qc = sourceio_module('source1.model_export.prop_qc')
    if table is None or prop_qc is None:
        return
    try:
        renames = dict(prop_qc.parse_bone_table(table.as_string()))
    except ValueError as exc:
        raise PlanError(f'Bone rename table {table.name}: {exc}') from exc
    seen = {}
    for bone in rig.data.bones if rig is not None else ():
        name = renames.get(bone.name, bone.name)
        if name in seen:
            raise PlanError(f'Bone rename table {table.name}: {seen[name]!r} and {bone.name!r} both export as '
                            f"{name!r}; rename one, or press Auto bip_ Names to sort it out")
        seen[name] = bone.name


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


def _build_helper(tree, rig, recipe):
    """SourceIO's Helper bone node of ``recipe``; returns its output socket."""
    node = _node(tree, 'SourceIOHelperBoneNode', (900, 0), armature=rig,
                 bone=recipe.bone, control_bone=recipe.control, label=recipe.bone)
    for source in recipe.triggers:
        trigger = node.triggers.add()
        for name in ('tolerance', 'control_rotation', 'helper_rotation', 'helper_location'):
            setattr(trigger, name, getattr(source, name))
    return node.outputs['Helper bone']


def _plan_jiggles(settings):
    """``((row, recipes), ...)`` of the Jiggle Bones chains; raises :class:`PlanError` for a row
    that makes none, a bone in two chains or one that is also a Procedural Bones helper."""
    planned, owners = [], {}
    helpers = {row.bone for row in settings.helpers}
    for index, row in enumerate(settings.jiggle_chains):
        chain = f'chain {index + 1} ({row.start_bone})' if row.start_bone else f'chain {index + 1}'
        try:
            recipes = jiggle.chain_recipes(row, settings.rig, settings.model_scale)
        except ValueError as exc:
            raise PlanError(f'Jiggle Bones: {chain}: {exc}') from exc
        for recipe in recipes:
            other = owners.setdefault(recipe.bone, chain)
            if other != chain:
                raise PlanError(f'Jiggle Bones: {recipe.bone} is in {other} and {chain}')
            if recipe.bone in helpers:
                raise PlanError(f'Jiggle Bones: {recipe.bone} is also a Procedural Bones helper')
        planned.append((row, recipes))
    return tuple(planned)


def _build_jiggle_chain(tree, rig, row, recipes):
    """One SourceIO Jiggle bone node per recipe of chain ``row``, side by side ending at x 900, tagged
    with the chain's uid; returns their output sockets."""
    step = 320  # a jiggle node is 260 wide
    nodes = []
    for index, recipe in enumerate(recipes):
        node = _node(tree, 'SourceIOJiggleBoneNode', (900 - step * (len(recipes) - 1 - index), 0), bone=recipe.bone)
        node[jiggle.JIGGLE_TAG] = row.uid
        nodes.append(node)
    jiggle.fill_nodes(nodes, recipes, rig)
    return [node.outputs['Jiggle bone'] for node in nodes]


def sfm_rig_name(model_path):
    """SFM rig script name of a model: its .mdl file name plus ``_rig``, with everything but
    letters, digits and underscores (which SourceIO allows) turned into ``_``."""
    stem = PurePosixPath(model_path.replace('\\', '/')).stem
    return (re.sub(r'[^A-Za-z0-9_]+', '_', stem).strip('_') or 'model') + '_rig'


def _plan_sfm_rig(settings):
    """Script name of the SFM IK rig, or ``None`` when it is off or there is no rig (the option is
    greyed out then); raises :class:`PlanError` when SourceIO's bone detection finds no pelvis,
    which every SFM IK rig needs."""
    rig = settings.rig
    if not settings.sfm_rig or rig is None:
        return None
    detect = sourceio_module('source1.model_export.sfm_rig').detect_biped
    if not detect({bone.name: bone.parent.name if bone.parent else None for bone in rig.data.bones})['pelvis']:
        raise PlanError(f'SFM IK rig: no pelvis found in {rig.name} (the common parent of the thighs, '
                        'or a bone named pelvis or hips); turn the SFM IK rig off in Model Setup')
    return sfm_rig_name(settings.model_path)


def _build_sfm_rig(tree, rig, name, target, y):
    """SourceIO's SFM IK rig node, its bones found by SourceIO's Detect bones, linked to ``target``."""
    node = _node(tree, 'SourceIOSfmIkRigNode', (900, y), script_name=name)
    sourceio_module('source1.export_graph.rig_graph').detect_rig_bones(tree, node, rig)
    ik_chains = [link.from_node for link in reversed(node.inputs['IK chains'].links)]  # in socket order
    if ik_chains:  # two columns to its left, read left to right
        step_x = max(chain.width for chain in ik_chains) + layout.ITEM_GAP
        step_y = max(layout.height(chain) for chain in ik_chains) + layout.ITEM_GAP
        for index, chain in enumerate(ik_chains):
            chain.location = (node.location.x - step_x * (2 - index % 2), y - step_y * (index // 2))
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
    skip_static_flexes(settings)  # keys edited since the last Scan
    flex = scene_flex_plan(settings, rows)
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
            raise PlanError(f'{material.name}: both eyes use it; pick its Iris Texture again in Materials '
                            'to give the other eye its own copy (they export as eyeball_l and eyeball_r)')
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
    _check_bone_table(settings.bone_table, settings.rig)
    jiggles = _plan_jiggles(settings)
    helpers = _plan_helpers(settings)
    sfm_rig = _plan_sfm_rig(settings)
    pieces = _plan_pieces(settings, parts)

    # Planning succeeded: from here on data is written.
    objects = {obj.name: obj for obj in exported}
    if len(eyes) == 2 and not settings.use_eye_position and settings.eye_position_empty is None:
        # Never placed: store the default spot between the eyes (where Place eye position starts).
        # Pupils get centred on the visible eye as on a first Store, unless the Eyes Convergence Offset was set.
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
        # SFM's SSAO on in the compiled previews; weights fitted on 128 sampled poses (SourceIO: 24).
        output = _node(tree, 'SourceIOPropModelNode', (1500, 0), name=OUTPUT_NODE_NAME, geometry_format='DMX',
                       compiled_preview_ambient_occlusion=True, fit_weight_poses=128)

        def geometry(row, y=0):
            node = _node(tree, 'SourceIOPropGeometryNode', (0, y), obj=objects[row.key],
                         basename=row.file)
            node.rig = settings.rig
            return node.outputs['Geometry']

        def flex_group(plan, location):
            group = _node(tree, 'SourceIOFlexGroupNode', location)
            # The inner graph's own update skips the flex sync; the model tree's, when the
            # outer block ends, syncs it against the meshes once.
            with _flex_sync_paused(group.node_tree), _updates_paused(group.node_tree):
                _build_flex(group.node_tree, plan, objects)
            return group.outputs['Flex Rules']

        # One framed section per input of the main output, top down in its socket order.
        stack = layout.Stack(tree, 0, 1200)
        entries = []
        with stack.section('Models & Eyes'):
            for row in parts.models:
                with stack.item():
                    entry = _node(tree, 'SourceIOModelEntryNode', (300, 0), entry_name=row.name,
                                  directive='MODEL')
                    tree.links.new(geometry(row), entry.inputs['Geometry'])
                    entries.append(entry.outputs['Model'])
            for row, material, centre, side in eyes:
                with stack.item():
                    entry = _node(tree, 'SourceIOModelEntryNode', (300, 0), entry_name=row.entry_name,
                                  directive='MODEL')
                    tree.links.new(geometry(MeshRow(row.obj.name, row.entry_name, 'EYE')), entry.inputs['Geometry'])
                    origin, diameter, z_angle, iris = eyeball_values(settings, row, centre, side)
                    eyeball = _node(tree, 'SourceIOEyeballNode', (0, -330), eyeball_name=side,
                                    bone=row.eye_bone, position=origin, diameter=diameter, z_angle=z_angle,
                                    iris_size=iris / diameter)
                    eyeball.armature, eyeball.material = settings.rig, material
                    tree.links.new(eyeball.outputs['Eyeball'], entry.inputs['Eyeballs'])
                    entries.append(entry.outputs['Model'])
        _link_in_order(tree, entries, output.inputs['Models'])

        vmts = {}
        with stack.section('Materials'):
            for material in used:
                with stack.item():
                    vmts[material] = _build_material(tree, material_rows[material], file_names[material],
                                                     settings.material_dir, 0).outputs['Material']
        _link_in_order(tree, list(vmts.values()), output.inputs['Materials'])

        groups = []
        hidden = {group.name for group in settings.bodygroups if group.hidden}
        with stack.section('Bodygroups'):
            for name, choices, blank in parts.bodygroups:
                with stack.item():
                    group = _node(tree, 'SourceIOPropBodygroupNode', (300, 0), bodygroup_name=name)
                    first = blank and name in hidden  # SFM shows the first choice by default
                    sockets = [geometry(row, -320 * (index + first)) for index, row in enumerate(choices)]
                    if blank:
                        off = _node(tree, 'SourceIOPropBlankNode', (0, 0 if first else -320 * len(choices)))
                        sockets.insert(0 if first else len(sockets), off.outputs['Blank'])
                    _link_in_order(tree, sockets, group.inputs['Choices'])
                    groups.append(group.outputs['Bodygroup'])
        _link_in_order(tree, groups, output.inputs['Bodygroups'])

        with stack.section('Flexes'):
            if flex.rules:
                with stack.item():
                    tree.links.new(flex_group(flex, (900, 0)), output.inputs['Flex Rules'])

        renames = None
        with stack.section('Bone Renames'):
            if settings.bone_table is not None:
                with stack.item():
                    renames = _node(tree, 'SourceIOBoneRenameNode', (900, 0), table=settings.bone_table)
                tree.links.new(renames.outputs['Bone names'], output.inputs['Bone names'])

        with stack.section('IK Rig'):
            if sfm_rig:  # Detect bones puts its chain nodes to its left
                with stack.item():
                    _build_sfm_rig(tree, settings.rig, sfm_rig, output.inputs['SFM rig'], 0)

        helper_sockets, chain_sockets = [], []
        with stack.section('Procedural & Jiggle Bones'):
            for recipe in helpers:
                with stack.item():
                    helper_sockets.append((recipe, _build_helper(tree, settings.rig, recipe)))
            for row, recipes in jiggles:  # one row per chain, its bones left to right
                with stack.item():
                    chain_sockets.append((recipes, _build_jiggle_chain(tree, settings.rig, row, recipes)))
        _link_in_order(tree, [socket for _, socket in helper_sockets]
                       + [socket for _, sockets in chain_sockets for socket in sockets],
                       output.inputs['Procedural bones'])
        apply_output_settings(output, settings)  # last: sets values on the eye nodes too
        top, bottom = stack.finish()
        output.location.y = (top + bottom + layout.height(output)) / 2  # level with the frames' middle

        # Bonemergeable pieces right of the lane, below the main output, sharing its material,
        # helper and jiggle nodes; one row each: mesh, entry (flexes above it), piece output.
        pieces_stack = layout.Stack(tree, output.location.y - layout.height(output) - 300, 2800, width=0)
        with pieces_stack.section('Bonemergeable Models'):
            for row, plan in pieces:
                with pieces_stack.item():
                    obj = row.obj
                    piece = _node(tree, 'SourceIOPropModelNode', (2500, 0),
                                  name=f'SFM piece {default_entry_name(obj.name)}', geometry_format='DMX',
                                  compiled_preview_ambient_occlusion=True, fit_weight_poses=128)
                    piece[PIECE_TAG] = obj.name
                    entry = _node(tree, 'SourceIOModelEntryNode', (2200, 0),
                                  entry_name=default_entry_name(obj.name), directive='MODEL')
                    mesh = geometry(MeshRow(obj.name, row.entry_name, 'BODYGROUP'))
                    mesh.node.location.x = 1900
                    tree.links.new(mesh, entry.inputs['Geometry'])
                    tree.links.new(entry.outputs['Model'], piece.inputs['Models'])
                    own = dict.fromkeys(slot.material for slot in obj.material_slots if slot.material)
                    _link_in_order(tree, [vmts[material] for material in own], piece.inputs['Materials'])
                    if plan.rules:
                        tree.links.new(flex_group(plan, (2200, 300)), piece.inputs['Flex Rules'])
                    bones = weighted_bones(obj)
                    _link_in_order(tree, [socket for recipe, socket in helper_sockets if recipe.bone in bones]
                                   + [socket for recipes, sockets in chain_sockets
                                      if any(recipe.bone in bones for recipe in recipes) for socket in sockets],
                                   piece.inputs['Procedural bones'])
                    if renames is not None:
                        tree.links.new(renames.outputs['Bone names'], piece.inputs['Bone names'])
                    apply_piece_settings(piece, output)
        pieces_stack.finish()
        layout.route(tree, stack, [output, *piece_outputs(tree)])
        for node in tree.nodes:  # new nodes start selected: the tree opens with none
            node.select = False
    tree[STALE_TAG] = json.dumps(part_signatures(settings))  # for the Build panel's warning
    return tree


class SCB_OT_Build(bpy.types.Operator):
    """Create (or replace) the SourceIO node tree from the lists above"""
    bl_idname = 'sio_character.build'
    bl_label = 'Build Nodes'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return sourceio_available() and sourceio_current()

    def invoke(self, context, event):
        from . import links  # it imports this module
        settings = context.scene.sio_character
        tree = settings.tree if settings.tree is not None and settings.tree.get(chains.TREE_TAG) else None
        edited = sum(1 for row in settings.materials if row.node_overrides or tree is not None and row.mat is not None
                     and links.custom_chains(row, chains.material_nodes(tree, row.mat)))
        edited += sum(1 for row in settings.jiggle_chains if row.node_edited)
        if edited:
            return context.window_manager.invoke_confirm(
                self, event, message=f'{edited} materials or jiggle chains have edits made in the nodes; '
                                     'Build Nodes replaces them')
        return self.execute(context)

    def execute(self, context):
        from . import links, sync  # they import this module
        try:
            build_tree(context.scene)
        except PlanError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        settings = context.scene.sio_character
        for row in settings.materials:  # the new nodes hold the panel's values, not the edits
            links.clear_overrides(row)
        for row in settings.jiggle_chains:
            row.node_edited = False
        sync.snapshot(settings)  # the new nodes are the panel's: nothing to sync
        plan = scene_flex_plan(settings)
        self.report({'INFO'}, f'Built: {plan.slider_count} sliders, '
                              f'{flex_controller_count(settings, plan)} flex controllers')
        return {'FINISHED'}


classes = (SCB_OT_Build,)
