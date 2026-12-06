"""Preview Source Materials: SourceIO's compiled model in the 3D view (its *Show compiled model*,
rendered by SFM's shaders through HLMV), with the materials following the Materials panel live.

A timer compares each material's settings with the last ones it saw. Once an edit has settled
(unchanged for one tick) the material's nodes in the generated tree are rebuilt from the panel
(:func:`build.rebuild_material`), and the compiled model's material slot gets the tree's VMT with
its textures encoded from the tree in memory (only the ones whose nodes changed), not the files of
the last compile. Edits made in the tree's VMT nodes reach the viewport through SourceIO's own sync;
the textures stay the live ones. Meshes, bones, flexes and new materials need a compile.

shortcut: reads SourceIO's compiled preview internals (``compiled_preview._previews``, a preview's
``viewer`` and ``graph_vmts``); ask REDxEYE for a public hook when SourceIO changes them."""

from pathlib import Path, PurePosixPath

import bpy
import numpy as np

from .build import OUTPUT_NODE_NAME, apply_output_settings, material_vmt, rebuild_material
from .scan import phong_sources
from .sourceio_api import sourceio_module

#: Seconds between looks at the panel while the preview is on.
POLL = 0.3

_state = {}


def _compiled():
    return sourceio_module('ui.export_nodes.compiled_preview')


def model_file(settings):
    """The compiled model the preview shows: the model path under the game root."""
    return Path(bpy.path.abspath(settings.game_root)) / settings.model_path


def unavailable(settings):
    """Why Preview Source Materials can't start, or ``''`` when it can."""
    if settings.tree is None or OUTPUT_NODE_NAME not in settings.tree.nodes:
        return 'Build the nodes and compile the model first'
    compiled = _compiled()
    if compiled is None or not hasattr(compiled, 'show_compiled_preview'):
        return 'Update SourceIO: it has no compiled model preview'
    if not settings.game_root or not model_file(settings).is_file():
        return f'Compile the model first: no {settings.model_path} in the game root yet'
    return ''


def preview(settings):
    """SourceIO's compiled preview of the generated tree, or ``None`` when it isn't on."""
    compiled = _compiled()
    if compiled is None or settings.tree is None:
        return None
    return getattr(compiled, '_previews', {}).get((settings.tree.name, OUTPUT_NODE_NAME))


def _value(value):
    """A property value as something hashable that changes when what it shows does."""
    if isinstance(value, bpy.types.Image):
        return ('image', value.name, tuple(value.size), value.filepath, value.is_dirty)
    if isinstance(value, bpy.types.Texture):
        ramp = getattr(value, 'color_ramp', None)
        return ('ramp', value.name, None if ramp is None else
                (ramp.interpolation, tuple((e.position, tuple(e.color)) for e in ramp.elements)))
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, (tuple, list)):
        return tuple(_value(item) for item in value)
    if hasattr(value, '__len__') and not isinstance(value, str):
        return tuple(value)
    return value


def _rna_values(item):
    """Every RNA property of ``item`` (collections item by item) through :func:`_value`."""
    values = []
    for prop in item.bl_rna.properties:
        if prop.identifier == 'rna_type':
            continue
        value = getattr(item, prop.identifier)
        values.append(tuple(_rna_values(entry) for entry in value) if prop.type == 'COLLECTION'
                      else _value(value))
    return tuple(values)


def _row_signature(row):
    """What the material's export is made from: the row's settings and where its roughness and
    metalness come from (the Blender material)."""
    return _rna_values(row), _value(tuple(phong_sources(row).values()))


def _node_signature(node):
    """A node and everything upstream of it: changes when the texture it makes would."""
    parts = [node.bl_idname]
    for prop in node.bl_rna.properties:
        if prop.is_runtime:  # the node class's own settings, not Blender's (location, name…)
            parts.append((prop.identifier, _value(getattr(node, prop.identifier))))
    for socket in node.inputs:
        if socket.is_linked:
            link = socket.links[0]
            parts.append((socket.identifier, link.from_socket.identifier, _node_signature(link.from_node)))
        elif hasattr(socket, 'default_value'):
            parts.append((socket.identifier, _value(socket.default_value)))
    return tuple(parts)


def _texture(vtf, name, studiomdl):
    """The texture VTF Output node ``vtf`` makes, in memory. Its pixels as the export has them,
    left uncompressed (DXT encoding took 2/3 of a 4K normal map's 7.6 s); a VTF Output that
    converts to sRGB (*Linear space* off) is encoded as the export does."""
    build_graph = sourceio_module('ui.export_nodes.build_graph')
    if not vtf.linear_space and not vtf.is_normal:
        data = build_graph.GraphResolver()(vtf.outputs['VTF']).artifact.data
        return studiomdl.Texture.from_vtf_bytes(data, name=name)
    resolver = build_graph.GraphResolver()
    pixels = resolver(vtf.inputs['Texture'].links[0].from_socket)
    if hasattr(pixels, 'bake'):  # a generated texture: at its own size, as VTF Output bakes it
        pixels = pixels.bake()
    pixels = np.asarray(resolver.pixels_for(pixels), np.float32)
    if pixels.ndim == 2:
        pixels = np.repeat(pixels[..., None], 3, axis=2)
    if pixels.shape[2] == 3:
        pixels = np.concatenate((pixels, np.ones(pixels.shape[:2] + (1,), np.float32)), axis=2)
    return studiomdl.Texture.from_pixels(np.ascontiguousarray(pixels[::-1]), name=name, srgb=False,
                                         normal=vtf.is_normal, clamp_s=vtf.clamp_s, clamp_t=vtf.clamp_t,
                                         mipmaps=vtf.generate_mipmaps)  # Blender's rows run bottom up


def _textures(vmt, material, studiomdl):
    """``{VMT parameter: Texture}`` made in memory from ``vmt``'s VTF Output nodes, for the
    parameters ``material`` (the VMT parsed) names them in; unchanged ones from the cache."""
    named = {str(value).replace('\\', '/').casefold(): key for key, value in material.items()
             if isinstance(value, str)}
    textures = {}
    for socket in vmt.inputs:
        node = socket.links[0].from_node if socket.is_linked else None
        if node is None or node.bl_idname != 'SourceIOVTFOutputNode' or not node.inputs['Texture'].is_linked:
            continue
        name = node.vtf_name.replace('\\', '/')
        name = name[:-4] if name.casefold().endswith('.vtf') else name
        key = named.get(name.casefold())
        if key is None:
            continue
        signature = _node_signature(node)
        cached = _state['textures'].get(name)
        if cached is None or cached[0] != signature:
            cached = _state['textures'][name] = (signature, _texture(node, name, studiomdl))
        textures[key] = cached[1]
    return textures


def _push(settings, current, vmt):
    """Give the compiled model's slot of ``vmt``'s material the tree's VMT and live textures."""
    compiled = _compiled()
    build_graph = sourceio_module('ui.export_nodes.build_graph')
    output = settings.tree.nodes[OUTPUT_NODE_NAME]
    stem = PurePosixPath(vmt.vmt_path).stem.casefold()
    try:
        text = build_graph.graph_vmts(output).get(stem)
        if text is None:
            return
        studiomdl = compiled.builtin_studiomdl()
        for index, slot in enumerate(current.viewer.materials()):
            if slot['name'].replace('\\', '/').rsplit('/', 1)[-1].casefold() != stem:
                continue
            material = studiomdl.Material.from_vmt(text, name=slot['name'], path=slot['vmt'] or None)
            material.update(_textures(vmt, material, studiomdl))
            current.viewer.set_material(index, material)
            current.graph_vmts[index] = text  # SourceIO's sync then leaves it until the tree changes
            _state['pushed'][index] = (text, vmt.mat.name)
    except (build_graph.GraphBuildError, ValueError, RuntimeError) as exc:
        output.compiled_preview_error = f'Live material {vmt.mat.name}: {exc}'
        return
    current.revision += 1
    compiled._redraw()


def tick():
    """One look at the panel (see the module docstring); returns the seconds to the next."""
    scene = getattr(bpy.context, 'scene', None)
    settings = getattr(scene, 'sio_character', None)
    current = preview(settings) if settings is not None else None
    if current is None:
        _state.clear()
        return POLL * 2
    rows = [row for row in settings.materials if row.mat is not None]
    if _state.get('preview') is not current:  # just turned on: the compiled materials as they are
        _state.clear()
        _state.update(preview=current, seen={row.mat.name: _row_signature(row) for row in rows},
                      pending={}, pushed={}, textures={})
        return POLL
    for row in rows:
        name, signature = row.mat.name, _row_signature(row)
        if signature == _state['seen'].get(name):
            _state['pending'].pop(name, None)
        elif _state['pending'].get(name) != signature:
            _state['pending'][name] = signature  # still changing: wait for it to settle
        else:
            _state['seen'][name] = signature
            del _state['pending'][name]
            vmt = rebuild_material(settings, row)
            if vmt is not None:
                _push(settings, current, vmt)
    # A VMT node edited by hand: SourceIO's sync binds the tree's text with the compiled
    # textures; put the live ones back on top.
    for index, (text, name) in list(_state['pushed'].items()):
        if current.graph_vmts.get(index) != text:
            vmt = material_vmt(settings.tree, bpy.data.materials.get(name))
            if vmt is None:
                del _state['pushed'][index]
            else:
                _push(settings, current, vmt)
    return POLL


def _timer():
    try:
        return tick()
    except Exception as exc:  # the preview must not stop for good on one bad state
        print(f'SourceIO UI: live material preview: {exc}')
        _state.clear()
        return POLL * 2


class SCB_OT_PreviewMaterials(bpy.types.Operator):
    """Show the compiled model in the 3D view with SFM's own shaders (SourceIO's Show compiled
    model): the material settings here update it live. Press again to turn it off"""
    bl_idname = 'sio_character.preview_materials'
    bl_label = 'Preview Source Materials'

    @classmethod
    def poll(cls, context):
        settings = context.scene.sio_character
        return preview(settings) is not None or not unavailable(settings)

    @classmethod
    def description(cls, context, properties):
        reason = unavailable(context.scene.sio_character)
        return reason or cls.__doc__

    def execute(self, context):
        settings = context.scene.sio_character
        output = settings.tree.nodes[OUTPUT_NODE_NAME]
        if output.show_compiled_preview:
            output.show_compiled_preview = False
            return {'FINISHED'}
        apply_output_settings(output, settings)  # edits made after Build apply
        output.show_compiled_preview = True
        if output.compiled_preview_error:
            self.report({'ERROR'}, output.compiled_preview_error)
            return {'CANCELLED'}
        return {'FINISHED'}


classes = (SCB_OT_PreviewMaterials,)


def register():
    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _state.clear()
