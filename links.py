"""The link table: each panel field of a material row and the generated nodes that hold it.

A :class:`Link` owns ``fields`` of the row and the nodes of ``roles`` (see :mod:`chains`).
``forward`` writes the row's values into the nodes; ``inverse`` reads them back as
``{field: value}`` (``None``: the nodes hold no panel value, an override). ``nodes`` is
``chains.material_nodes(tree, row.mat)``. A ``value`` link writes node values in place; a
``structure`` link's field decides which nodes exist: its forward rebuilds the chains
(:func:`chains.rebuild_chain`) and its inverse reads which nodes are there.
"""

from dataclasses import dataclass
from typing import Callable

from . import build
from .chains import ROLE_CHAIN, rebuild_chain
from .scan import phong_sources, shifted

#: (role, property) node values only the derived values (Task 4's ``derive``) write: no field
#: has them. ``('phongwarp_ramp', 'color_ramp')``: the default warp's ramp stops (Phong Warp
#: unticked).
DERIVED_ONLY = frozenset({
    ('pbr_to_phong', 'dielectric_mask'), ('pbr_to_phong', 'exponent_scale'),
    ('pbr_to_phong', 'mask_gloss_power'), ('pbr_to_phong', 'mask_gloss_reference'),
    ('pbr_to_phong', 'energy_peak'), ('vmt', 'color'), ('vmt', 'blend_tint_by_base_alpha'),
    ('vmt', 'phong_albedo_tint'), ('phongwarp_ramp', 'color_ramp'),
})
#: (role, property) of the material's place: Build sets them, :func:`chains.rebuild_chain` keeps
#: them, no link writes them.
IDENTITY = frozenset({('vmt', 'vmt_path'), ('vmt', 'mat')})


@dataclass(frozen=True)
class Link:
    fields: tuple
    roles: tuple
    kind: str  # 'value', 'derived' or 'structure'
    forward: Callable
    inverse: Callable
    #: (role, property) node values the link writes; a structure link also owns every other
    #: property of its roles' nodes (see :func:`owners`).
    props: tuple = ()


def _paused(row):
    return build._updates_paused(row.id_data.sio_character.tree)


def _first(nodes, role):
    found = nodes.get(role)
    return found[0] if found else None


def _phong(row):
    """Build writes the phong and rim values only on a phong VERTEXLIT material."""
    return row.shader == 'VERTEXLIT' and row.phong


def _vertexlit(row):
    """Build writes the ambient occlusion only on VERTEXLIT."""
    return row.shader == 'VERTEXLIT'


def _vmt_copy(field):
    """A VMT node value of the same name as the row's ``field``."""
    def forward(row, nodes):
        vmt = _first(nodes, 'vmt')
        if vmt is not None and _phong(row):
            with _paused(row):
                setattr(vmt, field, getattr(row, field))

    def inverse(row, nodes):
        vmt = _first(nodes, 'vmt')
        if vmt is None or not _phong(row):
            return {}
        value = getattr(vmt, field)
        return {field: tuple(value) if hasattr(value, '__len__') else value}
    return Link((field,), ('vmt',), 'value', forward, inverse, (('vmt', field),))


def _ao_forward(row, nodes):
    vmt = _first(nodes, 'vmt')
    if vmt is None or not _vertexlit(row):
        return
    with _paused(row):
        if row.use_ambient_occlusion:
            vmt.ambient_occlusion, vmt.ambient_occlusion_tint = row.ambient_occlusion, row.ambient_occlusion_tint
        else:
            vmt.ambient_occlusion = 0.0


def _ao_inverse(row, nodes):
    vmt = _first(nodes, 'vmt')
    if vmt is None or not _vertexlit(row):
        return {}
    if vmt.ambient_occlusion <= 0.0:
        return {'use_ambient_occlusion': False}
    return {'use_ambient_occlusion': True, 'ambient_occlusion': vmt.ambient_occlusion,
            'ambient_occlusion_tint': tuple(vmt.ambient_occlusion_tint)}


def _base_color_forward(row, nodes):
    solid = _first(nodes, 'base_solid')
    if solid is not None:
        r, g, b, a = row.base_color
        with _paused(row):
            solid.color = (build.linear_to_srgb(r), build.linear_to_srgb(g), build.linear_to_srgb(b), a)


def _base_color_inverse(row, nodes):
    solid = _first(nodes, 'base_solid')
    if solid is None:
        return {}
    r, g, b, a = solid.color
    return {'base_color': (build.srgb_to_linear(r), build.srgb_to_linear(g), build.srgb_to_linear(b), a)}


def _normal_color_forward(row, nodes):
    solid = _first(nodes, 'flat_normal')
    if solid is not None:
        with _paused(row):
            solid.color = (*row.normal_color, 1.0)


def _normal_color_inverse(row, nodes):
    solid = _first(nodes, 'flat_normal')
    return {} if solid is None else {'normal_color': tuple(solid.color[:3])}


def _warp_rows(row):
    """The rows the Phong Warp node's inputs stand for, in Build's order."""
    return [r for r in row.phong_warp_rows if r.ramp is not None]


def _fresnel_forward(row, nodes):
    warp = _first(nodes, 'phongwarp')
    if warp is not None and row.use_phong_warp:
        with _paused(row):
            for index, warp_row in enumerate(_warp_rows(row)[:warp.ramp_count], 1):
                warp.inputs[f'Fresnel {index}'].default_value = warp_row.fresnel


def _fresnel_inverse(row, nodes):
    """Only the ticked rows: unticked, the node holds Build's default warp."""
    warp = _first(nodes, 'phongwarp')
    if warp is None or not row.use_phong_warp:
        return {}
    return {'phong_warp_rows': tuple(warp.inputs[f'Fresnel {index}'].default_value
                                     for index in range(1, warp.ramp_count + 1))}


def _offset_link(field, label, offset_roles, value_inputs):
    """``field`` (an offset) ↔ the ``B`` of its Math nodes (``offset_roles``) or, for a value
    source, the inputs holding ``shifted(value, offset)`` (``value_inputs``: ``(role, socket,
    present)``, used while the material has a node of role ``present``)."""
    def holders(nodes):
        return [(nodes[role][0], socket) for role, socket, present in value_inputs
                if role in nodes and present in nodes]

    def forward(row, nodes):
        if not _phong(row):
            return
        offset = getattr(row, field)
        source = phong_sources(row)[label]
        with _paused(row):
            for role in offset_roles:
                for node in nodes.get(role, ()):
                    node.inputs['B'].default_value = offset
            if source.image is None:
                for node, socket in holders(nodes):
                    node.inputs[socket].default_value = float(shifted(source.value, offset))

    def inverse(row, nodes):
        if not _phong(row):
            return {}
        for role in offset_roles:
            node = _first(nodes, role)
            if node is not None:
                return {field: node.inputs['B'].default_value}
        found = holders(nodes)
        if not found:
            return {}
        source = phong_sources(row)[label]
        if source.image is not None:
            return {field: 0.0}  # no Math node: no offset
        node, socket = found[0]
        held, current = node.inputs[socket].default_value, getattr(row, field)
        if abs(float(shifted(source.value, current)) - held) < 1e-6:
            return {field: current}  # the row's offset gives it (clamped ends)
        return {field: held - float(source.value)}
    roles = (*offset_roles, *(role for role, _, _ in value_inputs))
    return Link((field,), roles, 'value', forward, inverse)


def _chain_roles(*names):
    return tuple(role for role, chain in ROLE_CHAIN.items() if chain in names)


def _rebuild(row, *names):
    for name in names:
        rebuild_chain(row.id_data.sio_character, row, name)


def _structure(fields, chains, inverse, forward=None):
    """Link of ``fields`` deciding the nodes of ``chains``: its forward rebuilds them."""
    def rebuild(row, nodes):
        _rebuild(row, *chains)
    return Link(fields, _chain_roles(*chains), 'structure', forward or rebuild, inverse)


def _phong_forward(row, nodes):
    """The VMT's phong values and every chain the phong path changes (normal brings exponent)."""
    vmt = _first(nodes, 'vmt')
    if vmt is None or not _vertexlit(row):
        return
    phong = build.material_sources(row) is not None  # sets the phong values of a new phong row
    with _paused(row):
        build.write_phong(vmt, row, phong)
    _rebuild(row, 'base', 'normal', 'phongwarp', 'lightwarp')


def _phong_inverse(row, nodes):
    vmt = _first(nodes, 'vmt')
    return {'phong': vmt.phong} if vmt is not None and _vertexlit(row) else {}


def _exponent_forward(row, nodes):
    """Rebuild when ``$phongexponent`` crossed 0: the exponent texture comes or goes, the
    roughness channel's size and the default warp follow it."""
    if _phong(row) and 'pbr_to_phong' in nodes and build._exponent_textured(row) != ('exponent_vtf' in nodes):
        _rebuild(row, 'normal', 'phongwarp')


def _exponent_inverse(row, nodes):
    """The VMT's ``$phongexponent`` (the value link) holds it."""
    return {}


def _base_inverse(row, nodes):
    image = _first(nodes, 'base_image')
    if image is not None:
        return {'base_image': image.image}
    return {'base_image': None} if 'base_solid' in nodes else {}


def _normal_inverse(row, nodes):
    vmt = _first(nodes, 'vmt')
    if vmt is None or row.shader == 'EYEREFRACT' or vmt.inputs.get('Normal texture') is None:
        return {}
    image = _first(nodes, 'normal_image')
    if image is None:  # a flat normal, or no normal map
        return {'normal_image': None}
    flip = _first(nodes, 'flip_green')
    return {'normal_image': image.image, 'flip_green': flip is not None and flip.flip_green}


def _lightwarp_inverse(row, nodes):
    if not _phong(row) or 'vmt' not in nodes:
        return {}
    ramp = _first(nodes, 'lightwarp_ramp')
    return {'use_lightwarp': False} if ramp is None else {'lightwarp': ramp.ramp}


def _warp_inverse(row, nodes):
    """The Phong Warp node's ramps as the rows, ``((fresnel, ramp texture), ...)`` over its
    ``ramp_count``. Unticked at ``$phongexponent`` 0 the node holds Build's default warp, not
    rows; unticked above 0 a warp there was added in the graph: it ticks Phong Warp."""
    if not _phong(row) or 'vmt' not in nodes:
        return {}
    warp = _first(nodes, 'phongwarp')
    if warp is None:  # without ramps Build makes a white Solid Color
        return {'use_phong_warp': False} if row.use_phong_warp and 'phongwarp_solid' not in nodes else {}
    if not row.use_phong_warp and build._exponent_textured(row):
        return {}
    rows = []
    for index in range(1, warp.ramp_count + 1):
        socket = warp.inputs[f'Ramp {index}']
        source = socket.links[0].from_node if socket.is_linked else None
        if source is not None and source.bl_idname == 'SourceIOColorRampNode' and source.ramp is not None:
            rows.append((warp.inputs[f'Fresnel {index}'].default_value, source.ramp))
    return {'phong_warp_rows': tuple(rows), 'use_phong_warp': True}


def _iris_inverse(row, nodes):
    image = _first(nodes, 'iris_image')
    return {} if image is None else {'iris_image': image.image}


# Structure links come after the value links: a merge of their inverses keeps the structure's
# ``phong_warp_rows`` (rows and Fresnels) over the Fresnels alone.
MATERIAL_LINKS = (
    *(_vmt_copy(field) for field in ('phong_boost', 'phong_exponent', 'phong_tint', 'phong_fresnel_ranges',
                                     'rimlight', 'rimlight_boost', 'rimlight_exponent')),
    Link(('use_ambient_occlusion', 'ambient_occlusion', 'ambient_occlusion_tint'), ('vmt',), 'value',
         _ao_forward, _ao_inverse, (('vmt', 'ambient_occlusion'), ('vmt', 'ambient_occlusion_tint'))),
    Link(('base_color',), ('base_solid',), 'value', _base_color_forward, _base_color_inverse,
         (('base_solid', 'color'),)),
    Link(('normal_color',), ('flat_normal',), 'value', _normal_color_forward, _normal_color_inverse,
         (('flat_normal', 'color'),)),
    Link(('phong_warp_rows',), ('phongwarp',), 'value', _fresnel_forward, _fresnel_inverse),
    _offset_link('roughness_offset', 'Roughness', ('roughness_offset',),
                 (('pbr_to_phong', 'Roughness', 'pbr_to_phong'),)),
    # PBR to Phong takes the metalness only with the exponent texture.
    _offset_link('metallic_offset', 'Metalness', ('metal_offset', 'metal_offset_exp'),
                 (('metal_combine', 'A', 'metal_combine'), ('pbr_to_phong', 'Metalness', 'exponent_vtf'))),
    Link(('phong',), ('vmt',), 'structure', _phong_forward, _phong_inverse,
         (('vmt', 'phong'), ('vmt', 'phong_fresnel_enabled'))),
    _structure(('phong_exponent',), ('exponent',), _exponent_inverse, _exponent_forward),
    _structure(('base_image',), ('base',), _base_inverse),
    _structure(('normal_image', 'flip_green'), ('normal',), _normal_inverse),
    _structure(('use_lightwarp', 'lightwarp'), ('lightwarp',), _lightwarp_inverse),
    _structure(('use_phong_warp', 'phong_warp_rows'), ('phongwarp',), _warp_inverse),
    _structure(('iris_image',), ('iris',), _iris_inverse),
)


def owners(role: str, prop: str) -> list:
    """The links owning node property ``prop`` of ``role``'s nodes: those listing it in
    ``props``, else (unless derived or the material's identity) the structure link of the
    role's chain, which builds the node."""
    listed = [link for link in MATERIAL_LINKS if (role, prop) in link.props]
    if listed or (role, prop) in DERIVED_ONLY | IDENTITY or role not in ROLE_CHAIN:
        return listed
    return [link for link in MATERIAL_LINKS if link.kind == 'structure' and role in link.roles]


def links_for_fields(fields: set) -> list:
    """The links owning any of ``fields``."""
    return [link for link in MATERIAL_LINKS if fields.intersection(link.fields)]


def links_for_roles(roles: set) -> list:
    """The links owning nodes of any of ``roles``."""
    return [link for link in MATERIAL_LINKS if roles.intersection(link.roles)]


def _set_warp_rows(row, rows):
    """The rows Build links (:func:`_warp_rows`) become ``rows``, ``[(fresnel, ramp)]``: extra
    ones go, missing ones are added at the end; rows without a ramp stay."""
    collection = row.phong_warp_rows
    linked = [index for index, warp_row in enumerate(collection) if warp_row.ramp is not None]
    kept = linked[:len(rows)]
    for index in reversed(linked[len(rows):]):
        collection.remove(index)
    added = len(rows) - len(kept)
    for _ in range(added):
        collection.add()
    targets = kept + list(range(len(collection) - added, len(collection)))
    for index, (fresnel, ramp) in zip(targets, rows):
        collection[index].fresnel, collection[index].ramp = fresnel, ramp


def apply_inverse(row, values: dict) -> None:
    """Write an inverse's ``{field: value}`` into ``row`` in order. ``phong_warp_rows``: the
    Fresnel of each row Build linked (value link), or ``(fresnel, ramp)`` pairs the linked rows
    become (structure link)."""
    for field, value in values.items():
        if field == 'phong_warp_rows':
            if value and isinstance(value[0], tuple):
                _set_warp_rows(row, value)
            else:
                for warp_row, fresnel in zip(_warp_rows(row), value):
                    warp_row.fresnel = fresnel
        else:
            setattr(row, field, value)
