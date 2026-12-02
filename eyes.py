"""Eye geometry for SFM eyeballs: centre, size, bone, side, iris projection.

Source's ``Eyes`` shader projects ``$iris`` flat along the eye's forward
axis. For SourceIO's DMX the compiled eyeball's forward is Blender -Y and up
is Blender +Z (checked on a compiled model). See
``docs/superpowers/specs/2026-11-27-eyes-design.md``.
"""

import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from math import atan, degrees, pi, radians, tan
from statistics import median

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

from .sourceio_api import sourceio_module

_LEFT = re.compile(r'(?i)(^|[._\s-])(l|left)([._\s-]|$)|left')
_RIGHT = re.compile(r'(?i)(^|[._\s-])(r|right)([._\s-]|$)|right')
#: World axes of an eye looking straight ahead: forward, left, up.
_FORWARD, _LEFT_AXIS, _UP = Vector((0, -1, 0)), Vector((1, 0, 0)), Vector((0, 0, 1))
#: Head-room around the exported eye in the iris picture (keeps its rim off the edge).
_IRIS_MARGIN = 1.05
#: Custom property marking iris images this add-on made (the only ones it rewrites).
IRIS_TAG = 'sio_iris'


def _rest_world(obj):
    """``obj``'s world matrix with its armature parents at rest, as SourceIO exports."""
    capture = sourceio_module('source1.model_export.dmx_capture')
    return capture.rest_world_matrix(obj) if capture else obj.matrix_world.copy()


def _original_vertices(obj):
    """``(co, selected)`` of the mesh before modifiers (live edit mesh in Edit Mode)."""
    if obj.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(obj.data)
        return [(v.co.copy(), v.select) for v in bm.verts]
    return [(v.co.copy(), v.select) for v in obj.data.vertices]


def eye_centre(obj) -> Vector:
    """World centre: average of the selected original vertices (all if none)."""
    vertices = _original_vertices(obj)
    picked = [co for co, selected in vertices if selected] or [co for co, _ in vertices]
    return _rest_world(obj) @ (sum(picked, Vector()) / len(picked))


def temporal_axis(rig, bone_name, centre) -> Vector:
    """Unit X of ``bone_name`` at rest, pointing to the side ``centre`` is on (toward that eye's
    outer corner)."""
    rest = rig.matrix_world @ rig.data.bones[bone_name].matrix_local
    axis = rest.col[0].xyz.normalized()
    return axis if (centre - rest.translation).dot(axis) >= 0 else -axis


def pupil_pivot(centre, radius, axis, angle) -> Vector:
    """The eyeball origin exported for Pupil Angle ``angle`` (degrees): ``centre`` moved along
    ``axis`` by ``radius`` x tan(angle), so a pupil looking straight ahead lands where it would
    after turning ``angle`` toward the outer corner (negative: toward the nose)."""
    return centre + axis * radius * tan(radians(angle))


def centred_pupil_angle(row, rig) -> float:
    """The Pupil Angle that puts the eyeball origin under the visible eye: the middle of the mesh
    after its modifiers (a lattice may move it), across the head."""
    obj = row.obj
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        world = _rest_world(obj)  # the same space as eye_centre
        points = [world @ v.co for v in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()
    low = Vector([min(p[i] for p in points) for i in range(3)])
    high = Vector([max(p[i] for p in points) for i in range(3)])
    centre = eye_centre(obj)
    axis = temporal_axis(rig, row.eye_bone, centre)
    return degrees(atan(((low + high) / 2 - centre).dot(axis) / (row.eye_diameter / 2)))


def eyes_centred_pupil_angle(settings) -> float:
    """``centred_pupil_angle`` averaged over the Eye rows that can be measured (0 without)."""
    rig = settings.rig
    angles = [centred_pupil_angle(row, rig) for row in settings.meshes
              if row.obj is not None and row.role == 'EYE' and row.eye_diameter > 0
              and rig is not None and row.eye_bone in rig.data.bones]
    return sum(angles) / len(angles) if angles else 0.0


def eye_diameter(obj, centre) -> float:
    """Twice the median distance of the original vertices from ``centre``."""
    world = _rest_world(obj)
    return 2 * median((world @ co - centre).length for co, _ in _original_vertices(obj))


def eye_bone(obj, rig) -> str:
    """Bone the eyeball turns with: the parent of the eye's bone when that is an
    eye bone, else that bone. The eye's bone is its most weighted deform bone,
    else its parent bone, else the rig's first root bone."""
    if rig is None:
        return ''
    weights = {}
    for vertex in obj.data.vertices:
        for element in vertex.groups:
            name = obj.vertex_groups[element.group].name
            weights[name] = weights.get(name, 0.0) + element.weight
    bones = [name for name in sorted(weights, key=weights.get, reverse=True)
             if name in rig.data.bones]
    if not bones and obj.parent_type == 'BONE' and obj.parent_bone in rig.data.bones:
        bones = [obj.parent_bone]
    if not bones:
        roots = [bone.name for bone in rig.data.bones if bone.parent is None]
        return roots[0] if roots else ''
    bone = rig.data.bones[bones[0]]
    if 'eye' in bone.name.lower() and bone.parent is not None:
        return bone.parent.name
    return bone.name


def holds_both_eyes(obj) -> bool:
    """The mesh has loose parts centred on both sides of X = 0 (two eyes in one mesh).

    Counting vertices per side is not enough: an eyeball sphere shaped by a
    lattice (Loona) can be wider than its offset from the middle.
    """
    if obj.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(obj.data)
        owned = False
    else:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        owned = True
    try:
        world = _rest_world(obj)
        seen, sides = set(), set()
        for start in bm.verts:
            if start in seen:
                continue
            seen.add(start)
            stack, part = [start], []
            while stack:
                vert = stack.pop()
                part.append(vert)
                for edge in vert.link_edges:
                    other = edge.other_vert(vert)
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            x = sum((world @ vert.co).x for vert in part) / len(part)
            if abs(x) > 1e-6:
                sides.add(x > 0)
        return len(sides) == 2
    finally:
        if owned:
            bm.free()


def eye_side(obj, centre) -> str:
    """``lefteye`` or ``righteye``: from the object name, else +X is the character's left."""
    if _LEFT.search(obj.name) and not _RIGHT.search(obj.name):
        return 'lefteye'
    if _RIGHT.search(obj.name) and not _LEFT.search(obj.name):
        return 'righteye'
    return 'lefteye' if centre.x >= 0 else 'righteye'


def front_uv(point, centre, size) -> tuple[float, float]:
    """Image UV of ``point`` in the ``$iris`` projection ``size`` wide around ``centre``."""
    offset = Vector(point) - Vector(centre)
    return (0.5 + offset.dot(_LEFT_AXIS) / size, 0.5 + offset.dot(_UP) / size)


def _emit_base_colour(material):
    """Rewire ``material`` (a temporary copy) to emit its Principled Base Color.

    Exact base colour, unlike the Diffuse Color pass, which leaves out what the
    specular layer reflects. Returns ``False`` when there is no Principled BSDF.
    """
    tree = material.node_tree
    output = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output),
                  None)
    principled = next((n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if output is None or principled is None:
        return False
    base = principled.inputs['Base Color']
    emission = tree.nodes.new('ShaderNodeEmission')
    if base.is_linked:
        tree.links.new(base.links[0].from_socket, emission.inputs['Color'])
    else:
        emission.inputs['Color'].default_value = base.default_value
    tree.links.new(emission.outputs['Emission'], output.inputs['Surface'])
    return True


@contextmanager
def _rest_pose(rig):
    """Evaluate the scene with ``rig`` in its rest pose, as SourceIO exports it."""
    pose = rig.data.pose_position if rig is not None else 'REST'
    if pose != 'REST':
        rig.data.pose_position = 'REST'
        bpy.context.view_layer.update()
    try:
        yield
    finally:
        if pose != 'REST':
            rig.data.pose_position = pose
            bpy.context.view_layer.update()


def iris_coverage(obj, centre, rig) -> float:
    """Iris size holding the whole exported eye: twice its furthest reach from
    ``centre`` across the front. Modifiers (e.g. a lattice) may shift the visible
    eye off its pivot, so the exported shape is measured, not the original mesh."""
    world = _rest_world(obj)
    with _rest_pose(rig):
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        try:
            offsets = [world @ vertex.co - centre for vertex in mesh.vertices]
        finally:
            evaluated.to_mesh_clear()
    return 2 * _IRIS_MARGIN * max(max(abs(d.dot(_LEFT_AXIS)), abs(d.dot(_UP))) for d in offsets)


def _setup_front_render(scene, camera, eye, centre, size, resolution):
    """Fill the temporary ``scene``: only ``eye`` and an orthographic ``camera``.

    The camera looks along +Y at the face, so image right is +X and up is +Z:
    the same frame as :func:`front_uv` and Source's ``$iris`` projection.
    """
    scene.collection.objects.link(eye)
    distance = 2 * size + 1.0  # clear of the eye at any rig scale
    camera.data.type, camera.data.ortho_scale = 'ORTHO', size
    camera.data.clip_start, camera.data.clip_end = 0.001, 2 * distance
    camera.location = centre + _FORWARD * distance
    camera.rotation_euler = (pi / 2, 0.0, 0.0)
    scene.collection.objects.link(camera)
    scene.camera = camera
    render = scene.render
    render.engine = 'CYCLES'
    scene.cycles.device, scene.cycles.samples = 'CPU', 16  # no eGPU dependency
    render.resolution_x = render.resolution_y = resolution
    render.resolution_percentage = 100
    render.film_transparent = True  # marks what is outside the eye for fill_outside
    render.dither_intensity = 0.0  # exact colours: the fill copies the edge colour
    scene.cycles.use_denoising = False  # the denoiser shifted flat colours, brightest at the rim
    render.image_settings.file_format, render.image_settings.color_mode = 'PNG', 'RGBA'
    scene.view_settings.view_transform, scene.view_settings.look = 'Standard', 'None'
    scene.view_settings.exposure, scene.view_settings.gamma = 0.0, 1.0


def _iris_image(material_row, resolution):
    """The row's iris image when this add-on made it, else a new one; never the user's."""
    image = material_row.iris_image
    if image is None or not image.get(IRIS_TAG):
        image = bpy.data.images.new(f'{material_row.mat.name}_iris', resolution, resolution,
                                    alpha=True)
        image[IRIS_TAG] = True
    elif tuple(image.size) != (resolution, resolution):
        image.scale(resolution, resolution)
    return image


#: The nearest-colour fill runs on a grid at most this wide (blocks of a bigger image averaged).
_FILL_GRID = 1024


def _nearest(rgb, known):
    """``rgb`` (H×W×3) where every pixel outside ``known`` takes the colour of the nearest known
    pixel. Jump flooding: each pixel keeps the nearest known pixel found so far and checks its 8
    neighbours at steps of half the size, a quarter, …, 1 (and 1 once more), so about
    log2(size) passes whatever the gaps."""
    h, w = known.shape
    far = np.int32(1 << 14)
    ys, xs = np.indices((h, w), dtype=np.int32)
    sy, sx = np.where(known, ys, far), np.where(known, xs, far)
    best = np.where(known, 0, np.int32(2 * 16384 * 16384 - 1)).astype(np.int32)
    steps, step = [], 1 << max(h, w).bit_length()
    while step > 1:
        step //= 2
        steps.append(step)
    for step in steps + [1]:
        for dy in (-step, 0, step):
            for dx in (-step, 0, step):
                y0, y1, x0, x1 = max(0, -dy), h - max(0, dy), max(0, -dx), w - max(0, dx)
                if (dy == 0 and dx == 0) or y0 >= y1 or x0 >= x1:
                    continue
                cy = sy[y0 + dy:y1 + dy, x0 + dx:x1 + dx]  # the neighbour's nearest known pixel
                cx = sx[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
                d = (cy - ys[y0:y1, x0:x1]) ** 2 + (cx - xs[y0:y1, x0:x1]) ** 2
                region = best[y0:y1, x0:x1]
                better = d < region
                region[better] = d[better]
                sy[y0:y1, x0:x1][better] = cy[better]
                sx[y0:y1, x0:x1][better] = cx[better]
    return rgb[sy, sx]


def fill_outside(pixels, size):
    """RGBA ``pixels`` with every see-through pixel given the colour of the
    nearest fully opaque one (:func:`_nearest`); all pixels end opaque. The
    antialiased rim is refilled too: its partly covered pixels come out too
    bright from the render. Images wider than :data:`_FILL_GRID` are filled on a
    grid of block averages of their opaque pixels, so empty space takes the
    nearest island's colour in blocks of at most size / 1024 pixels."""
    rgba = np.asarray(pixels, dtype=np.float32).reshape(size, size, 4).copy()
    known = rgba[..., 3] >= 1.0
    if not known.any():
        return rgba.ravel()
    rgb = rgba[..., :3]
    block = max(1, -(-size // _FILL_GRID))
    if block == 1:
        filled = _nearest(rgb, known)
    else:
        grid = -(-size // block)
        weighted = np.zeros((grid * block, grid * block, 3), np.float32)
        weighted[:size, :size] = rgb * known[..., None]
        weights = np.zeros((grid * block, grid * block), np.float32)
        weights[:size, :size] = known
        sums = weighted.reshape(grid, block, grid, block, 3).sum(axis=(1, 3))
        counts = weights.reshape(grid, block, grid, block).sum(axis=(1, 3))
        grid_known = counts > 0
        colours = np.zeros_like(sums)
        colours[grid_known] = sums[grid_known] / counts[grid_known, None]
        filled = _nearest(colours, grid_known).repeat(block, axis=0).repeat(block, axis=1)[:size, :size]
    rgba[..., :3] = np.where(known[..., None], rgb, filled)
    rgba[..., 3] = 1.0
    return rgba.ravel()


def bake_iris(scene, row, resolution=512):
    """Render the eye straight from the front as its ``$iris`` texture; returns the image.

    A front render rather than a texture bake: Source projects ``$iris`` flat
    along the eye's forward axis, and eye materials that use the view
    direction (parallax irises like Loona's) only look right from the front.
    Uses temporary copies (the eye with its modifiers applied at rest pose, its
    material emitting the Principled Base Color) in a temporary scene, so the
    user's data is unchanged. The packed image ``<material>_iris`` becomes the
    material row's iris texture.
    """
    obj, settings = row.obj, scene.sio_character
    material = next(slot.material for slot in obj.material_slots if slot.material)
    material_row = next(r for r in settings.materials if r.mat == material)
    centre = eye_centre(obj)
    size = row.iris_size or row.eye_diameter
    with _rest_pose(settings.rig):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(depsgraph))
    temp_material = material.copy()
    eye = bpy.data.objects.new('sio_iris_eye', mesh)
    render_scene = camera = loaded = None
    folder = tempfile.mkdtemp(prefix='sio_iris_')
    try:
        if not _emit_base_colour(temp_material):
            raise RuntimeError(f'{material.name} has no Principled BSDF to take the colour from')
        mesh.materials.clear()
        mesh.materials.append(temp_material)
        for polygon in mesh.polygons:
            polygon.material_index = 0
        eye.matrix_world = _rest_world(obj)
        render_scene = bpy.data.scenes.new('sio_iris_render')
        camera = bpy.data.objects.new('sio_iris_camera', bpy.data.cameras.new('sio_iris_camera'))
        _setup_front_render(render_scene, camera, eye, centre, size, resolution)
        render_scene.render.filepath = os.path.join(folder, 'iris.png')
        bpy.ops.render.render(write_still=True, scene=render_scene.name)
        loaded = bpy.data.images.load(render_scene.render.filepath)
        image = _iris_image(material_row, resolution)
        image.pixels.foreach_set(fill_outside(loaded.pixels[:], resolution))
        image.pack()
    finally:
        if loaded is not None:
            bpy.data.images.remove(loaded)
        if render_scene is not None:
            bpy.data.scenes.remove(render_scene)
        if camera is not None:
            camera_data = camera.data
            bpy.data.objects.remove(camera)
            bpy.data.cameras.remove(camera_data)
        bpy.data.objects.remove(eye)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(temp_material)
        shutil.rmtree(folder, ignore_errors=True)
    material_row.iris_image = image
    return image


class SCB_OT_BakeIris(bpy.types.Operator):
    """Bake the eye material's colour into an iris texture (saves the file first)"""
    bl_idname = 'sio_character.bake_iris'
    bl_label = 'Bake from material'
    bl_options = {'REGISTER', 'UNDO'}

    object_name: bpy.props.StringProperty()

    def execute(self, context):
        settings = context.scene.sio_character
        row = next((r for r in settings.meshes
                    if r.obj is not None and r.obj.name == self.object_name), None)
        if row is None or not any(slot.material for slot in row.obj.material_slots):
            self.report({'ERROR'}, f'{self.object_name}: no eye mesh with a material')
            return {'CANCELLED'}
        if bpy.data.filepath:
            bpy.ops.wm.save_mainfile()  # baking runs Cycles: keep the work safe
        try:
            image = bake_iris(context.scene, row)
        except Exception as exc:  # report any failure in the UI; the bake cleans up after itself
            self.report({'ERROR'}, f'Bake failed: {exc}')
            return {'CANCELLED'}
        self.report({'INFO'}, f'Baked {image.name}')
        return {'FINISHED'}


class SCB_OT_PlaceEyePosition(bpy.types.Operator):
    """Place the eye position with an empty (usually on the bridge of the nose), then press again
    to store it: the eyes attachment the viewTarget follows sits there, facing it from between the
    eyes, and $eyeposition copies it"""
    bl_idname = 'sio_character.place_eye_position'
    bl_label = 'Place eye position'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        settings = context.scene.sio_character
        empty = settings.eye_position_empty
        if empty is not None:
            if not settings.use_eye_position:  # first placement: pupils centred on the visible eye
                settings.pupil_angle = eyes_centred_pupil_angle(settings)
            settings.eye_position = _rest_world(empty).translation
            settings.use_eye_position = True
            settings.eye_position_empty = None
            bpy.data.objects.remove(empty, do_unlink=True)
            self.report({'INFO'}, 'Eye position stored')
            return {'FINISHED'}
        eyes = [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']
        if not eyes:
            self.report({'ERROR'}, 'Set the eye meshes to Eye in Models first')
            return {'CANCELLED'}
        point = (Vector(settings.eye_position) if settings.use_eye_position
                 else sum((eye_centre(row.obj) for row in eyes), Vector()) / len(eyes))
        empty = bpy.data.objects.new('eye position', None)
        empty.empty_display_type = 'PLAIN_AXES'
        empty.empty_display_size = max(eyes[0].eye_diameter / 2, 0.001)
        empty.show_in_front = True
        context.scene.collection.objects.link(empty)
        rig, bone = settings.rig, eyes[0].eye_bone
        if rig is not None and bone in rig.data.bones:
            # Follows the head; sits at ``point`` while the rig is at rest (bone parents sit at the tail).
            pose_bone = rig.pose.bones[bone]
            rest = rig.matrix_world @ pose_bone.bone.matrix_local
            pose = rig.matrix_world @ pose_bone.matrix
            empty.parent, empty.parent_type, empty.parent_bone = rig, 'BONE', bone
            empty.matrix_basis = ((pose @ Matrix.Translation((0, pose_bone.bone.length, 0))).inverted()
                                  @ pose @ rest.inverted() @ Matrix.Translation(point))
        else:
            empty.matrix_basis = Matrix.Translation(point)
        settings.eye_position_empty = empty
        for obj in context.view_layer.objects:
            obj.select_set(obj == empty)
        context.view_layer.objects.active = empty
        self.report({'INFO'}, 'Move the empty to the eye position, then press Store eye position')
        return {'FINISHED'}


classes = (SCB_OT_BakeIris, SCB_OT_PlaceEyePosition)
