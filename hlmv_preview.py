"""The material sphere rendered by SFM's own VertexLitGeneric shader, through SourceIO's HLMV
offscreen viewer, beside the numpy sphere of :mod:`phong_preview` (the reference).

Same inputs as the numpy sphere: a flat swatch of the material's averages (:func:`phong_preview.look`),
as in-memory textures and VMT values the way Build writes them; same head-on view and lights.
Nothing is written to disk. Without a game root whose SFM shaders exist, or with a SourceIO whose
viewer has no in-memory materials, there is no HLMV sphere."""

import shutil
import tempfile
import time
from pathlib import Path

import bpy
import numpy as np

from . import phong_preview
from .build import lightwarp_ramp, phong_warp_texels
from .derive import FULL_METAL, METAL_DIFFUSE
from .sourceio_api import sourceio_module

#: UV sphere segments around and from pole to pole.
_SEGMENTS = (96, 48)
#: Sphere radius in model units: about a head.
RADIUS = 10.0


def _to_model(view):
    """A view-space vector of the numpy sphere (x right, y up, z towards the camera) in the HLMV
    sphere's model space (Source's axes: z up, the camera in front on −Y)."""
    x, y, z = view
    return (float(x), float(-z), float(y))


#: The numpy sphere's lights (``phong_preview.LIGHTS``, ``AMBIENT``) as HLMV lights:
#: ``(kind, direction of travel in model space, linear RGB, quadratic falloff)``.
LIGHTS = tuple(('directional', _to_model(-direction), (power,) * 3, 0.0)
               for direction, power in phong_preview.LIGHTS)
AMBIENT = (phong_preview.AMBIENT,) * 3
#: Distance from the camera to the sphere's centre.
_CAMERA = 4.0 * RADIUS
#: Columns of the light warp texture (as Build's LIGHTWARP_SIZE).
_LIGHTWARP_WIDTH = 256

_state = {}  # shaders path, viewer, material, textures, temporary game dir; or a failed shaders path


def _studiomdl():
    """SourceIO's pylib studiomdl when its viewer takes in-memory materials, else ``None``."""
    compiled = sourceio_module('ui.export_nodes.compiled_preview')
    studiomdl = compiled.builtin_studiomdl() if compiled is not None else None
    if studiomdl is None or not all(hasattr(studiomdl, name) for name in ('OffscreenViewer', 'Material', 'Texture')):
        return None
    return studiomdl


def _shaders(settings):
    """SFM's shader folder next to the game root's mod folder, if its VertexLitGeneric is there."""
    return shaders_dir(settings.game_root)


def _sphere_mesh():
    """``(positions, normals, triangles, uvs)`` of a UV sphere of :data:`RADIUS`."""
    around, down = _SEGMENTS
    theta, phi = np.meshgrid(np.linspace(0.0, np.pi, down + 1), np.linspace(0.0, 2.0 * np.pi, around + 1),
                             indexing='ij')
    normals = np.stack((np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi), np.cos(theta)),
                       axis=-1).reshape(-1, 3).astype(np.float32)
    uvs = np.stack((phi / (2.0 * np.pi), theta / np.pi), axis=-1).reshape(-1, 2).astype(np.float32)
    corner = (np.arange(down)[:, None] * (around + 1) + np.arange(around)[None, :]).ravel()
    below = corner + around + 1
    # Clockwise seen from outside: Source's front faces (counter-clockwise ones are culled).
    triangles = np.concatenate((np.stack((corner, corner + 1, below), axis=1),
                                np.stack((corner + 1, below + 1, below), axis=1))).astype(np.int32)
    return normals * RADIUS, normals, triangles, uvs


def _viewer(shaders, game_root=None):
    """The viewer for ``shaders`` and game folder ``game_root`` (made once), or ``None`` when it
    can't be made. Without a game folder it gets an empty one: the row swatch's textures all come
    from memory. A tree's material loads its compiled textures from the model's own folder; an
    empty one there would also remount SourceIO's shared game filesystem away from the compiled
    preview's, losing its textures."""
    if _state.get('key') == (shaders, game_root):
        return _state.get('viewer')
    release()
    _state['key'], _state['shaders'] = (shaders, game_root), shaders
    studiomdl = _studiomdl()
    if studiomdl is None:
        return None
    try:
        size = phong_preview.SIZE
        viewer = studiomdl.OffscreenViewer(size, size, shader_dir=str(shaders))
        game = None if game_root else Path(tempfile.mkdtemp(prefix='sio_swatch_'))
        viewer.load_mesh(*_sphere_mesh(), materials=['swatch'], game_dir=game_root or str(game))
    except Exception as exc:  # no OpenGL context, a broken install: no HLMV sphere, the numpy one stays
        print(f'SourceIO UI: no HLMV material sphere: {exc}')
        return None
    # Orthographic like the numpy sphere, in Source's axes: the camera on −Y looking along +Y,
    # Z up, X right (eye x = x, eye y = z, eye z = −y − distance).
    view = np.array(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, -1.0, 0.0, -_CAMERA),
                     (0.0, 0.0, 0.0, 1.0)), np.float32)
    near, far = _CAMERA - 2.0 * RADIUS, _CAMERA + 2.0 * RADIUS
    projection = np.diag((1.0 / RADIUS, 1.0 / RADIUS, -2.0 / (far - near), 1.0)).astype(np.float32)
    projection[2, 3] = -(far + near) / (far - near)
    viewer.set_view_projection(view, projection)
    viewer.set_lights(LIGHTS, ambient=AMBIENT)
    viewer.set_background((0.0, 0.0, 0.0))
    _state.update(viewer=viewer, game=game, studiomdl=studiomdl, material=None, textures={})
    return viewer


def _texture(role, pixels, **flags):
    """The swatch's ``role`` texture, made once with ``flags`` and updated with ``pixels``
    ((H, W, 4) floats 0..1, top row first)."""
    pixels = np.ascontiguousarray(np.clip(pixels, 0.0, 1.0), dtype=np.float32)
    textures = _state['textures']
    if role in textures:
        textures[role].update(pixels)
    else:
        textures[role] = _state['studiomdl'].Texture.from_pixels(pixels, name=f'swatch_{role}', **flags)
    return textures[role]


def _solid(rgba):
    return np.tile(np.array(rgba, np.float32), (4, 4, 1))


def _params(row, look_values):
    """The swatch's VMT values, as Build writes them for ``row``, from the same averages as the
    numpy sphere."""
    base, metal, _, rows, _, tail, exponent, boost, tint, ranges, rimlight, rim_boost, rim_exponent = look_values[:13]
    mask, written, _ = phong_preview.phong_terms(look_values)
    srgb = np.where(np.array(base) <= 0.0031308, np.array(base) * 12.92,
                    1.055 * np.array(base) ** (1 / 2.4) - 0.055)
    is_metal = metal > 0.0
    params = dict.fromkeys(('$phongexponent', '$phongexponenttexture', '$phongtint', '$phongalbedotint',
                            '$phongwarptexture', '$lightwarptexture', '$rimlight', '$rimlightboost',
                            '$rimlightexponent', '$blendtintbybasealpha', '$color2'))
    params.update({
        '$basetexture': _texture('base', _solid((*srgb, metal))),
        '$bumpmap': _texture('normal', _solid((*row.normal_color, mask)), srgb=False, normal=True),
        '$phong': 1, '$phongboost': boost, '$phongfresnelranges': list(ranges),
    })
    textured = exponent <= 0.0
    if textured:
        params['$phongexponenttexture'] = _texture('exponent', _solid(((written - 1.0) / 149.0, metal, 0.0, 1.0)),
                                                   srgb=False)
    else:
        params['$phongexponent'] = exponent
    if textured and is_metal and tuple(tint) == (1.0, 1.0, 1.0):
        params['$phongalbedotint'] = 1  # the exponent texture's G is the metalness
    else:
        params['$phongtint'] = list(tint)
    warp = phong_warp_texels(row, rows, tail, metal >= FULL_METAL)  # as Build writes it
    if warp is not None:
        params['$phongwarptexture'] = _texture(
            'phongwarp', np.concatenate((warp, np.ones(warp.shape[:2] + (1,), np.float32)), axis=-1),
            srgb=False, clamp_s=True, clamp_t=True, mipmaps=False)
    if row.lightwarp is not None:
        line = np.ones((_LIGHTWARP_WIDTH, 4), np.float32)
        line[:, :3] = lightwarp_ramp(row, _LIGHTWARP_WIDTH) * 0.5  # the shader doubles the texel
        params['$lightwarptexture'] = _texture('lightwarp', np.tile(line, (16, 1, 1)), srgb=False,
                                               clamp_s=True, clamp_t=True, mipmaps=False)
    if rimlight:
        params.update({'$rimlight': 1, '$rimlightboost': rim_boost, '$rimlightexponent': rim_exponent})
    if is_metal:
        params.update({'$blendtintbybasealpha': 1, '$color2': [METAL_DIFFUSE] * 3})
    return params


def _request(row):
    """Set the swatch to ``row``'s look and ask the viewer for a frame (with depth); ``None`` when
    HLMV can't render it."""
    shaders = _shaders(bpy.context.scene.sio_character)
    viewer = _viewer(shaders) if shaders is not None else None
    if viewer is None:
        return None
    params = _params(row, phong_preview.look(row))
    material = _state['material']
    if material is None:
        material = _state['material'] = _state['studiomdl'].Material(
            'VertexLitGeneric', {key: value for key, value in params.items() if value is not None}, name='swatch')
        viewer.set_material(0, material)
    else:
        material.update(params)
    return viewer.request_frame(True)


def _pixels(frame):
    """A finished frame as display RGBA floats, bottom row first, transparent around the sphere."""
    rgba, depth = frame.result()
    pixels = rgba.astype(np.float32) / 255.0
    pixels[..., 3] = (depth < 1.0) if depth is not None else 1.0
    return pixels


def render(row):
    """``(SIZE, SIZE, 4)`` display RGBA floats, bottom row first, of ``row``'s material on the HLMV
    sphere (transparent around it), or ``None`` when HLMV can't render it. Waits for the frame."""
    frame = _request(row)
    return None if frame is None else _pixels(frame)


def available(settings):
    """HLMV can render the sphere: SFM's shaders by the game root, and no failed viewer for them."""
    shaders = _shaders(settings)
    return shaders is not None and not (_state.get('shaders') == shaders and _state.get('viewer') is None)


def _key(row, settings):
    return 'hlmv' + str(hash((phong_preview.look(row), tuple(row.normal_color), str(_shaders(settings)))))


#: Shown icon name → (cache key, request) of the newest look to render, and the frame being
#: rendered, if any: ``(key, shown, frame)``.
_wanted = {}
_frame = []


def _want(shown, key, request):
    """``icon_id`` of the sphere cached under ``key``; else ``request()`` (a frame, or ``None``)
    renders it in the background and the last sphere shown as ``shown`` stays meanwhile."""
    done = phong_preview.ready(key)
    if done is not None:
        phong_preview._shown[shown] = done
        return done
    _wanted[shown] = (key, request)
    if not bpy.app.timers.is_registered(_step):
        bpy.app.timers.register(_step, first_interval=0.02)
    return phong_preview._shown.get(shown)


def icon(row):
    """``icon_id`` of the row's HLMV sphere, ``None`` when HLMV can't render it or before its first
    frame. A new look is rendered by the viewer while the draw goes on (:func:`_step`); until it's
    done the row's last sphere stays."""
    settings = bpy.context.scene.sio_character
    if not available(settings):
        return None

    def request(name=row.mat.name):
        found = next((r for r in bpy.context.scene.sio_character.materials if r.mat and r.mat.name == name), None)
        return _request(found) if found is not None else None

    return _want(('hlmv', row.mat.name), _key(row, settings), request)


def shaders_dir(game_root):
    """SFM's shader folder next to the mod folder ``game_root``, if its VertexLitGeneric is there."""
    if not game_root:
        return None
    shaders = Path(bpy.path.abspath(game_root)).parent / 'platform' / 'shaders' / 'fxc'
    return shaders if (shaders / 'vertexlit_and_unlit_generic_vs30.vcs').is_file() else None


def vmt_text(vmt):
    """The VMT SourceIO writes for VMT node ``vmt``, without encoding its textures."""
    resolver = sourceio_module('source1.export_graph.resolver').GraphResolver()
    sourceio_module('source1.export_graph.textures').stub_textures(resolver, vmt)  # as graph_vmt_nodes uses it
    return resolver(vmt.outputs['Material']).vmt_text


def _live():
    return sourceio_module('source1.export_graph.live_textures')


def _request_vmt(tree_name, node_name, output_name, shaders, game_root):
    """Bind VMT node ``node_name``'s material to the swatch and ask for a frame; ``None`` when it or
    the viewer is gone. Its textures load from ``game_root`` as compiled, except the ones the
    compiled files don't match (looked at once per tree and viewer, SourceIO's
    ``texture_baseline`` for model output ``output_name``) or whose nodes changed since, which
    SourceIO makes in memory, as for its compiled preview."""
    tree = bpy.data.node_groups.get(tree_name)
    vmt = tree.nodes.get(node_name) if tree is not None else None
    viewer = _viewer(shaders, game_root) if vmt is not None else None
    if viewer is None:
        return None
    studiomdl, live = _state['studiomdl'], _live()
    baseline = _state.setdefault('baselines', {}).get(tree_name)
    output = tree.nodes.get(output_name)
    if baseline is None and output is not None:
        baseline = _state['baselines'][tree_name] = live.texture_baseline(output)
    baseline = baseline or {}
    material = studiomdl.Material.from_vmt(vmt_text(vmt), name='swatch')
    material.update(live.live_textures(vmt, material, studiomdl, _state.setdefault('graph_textures', {}), baseline))
    _state['material'] = None  # a row's sphere binds its own material again
    viewer.set_material(0, material)
    return viewer.request_frame(True)


def vmt_icon(vmt, output):
    """``icon_id`` of VMT node ``vmt``'s material on the HLMV sphere, with SFM's shaders and the
    compiled textures by ``output``'s game root; ``None`` when HLMV can't render it or before its
    first frame."""
    shaders = shaders_dir(output.game_root)
    game_root = str(Path(bpy.path.abspath(output.game_root)))
    if shaders is None or _studiomdl() is None or (_state.get('key') == (shaders, game_root)
                                                    and _state.get('viewer') is None):
        return None
    key = 'hlmvvmt' + str(hash((_live().node_signature(vmt), str(shaders), game_root)))
    tree_name, node_name = vmt.id_data.name, vmt.name
    return _want(('vmt', tree_name, node_name), key,
                 lambda: _request_vmt(tree_name, node_name, output.name, shaders, game_root))


def _step():
    """Timer: start a frame for one wanted sphere (one at a time: one swatch), and cache the
    frame once the viewer has it."""
    if not _frame and _wanted:
        shown, (key, request) = _wanted.popitem()
        try:
            frame = request()
        except Exception as exc:  # a broken install or value: no new sphere
            print(f'SourceIO UI: HLMV material sphere: {exc}')
            frame = None
        if frame is not None:
            _frame.append((key, shown, frame))
    if _frame and _frame[0][2].ready():
        key, shown, frame = _frame.pop()
        pixels = _pixels(frame)
        phong_preview._shown[shown] = phong_preview._cached(key, phong_preview.SIZE, lambda: pixels)
        phong_preview.redraw()
    return 0.02 if _frame or _wanted else None


def flush():
    """Render every wanted sphere now and cache it."""
    while _wanted or _frame:
        _step()
        if _frame:
            while not _frame[0][2].ready():
                time.sleep(0.001)


def release():
    """Drop the viewer, its temporary game folder and the spheres waiting for it."""
    game = _state.get('game')
    _state.clear()
    _wanted.clear()
    _frame.clear()
    if game is not None:
        shutil.rmtree(game, ignore_errors=True)


def unregister():
    """Release the viewer."""
    if bpy.app.timers.is_registered(_step):
        bpy.app.timers.unregister(_step)
    release()
