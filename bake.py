"""Layered material textures (Ucupaint and other node stacks) baked into the images the export uses.

The export takes one image per channel; a material made of layers has many. Baking renders the
material's own result into one image per layered channel: Base Color, Roughness and Metallic
through an emission copy of the material (exact values, as the iris bake does) and the normal as a
tangent-space Normal bake. Everything runs on temporary copies in a temporary scene, so the user's
data is unchanged.
"""

import bmesh
import bpy
import numpy as np

from .eyes import _emit_base_colour, _rest_pose, fill_outside
from .build import EYE_SHADERS
from .scan import _images, _principled, _upstream, normal_layered, trace_base, trace_scalar

#: Custom property marking images this add-on baked (the only ones it rewrites).
BAKE_TAG = 'sio_bake'
#: Bake size when no image feeds the channel (colour nodes only).
DEFAULT_SIZE = 1024


def _channel_size(material, socket_name):
    """Largest image feeding the Principled input ``socket_name``, else :data:`DEFAULT_SIZE`."""
    images = _images(_upstream(_principled(material).inputs[socket_name]))
    return max((max(image.size) for image in images), default=0) or DEFAULT_SIZE


def _emit_input(material, name):
    """Rewire ``material`` (a temporary copy) to emit what feeds its Principled input ``name``
    (a grey value for Roughness and Metallic). A Math node takes the value first: emitting a
    colour or vector source straight would keep its channels (a vector through a group's
    float socket stays a vector), while the Principled input reads their average."""
    tree = material.node_tree
    output = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output)
    value = tree.nodes.new('ShaderNodeMath')
    value.operation, value.use_clamp = 'ADD', False
    value.inputs[1].default_value = 0.0
    tree.links.new(_principled(material).inputs[name].links[0].from_socket, value.inputs[0])
    emission = tree.nodes.new('ShaderNodeEmission')
    tree.links.new(value.outputs['Value'], emission.inputs['Color'])
    tree.links.new(emission.outputs['Emission'], output.inputs['Surface'])


#: Layered scalar channels: (Principled input, row image property, baked image suffix).
_SCALARS = (('Roughness', 'roughness_image', '_baked_rough'),
            ('Metallic', 'metallic_image', '_baked_metal'))


def _bake_image(current, name, size, non_color):
    """``current`` when this add-on baked it (resized to ``size``), else a new image; never the
    user's. Returns ``(image, created)``."""
    if current is not None and current.get(BAKE_TAG):
        if tuple(current.size) != (size, size):
            current.scale(size, size)
        return current, False
    image = bpy.data.images.new(name, size, size)
    image[BAKE_TAG] = True
    if non_color:
        image.colorspace_settings.name = 'Non-Color'
    return image, True


def bake_device():
    """``'GPU'`` when Cycles' preferences have a GPU backend with an enabled GPU device, else
    ``'CPU'``; whatever the scene's own Device setting. Cycles itself falls back to the CPU when
    that GPU is gone (an eGPU unplugged since)."""
    addon = bpy.context.preferences.addons.get('cycles')
    prefs = addon.preferences if addon else None
    if prefs is None or prefs.compute_device_type == 'NONE':
        return 'CPU'
    prefs.refresh_devices()
    return 'GPU' if any(device.use and device.type != 'CPU' for device in prefs.devices) else 'CPU'


def _uses(obj, material):
    """Some face of ``obj`` has ``material`` (a slot alone doesn't count)."""
    slots = [index for index, slot in enumerate(obj.material_slots) if slot.material == material]
    if not slots:
        return False
    indices = np.empty(len(obj.data.polygons), dtype=np.int32)
    obj.data.polygons.foreach_get('material_index', indices)
    return bool(np.isin(indices, slots).any())


def _exported_users(settings, material):
    """Exported meshes (role not Skip) with faces using ``material``; raises ``RuntimeError``
    without one or for one without UVs."""
    objects = [row.obj for row in settings.meshes
               if row.obj is not None and row.role != 'SKIP' and _uses(row.obj, material)]
    if not objects:
        raise RuntimeError(f'No exported mesh uses {material.name}')
    for obj in objects:
        if not obj.data.uv_layers:
            raise RuntimeError(f'{obj.name} has no UV map to bake {material.name} into')
    return objects


def _material_faces(obj, mesh, material):
    """Reduce ``mesh`` (a copy of ``obj``) to the faces with ``material``, all on slot 0, with
    only its render UV map, named ``UVMap`` so the copies join onto one map."""
    keep = {index for index, slot in enumerate(obj.material_slots) if slot.material == material}
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.delete(bm, geom=[face for face in bm.faces if face.material_index not in keep],
                     context='FACES')
    for face in bm.faces:
        face.material_index = 0
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.clear()
    for name in [layer.name for layer in mesh.uv_layers if not layer.active_render]:
        mesh.uv_layers.remove(mesh.uv_layers[name])
    mesh.uv_layers[0].name = 'UVMap'


def _join(scene, objects):
    """``objects`` (temporary, in ``scene``) joined into the first: Cycles sets up a bake once
    per object, about 10 s at 4K for even a few faces. Join keeps custom normals."""
    if len(objects) > 1:
        with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0],
                                       active_object=objects[0], selected_objects=objects,
                                       selected_editable_objects=objects):
            bpy.ops.object.join()
    return objects[:1]


def _bake(scene, objects, material, image, kind, label):
    """Cycles-bake ``kind`` of ``material`` (a temporary copy) on ``objects`` into ``image``;
    ``label`` names it in the System Console (``'body_female: normal'``).

    The image starts fully transparent and is baked with no margin. Afterwards every pixel no face
    covers takes the colour of the nearest baked one (:func:`eyes.fill_outside`, as the iris bake
    does), so seams and the space between UV islands carry the surface colour, not a margin and
    black.
    """
    width, height = image.size
    print(f'SourceIO UI: baking {label} ({width}×{height}) on {_device_name()}', flush=True)
    node = material.node_tree.nodes.new('ShaderNodeTexImage')
    node.image = image
    material.node_tree.nodes.active = node
    for obj in objects:
        if obj.data.materials:
            obj.data.materials[0] = material
        else:
            obj.data.materials.append(material)
    image.pixels.foreach_set(np.zeros(width * height * 4, dtype=np.float32))
    view_layer = scene.view_layers[0]
    with bpy.context.temp_override(scene=scene, view_layer=view_layer, object=objects[0],
                                   active_object=objects[0], selected_objects=objects,
                                   selected_editable_objects=objects):
        bpy.ops.object.bake(type=kind, margin=0, use_clear=False, target='IMAGE_TEXTURES')
    pixels = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    image.pixels.foreach_set(fill_outside(pixels, width))  # bake images are square (_bake_image)
    print(f'SourceIO UI: baked {label}', flush=True)


def _device_name():
    return 'the GPU' if bake_device() == 'GPU' else 'the CPU'


def bake_material(scene, row):
    """Bake the layered channels of a material row and make them its textures.

    Base Color when it is layered (``trace_base``), the normal when it is layered
    (:func:`scan.normal_layered`; Blender bakes OpenGL normals, so Flip green is turned on), and
    Roughness / Metallic when they are layered (:func:`scan.trace_scalar`; they feed PBR to Phong).
    Bakes on the exported meshes using the material, at rest pose with modifiers applied, into
    packed images ``<material>_baked`` / ``_baked_n`` / ``_baked_rough`` / ``_baked_metal`` sized
    like the largest layer. Raises ``RuntimeError`` without a mesh to bake on; nothing is left
    behind on failure.
    """
    settings, material = scene.sio_character, row.mat
    base, normal = trace_base(material)[2], normal_layered(material)
    scalars = [item for item in _SCALARS if trace_scalar(material, item[0])[3]]
    if not (base or normal or scalars):
        raise RuntimeError(f'{material.name} has no layered colour, normal, roughness or metallic to bake')
    objects = _exported_users(settings, material)
    created, meshes, temp_objects, copies, baked = [], [], [], [], {}
    bake_scene = None
    try:
        with _rest_pose(settings.rig):
            depsgraph = bpy.context.evaluated_depsgraph_get()
            for obj in objects:
                meshes.append(bpy.data.meshes.new_from_object(obj.evaluated_get(depsgraph)))
                _material_faces(obj, meshes[-1], material)
        bake_scene = bpy.data.scenes.new('sio_material_bake')
        bake_scene.render.engine = 'CYCLES'
        bake_scene.cycles.samples = 1
        bake_scene.cycles.device = bake_device()
        for obj, mesh in zip(objects, meshes):
            temp = bpy.data.objects.new(f'sio_bake_{obj.name}', mesh)
            temp.matrix_world = obj.matrix_world
            bake_scene.collection.objects.link(temp)
            temp_objects.append(temp)
        temp_objects = _join(bake_scene, temp_objects)
        if base:
            image, new = _bake_image(row.base_image, f'{material.name}_baked',
                                     _channel_size(material, 'Base Color'), non_color=False)
            created += [image] if new else []
            copies.append(material.copy())
            _emit_base_colour(copies[-1])
            _bake(bake_scene, temp_objects, copies[-1], image, 'EMIT', f'{material.name}: base colour')
            baked['base_image'] = image
        if normal:
            image, new = _bake_image(row.normal_image, f'{material.name}_baked_n',
                                     _channel_size(material, 'Normal'), non_color=True)
            created += [image] if new else []
            copies.append(material.copy())
            _bake(bake_scene, temp_objects, copies[-1], image, 'NORMAL', f'{material.name}: normal')
            baked['normal_image'] = image
        for socket_name, attribute, suffix in scalars:
            image, new = _bake_image(getattr(row, attribute), material.name + suffix,
                                     _channel_size(material, socket_name), non_color=True)
            created += [image] if new else []
            copies.append(material.copy())
            _emit_input(copies[-1], socket_name)
            _bake(bake_scene, temp_objects, copies[-1], image, 'EMIT',
                  f'{material.name}: {socket_name.lower()}')
            baked[attribute] = image
    except Exception:
        for image in created:
            bpy.data.images.remove(image)
        raise
    finally:
        if bake_scene is not None:
            bpy.data.scenes.remove(bake_scene)
        for temp in temp_objects:
            bpy.data.objects.remove(temp)
        for mesh in meshes:
            bpy.data.meshes.remove(mesh)
        for copy in copies:
            bpy.data.materials.remove(copy)
    for attribute, image in baked.items():
        image.pack()
        setattr(row, attribute, image)
    if normal:
        row.flip_green = True


def is_baked(row):
    """The row's textures come from :func:`bake_material`."""
    return any(image is not None and image.get(BAKE_TAG)
               for image in (row.base_image, row.normal_image, row.roughness_image,
                             row.metallic_image))


def layered_rows(settings):
    """Material rows flagged as layered (several images or colour changes), eye materials aside
    (their iris is baked in the Eyes panel)."""
    return [row for row in settings.materials
            if row.mat is not None and row.needs_check and row.shader not in EYE_SHADERS]


class SCB_OT_BakeMaterial(bpy.types.Operator):
    """Bake the material's layered colour, normal, roughness and metallic into the textures the
    export uses (saves the file first; press again after editing the layers)"""
    bl_idname = 'sio_character.bake_material'
    bl_label = 'Bake textures'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()

    def execute(self, context):
        settings = context.scene.sio_character
        row = next((r for r in settings.materials if r.mat is not None and r.mat.name == self.material_name),
                   None)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        if bpy.data.filepath:
            bpy.ops.wm.save_mainfile()  # baking runs Cycles: keep the work safe
        try:
            bake_material(context.scene, row)
        except Exception as exc:  # report any failure in the UI; the bake cleans up after itself
            self.report({'ERROR'}, f'Bake failed: {exc}')
            return {'CANCELLED'}
        self.report({'INFO'}, f'Baked {row.mat.name}')
        return {'FINISHED'}


def _bake_all_plan(settings):
    """``(rows to bake, skipped rows)``: layered rows an exported mesh uses, and the others."""
    rows, skipped = [], []
    for row in layered_rows(settings):
        used = any(r.obj is not None and r.role != 'SKIP' and _uses(r.obj, row.mat)
                   for r in settings.meshes)
        (rows if used else skipped).append(row)
    return rows, skipped


def _bake_all_message(done, skipped):
    message = f'Baked {", ".join(done)}'
    if skipped:
        message += f'; skipped (no exported mesh uses them): {", ".join(skipped)}'
    return message


class SCB_OT_BakeAllMaterials(bpy.types.Operator):
    """Bake every layered material an exported mesh uses into the textures the export uses
    (saves the file first; the status bar shows which material is baking, Esc stops after it)"""
    bl_idname = 'sio_character.bake_all_materials'
    bl_label = 'Bake all layered'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        """All at once (scripts): Blender doesn't redraw until every bake is done."""
        settings = context.scene.sio_character
        rows, skipped = _bake_all_plan(settings)
        if not rows:
            self.report({'ERROR'}, 'No exported mesh uses a layered material')
            return {'CANCELLED'}
        if bpy.data.filepath:
            bpy.ops.wm.save_mainfile()  # baking runs Cycles: keep the work safe
        for index, row in enumerate(rows):
            try:
                bake_material(context.scene, row)
            except Exception as exc:  # report any failure in the UI; each bake cleans up after itself
                done = ', '.join(r.mat.name for r in rows[:index]) or 'none'
                self.report({'ERROR'}, f'{row.mat.name}: bake failed: {exc} (baked before it: {done})')
                return {'CANCELLED'}
        self.report({'INFO'}, _bake_all_message([r.mat.name for r in rows], [r.mat.name for r in skipped]))
        return {'FINISHED'}

    def invoke(self, context, event):
        """From the button: one material per timer step, so the status bar can say which one is
        baking (each bake still blocks Blender while it runs)."""
        rows, skipped = _bake_all_plan(context.scene.sio_character)
        if not rows:
            self.report({'ERROR'}, 'No exported mesh uses a layered material')
            return {'CANCELLED'}
        if bpy.data.filepath:
            bpy.ops.wm.save_mainfile()  # baking runs Cycles: keep the work safe
        # Material names, not rows: collection items may move in memory between steps.
        self._queue = [row.mat.name for row in rows]
        self._skipped = [row.mat.name for row in skipped]
        self._done, self._announced, self._stop = [], False, False
        self._timer = context.window_manager.event_timer_add(0.1, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC' and event.value == 'PRESS':
            self._stop = True
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}  # no edits while queued bakes still use the scene
        if self._stop or len(self._done) == len(self._queue):
            return self._finish(context)
        name = self._queue[len(self._done)]
        if not self._announced:  # show it first; the next step bakes, after a redraw
            context.workspace.status_text_set(
                f'SourceIO UI: baking {len(self._done) + 1}/{len(self._queue)}: {name} '
                '(Esc stops after this material; details in Window › Toggle System Console)')
            self._announced = True
            return {'RUNNING_MODAL'}
        self._announced = False
        row = next((r for r in context.scene.sio_character.materials
                    if r.mat is not None and r.mat.name == name), None)
        try:
            if row is None:
                raise RuntimeError('its material row is gone')
            bake_material(context.scene, row)
        except Exception as exc:  # report any failure in the UI; each bake cleans up after itself
            self.report({'ERROR'}, f'{name}: bake failed: {exc} '
                                   f'(baked before it: {", ".join(self._done) or "none"})')
            return self._finish(context, failed=True)
        self._done.append(name)
        return {'RUNNING_MODAL'}

    def _finish(self, context, failed=False):
        context.window_manager.event_timer_remove(self._timer)
        context.workspace.status_text_set(None)
        if failed:
            return {'CANCELLED'}
        message = _bake_all_message(self._done, self._skipped)
        left = self._queue[len(self._done):]
        if left:
            message += f'; stopped before {", ".join(left)}'
        self.report({'INFO'}, message)
        return {'FINISHED'}


classes = (SCB_OT_BakeMaterial, SCB_OT_BakeAllMaterials)
