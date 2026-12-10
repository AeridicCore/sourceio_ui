"""The link table: each panel field of a material row and the generated nodes that hold it.

A :class:`Link` owns ``fields`` of the row and the nodes of ``roles`` (see :mod:`chains`).
``forward`` writes the row's values into the nodes; ``inverse`` reads them back as
``{field: value}`` (``None``: the nodes hold no panel value, an override). ``nodes`` is
``chains.material_nodes(tree, row.mat)``.
"""

from dataclasses import dataclass
from typing import Callable

from . import build
from .scan import phong_sources, shifted


@dataclass(frozen=True)
class Link:
    fields: tuple
    roles: tuple
    kind: str  # 'value', 'derived' or 'structure'
    forward: Callable
    inverse: Callable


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
    return Link((field,), ('vmt',), 'value', forward, inverse)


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


MATERIAL_LINKS = (
    *(_vmt_copy(field) for field in ('phong_boost', 'phong_exponent', 'phong_tint', 'phong_fresnel_ranges',
                                     'rimlight', 'rimlight_boost', 'rimlight_exponent')),
    Link(('use_ambient_occlusion', 'ambient_occlusion', 'ambient_occlusion_tint'), ('vmt',), 'value',
         _ao_forward, _ao_inverse),
    Link(('base_color',), ('base_solid',), 'value', _base_color_forward, _base_color_inverse),
    Link(('normal_color',), ('flat_normal',), 'value', _normal_color_forward, _normal_color_inverse),
    Link(('phong_warp_rows',), ('phongwarp',), 'value', _fresnel_forward, _fresnel_inverse),
    _offset_link('roughness_offset', 'Roughness', ('roughness_offset',),
                 (('pbr_to_phong', 'Roughness', 'pbr_to_phong'),)),
    # PBR to Phong takes the metalness only with the exponent texture.
    _offset_link('metallic_offset', 'Metalness', ('metal_offset', 'metal_offset_exp'),
                 (('metal_combine', 'A', 'metal_combine'), ('pbr_to_phong', 'Metalness', 'exponent_vtf'))),
)


def links_for_fields(fields: set) -> list:
    """The links owning any of ``fields``."""
    return [link for link in MATERIAL_LINKS if fields.intersection(link.fields)]


def links_for_roles(roles: set) -> list:
    """The links owning nodes of any of ``roles``."""
    return [link for link in MATERIAL_LINKS if roles.intersection(link.roles)]


def apply_inverse(row, values: dict) -> None:
    """Write an inverse's ``{field: value}`` into ``row`` (``phong_warp_rows``: the Fresnel of
    each row Build linked, in order)."""
    for field, value in values.items():
        if field == 'phong_warp_rows':
            for warp_row, fresnel in zip(_warp_rows(row), value):
                warp_row.fresnel = fresnel
        else:
            setattr(row, field, value)
