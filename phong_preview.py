"""A material sphere for the Phong panel: what the exported VMT's phong values do, worked out
with the shader's own math (SDK 2013 VertexLitGeneric, as decompiled from SFM) under one
fixed key light, so a change to any phong value shows at once.

Not a render: one light, no shadows or environment, and the material's roughness, metalness and
base colour as their texture averages."""

from concurrent.futures import ThreadPoolExecutor

import bpy
import bpy.utils.previews
import numpy as np

from .build import (FULL_METAL, METAL_DIFFUSE, PHONG_WARP_SIZE, REFERENCE_PEAK, REFERENCE_RANGES,
                    SOFT_TAIL, SPREAD, _thumbnail, fresnel_at, fresnel_ranges, lightwarp_ramp,
                    roughness_mask, soft_tail, sourceio_module, warp_at, warp_layers, warp_rows)
from .scan import phong_sources, shifted, trace_base, trace_specular

#: Columns the sphere samples each phong warp ramp at: the texture's own, so the steep start of
#: the soft highlight's curve shows as written (64 left a ring around the highlight).
WARP_COLUMNS = PHONG_WARP_SIZE[0]
#: Pixels per side of the phong warp icon.
WARP_ICON = 128

#: Pixels per side of the sphere (Blender scales icons down smoothly, up with steps), and
#: supersampling per side for a smooth silhouette.
SIZE, SAMPLES = 256, 2
#: ``(direction, strength)`` of the lights: a key from the upper left in front, and a back light
#: from the upper right behind, which is where Fresnel shows (on the edges facing it). The
#: ambient light also lights the rim. Picked so a dark cloth and the reference gold both read.
LIGHTS = tuple((np.array(d) / np.linalg.norm(d), s)
               for d, s in (((-0.45, 0.55, 0.7), 1.0), ((0.6, 0.45, -0.65), 0.6)))
AMBIENT = 0.05

#: Means of images already read, keyed by :func:`_image_key`: reading a 4K image takes a
#: moment, and the panel redraws often.
_means = {}


def _image_key(image):
    """Cache key of ``image``: its name, size and packed data or file."""
    return (image.name, tuple(image.size),
            image.packed_file.as_pointer() if image.packed_file else image.filepath)


def _image_mean(image):
    """``(raw RGBA mean, linear RGB mean)`` of ``image``; 8-bit colour images hold sRGB."""
    key = _image_key(image)
    if key not in _means:
        pixels = np.empty(len(image.pixels), np.float32)
        image.pixels.foreach_get(pixels)
        pixels = pixels.reshape(-1, 4)
        rgb = pixels[:, :3]
        if not image.is_float and image.colorspace_settings.name != 'Non-Color':
            rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
        if len(_means) > 32:
            _means.clear()
        _means[key] = (pixels.mean(axis=0), rgb.mean(axis=0))
    return _means[key]


#: Channel samples (build's F0_SAMPLES² thumbnail) of images already read, keyed as :data:`_means`.
_thumbnails = {}


def _source_samples(source):
    """A :class:`scan.Source`'s samples before its offset: the value, or its image channel's
    thumbnail (cached: the panel reads it on every redraw)."""
    image, channel, value, offset = source
    if image is None:
        return np.float32(value)
    key = _image_key(image)
    if key not in _thumbnails:
        if len(_thumbnails) > 32:
            _thumbnails.clear()
        _thumbnails[key] = _thumbnail(image)[0]
    return _thumbnails[key][..., 'RGBA'.index(channel)]


def source_mean(source):
    """Mean of a :class:`scan.Source` as the export reads it: offset and clamped per texel."""
    return float(np.mean(shifted(_source_samples(source), source.offset)))


def slider_offset(source, total):
    """The offset that makes the source's mean (offset and clamped per texel) ``total``: the
    mean rises with the offset, so bisect between taking every texel to 0 and to 1."""
    samples = np.asarray(_source_samples(source), np.float32)
    low, high = -float(samples.max()), 1.0 - float(samples.min())
    for _ in range(40):
        middle = (low + high) / 2.0
        if np.mean(shifted(samples, middle)) < total:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


#: Build's soft tail K per roughness image and offset, keyed as :data:`_means`: it reads the
#: whole image.
_tails = {}


def warp_tail(sources):
    """:func:`build.soft_tail` of the ``phong_sources``, cached per roughness image: the tail K
    that sets the exponent Build writes, so the sphere reads the warp ramps where SFM will."""
    if source_mean(sources['Metalness']) >= FULL_METAL:  # as build.full_metal, from the cached mean
        return SOFT_TAIL
    image, channel, value, offset = sources['Roughness']
    if image is None:
        return soft_tail(sources)
    key = _image_key(image) + (channel, round(offset, 4))
    if key not in _tails:
        if len(_tails) > 32:
            _tails.clear()
        _tails[key] = soft_tail(sources)
    return _tails[key]


def look(row):
    """The row's preview inputs as a hashable tuple (rounded, so it keys the icon cache)."""
    sources = phong_sources(row)
    metal = source_mean(sources['Metalness'])
    rough = source_mean(sources['Roughness'])
    base = (tuple(_image_mean(row.base_image)[1]) if row.base_image is not None
            else tuple(row.base_color[:3]))
    # As build.mean_f0: the colour Blender renders sets metal's reflectance.
    rendered = base if row.base_image is not None else tuple(trace_base(row.mat)[1][:3])
    luminance = float(np.dot(rendered, (0.2126, 0.7152, 0.0722)))
    dielectric = trace_specular(row.mat)[0]
    f0 = dielectric + (luminance - dielectric) * metal
    # As build.warp_ranges: the Fresnel curve in the warp's rows.
    rows = REFERENCE_RANGES if metal >= FULL_METAL else fresnel_ranges(f0)
    # 64 steps: fewer show as rings on the sphere.
    ramp = (tuple(map(tuple, lightwarp_ramp(row, 64))) if row.lightwarp is not None else None)
    tail = warp_tail(sources)
    # The warp Build writes: the ticked ramps, or at exponent 0 the default ones.
    layers = warp_layers(row, rows, tail, metal >= FULL_METAL, WARP_COLUMNS)
    warp = None if layers is None else (tuple(np.round(layers[0], 4).tolist()),
                                        tuple(np.round(layers[1], 4).ravel().tolist()))
    values = (base, metal, rough, rows, dielectric, tail, row.phong_exponent, row.phong_boost,
              tuple(row.phong_tint), tuple(row.phong_fresnel_ranges), row.rimlight,
              row.rimlight_boost, row.rimlight_exponent)
    rounded = lambda value: round(float(value), 4)  # noqa: E731 (also turns numpy floats into keys)
    return tuple(tuple(map(rounded, v)) if isinstance(v, tuple) else
                 v if isinstance(v, bool) else rounded(v) for v in values) + (ramp, warp)


def phong_terms(look_values):
    """``(mask, written, n)`` the export writes for the look: the phong mask (normal map alpha),
    the exponent Source reads (``$phongexponent``, or the lowered one in the exponent texture,
    which Source floors at 1) and the roughness's own exponent n (0 with ``$phongexponent``)."""
    _, metal, rough, _, dielectric, tail, exponent = look_values[:7]
    if exponent > 0.0:  # one exponent; the mask from the roughness
        return float(roughness_mask(rough)), exponent, 0.0
    n = float(sourceio_module('ui.export_nodes.nodes.textures.texture_ops').phong_exponent(
        np.float32(rough)))
    level = (dielectric / SPREAD ** 2) + (1.0 - dielectric / SPREAD ** 2) * metal
    return (min(level * (n + 2.0) / REFERENCE_PEAK, 1.0),
            max(n / (max(tail, 1e-6) * SPREAD ** 2), 1.0), n)


def sphere(look_values):
    """``(SIZE, SIZE, 4)`` display (sRGB) RGBA pixels, bottom row first, of a sphere seen
    head-on with the look's phong values (see :func:`look`)."""
    (base, metal, rough, rows, dielectric, tail, exponent, boost, tint, ranges, rimlight,
     rim_boost, rim_exponent, ramp, warp) = look_values
    base, tint = np.array(base), np.array(tint)
    axis = (np.arange(SIZE * SAMPLES) + 0.5) / (SIZE * SAMPLES) * 2.0 - 1.0
    x, y = np.meshgrid(axis, axis)  # y up: Blender images run bottom to top
    inside = (x * x + y * y < 1.0).astype(np.float32)
    facing = np.sqrt(np.clip(1.0 - x * x - y * y, 0.0, 1.0))  # N·V, V = (0, 0, 1)
    normal = np.stack((x, y, facing), axis=-1)
    reflected = 2.0 * facing[..., None] * normal - (0.0, 0.0, 1.0)  # the view mirrored about N
    fresnel = np.maximum(fresnel_at(ranges, (1.0 - facing) ** 2), 0.0)
    v = np.clip(fresnel, 0.0, 1.0)  # the phong warp row: Source reads it clamped
    mask, written, n = phong_terms(look_values)
    if exponent > 0.0:  # one exponent; the mask from the roughness, as the export
        strength = fresnel
        lobe_of = lambda r_dot_l: r_dot_l ** exponent  # noqa: E731
    elif tuple(tint) == (1.0, 1.0, 1.0):  # exponent texture: $phongalbedotint by the metalness
        tint = 1.0 + (base - 1.0) * metal
    if warp is not None:  # the texture as written: s × warp(s, v), no Fresnel besides
        positions = np.array(warp[0], np.float32)
        ramps = np.array(warp[1], np.float32).reshape(len(positions), WARP_COLUMNS, 3)
        strength = np.ones_like(v)
        lobe_of = lambda r_dot_l: r_dot_l ** written  # noqa: E731
    light, specular = AMBIENT, 0.0
    for direction, power in LIGHTS:
        n_dot_l = normal @ direction
        # Diffuse: half-Lambert squared (the phong path), or the light warp ramp at (N·L + 1) / 2.
        half = np.clip(n_dot_l * 0.5 + 0.5, 0.0, 1.0)
        if ramp is None:
            falloff = (half * half)[..., None]
        else:
            table = np.array(ramp)
            falloff = table[np.minimum((half * len(table)).astype(int), len(table) - 1)]
        light = light + power * falloff
        r_dot_l = np.clip(reflected @ direction, 1e-6, 1.0)
        term = (power * lobe_of(r_dot_l) * np.clip(n_dot_l, 0.0, 1.0))[..., None]
        if warp is not None:  # the texture as written (clipped) at the strength the shader reads
            term = term * np.clip(warp_at(positions, ramps, r_dot_l ** written, v), 0.0, 1.0)
        specular = specular + term
    diffuse = base * light * (1.0 + (METAL_DIFFUSE - 1.0) * metal)
    specular = specular * (strength * mask * boost)[..., None] * tint
    rim = 0.0
    if rimlight:  # ambient-lit, up-facing, untinted (as seen in SFM)
        rim = (AMBIENT * rim_boost * (1.0 - facing) ** rim_exponent * np.clip(y, 0.0, 1.0))[..., None]
    colour = diffuse + np.maximum(specular, rim)

    # Soft clip, so a boosted highlight keeps its shape instead of a flat white disc; then sRGB.
    colour = (1.0 - np.exp(-colour)) * inside[..., None]
    colour = np.where(colour <= 0.0031308, colour * 12.92, 1.055 * colour ** (1 / 2.4) - 0.055)
    blocks = np.concatenate((colour, inside[..., None]), axis=-1)
    pixels = blocks.reshape(SIZE, SAMPLES, SIZE, SAMPLES, 4).mean(axis=(1, 3))
    pixels[..., :3] /= np.maximum(pixels[..., 3:], 1e-6)  # premultiplied → straight alpha
    return pixels.astype(np.float32)


_previews = None
#: ``(kind, material name)`` → ``icon_id`` shown last, kept on screen while the next one renders.
_shown = {}
#: Preview key → the numpy sphere being rendered on :data:`_pool`.
_jobs = {}
_pool = None


def _cached(key, size, make):
    """``icon_id`` of the preview ``key``, its RGBA float pixels made by ``make()`` when new."""
    global _previews
    if _previews is None or len(_previews) > 64:
        if _previews is not None:
            bpy.utils.previews.remove(_previews)
            _shown.clear()  # their icons went with them
        _previews = bpy.utils.previews.new()
    preview = _previews.get(key)
    if preview is None:
        preview = _previews.new(key)
        preview.image_size = (size, size)
        preview.image_pixels_float.foreach_set(make().ravel())
    return preview.icon_id


def ready(key):
    """``icon_id`` of the preview ``key`` when it has been made, else ``None``."""
    preview = _previews.get(key) if _previews is not None else None
    return preview.icon_id if preview is not None else None


def redraw():
    """Redraw the 3D views (the sidebar shows the spheres)."""
    for window in getattr(bpy.context.window_manager, 'windows', ()):
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def icon(row):
    """``icon_id`` of the row's sphere. A new look renders on a worker thread, so the draw never
    waits: until it's done the row's last sphere stays (``None`` before the first)."""
    global _pool
    values = look(row)
    key, shown = str(hash(values)), ('numpy', row.mat.name)
    done = ready(key)
    if done is not None:
        _shown[shown] = done
        return done
    if key not in _jobs:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sio_sphere')
        _jobs[key] = (_pool.submit(sphere, values), shown)
        if not bpy.app.timers.is_registered(_collect):
            bpy.app.timers.register(_collect, first_interval=0.02)
    return _shown.get(shown)


def _collect():
    """Timer: hand finished spheres to the icon cache (only the main thread may) and redraw."""
    finished = [(key, job) for key, job in _jobs.items() if job[0].done()]
    for key, (future, shown) in finished:
        del _jobs[key]
        try:
            pixels = future.result()
        except Exception as exc:  # a bad value must not stop the next ones
            print(f'SourceIO UI: material sphere: {exc}')
            continue
        _shown[shown] = _cached(key, SIZE, lambda: pixels)
    if finished:
        redraw()
    return 0.02 if _jobs else None


def flush():
    """Wait for the spheres being rendered and cache them."""
    for future, _ in list(_jobs.values()):
        future.exception()  # waits
    _collect()


def warp_icon(row):
    """``icon_id`` of the row's phong warp ramps blended (what the user designs; the sphere shows
    them over the highlight): across the highlight's edge → centre, down Fresnel 0 → 1."""
    values = look(row)

    def make():
        centres = (np.arange(WARP_ICON) + 0.5) / WARP_ICON
        u, v = np.meshgrid(centres, centres)
        colour = np.clip(warp_at(*warp_rows(row, WARP_ICON), u, v), 0.0, 1.0)
        # sRGB, as the ramp widgets above it show the same colours.
        colour = np.where(colour <= 0.0031308, colour * 12.92, 1.055 * colour ** (1 / 2.4) - 0.055)
        pixels = np.ones((WARP_ICON, WARP_ICON, 4), np.float32)
        pixels[..., :3] = colour[::-1]  # icons run bottom to top
        return pixels

    return _cached('warp' + str(hash(values)), WARP_ICON, make)


def graph_warp_icon(warp):
    """``icon_id`` of SourceIO Phong Warp node ``warp``'s texture as it bakes (sRGB, as the ramp
    widgets show the colours), keyed by the node and its ramps; 0 when it can't bake yet."""
    node_signature = sourceio_module('source1.export_graph.live_textures').node_signature

    def make():
        texture = sourceio_module('source1.export_graph.resolver').GraphResolver()(warp.outputs['texture'])
        pixels = np.array(texture.bake((WARP_ICON, WARP_ICON)), np.float32)  # bottom row first, as icons run
        colour = np.clip(pixels[..., :3], 0.0, 1.0)
        pixels[..., :3] = np.where(colour <= 0.0031308, colour * 12.92, 1.055 * colour ** (1 / 2.4) - 0.055)
        pixels[..., 3] = 1.0
        return pixels

    try:
        return _cached('graphwarp' + str(hash(node_signature(warp))), WARP_ICON, make)
    except Exception as exc:  # a ramp not connected yet: no strip, the rows still show
        print(f'SourceIO UI: phong warp strip: {exc}')
        return 0


def unregister():
    """Free the sphere previews and stop the worker."""
    global _previews, _pool
    if bpy.app.timers.is_registered(_collect):
        bpy.app.timers.unregister(_collect)
    _jobs.clear()
    _shown.clear()
    if _pool is not None:
        _pool.shutdown(wait=True, cancel_futures=True)
        _pool = None
    if _previews is not None:
        bpy.utils.previews.remove(_previews)
        _previews = None
