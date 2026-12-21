"""3D Viewport sidebar tab *Source Materials*: edits the VMT nodes of a SourceIO model tree in place.

Not tied to Scan or Build: the tree is the data, so it works on any SourceIO model tree, Build's
included. It edits what a VMT node holds (phong, rim light, surface values), the light warp and
phong warp chains (Color Ramp → VTF Output, Color Ramps → Phong Warp → VTF Output; it adds and
removes them), and the texture sources simple enough to show on their own (an image, a solid
color, PBR to Phong). Anything else feeding a texture (math nodes and the like) is left to the
graph. Build's Materials panel rebuilds a material's nodes from its own settings when those
change, replacing edits made here."""

from pathlib import PurePosixPath

import bpy

from .build import (LIGHTWARP_SIZE, OUTPUT_NODE_NAME, TREE_TYPE, _color_ramp, _drop_unused_ramps, _node,
                    _phong_warp, _untagged, new_lightwarp, new_warp_ramp, warp_ramp_location)
from . import chains, hlmv_preview, phong_preview
from .derive import PHONG_WARP_SIZE
from .phong_warp_presets import ITEMS as PHONG_WARP_PRESETS, preset_data
from .ui import _ramp_data, _set_ramp, _split

MODEL_OUTPUT = 'SourceIOPropModelNode'
VTF_OUTPUT = 'SourceIOVTFOutputNode'
COLOR_RAMP = 'SourceIOColorRampNode'
PHONG_WARP = 'SourceIOPhongWarpNode'
LIGHT_WARP_INPUT, PHONG_WARP_INPUT = 'Light warp texture', 'Phong warp texture'
#: Texture sources the Textures section draws with the source node's own controls.
SIMPLE_SOURCES = ('SourceIOImageSourceNode', 'SourceIOExternalTextureNode', 'SourceIOSolidColorNode',
                  COLOR_RAMP)
#: VMT node values Copy and Paste carry.
MATERIAL_PROPS = ('phong', 'phong_exponent', 'phong_boost', 'phong_tint', 'phong_fresnel_enabled',
                  'phong_fresnel_ranges', 'phong_albedo_tint', 'rimlight', 'rimlight_boost',
                  'rimlight_exponent', 'rim_mask', 'ambient_occlusion', 'ambient_occlusion_tint',
                  'halflambert', 'color', 'blend_tint_by_base_alpha')
#: Surface values the Surface section shows, where the node has them.
SURFACE_PROPS = ('color', 'blend_tint_by_base_alpha', 'halflambert', 'translucent', 'alphatest',
                 'alphatest_reference', 'nocull', 'selfillum')
#: VTF Output settings of the warp textures, as Build writes them (lookups: no wrap, no mipmaps).
WARP_VTF = {'img_format': 'BGR888', 'generate_mipmaps': False, 'clamp_s': True, 'clamp_t': True}


def is_vmt(node):
    return hasattr(node, 'vmt_path') and node.bl_idname.endswith('VMTNode')


def _is_model_tree(_editor, tree):
    return tree.bl_idname == TREE_TYPE


class SCB_MaterialEditor(bpy.types.PropertyGroup):
    """The tree the Source Materials tab edits and its active VMT node."""
    tree: bpy.props.PointerProperty(
        name='Tree', type=bpy.types.NodeTree, poll=_is_model_tree,
        description='SourceIO model tree whose materials to edit; empty: the one Build made')
    node_index: bpy.props.IntProperty(name='Material', default=-1)


def editor_tree(context):
    """The tree the tab edits: the one picked, else Build's."""
    editor = context.scene.sio_material_editor
    if editor.tree is not None:
        return editor.tree
    settings = getattr(context.scene, 'sio_character', None)
    return settings.tree if settings is not None else None


def active_vmt(context):
    tree = editor_tree(context)
    index = context.scene.sio_material_editor.node_index
    if tree is None or not 0 <= index < len(tree.nodes):
        return None
    node = tree.nodes[index]
    return node if is_vmt(node) else None


def model_output(tree):
    """The tree's model output: Build's, else the first one."""
    outputs = [node for node in tree.nodes if node.bl_idname == MODEL_OUTPUT]
    return next((node for node in outputs if node.name == OUTPUT_NODE_NAME), outputs[0] if outputs else None)


def feeding(socket):
    """The node linked into ``socket``, or ``None``."""
    return socket.links[0].from_node if socket is not None and socket.is_linked else None


def vtf_source(vmt, label):
    """``(VTF Output, its texture source)`` feeding ``vmt``'s texture input ``label``; the VTF
    Output is ``None`` when something else feeds it."""
    # shortcut: reroutes between nodes read as custom chains; follow them if graphs use them
    vtf = feeding(vmt.inputs.get(label))
    if vtf is None or vtf.bl_idname != VTF_OUTPUT:
        return None, None
    return vtf, feeding(vtf.inputs['Texture'])


def vtf_name(vmt, suffix):
    """A texture path next to ``vmt``'s VMT: ``models/x/mat.vmt`` → ``models/x/mat<suffix>.vtf``."""
    return f'{PurePosixPath(vmt.vmt_path.replace(chr(92), "/")).with_suffix("")}{suffix}.vtf'


def _upstream(node):
    found, stack = set(), [node]
    while stack:
        for socket in stack.pop().inputs:
            for link in socket.links:
                if link.from_node not in found:
                    found.add(link.from_node)
                    stack.append(link.from_node)
    return found


def remove_chain(vmt, label):
    """Unlink ``vmt``'s texture input ``label`` and delete the nodes feeding it that feed nothing else."""
    head = feeding(vmt.inputs.get(label))
    if head is None:
        return
    tree = vmt.id_data
    doomed = {head} | _upstream(head)
    while True:
        kept = {node for node in doomed for socket in node.outputs for link in socket.links
                if link.to_node not in doomed and not (node == head and link.to_node == vmt)}
        if not kept:
            break
        for node in kept:
            doomed -= {node} | _upstream(node)
    if head not in doomed:  # it feeds something else too: only unlink it
        tree.links.remove(vmt.inputs[label].links[0])
        return
    for node in doomed:
        tree.nodes.remove(node)
    _drop_unused_ramps()


def _tagger(vmt):
    """``tag(node, role)`` for nodes made for ``vmt``: :func:`chains.tag` in a tree Build tagged
    (they become the material's linked chains), else nothing."""
    if vmt.id_data.get(chains.TREE_TAG) and vmt.mat is not None:
        name = vmt.mat.name
        return lambda node, role: chains.tag(node, name, role)
    return _untagged


def _vtf_node(vmt, texture, suffix, offset_y, tag, role):
    """VTF Output of ``texture`` (a texture output) into the matching warp input of ``vmt``."""
    tree = vmt.id_data
    vtf = tag(_node(tree, VTF_OUTPUT, (vmt.location.x - 300, vmt.location.y + offset_y),
                    vtf_name=vtf_name(vmt, suffix), **WARP_VTF), role)
    tree.links.new(texture, vtf.inputs['Texture'])
    return vtf


def add_light_warp(vmt, data=None):
    """Light warp chain: a Color Ramp at half value (Source doubles the texel), Source's own falloff
    unless ``data`` (:func:`ui._ramp_data`) gives the ramp, into ``$lightwarptexture``."""
    remove_chain(vmt, LIGHT_WARP_INPUT)
    name, tag = vmt.mat.name if vmt.mat else vmt.name, _tagger(vmt)
    ramp = tag(_color_ramp(vmt.id_data, new_lightwarp(f'{name}_lightwarp'), LIGHTWARP_SIZE,
                           (vmt.location.x - 600, vmt.location.y - 840), scale=0.5), 'lightwarp_ramp')
    if data is not None:
        _set_ramp(ramp.ramp.color_ramp, data)
    vtf = _vtf_node(vmt, ramp.outputs['texture'], '_lightwarp', -840, tag, 'lightwarp_vtf')
    vmt.id_data.links.new(vtf.outputs['VTF'], vmt.inputs[LIGHT_WARP_INPUT])


def add_phong_warp(vmt, rows=None):
    """Phong warp chain from ``rows`` (``[(fresnel, ramp data)]``; white at 0 and 1 by default):
    a Color Ramp per row into a Phong Warp, into ``$phongwarptexture``."""
    remove_chain(vmt, PHONG_WARP_INPUT)
    name, tag = vmt.mat.name if vmt.mat else vmt.name, _tagger(vmt)
    ramps = []
    for fresnel, data in rows or ((0.0, None), (1.0, None)):
        texture = new_warp_ramp(f'{name}_phongwarp')
        if data is not None:
            _set_ramp(texture.color_ramp, data)
        ramps.append((fresnel, texture))
    warp = _phong_warp(vmt.id_data, ramps, (vmt.location.x - 600, vmt.location.y - 1120), tag)
    vtf = _vtf_node(vmt, warp, '_phongwarp', -1120, tag, 'phongwarp_vtf')
    vmt.id_data.links.new(vtf.outputs['VTF'], vmt.inputs[PHONG_WARP_INPUT])


def warp_rows(warp):
    """``[(index, Fresnel socket, Color Ramp node or None)]`` of a Phong Warp node, 1-based."""
    return [(index, warp.inputs[f'Fresnel {index}'], ramp if ramp is not None and ramp.bl_idname == COLOR_RAMP
             else None)
            for index in range(1, warp.ramp_count + 1)
            for ramp in (feeding(warp.inputs[f'Ramp {index}']),)]


def light_warp_data(vmt):
    _, source = vtf_source(vmt, LIGHT_WARP_INPUT)
    return _ramp_data(source.ramp.color_ramp) if source is not None and source.bl_idname == COLOR_RAMP \
        and source.ramp is not None else None


def phong_warp_data(vmt):
    _, warp = vtf_source(vmt, PHONG_WARP_INPUT)
    if warp is None or warp.bl_idname != PHONG_WARP:
        return None
    return [(socket.default_value, _ramp_data(ramp.ramp.color_ramp))
            for _, socket, ramp in warp_rows(warp) if ramp is not None and ramp.ramp is not None]


def _redraw(context):
    for area in context.screen.areas if context.screen else ():
        if area.type in ('VIEW_3D', 'NODE_EDITOR'):
            area.tag_redraw()


class _EditOperator:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return active_vmt(context) is not None


class SCB_OT_MaterialLightWarp(_EditOperator, bpy.types.Operator):
    """Add a light warp (a color ramp that replaces the diffuse falloff, starting as Source's
    own), or remove it and the nodes making it"""
    bl_idname = 'sio_material.light_warp'
    bl_label = 'Light Warp'

    enable: bpy.props.BoolProperty()

    @classmethod
    def poll(cls, context):
        vmt = active_vmt(context)
        return vmt is not None and vmt.inputs.get(LIGHT_WARP_INPUT) is not None

    def execute(self, context):
        vmt = active_vmt(context)
        add_light_warp(vmt) if self.enable else remove_chain(vmt, LIGHT_WARP_INPUT)
        return {'FINISHED'}


class SCB_OT_MaterialPhongWarp(_EditOperator, bpy.types.Operator):
    """Add a phong warp (color ramps that shape and color the highlight by view angle, starting
    white: no change), or remove it and the nodes making it"""
    bl_idname = 'sio_material.phong_warp'
    bl_label = 'Phong Warp'

    enable: bpy.props.BoolProperty()

    @classmethod
    def poll(cls, context):
        vmt = active_vmt(context)
        return vmt is not None and vmt.inputs.get(PHONG_WARP_INPUT) is not None

    def execute(self, context):
        vmt = active_vmt(context)
        add_phong_warp(vmt) if self.enable else remove_chain(vmt, PHONG_WARP_INPUT)
        return {'FINISHED'}


class SCB_OT_MaterialPhongWarpPreset(_EditOperator, bpy.types.Operator):
    """Replace the active material's Phong Warp ramps and Fresnel ranges"""
    bl_idname = 'sio_material.phong_warp_preset'
    bl_label = 'Phong Warp Preset'

    preset: bpy.props.EnumProperty(items=PHONG_WARP_PRESETS)

    @classmethod
    def poll(cls, context):
        return SCB_OT_MaterialPhongWarp.poll(context)

    def execute(self, context):
        vmt = active_vmt(context)
        ranges, rows = preset_data(self.preset)
        add_phong_warp(vmt, rows)
        vmt.phong = vmt.phong_fresnel_enabled = True
        vmt.phong_fresnel_ranges = ranges
        _redraw(context)
        return {'FINISHED'}


def _active_warp(context):
    vmt = active_vmt(context)
    _, warp = vtf_source(vmt, PHONG_WARP_INPUT) if vmt is not None else (None, None)
    return warp if warp is not None and warp.bl_idname == PHONG_WARP else None


class SCB_OT_MaterialWarpAdd(_EditOperator, bpy.types.Operator):
    """Add a phong warp ramp in the middle of the widest view angle gap, a copy of the nearest one"""
    bl_idname = 'sio_material.phong_warp_add'
    bl_label = 'Add Phong Warp Ramp'

    @classmethod
    def poll(cls, context):
        warp = _active_warp(context)
        return warp is not None and warp.ramp_count < warp.bl_rna.properties['ramp_count'].hard_max

    def execute(self, context):
        warp = _active_warp(context)
        rows = warp_rows(warp)
        stops = [0.0] + sorted(socket.default_value for _, socket, _ in rows) + [1.0]
        low, high = max(zip(stops, stops[1:]), key=lambda gap: gap[1] - gap[0])
        fresnel = (low + high) / 2.0
        nearest = min((row for row in rows if row[2] is not None and row[2].ramp is not None),
                      key=lambda row: abs(row[1].default_value - fresnel), default=None)
        tree = warp.id_data
        ramp = _color_ramp(tree, None, (PHONG_WARP_SIZE[0], 1),
                           warp_ramp_location(tuple(warp.location), warp.ramp_count + 1))
        if chains.MATERIAL_TAG in warp:  # a linked chain's: the ramp is part of it
            chains.tag(ramp, warp[chains.MATERIAL_TAG], 'phongwarp_ramp')
        if nearest is not None:
            _set_ramp(ramp.ramp.color_ramp, _ramp_data(nearest[2].ramp.color_ramp))
        else:
            for element in ramp.ramp.color_ramp.elements:
                element.color = (1.0, 1.0, 1.0, 1.0)
        warp.ramp_count += 1
        tree.links.new(ramp.outputs['texture'], warp.inputs[f'Ramp {warp.ramp_count}'])
        warp.inputs[f'Fresnel {warp.ramp_count}'].default_value = fresnel
        return {'FINISHED'}


class SCB_OT_MaterialWarpRemove(_EditOperator, bpy.types.Operator):
    """Remove this phong warp ramp"""
    bl_idname = 'sio_material.phong_warp_remove'
    bl_label = 'Remove Phong Warp Ramp'

    index: bpy.props.IntProperty()

    @classmethod
    def poll(cls, context):
        warp = _active_warp(context)
        return warp is not None and warp.ramp_count > 1

    def execute(self, context):
        warp = _active_warp(context)
        tree = warp.id_data
        removed = feeding(warp.inputs[f'Ramp {self.index}'])
        kept = [(feeding(warp.inputs[f'Ramp {i}']) and warp.inputs[f'Ramp {i}'].links[0].from_socket,
                 warp.inputs[f'Fresnel {i}'].default_value)
                for i in range(1, warp.ramp_count + 1) if i != self.index]
        for i in range(1, warp.ramp_count + 1):
            for link in list(warp.inputs[f'Ramp {i}'].links):
                tree.links.remove(link)
        warp.ramp_count -= 1  # Ramp/Fresnel pairs are positional: put the others back in order
        for i, (source, fresnel) in enumerate(kept, 1):
            if source:
                tree.links.new(source, warp.inputs[f'Ramp {i}'])
            warp.inputs[f'Fresnel {i}'].default_value = fresnel
        if removed is not None and not any(socket.links for socket in removed.outputs):
            tree.nodes.remove(removed)
            _drop_unused_ramps()
        return {'FINISHED'}


#: Settings copied with the copy button: values, light warp ramp and phong warp rows as data.
_copied = None


class SCB_OT_MaterialCopy(_EditOperator, bpy.types.Operator):
    """Copy this material's phong, rim light, surface values and warp ramps"""
    bl_idname = 'sio_material.copy'
    bl_label = 'Copy Material Settings'
    bl_options = set()

    def execute(self, context):
        global _copied
        vmt = active_vmt(context)
        values = {name: getattr(vmt, name) for name in MATERIAL_PROPS if hasattr(vmt, name)}
        _copied = {'values': {name: tuple(v) if hasattr(v, '__len__') else v for name, v in values.items()},
                   'light': light_warp_data(vmt), 'warp': phong_warp_data(vmt),
                   'source': vmt.mat.name if vmt.mat else vmt.name}
        self.report({'INFO'}, f'Copied the settings of {_copied["source"]}')
        return {'FINISHED'}


class SCB_OT_MaterialPaste(_EditOperator, bpy.types.Operator):
    """Paste the copied material settings onto this material, warp ramps included"""
    bl_idname = 'sio_material.paste'
    bl_label = 'Paste Material Settings'

    @classmethod
    def poll(cls, context):
        return _copied is not None and active_vmt(context) is not None

    def execute(self, context):
        vmt = active_vmt(context)
        for name, value in _copied['values'].items():
            if hasattr(vmt, name):
                setattr(vmt, name, value)
        for label, data, add in ((LIGHT_WARP_INPUT, _copied['light'], add_light_warp),
                                 (PHONG_WARP_INPUT, _copied['warp'], add_phong_warp)):
            if vmt.inputs.get(label) is None:
                continue
            if data is None:
                remove_chain(vmt, label)
            else:
                add(vmt, data)
        return {'FINISHED'}


class SCB_OT_MaterialPreview(bpy.types.Operator):
    """Show the tree's compiled model in the 3D view with SFM's own shaders (SourceIO's Show
    compiled model); edits here update it live. Press again to turn it off"""
    bl_idname = 'sio_material.preview'
    bl_label = 'Preview Compiled Model'

    @classmethod
    def poll(cls, context):
        tree = editor_tree(context)
        return tree is not None and model_output(tree) is not None

    def execute(self, context):
        output = model_output(editor_tree(context))
        output.show_compiled_preview = not output.show_compiled_preview
        if output.show_compiled_preview and output.compiled_preview_error:
            self.report({'ERROR'}, output.compiled_preview_error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SCB_UL_vmt_nodes(bpy.types.UIList):
    """The tree's VMT nodes: Blender material (or node name) and shader."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        row = layout.row(align=True)
        row.label(text=item.mat.name if item.mat else item.name, icon='MATERIAL')
        row.label(text=item.bl_label.removeprefix('VMT '))

    def filter_items(self, context, data, propname):
        nodes = getattr(data, propname)
        flags = [self.bitflag_filter_item if is_vmt(node) else 0 for node in nodes]
        return flags, []


def _missing_input(layout, vmt, label, title):
    """Note that ``vmt`` was saved before SourceIO gave it input ``label``; True when it was."""
    if vmt.inputs.get(label) is not None:
        return False
    row = layout.row()
    row.active = False
    row.label(text=f'{title}: this VMT node has no {label} input; update SourceIO and open the file again',
              icon='INFO')
    return True


def _draw_source(context, layout, label, source):
    """A texture input's source with its own controls when it's simple, else a note."""
    box = layout.box()
    box.label(text=label, icon='TEXTURE')
    if source is None:
        box.label(text='Not a VTF Output: edit it in the graph', icon='INFO')
    elif source.bl_idname in SIMPLE_SOURCES:
        source.draw_buttons(context, box)
    elif source.bl_idname == 'SourceIOPBRToPhongNode':
        box.label(text='PBR to Phong (phong mask in the alpha)')
        source.draw_buttons(context, box)
        for socket in source.inputs:
            inner = feeding(socket)
            if inner is None and hasattr(socket, 'default_value'):
                box.prop(socket, 'default_value', text=socket.name)
            elif inner is not None and inner.bl_idname in SIMPLE_SOURCES:
                sub = box.box()
                sub.label(text=socket.name)
                inner.draw_buttons(context, sub)
            elif inner is not None:
                box.label(text=f'{socket.name}: from {inner.bl_label} (graph)')
    else:
        box.label(text=f'Built from nodes ({source.bl_label}): edit it in the graph', icon='NODETREE')


class SCB_PT_material_editor(bpy.types.Panel):
    """Edit the VMT nodes of a SourceIO model tree."""
    bl_label = 'Source Materials'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Source Materials'

    def draw(self, context):
        layout = self.layout
        editor = context.scene.sio_material_editor
        layout.prop(editor, 'tree')
        tree = editor_tree(context)
        if tree is None:
            layout.label(text='Pick a SourceIO model tree (or Build one)', icon='INFO')
            return
        layout.template_list('SCB_UL_vmt_nodes', '', tree, 'nodes', editor, 'node_index', rows=6)
        output = model_output(tree)
        if output is not None:
            layout.operator('sio_material.preview', icon='HIDE_OFF', depress=output.show_compiled_preview)
            if output.compiled_preview_error:
                layout.label(text=output.compiled_preview_error, icon='ERROR')
        vmt = active_vmt(context)
        if vmt is None:
            layout.label(text='Select a material above')
            return
        row = layout.row(align=True)
        row.prop(vmt, 'mat', text='')
        row.operator('sio_material.copy', text='', icon='COPYDOWN')
        row.operator('sio_material.paste', text='', icon='PASTEDOWN')
        layout.prop(vmt, 'vmt_path', text='VMT')
        self._draw_textures(context, layout, vmt)
        if hasattr(vmt, 'phong') and vmt.inputs.get('Phong exponent texture') is not None:
            self._draw_phong(context, layout, vmt, output)
        self._draw_surface(layout, vmt)

    @staticmethod
    def _draw_textures(context, layout, vmt):
        header, body = layout.panel('sio_material_textures', default_closed=False)
        header.label(text='Textures')
        if body is None:
            return
        linked = [socket for socket in vmt.inputs if socket.is_linked
                  and socket.name not in (LIGHT_WARP_INPUT, PHONG_WARP_INPUT)]
        if not linked:
            body.label(text='No textures linked')
        for socket in linked:
            vtf, source = vtf_source(vmt, socket.name)
            _draw_source(context, body, socket.name, source if vtf is not None else None)

    @staticmethod
    def _draw_phong(context, layout, vmt, output):
        header, panel = layout.panel('sio_material_phong', default_closed=False)
        header.prop(vmt, 'phong', text='Phong')
        if panel is not None:
            panel.active = vmt.phong
            col = _split(panel)
            exponent_texture = vmt.inputs['Phong exponent texture'].is_linked
            if exponent_texture:
                col.label(text='$phongexponent: from the exponent texture')
                col.prop(vmt, 'phong_albedo_tint')
            else:
                col.prop(vmt, 'phong_exponent')
            for name in ('phong_boost', 'phong_tint', 'phong_fresnel_enabled'):
                col.prop(vmt, name)
            if vmt.phong_fresnel_enabled:
                col.prop(vmt, 'phong_fresnel_ranges')
            sphere = hlmv_preview.vmt_icon(vmt, output) if output is not None else None
            if sphere is not None:
                box = panel.box().row()
                box.alignment = 'CENTER'
                box.template_icon(icon_value=sphere, scale=6.0)
        header, panel = layout.panel('sio_material_rim', default_closed=False)
        header.active = vmt.phong
        header.prop(vmt, 'rimlight', text='Rim Light')
        if panel is not None:
            panel.active = vmt.phong and vmt.rimlight
            col = _split(panel)
            for name in ('rimlight_boost', 'rimlight_exponent'):
                col.prop(vmt, name)
            if vmt.inputs['Phong exponent texture'].is_linked:
                col.prop(vmt, 'rim_mask')
        if vmt.bl_idname == 'SourceIOVertexLitGenericVMTNode' and hasattr(vmt, 'ambient_occlusion'):
            header, panel = layout.panel('sio_material_ao', default_closed=False)
            header.label(text='Ambient Occlusion')
            if panel is not None:
                col = _split(panel)
                col.prop(vmt, 'ambient_occlusion', slider=True)
                if 'ambient_occlusion_tint' in vmt.bl_rna.properties:
                    col.prop(vmt, 'ambient_occlusion_tint')
        SCB_PT_material_editor._draw_light_warp(layout, vmt)
        SCB_PT_material_editor._draw_phong_warp(layout, vmt)

    @staticmethod
    def _draw_light_warp(layout, vmt):
        if _missing_input(layout, vmt, LIGHT_WARP_INPUT, 'Light Warp'):
            return
        linked = vmt.inputs[LIGHT_WARP_INPUT].is_linked
        header, panel = layout.panel('sio_material_lightwarp', default_closed=not linked)
        header.active = vmt.phong
        header.operator('sio_material.light_warp', text='Light Warp', depress=linked,
                        icon='CHECKBOX_HLT' if linked else 'CHECKBOX_DEHLT', emboss=False).enable = not linked
        if panel is None or not linked:
            return
        _, source = vtf_source(vmt, LIGHT_WARP_INPUT)
        if source is not None and source.bl_idname == COLOR_RAMP and source.ramp is not None:
            panel.template_color_ramp(source.ramp, 'color_ramp', expand=True)
            panel.prop(source, 'scale')
        else:
            panel.label(text='Made by other nodes: edit it in the graph', icon='NODETREE')

    @staticmethod
    def _draw_phong_warp(layout, vmt):
        if _missing_input(layout, vmt, PHONG_WARP_INPUT, 'Phong Warp'):
            return
        linked = vmt.inputs[PHONG_WARP_INPUT].is_linked
        header, panel = layout.panel('sio_material_phongwarp', default_closed=not linked)
        toggle = header.row()
        toggle.active = vmt.phong
        toggle.operator('sio_material.phong_warp', text='Phong Warp', depress=linked,
                        icon='CHECKBOX_HLT' if linked else 'CHECKBOX_DEHLT', emboss=False).enable = not linked
        header.operator_menu_enum('sio_material.phong_warp_preset', 'preset', text='Presets')
        if panel is None or not linked:
            return
        _, warp = vtf_source(vmt, PHONG_WARP_INPUT)
        if warp is None or warp.bl_idname != PHONG_WARP:
            panel.label(text='Made by other nodes: edit it in the graph', icon='NODETREE')
            return
        strip = panel.box().row()
        strip.alignment = 'CENTER'
        strip.template_icon(icon_value=phong_preview.graph_warp_icon(warp), scale=6.0)
        # By view angle, top to bottom like the texture; remove takes the socket's index.
        for index, socket, ramp in sorted(warp_rows(warp), key=lambda row: row[1].default_value):
            box = panel.box()
            line = box.row(align=True)
            line.prop(socket, 'default_value', text='View Angle', slider=True)
            line.operator('sio_material.phong_warp_remove', text='', icon='X').index = index
            if ramp is not None and ramp.ramp is not None:
                box.template_color_ramp(ramp.ramp, 'color_ramp', expand=True)
            else:
                box.label(text='Made by other nodes: edit it in the graph', icon='NODETREE')
        panel.operator('sio_material.phong_warp_add', text='Add Ramp', icon='ADD')

    @staticmethod
    def _draw_surface(layout, vmt):
        header, panel = layout.panel('sio_material_surface', default_closed=True)
        header.label(text='Surface')
        if panel is None:
            return
        col = _split(panel)
        for name in SURFACE_PROPS:
            if hasattr(vmt, name) and (name != 'alphatest_reference' or vmt.alphatest):
                col.prop(vmt, name)


classes = (SCB_MaterialEditor, SCB_OT_MaterialLightWarp, SCB_OT_MaterialPhongWarp, SCB_OT_MaterialPhongWarpPreset,
           SCB_OT_MaterialWarpAdd, SCB_OT_MaterialWarpRemove, SCB_OT_MaterialCopy, SCB_OT_MaterialPaste,
           SCB_OT_MaterialPreview, SCB_UL_vmt_nodes, SCB_PT_material_editor)


def register():
    bpy.types.Scene.sio_material_editor = bpy.props.PointerProperty(type=SCB_MaterialEditor)


def unregister():
    del bpy.types.Scene.sio_material_editor
