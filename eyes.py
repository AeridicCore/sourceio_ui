"""Eye geometry for SFM eyeballs: centre, size, bone, side, iris projection.

Source's ``Eyes`` shader projects ``$iris`` flat along the eye's forward
axis. For SourceIO's DMX the compiled eyeball's forward is Blender -Y and up
is Blender +Z (checked on a compiled model).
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
from mathutils import Color, Matrix, Vector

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
    capture = sourceio_module('source1.model_export.geometry_capture')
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


def eyeball_centre(row) -> Vector:
    """An Eye row's eyeball centre (world, rig at rest): its stored sphere's (Place Eyeballs), else
    :func:`eye_centre` of its mesh."""
    return Vector(row.eyeball_centre) if row.eyeball_placed else eye_centre(row.obj)


def temporal_axis(rig, bone_name, centre) -> Vector:
    """Unit X of ``bone_name`` at rest, pointing to the side ``centre`` is on (toward that eye's
    outer corner)."""
    rest = rig.matrix_world @ rig.data.bones[bone_name].matrix_local
    axis = rest.col[0].xyz.normalized()
    return axis if (centre - rest.translation).dot(axis) >= 0 else -axis


def pupil_pivot(centre, radius, axis, angle) -> Vector:
    """The eyeball origin exported for Eyes Convergence Offset ``angle`` (degrees): ``centre`` moved along
    ``axis`` by ``radius`` x tan(angle), so a pupil looking straight ahead lands where it would
    after turning ``angle`` toward the outer corner (negative: toward the nose)."""
    return centre + axis * radius * tan(radians(angle))


def centred_pupil_angle(row, rig) -> float:
    """The Eyes Convergence Offset that puts the eyeball origin under the visible eye: the middle of the mesh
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
    centre = eyeball_centre(row)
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


def _eye_groups(bm, world) -> list[tuple[list, float]]:
    """``(faces, x)`` per loose part and material of ``bm``: an eye is one or more of these, each
    centred (``x``, world X at rest) on its eye's side."""
    part_of, part = {}, 0
    for start in bm.verts:
        if start in part_of:
            continue
        part_of[start] = part
        stack = [start]
        while stack:
            for edge in stack.pop().link_edges:
                for other in edge.verts:
                    if other not in part_of:
                        part_of[other] = part
                        stack.append(other)
        part += 1
    groups = {}
    for face in bm.faces:
        groups.setdefault((part_of[face.verts[0]], face.material_index), []).append(face)
    result = []
    for faces in groups.values():
        verts = {vert for face in faces for vert in face.verts}
        result.append((faces, sum((world @ vert.co).x for vert in verts) / len(verts)))
    return result


def holds_both_eyes(obj) -> bool:
    """The mesh has eyes on both sides of X = 0: its faces, grouped by loose part and material,
    centre on both sides (two eyes in one mesh, also joined at the middle with a material each).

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
        sides = {x > 0 for _, x in _eye_groups(bm, _rest_world(obj)) if abs(x) > 1e-6}
        return len(sides) == 2
    finally:
        if owned:
            bm.free()


def split_eye_mesh(obj):
    """``(left, right)``: copies of ``obj`` named ``<name>.L`` and ``<name>.R`` (+X is the
    character's left), each with its side's faces (:func:`holds_both_eyes`' groups) and only the
    materials they use, nothing selected. Modifiers, vertex groups, parent and shape keys come
    along; ``obj`` is left as it is."""
    world = _rest_world(obj)
    copies = []
    for left, suffix in ((True, 'L'), (False, 'R')):
        copy = obj.copy()
        copy.data = obj.data.copy()
        copy.name = f'{obj.name}.{suffix}'
        for collection in obj.users_collection:
            collection.objects.link(copy)
        bm = bmesh.new()
        bm.from_mesh(copy.data)
        keep = {face for faces, x in _eye_groups(bm, world) if (x > 0) == left for face in faces}
        bmesh.ops.delete(bm, geom=[face for face in bm.faces if face not in keep], context='FACES_ONLY')
        bmesh.ops.delete(bm, geom=[vert for vert in bm.verts if not vert.link_faces], context='VERTS')
        used = sorted({face.material_index for face in bm.faces})
        for face in bm.faces:
            face.material_index = used.index(face.material_index)
        for item in (*bm.verts, *bm.edges, *bm.faces):
            item.select = False  # a leftover selection would place the eye's centre
        bm.to_mesh(copy.data)
        bm.free()
        materials = [copy.data.materials[index] for index in used]
        copy.data.materials.clear()
        for material in materials:
            copy.data.materials.append(material)
        copies.append(copy)
    return tuple(copies)


def eye_side(obj, centre) -> str:
    """``lefteye`` or ``righteye``: from the object name, else +X is the character's left."""
    if _LEFT.search(obj.name) and not _RIGHT.search(obj.name):
        return 'lefteye'
    if _RIGHT.search(obj.name) and not _LEFT.search(obj.name):
        return 'righteye'
    return 'lefteye' if centre.x >= 0 else 'righteye'


#: Extensions kept at the end of a mirrored image name (``pupil_l.png`` → ``pupil_r.png``).
_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.tga', '.tif', '.tiff', '.exr', '.bmp', '.hdr', '.webp', '.dds'}
_pairing_paused = 0


@contextmanager
def no_iris_pairing():
    """Iris textures set inside aren't paired with the other eye (scans, shader switches, bakes:
    not a texture the user picked)."""
    global _pairing_paused
    _pairing_paused += 1
    try:
        yield
    finally:
        _pairing_paused -= 1


#: A side marker on its own between separators (``eyeball_L_color``, ``iris_Left_blue``).
_SIDE_TOKEN = re.compile(r'(?<![A-Za-z0-9])(L|R|l|r|Left|Right|left|right|LEFT|RIGHT)(?![A-Za-z0-9])')
_OTHER_SIDE = {'L': 'R', 'R': 'L', 'l': 'r', 'r': 'l', 'Left': 'Right', 'Right': 'Left',
               'left': 'right', 'right': 'left', 'LEFT': 'RIGHT', 'RIGHT': 'LEFT'}


def mirrored_name(name, side, image=False) -> str:
    """``name`` for the eye on ``side`` (``'L'``/``'R'``): Blender's flipped name (``iris.L`` →
    ``iris.R``, ``pupil_l.png`` → ``pupil_r.png``), else its last side marker between separators
    flipped (``eyeball_L_color`` → ``eyeball_R_color``), else ``<name>.<side>``."""
    stem, ext = os.path.splitext(name) if image else (name, '')
    if ext.lower() not in _IMAGE_EXTENSIONS:
        stem, ext = name, ''
    flipped = bpy.utils.flip_name(stem)
    if flipped == stem:
        marker = next(reversed(list(_SIDE_TOKEN.finditer(stem))), None)
        flipped = (stem[:marker.start()] + _OTHER_SIDE[marker.group()] + stem[marker.end():] if marker
                   else f'{stem}.{side}')
    return flipped + ext


def _named(collection, name):
    """The item of ``collection`` (``bpy.data.images``, ``.materials``) called ``name``, ignoring
    letter case (``eye_r_iris.png`` for ``Eye_R_Iris.png``), or ``None``."""
    found = collection.get(name)
    if found is None:
        key = name.casefold()
        found = next((item for item in collection if item.name.casefold() == key), None)
    return found


def _split_material(settings, row, obj, side):
    """Give ``obj`` its own copy of ``row``'s material (the material under the mirrored name if
    there is one) with a material row holding ``row``'s settings; returns that row."""
    material = row.mat
    name = mirrored_name(material.name, side)
    copy = _named(bpy.data.materials, name)
    if copy is None:
        copy = material.copy()
        copy.name = name
    for slot in obj.material_slots:
        if slot.material == material:
            if slot.link == 'DATA' and obj.data.users > 1:  # linked duplicates: the other eye keeps it
                slot.link = 'OBJECT'
            slot.material = copy
    new = next((r for r in settings.materials if r.mat == copy), None)
    if new is None:
        new = settings.materials.add()
        new.mat = copy
        with no_iris_pairing():
            new.shader = row.shader  # first: its update moves images around
            for prop in row.bl_rna.properties:
                if (prop.identifier not in {'rna_type', 'name', 'mat', 'shader'} and not prop.is_readonly
                        and prop.type != 'COLLECTION'):
                    setattr(new, prop.identifier, getattr(row, prop.identifier))
    return new


def pair_other_eye(settings, material_row):
    """After an iris texture is picked for one eye's material, the other eye gets one too, unless
    its material already has one: the image under the mirrored name if there is one, else a copy
    of this one under that name. Eyes sharing the material are split first (Source needs one
    material per eye): the other eye gets a copy of it under its mirrored name. Returns the other
    eye's material row, or ``None`` when nothing changed."""
    image, material = material_row.iris_image, material_row.mat
    eyes = [row.obj for row in settings.meshes if row.obj is not None and row.role == 'EYE']
    if _pairing_paused or image is None or material is None or len(eyes) != 2:
        return None
    sides = {obj: eye_side(obj, eye_centre(obj)) for obj in eyes}
    users = [obj for obj in eyes if any(slot.material == material for slot in obj.material_slots)]
    if not users or len(set(sides.values())) != 2:
        return None
    if len(users) == 2:
        # The material stays on the eye its name points at (left when it names none).
        keep = 'righteye' if _RIGHT.search(material.name) and not _LEFT.search(material.name) else 'lefteye'
        other = next(obj for obj in eyes if sides[obj] != keep)
        other_row = _split_material(settings, material_row, other, 'R' if keep == 'lefteye' else 'L')
    else:
        other = next(obj for obj in eyes if obj not in users)
        other_material = next((slot.material for slot in other.material_slots if slot.material), None)
        other_row = next((r for r in settings.materials if r.mat is not None and r.mat == other_material), None)
        if other_row is None or other_row.iris_image is not None or other_row.shader not in {'EYES', 'EYEREFRACT'}:
            return None
    name = mirrored_name(image.name, 'R' if sides[other] == 'righteye' else 'L', image=True)
    mirror = _named(bpy.data.images, name)
    if mirror is None:
        mirror = image.copy()
        mirror.name = name
    with no_iris_pairing():
        other_row.iris_image = mirror
    return other_row


def front_uv(point, centre, size) -> tuple[float, float]:
    """Image UV of ``point`` in the ``$iris`` projection ``size`` wide around ``centre``."""
    offset = Vector(point) - Vector(centre)
    return (0.5 + offset.dot(_LEFT_AXIS) / size, 0.5 + offset.dot(_UP) / size)


def _emit_base_color(material):
    """Rewire ``material`` (a temporary copy) to emit its Principled Base Color.

    Exact base color, unlike the Diffuse Color pass, which leaves out what the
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
    render.dither_intensity = 0.0  # exact colors: the fill copies the edge color
    scene.cycles.use_denoising = False  # the denoiser shifted flat colors, brightest at the rim
    render.image_settings.file_format, render.image_settings.color_mode = 'PNG', 'RGBA'
    scene.view_settings.view_transform, scene.view_settings.look = 'Standard', 'None'
    scene.view_settings.exposure, scene.view_settings.gamma = 0.0, 1.0


def _iris_image(material_row, width, height):
    """The row's iris image when this add-on made it, else a new one; never the user's."""
    image = material_row.iris_image
    if image is None or not image.get(IRIS_TAG):
        image = bpy.data.images.new(f'{material_row.mat.name}_iris', width, height, alpha=True)
        image[IRIS_TAG] = True
    elif tuple(image.size) != (width, height):
        image.scale(width, height)
    return image


#: The nearest-color fill runs on a grid at most this wide (blocks of a bigger image averaged).
_FILL_GRID = 1024


def _nearest(rgb, known):
    """``rgb`` (H×W×3) where every pixel outside ``known`` takes the color of the nearest known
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
    """RGBA ``pixels`` with every see-through pixel given the color of the
    nearest fully opaque one (:func:`_nearest`); all pixels end opaque. The
    antialiased rim is refilled too: its partly covered pixels come out too
    bright from the render. Images wider than :data:`_FILL_GRID` are filled on a
    grid of block averages of their opaque pixels, so empty space takes the
    nearest island's color in blocks of at most size / 1024 pixels."""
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
        colors = np.zeros_like(sums)
        colors[grid_known] = sums[grid_known] / counts[grid_known, None]
        filled = _nearest(colors, grid_known).repeat(block, axis=0).repeat(block, axis=1)[:size, :size]
    rgba[..., :3] = np.where(known[..., None], rgb, filled)
    rgba[..., 3] = 1.0
    return rgba.ravel()


def _grown(mask, radius):
    """``mask`` grown by ``radius`` pixels (a disc)."""
    h, w = mask.shape
    out = mask.copy()
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dy * dy + dx * dx <= radius * radius:
                out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] |= \
                    mask[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return out


def _reachable(seed, allowed):
    """The ``allowed`` pixels connected to ``seed`` (4-neighbour): every run of allowed pixels
    along a row, then along a column, that holds a reached pixel is reached, until nothing grows."""
    reached = seed & allowed
    while True:
        before = int(reached.sum())
        for axis in (1, 0):
            runs = np.cumsum(~allowed, axis=axis)  # one id per run within a line
            line = np.arange(allowed.shape[1 - axis])
            runs = runs + (line[:, None] if axis == 1 else line[None, :]) * (allowed.shape[axis] + 1)
            hit = np.zeros(runs.max() + 1, bool)
            hit[runs[reached]] = True
            reached = hit[runs] & allowed
        if reached.sum() == before:
            return reached


#: Pixels across an iris rim that may be a mix of iris and eyeball.
_RIM = 2


def separate_eyeball(pixels):
    """Split an opaque eye picture (H×W×4, iris on a plain eyeball, as baked eye textures come)
    into ``(iris, eyeball color)``: the iris with the eyeball transparent around it, for
    ``$iris``, and the eyeball's RGB in the picture's own encoding.

    The eyeball color is the median of the picture's border. The eyeball is every pixel within
    a tolerance of it that connects to the border, so eyeball-colored spots inside the iris
    (catchlights) stay iris. Rim pixels are unmixed: alpha is how far a pixel sits from the
    eyeball color towards the nearest solid iris pixel's, and the eyeball part is taken out of
    its color, so the iris over the found eyeball color is the original and over another color
    shows no fringe of the old one. Raises ``ValueError`` when the picture already has
    transparency or no iris stands out."""
    rgba = np.asarray(pixels, np.float32)
    if (rgba[..., 3] < 0.99).any():
        raise ValueError('it already has transparency: its eyeball looks separated already')
    rgb = rgba[..., :3]
    h, w = rgb.shape[:2]
    band = max(2, min(h, w) // 64)
    border = np.zeros((h, w), bool)
    border[:band], border[-band:], border[:, :band], border[:, -band:] = True, True, True, True
    eyeball = np.median(rgb[border], axis=0)
    distance = np.linalg.norm(rgb - eyeball, axis=-1)
    tolerance = max(0.06, 3.0 * float(np.percentile(distance[border], 95)))  # a little noise is eyeball
    iris = ~_reachable(border, distance < tolerance)
    solid = ~_grown(~iris, _RIM)
    colored = solid & (distance >= tolerance)  # catchlights are iris but not its color
    if not colored.any():
        raise ValueError('no iris stands out from the eyeball color around it')
    # The iris color next to each pixel, around the iris only (a whole 4K image took 18 s);
    # farther out, the iris's mean color.
    ys, xs = np.nonzero(iris)
    box = (slice(max(0, ys.min() - 4 * _RIM), ys.max() + 4 * _RIM + 1),
           slice(max(0, xs.min() - 4 * _RIM), xs.max() + 4 * _RIM + 1))
    nearest = np.broadcast_to(rgb[colored].mean(axis=0), rgb.shape).copy()
    nearest[box] = _nearest(rgb[box], colored[box])
    rim = _grown(iris, _RIM) & ~solid
    towards = nearest - eyeball
    share = ((rgb - eyeball) * towards).sum(-1) / np.maximum((towards * towards).sum(-1), 1e-6)
    alpha = np.where(solid, 1.0, np.where(rim, np.clip(share, 0.0, 1.0), 0.0)).astype(np.float32)
    unmixed = eyeball + (rgb - eyeball) / np.maximum(alpha, 1e-3)[..., None]
    # See-through pixels take the nearest iris color, so filtering at the rim brings in no eyeball.
    color = np.where(solid[..., None], rgb, np.where((alpha > 0.02)[..., None], unmixed, nearest))
    return np.concatenate((np.clip(color, 0.0, 1.0), alpha[..., None]), axis=2), eyeball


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
    centre = eyeball_centre(row)
    size = row.iris_size or row.eye_diameter
    with _rest_pose(settings.rig):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(depsgraph))
    temp_material = material.copy()
    eye = bpy.data.objects.new('sio_iris_eye', mesh)
    render_scene = camera = loaded = None
    folder = tempfile.mkdtemp(prefix='sio_iris_')
    try:
        if not _emit_base_color(temp_material):
            raise RuntimeError(f'{material.name} has no Principled BSDF to take the color from')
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
        image = _iris_image(material_row, resolution, resolution)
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
    with no_iris_pairing():
        material_row.iris_image = image
    return image


class SCB_OT_BakeIris(bpy.types.Operator):
    """Bake the eye material's color into an iris texture (saves the file first)"""
    bl_idname = 'sio_character.bake_iris'
    bl_label = 'Bake from Material'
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


class SCB_OT_SeparateEyeball(bpy.types.Operator):
    """Cut the eyeball out of an iris texture that has both (iris on a plain eyeball): the iris
    becomes a new texture, transparent around it, and the eyeball color becomes the material's
    Eyeball Color. The original image is kept as it is"""
    bl_idname = 'sio_character.separate_eyeball'
    bl_label = 'Separate Eyeball Color'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()

    def execute(self, context):
        row = next((r for r in context.scene.sio_character.materials
                    if r.mat is not None and r.mat.name == self.material_name), None)
        source = row.iris_image if row is not None else None
        if source is None:
            self.report({'ERROR'}, f'{self.material_name}: no iris texture to separate')
            return {'CANCELLED'}
        width, height = source.size
        pixels = np.empty(width * height * 4, np.float32)
        source.pixels.foreach_get(pixels)
        try:
            iris, eyeball = separate_eyeball(pixels.reshape(height, width, 4))
        except ValueError as exc:
            self.report({'ERROR'}, f'{source.name}: {exc}')
            return {'CANCELLED'}
        # shortcut: values are copied in the source's encoding, so a float (linear) source comes
        # out too dark in the 8-bit sRGB result; convert when float iris sources turn up.
        image = _iris_image(row, width, height)
        image.pixels.foreach_set(iris.ravel())
        image.pack()
        with no_iris_pairing():
            row.iris_image = image
        # An 8-bit sRGB image holds sRGB values; Eyeball color is linear.
        color = Color(eyeball.tolist())
        if not source.is_float and source.colorspace_settings.name == 'sRGB':
            color = color.from_srgb_to_scene_linear()
        row.base_color = (*color, 1.0)
        self.report({'INFO'}, f'{image.name}: iris without the eyeball; Eyeball Color set')
        return {'FINISHED'}


def default_eye_position(eye_rows) -> Vector:
    """Between the eyes: the mean of the eyeball centres, rig at rest."""
    return sum((eyeball_centre(row) for row in eye_rows), Vector()) / len(eye_rows)


def _put_empty(empty, rig, bone, point):
    """Place the eye position ``empty`` at ``point`` (rig at rest), parented to ``bone`` when the
    rig has it, so it follows the head."""
    if rig is not None and bone in rig.data.bones:
        # Sits at ``point`` while the rig is at rest (bone parents sit at the tail).
        pose_bone = rig.pose.bones[bone]
        rest = rig.matrix_world @ pose_bone.bone.matrix_local
        pose = rig.matrix_world @ pose_bone.matrix
        empty.parent, empty.parent_type, empty.parent_bone = rig, 'BONE', bone
        empty.matrix_basis = ((pose @ Matrix.Translation((0, pose_bone.bone.length, 0))).inverted()
                              @ pose @ rest.inverted() @ Matrix.Translation(point))
    else:
        empty.matrix_basis = Matrix.Translation(point)


class SCB_OT_PlaceEyePosition(bpy.types.Operator):
    """Place the eye position with an empty (usually on the bridge of the nose), then press again
    to store it: the eyes attachment the viewTarget follows sits there, facing it from between the
    eyes, and $eyeposition copies it. Placing also measures both eyes' diameter and iris width again"""
    bl_idname = 'sio_character.place_eye_position'
    bl_label = 'Place Eye Position'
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
        for row in eyes:  # measured once at Scan; the meshes may have changed since (split, edited)
            centre = eyeball_centre(row)
            if not row.eyeball_placed:  # a stored sphere sets the diameter
                row.eye_diameter = eye_diameter(row.obj, centre)
            row.iris_size = iris_coverage(row.obj, centre, settings.rig)
        point = Vector(settings.eye_position) if settings.use_eye_position else default_eye_position(eyes)
        empty = bpy.data.objects.new('eye position', None)
        empty.empty_display_type = 'PLAIN_AXES'
        empty.empty_display_size = max(eyes[0].eye_diameter / 2, 0.001)
        empty.show_in_front = True
        context.scene.collection.objects.link(empty)
        _put_empty(empty, settings.rig, eyes[0].eye_bone, point)
        settings.eye_position_empty = empty
        for obj in context.view_layer.objects:
            obj.select_set(obj == empty)
        context.view_layer.objects.active = empty
        self.report({'INFO'}, 'Move the empty to the eye position, then press Store Eye Position')
        return {'FINISHED'}


class SCB_OT_ResetEyePosition(bpy.types.Operator):
    """Put the eye position empty back between the eyes, where Build places it when it was never
    placed; Store keeps it there"""
    bl_idname = 'sio_character.reset_eye_position'
    bl_label = 'Reset Eye Position'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.scene.sio_character.eye_position_empty is not None

    def execute(self, context):
        settings = context.scene.sio_character
        eyes = [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']
        if not eyes:
            self.report({'ERROR'}, 'Set the eye meshes to Eye in Models first')
            return {'CANCELLED'}
        _put_empty(settings.eye_position_empty, settings.rig, eyes[0].eye_bone, default_eye_position(eyes))
        return {'FINISHED'}


#: Custom property marking the eyeball spheres Place Eyeballs adds: Scan leaves them out.
SPHERE_TAG = 'sio_eyeball_sphere'


def _new_sphere(scene, name, mesh=None):
    """A wireframe unit-sphere object linked to ``scene`` (its scale is its radius), not rendered;
    ``mesh``: share that sphere mesh."""
    if mesh is None:
        mesh = bpy.data.meshes.new(name)
        bm = bmesh.new()
        bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=12, radius=1.0)
        bm.to_mesh(mesh)
        bm.free()
    sphere = bpy.data.objects.new(name, mesh)
    sphere.display_type = 'WIRE'
    sphere.show_in_front = True
    sphere.hide_render = True
    sphere[SPHERE_TAG] = 1
    scene.collection.objects.link(sphere)
    return sphere


def _size_sphere(sphere, radius):
    sphere.scale = (max(radius, 0.001),) * 3


def _drop_sphere(row):
    """Delete the row's eyeball sphere, and its mesh once no sphere uses it."""
    sphere, row.eyeball_sphere = row.eyeball_sphere, None
    if sphere is not None:
        mesh = sphere.data
        bpy.data.objects.remove(sphere, do_unlink=True)
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _sphere_rows(settings) -> list:
    """The Eye rows that get a sphere, the left eye's first: its sphere is the one to edit."""
    rows = [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']
    return sorted(rows, key=lambda row: eye_side(row.obj, eyeball_centre(row)) != 'lefteye')[:2]


def _mirrored(point) -> Vector:
    return Vector((-point.x, point.y, point.z))


def _follow_mirrored(sphere, lead):
    """Make ``sphere`` the mirror image of ``lead`` across X = 0 (location and scale); not selectable."""
    location = sphere.constraints.new('COPY_LOCATION')
    location.target, location.invert_x = lead, True
    sphere.constraints.new('COPY_SCALE').target = lead
    sphere.hide_select = True


def _measure(row, rig):
    """The eye's diameter and iris width measured from its mesh, around its mesh centre."""
    centre = eye_centre(row.obj)
    row.eye_diameter = eye_diameter(row.obj, centre)
    row.iris_size = iris_coverage(row.obj, centre, rig)


class SCB_OT_PlaceEyeballs(bpy.types.Operator):
    """Place a sphere on each eyeball (move and scale the left eye's; the right one mirrors it),
    then press again to store them: the eyeball centre and diameter come from the spheres instead
    of the eye meshes"""
    bl_idname = 'sio_character.place_eyeballs'
    bl_label = 'Place Eyeballs'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        settings = context.scene.sio_character
        rows = _sphere_rows(settings)
        if not rows:
            self.report({'ERROR'}, 'Set the eye meshes to Eye in Models first')
            return {'CANCELLED'}
        # Checked here, not from Scan's flag: one sphere on both eyes has no mirror, and the eye
        # position would default to that one eye.
        both = [row for row in rows if holds_both_eyes(row.obj)]
        if both:
            for row in both:
                row.both_eyes = True
            self.report({'ERROR'}, f'{both[0].obj.name} holds both eyes: select it in Models and press '
                                   'Split Eye Mesh first')
            return {'CANCELLED'}
        if any(row.eyeball_sphere is not None for row in rows):
            return self._store(settings, rows)
        lead = None
        for row in rows:
            if row.eye_diameter <= 0:
                _measure(row, settings.rig)
            sphere = _new_sphere(context.scene, f'eyeball sphere {row.obj.name}', lead and lead.data)
            if lead is None:
                _put_empty(sphere, settings.rig, row.eye_bone, eyeball_centre(row))
                _size_sphere(sphere, row.eye_diameter / 2)  # after placing: that sets the whole matrix
                lead = sphere
            else:
                _follow_mirrored(sphere, lead)
            row.eyeball_sphere = sphere
        for obj in context.view_layer.objects:
            obj.select_set(obj == lead)
        context.view_layer.objects.active = lead
        self.report({'INFO'}, 'Move and scale the sphere over the eyeball (the other eye mirrors it), '
                              'then press Store Eyeballs')
        return {'FINISHED'}

    def _store(self, settings, rows):
        lead = next(row.eyeball_sphere for row in rows
                    if row.eyeball_sphere is not None and not row.eyeball_sphere.constraints)
        world = _rest_world(lead)
        centre = world.translation.copy()
        diameter = 2 * max(world.to_scale())  # a unit sphere; SourceIO's rule for a Sphere empty of size 1
        for index, row in enumerate(rows):
            row.eyeball_centre = centre if index == 0 else _mirrored(centre)
            row.eye_diameter = diameter
            row.eyeball_placed = True
            row.iris_size = iris_coverage(row.obj, Vector(row.eyeball_centre), settings.rig)
        for row in rows:
            _drop_sphere(row)
        self.report({'INFO'}, 'Eyeballs stored')
        return {'FINISHED'}


class SCB_OT_ResetEyeballs(bpy.types.Operator):
    """Put the eyeball sphere back on the eye mesh's own centre and measured size; Store keeps it
    there"""
    bl_idname = 'sio_character.reset_eyeballs'
    bl_label = 'Reset Eyeballs'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(row.eyeball_sphere is not None for row in context.scene.sio_character.meshes)

    def execute(self, context):
        settings = context.scene.sio_character
        row = next(row for row in _sphere_rows(settings)
                   if row.eyeball_sphere is not None and not row.eyeball_sphere.constraints)
        centre = eye_centre(row.obj)
        sphere = row.eyeball_sphere
        _put_empty(sphere, settings.rig, row.eye_bone, centre)
        _size_sphere(sphere, eye_diameter(row.obj, centre) / 2)
        return {'FINISHED'}


class SCB_OT_ClearEyeballs(bpy.types.Operator):
    """Forget the stored eyeball spheres: the centre, diameter and iris width come from the eye
    meshes again"""
    bl_idname = 'sio_character.clear_eyeballs'
    bl_label = 'Clear Eyeballs'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        rows = context.scene.sio_character.meshes
        return (any(row.eyeball_placed for row in rows)
                and not any(row.eyeball_sphere is not None for row in rows))

    def execute(self, context):
        settings = context.scene.sio_character
        for row in settings.meshes:
            if row.eyeball_placed and row.obj is not None:
                row.eyeball_placed = False
                _measure(row, settings.rig)
        return {'FINISHED'}


class SCB_OT_SplitEyeMesh(bpy.types.Operator):
    """Split the selected Eye mesh, which holds both eyes, into one mesh per eye (<name>.L and
    <name>.R); the original is hidden and set to Skip"""
    bl_idname = 'sio_character.split_eye_mesh'
    bl_label = 'Split Eye Mesh'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        settings = context.scene.sio_character
        if not 0 <= settings.mesh_index < len(settings.meshes):
            return False
        row = settings.meshes[settings.mesh_index]
        if context.mode != 'OBJECT':
            cls.poll_message_set('Switch to Object Mode')
            return False
        return row.obj is not None and row.role == 'EYE' and row.both_eyes

    def execute(self, context):
        from .scan import scan_scene  # scan imports this module
        settings = context.scene.sio_character
        row = settings.meshes[settings.mesh_index]
        obj = row.obj
        if not holds_both_eyes(obj):
            self.report({'ERROR'}, f'{obj.name} no longer holds both eyes: scan again')
            return {'CANCELLED'}
        eye_bone, iris_angle = row.eye_bone, row.iris_angle
        _drop_sphere(row)  # one sphere over both eyes: each new eye gets its own on Place Eyeballs
        row.eyeball_placed = False
        left, right = split_eye_mesh(obj)
        row.role = 'SKIP'
        obj.hide_set(True)
        scan_scene(context.scene)  # the copies' eye materials make them Eye rows, measured on their own
        for row in settings.meshes:
            if row.obj in (left, right):
                row.role, row.eye_bone, row.iris_angle = 'EYE', eye_bone, iris_angle
        self.report({'INFO'}, f'Split {obj.name} into {left.name} and {right.name}; {obj.name} is hidden '
                              'and set to Skip')
        return {'FINISHED'}


classes = (SCB_OT_BakeIris, SCB_OT_SeparateEyeball, SCB_OT_PlaceEyePosition, SCB_OT_ResetEyePosition,
           SCB_OT_PlaceEyeballs, SCB_OT_ResetEyeballs, SCB_OT_ClearEyeballs, SCB_OT_SplitEyeMesh)
