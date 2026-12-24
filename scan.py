"""Scene → editable rows: which meshes, which materials, which textures."""

import re
from collections import Counter, namedtuple
from itertools import chain, count

import bpy
import numpy as np

from .eyes import SPHERE_TAG, holds_both_eyes
from .flex_plan import MeshShapes
from .model_plan import default_entry_name
from .selection import quietly
from .weights import missing_weights

# "eye" as a word, but not eye lashes/brows/lids/liner/shadow.
_EYE = re.compile(r'(?i)(^|[_.\s])eye(ball)?s?'
                  r'(?![_.\s]*(lash|brow|lid|liner|shadow))([_.\s]|$)|^eyeball')
# Nodes that change colors, so "first image" is only an approximation.
_ADJUSTING = {'MIX', 'MIX_RGB', 'VALTORGB', 'MATH', 'HUE_SAT',
              'BRIGHTCONTRAST', 'CURVE_RGB'}


def _armature_of(obj):
    for modifier in obj.modifiers:
        if modifier.type == 'ARMATURE' and modifier.object is not None:
            return modifier.object
    if obj.parent is not None and obj.parent.type == 'ARMATURE':
        return obj.parent
    return None


def detect_rig(scene):
    """The armature in the most meshes' Armature modifiers of ``scene``, or ``None``."""
    counts = Counter()
    for obj in scene.objects:
        if obj.type != 'MESH':
            continue
        rigs = {m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object is not None}
        counts.update(rig for rig in rigs if rig.type == 'ARMATURE')
    return counts.most_common(1)[0][0] if counts else None


def _is_eye(material):
    return material is not None and bool(_EYE.search(material.name))


def _default_shader(material):
    # Teeth materials too: SFM renders the Teeth shader broken.
    return 'EYES' if _is_eye(material) else 'VERTEXLIT'


def _upstream(socket, groups=(), seen=None, feeding=None):
    """Nodes feeding ``socket`` depth-first, looking inside node groups.

    Image Texture inputs are not followed: they carry coordinates, not color. Each input socket
    is walked once per group nesting (``seen``): layered graphs (Ucupaint) share branches, and
    walking them once per path grew exponentially. Links come from one map per tree
    (``feeding``), as ``socket.links`` scans every link of the tree on each call.
    """
    if seen is None:
        seen, feeding = set(), {}
    key = (socket.as_pointer(), *(group.as_pointer() for group in groups))
    if key in seen:
        return
    seen.add(key)
    tree = socket.id_data
    links = feeding.get(tree.as_pointer())
    if links is None:
        links = feeding[tree.as_pointer()] = {}
        for link in tree.links:
            links.setdefault(link.to_socket.as_pointer(), []).append(link)
        for found in links.values():  # socket.links' order: multi-input links last-first
            found.sort(key=lambda link: link.multi_input_sort_id, reverse=True)
    for link in links.get(socket.as_pointer(), ()):
        if link.is_muted:
            continue
        node = link.from_node
        if node.type == 'REROUTE':
            yield from _upstream(node.inputs[0], groups, seen, feeding)
        elif node.type == 'GROUP' and node.node_tree is not None:
            yield node
            output = next((n for n in node.node_tree.nodes
                           if n.type == 'GROUP_OUTPUT' and n.is_active_output), None)
            inner = output and next((s for s in output.inputs if s.identifier
                                     == link.from_socket.identifier), None)
            if inner is not None:
                yield from _upstream(inner, groups + (node,), seen, feeding)
        elif node.type == 'GROUP_INPUT':
            if groups:
                outer = next((s for s in groups[-1].inputs if s.identifier
                              == link.from_socket.identifier), None)
                if outer is not None:
                    yield from _upstream(outer, groups[:-1], seen, feeding)
        else:
            yield node
            if node.type != 'TEX_IMAGE':
                for child in node.inputs:
                    yield from _upstream(child, groups, seen, feeding)


def _principled(material):
    tree = material.node_tree
    if tree is None:
        return None
    return next((n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)


def _images(nodes):
    """Distinct images of the Image Texture nodes, in the order first reached (Separate/Combine
    Color reaches the same image once per channel)."""
    return list(dict.fromkeys(n.image for n in nodes if n.type == 'TEX_IMAGE' and n.image is not None))


def trace_base(material):
    """``(image, color, needs_check)`` for the material's base color.

    ``needs_check`` means the export can't match what Blender shows: several
    images, color-changing nodes, or a linked color that isn't a plain RGB
    node.
    """
    principled = _principled(material)
    if principled is None:
        return None, tuple(material.diffuse_color), False
    socket = principled.inputs['Base Color']
    if not socket.is_linked:
        return None, tuple(socket.default_value), False
    nodes = list(_upstream(socket))
    images = _images(nodes)
    source = socket.links[0].from_node
    if not images and source.type == 'RGB':
        return None, tuple(source.outputs[0].default_value), False
    needs_check = (len(images) != 1 or any(n.type in _ADJUSTING for n in nodes))
    return images[0] if images else None, tuple(socket.default_value), needs_check


def trace_specular(material):
    """``(f0, tint)`` of the material's non-metal reflection: Schlick F0 from the Principled IOR,
    times 2 × Specular IOR Level (0.5 leaves it, 1 doubles it, as Cycles does), and the linear
    Specular Tint. Linked inputs count with their own value; 0.04 and white without a
    Principled BSDF."""
    principled = _principled(material)
    if principled is None:
        return 0.04, (1.0, 1.0, 1.0)
    ior = principled.inputs['IOR'].default_value
    f0 = ((ior - 1.0) / (ior + 1.0)) ** 2 * 2.0 * principled.inputs['Specular IOR Level'].default_value
    return min(max(f0, 0.0), 1.0), tuple(principled.inputs['Specular Tint'].default_value[:3])


def trace_normal(material):
    """``(image, flip_green)`` for the material's normal map."""
    principled = _principled(material)
    if principled is None:
        return None, False
    nodes = list(_upstream(principled.inputs['Normal']))
    images = _images(nodes)
    if not images:
        return None, False
    types = {n.type for n in nodes}
    directx = ({'SEPARATE_COLOR', 'COMBINE_COLOR'} <= types
               or 'directx' in images[0].name.lower())
    return images[0], not directx


def normal_layered(material):
    """The normal is more than one normal map image: several images, color or Bump nodes, or
    a linked normal without an image, so the exported normal map can't match Blender."""
    principled = _principled(material)
    if principled is None or not principled.inputs['Normal'].is_linked:
        return False
    nodes = list(_upstream(principled.inputs['Normal']))
    return len(_images(nodes)) != 1 or any(n.type in _ADJUSTING or n.type == 'BUMP' for n in nodes)


_CHANNELS = {'Red': 'R', 'Green': 'G', 'Blue': 'B'}


def _source(socket):
    """The output socket feeding ``socket`` through reroutes, or ``None`` (unlinked or muted)."""
    while socket.is_linked and not socket.links[0].is_muted:
        source = socket.links[0].from_socket
        if source.node.type != 'REROUTE':
            return source
        socket = source.node.inputs[0]
    return None


def trace_scalar(material, name):
    """``(image, channel, value, layered)`` for the Principled input ``name`` (Roughness,
    Metallic): an Image Texture (``'R'``, or ``'A'`` from its Alpha) or one channel of it through
    Separate Color, else the input's value. ``layered``: something else feeds it (node groups,
    math, several images), so only a bake can match Blender."""
    principled = _principled(material)
    if principled is None:
        return None, 'R', {'Roughness': 0.5}.get(name, 0.0), False  # Principled's defaults
    socket = principled.inputs[name]
    value = float(socket.default_value)
    source = _source(socket)
    if source is None:
        return None, 'R', value, False
    node = source.node
    if node.type == 'TEX_IMAGE' and node.image is not None:
        return node.image, 'A' if source.name == 'Alpha' else 'R', value, False
    if node.type == 'SEPARATE_COLOR' and node.mode == 'RGB' and source.name in _CHANNELS:
        image_out = _source(node.inputs[0])
        if (image_out is not None and image_out.node.type == 'TEX_IMAGE'
                and image_out.node.image is not None and image_out.name == 'Color'):
            return image_out.node.image, _CHANNELS[source.name], value, False
    return None, 'R', value, True


#: A roughness or metalness source: an image ``channel`` (``image`` set) or the material's
#: ``value``, and the row's export-only ``offset``, added to the value or every texel
#: (:func:`shifted`) wherever the export reads them.
Source = namedtuple('Source', 'image channel value offset')


def shifted(samples, offset):
    """Roughness or metalness ``samples`` with the row's ``offset``, as the export reads them."""
    return np.clip(np.asarray(samples, np.float32) + offset, 0.0, 1.0)


def phong_sources(row):
    """``{'Roughness': Source, 'Metalness': Source}`` feeding PBR to Phong: the row's baked
    image while the input is still layered, else what :func:`trace_scalar` finds (an image
    channel or a value), with the row's offsets (the Roughness and Metallic sliders; the
    material itself is never changed). A bake left over from before the input was flattened
    is ignored."""
    sources = {}
    for label, name, baked, offset in (('Roughness', 'Roughness', row.roughness_image, row.roughness_offset),
                                       ('Metalness', 'Metallic', row.metallic_image, row.metallic_offset)):
        image, channel, value, layered = trace_scalar(row.mat, name)
        if baked is not None and layered:
            image, channel = baked, 'R'
        sources[label] = Source(image, channel, value, offset)
    return sources


#: Metal highlight tint from a solid base color: base ** this (linear). The owner's reference
#: gold, base #FFD67A, was tuned to $phongtint [1 0.57 0.14]; 1.2 gives [1 0.62 0.14].
METAL_TINT_POWER = 1.2


def drop_textures(textures):
    """Delete the ramp ``textures`` (phong warp rows' Blend textures) nothing uses any more."""
    for texture in textures:
        if texture is not None and texture.users == 0:
            bpy.data.textures.remove(texture)


def drop_warp_rows(row):
    """Delete the row's phong warp rows and their ramps."""
    ramps = [warp_row.ramp for warp_row in row.phong_warp_rows]
    row.phong_warp_rows.clear()
    drop_textures(ramps)


def clear_phong_warp(row):
    """Untick the row's phong warp and delete its ramps."""
    row.use_phong_warp = False
    drop_warp_rows(row)


def init_phong(row):
    """The row's starting VMT values from its material, once (``phong_initialized``); the user
    edits them afterwards. From the mean metalness m: ``$phongexponent`` 0 on metal (from the
    roughness, through the exponent texture) and 1 on non-metal (one broad sheen),
    ``$phongboost`` 1 → 15 and ``$rimlightboost`` 1 → 10 with m (from the owner's gold and
    cloth tuned in SFM). ``$phongtint``: uniform metal on a solid color gets that color^1.2,
    non-metal its Specular Tint, the rest white (metal then takes ``$phongalbedotint``). The
    phong warp: metal gets it ticked with the warp it exports as ramps (``build.set_default_warp``,
    the reference gold's on full metal), non-metal unticked and empty."""
    image, channel, value, offset = phong_sources(row)['Metalness']
    if image is None:
        metal = float(shifted(value, offset))
    else:
        pixels = np.empty(len(image.pixels), np.float32)
        image.pixels.foreach_get(pixels)
        metal = float(shifted(pixels['RGBA'.index(channel)::4], offset).mean())
    row.phong_exponent = 0.0 if metal > 0.0 else 1.0
    row.phong_boost = 1.0 + 14.0 * metal
    row.rimlight_boost = 1.0 + 9.0 * metal
    if metal <= 0.0:
        row.phong_tint = trace_specular(row.mat)[1]
    elif image is None and row.base_image is None:
        tint = np.array(row.base_color[:3]) ** METAL_TINT_POWER
        row.phong_tint = tuple(1.0 + (tint - 1.0) * metal)
    else:
        row.phong_tint = (1.0, 1.0, 1.0)
    if metal > 0.0:
        from .build import set_default_warp  # build imports this module
        set_default_warp(row)
        row.use_phong_warp = True
    else:
        clear_phong_warp(row)
    row.phong_initialized = True


def needs_bake(material):
    """Some channel the export reads can't be read as one image: base color, normal,
    roughness or metallic."""
    return (trace_base(material)[2] or normal_layered(material)
            or any(trace_scalar(material, name)[3] for name in ('Roughness', 'Metallic')))


def _default_roles(objects, static=False):
    """MODEL for the body with most shape keys and any head; EYE for meshes made
    only of eye materials; SKIP for other meshes with eye materials (merged eyes).
    ``static`` (no rig, a prop): every mesh is MODEL."""
    def keys(obj):
        return len(obj.data.shape_keys.key_blocks) if obj.data.shape_keys else 0

    bodies = [obj for obj in objects if 'body' in obj.name.lower()]
    body = max(bodies, key=keys) if bodies else None
    roles = {}
    for obj in objects:
        eyes = [_is_eye(slot.material) for slot in obj.material_slots if slot.material]
        if static:
            roles[obj] = 'MODEL'
        elif eyes and all(eyes):
            roles[obj] = 'EYE'
        elif any(eyes):
            roles[obj] = 'SKIP'
        elif obj is body or 'head' in obj.name.lower():
            roles[obj] = 'MODEL'
        else:
            roles[obj] = 'BODYGROUP'
    return roles


def remove_bodygroup(settings, index):
    """Delete bodygroup ``index``; the Bodygroups list keeps the same one selected."""
    settings.bodygroups.remove(index)
    selected = settings.bodygroup_index - (index < settings.bodygroup_index)
    settings.bodygroup_index = max(min(selected, len(settings.bodygroups) - 1), 0)


def leave_bodygroup(settings, obj):
    """Take ``obj`` out of its bodygroup; a group left empty is deleted.
    Returns the deleted group's index, or ``None``."""
    for index, group in enumerate(settings.bodygroups):
        choice = next((i for i, c in enumerate(group.choices) if c.obj == obj), None)
        if choice is None:
            continue
        group.choices.remove(choice)
        group.choice_index = max(min(group.choice_index, len(group.choices) - 1), 0)
        if group.choices:
            return None
        remove_bodygroup(settings, index)
        return index
    return None


def unique_bodygroup_name(settings, base) -> str:
    """``base``, or ``base_1``, ``base_2``… when a bodygroup has the name."""
    names = {group.name for group in settings.bodygroups}
    return next(name for name in chain([base], (f'{base}_{i}' for i in count(1)))
                if name not in names)


def assign_to_bodygroup(settings, rows, index) -> int:
    """Move ``rows``' meshes to the end of bodygroup ``index``, in order;
    returns how many moved (meshes already there stay)."""
    moved = 0
    for row in rows:
        if any(choice.obj == row.obj for choice in settings.bodygroups[index].choices):
            continue
        deleted = leave_bodygroup(settings, row.obj)
        index -= deleted is not None and deleted < index
        join_bodygroup(settings, row, settings.bodygroups[index])
        moved += 1
    return moved


def split_into_own_bodygroup(settings, row):
    """Move ``row``'s mesh into a new bodygroup named after it (made unique)."""
    leave_bodygroup(settings, row.obj)
    name = unique_bodygroup_name(settings, bodygroup_name(row))
    group = settings.bodygroups.add()
    group.name = name
    join_bodygroup(settings, row, group)


def bodygroup_name(row) -> str:
    """Name of the bodygroup a row starts in: its QC name, else its object's."""
    return row.entry_name or default_entry_name(row.obj.name)


def join_bodygroup(settings, row, group=None):
    """Append ``row``'s mesh to ``group``; by default the group named after the
    row, created when missing (Blank from a 0.4.0 row's old ``blank`` value)."""
    groups = settings.bodygroups
    name = bodygroup_name(row)
    if group is None:
        group = next((g for g in groups if g.name == name), None)
    if group is None:
        group = groups.add()
        group.name, group.blank = name, bool(row.get('blank', True))
    group.choices.add().obj = row.obj


@quietly()  # its index clamps don't touch the viewport selection
def scan_scene(scene) -> list[str]:
    """Refresh ``scene.sio_character`` rows from the scene, keeping user edits; returns the flexes it
    unticked because their shape keys move nothing."""
    settings = scene.sio_character
    if settings.rig is None:
        settings.rig = detect_rig(scene)
    rig = settings.rig
    # No rig: a static prop, every mesh in the scene.
    objects = [obj for obj in scene.objects  # Place Eyeballs' spheres sit on the rig but aren't meshes of it
               if obj.type == 'MESH' and SPHERE_TAG not in obj and (rig is None or _armature_of(obj) == rig)]

    _remove_meshes(settings, [i for i, row in enumerate(settings.meshes) if row.obj not in objects])

    # Bodygroups, before new rows join theirs: every $bodygroup mesh is in
    # exactly one, and none is empty. Group the meshes in none by their row
    # name (0.4.0 files keep their grouping this way).
    grouped = {choice.obj for group in settings.bodygroups for choice in group.choices}
    for row in settings.meshes:
        if row.role == 'BODYGROUP' and row.obj not in grouped:
            join_bodygroup(settings, row)

    known = {row.obj for row in settings.meshes}
    roles = _default_roles(objects, static=rig is None)
    for obj in objects:
        if obj not in known:
            row = settings.meshes.add()
            row.obj, row.entry_name = obj, default_entry_name(obj.name)
            row.role = roles[obj]  # after the name: a $bodygroup joins the group named after it
    for row in settings.meshes:
        row.missing_weights = len(missing_weights(row.obj, rig))
        row.both_eyes = row.role == 'EYE' and holds_both_eyes(row.obj)

    materials = list(dict.fromkeys(slot.material for obj in objects
                                   for slot in obj.material_slots if slot.material))
    for index in reversed(range(len(settings.materials))):
        if settings.materials[index].mat not in materials:
            settings.materials.remove(index)
    known = {row.mat for row in settings.materials}
    for row in settings.materials:
        if row.shader not in row.bl_rna.properties['shader'].enum_items:
            row.shader = 'VERTEXLIT'  # Teeth, removed (broken in SFM), in an older file
        row.needs_check = needs_bake(row.mat)  # also flags rows scanned before roughness counted
    for material in materials:
        if material in known:
            continue
        row = settings.materials.add()
        row.mat = material
        row.base_image, row.base_color, _ = trace_base(material)
        row.needs_check = needs_bake(material)
        row.normal_image, row.flip_green = trace_normal(material)
        row.shader = _default_shader(material)  # after tracing: Eyes moves the image to iris
    for row in settings.materials:
        if not row.phong_initialized:  # new rows, and rows from before these values existed
            init_phong(row)
    from .flex_rows import refresh, untick_static_flexes  # it imports this module
    refresh(settings)
    return untick_static_flexes(settings)


def _remove_meshes(settings, indices):
    """Remove the mesh rows at ``indices`` (ascending), keeping the same row selected. Then drop
    bodygroup choices whose object left or is no longer $bodygroup (0.5.0 kept them greyed) and
    delete emptied groups."""
    for index in reversed(indices):
        settings.meshes.remove(index)
    selected = settings.mesh_index - sum(index < settings.mesh_index for index in indices)
    settings.mesh_index = max(min(selected, len(settings.meshes) - 1), 0)
    switchable = {row.obj for row in settings.meshes if row.role == 'BODYGROUP'}
    for group_index in reversed(range(len(settings.bodygroups))):
        group = settings.bodygroups[group_index]
        for index in reversed(range(len(group.choices))):
            if group.choices[index].obj not in switchable:
                group.choices.remove(index)
        if not group.choices:
            remove_bodygroup(settings, group_index)
        else:
            group.choice_index = min(group.choice_index, len(group.choices) - 1)


@quietly()
def drop_deleted(scene):
    """Remove the Models rows (and bodygroup choices) of meshes deleted from ``scene``, as
    ``depsgraph_update_post`` sees them go. Returns whether any went."""
    settings = getattr(scene, 'sio_character', None)
    if settings is None:
        return False
    gone = [index for index, row in enumerate(settings.meshes)
            if row.obj is None or row.obj.name not in scene.objects]
    if gone:
        _remove_meshes(settings, gone)
    return bool(gone)


def mesh_shapes(rows):
    """Shape keys of every non-skipped row, as :class:`MeshShapes`."""
    result = []
    for row in rows:
        keys = row.obj.data.shape_keys if row.obj and row.role != 'SKIP' else None
        if keys is not None and len(keys.key_blocks) > 1:
            result.append(MeshShapes(row.obj.name, tuple(
                (key.name, key.mute) for key in keys.key_blocks[1:])))
    return result


class SCB_OT_Scan(bpy.types.Operator):
    """Find the model's meshes and materials (keeps your edits): the meshes on the rig, or every mesh
    when there is no rig (a static prop)"""
    bl_idname = 'sio_character.scan'
    bl_label = 'Scan Scene'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        unticked = scan_scene(context.scene)
        settings = context.scene.sio_character
        if not settings.meshes:
            self.report({'WARNING'}, 'No meshes found')
        else:
            self.report({'INFO'}, f'{len(settings.meshes)} meshes, {len(settings.materials)} materials'
                                  + ('' if settings.rig else ' (no rig: static prop)')
                                  + (f'; unticked {len(unticked)} flexes that move nothing: {", ".join(unticked)}'
                                     if unticked else ''))
        return {'FINISHED'}


classes = (SCB_OT_Scan,)
