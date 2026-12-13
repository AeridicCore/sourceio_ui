"""The link table: each panel field of a material row and the generated nodes that hold it; and
Model Setup's and the eye settings' fields and the model output and eye nodes (:data:`MODEL_LINKS`).

A :class:`Link` owns ``fields`` of the row and the nodes of ``roles`` (see :mod:`chains`).
``forward`` writes the row's values into the nodes; ``inverse`` reads them back as
``{field: value}`` (``{}`` when its nodes aren't there). ``nodes`` is
``chains.material_nodes(tree, row.mat)``. A ``value`` link writes node values in place; a
``structure`` link's field decides which nodes exist: its forward rebuilds the chains
(:func:`chains.rebuild_chain`) and its inverse reads which nodes are there.

"Set in Nodes": :func:`read_back` records a node value no field holds (a derived one, or one
no link writes) that was edited in the graph as an override of the row (``node_overrides``),
which forward sync never overwrites until :func:`reset_to_panel`. A chain rewired in the
graph so the table can't read it is ``custom`` (:func:`chain_state`): forward sync leaves it
as it is and its structure isn't read back.
"""

import dataclasses
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Callable

import bpy

from . import build, derive, eyes
from .chains import (DEPENDENTS, DERIVED_CHAINS, LINKS_TAG, MATERIAL_TAG, ROLE_CHAIN, ROLE_TAG, TREE_TAG,
                     incoming_links, material_nodes, rebuild_chain)
from .model_plan import in_folder
from .scan import phong_sources, shifted
from .sourceio_api import sourceio_module

#: (role, property) node values only :func:`derive.apply` writes: no field has them.
#: ``('phongwarp_ramp', 'color_ramp')``: the default warp's ramp stops (Phong Warp unticked).
DERIVED_ONLY = frozenset({
    ('pbr_to_phong', 'dielectric_mask'), ('pbr_to_phong', 'exponent_scale'),
    ('pbr_to_phong', 'mask_gloss_power'), ('pbr_to_phong', 'mask_gloss_reference'),
    ('pbr_to_phong', 'energy_peak'), ('vmt', 'color'), ('vmt', 'blend_tint_by_base_alpha'),
    ('vmt', 'phong_albedo_tint'), ('phongwarp_ramp', 'color_ramp'),
})
#: (role, property) of the material's place: Build sets them, :func:`chains.rebuild_chain` keeps
#: them, no material link writes them (the Material Folder's model link moves the VMT path).
IDENTITY = frozenset({('vmt', 'vmt_path'), ('vmt', 'mat')})
#: (role, property) SourceIO computes (a getter) unless set: nobody writes them.
COMPUTED = frozenset({('vmt', 'normal_alpha_envmap_mask')})

#: Panel names of the parts whose values can be set in the nodes, by role (others: the role).
PART_LABELS = {'vmt': 'VMT', 'pbr_to_phong': 'PBR to Phong'}
#: Panel names of the chains.
CHAIN_LABELS = {'base': 'Base Texture', 'normal': 'Normal Map', 'exponent': 'Phong Exponent Texture',
                'lightwarp': 'Light Warp', 'phongwarp': 'Phong Warp', 'iris': 'Iris Texture'}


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
        build.set_ambient_occlusion(vmt, row)


def _ao_inverse(row, nodes):
    vmt = _first(nodes, 'vmt')
    if vmt is None or not _vertexlit(row):
        return {}
    if vmt.ambient_occlusion <= 0.0:
        return {'use_ambient_occlusion': False}
    values = {'use_ambient_occlusion': True, 'ambient_occlusion': vmt.ambient_occlusion}
    if 'ambient_occlusion_tint' in vmt.bl_rna.properties:
        values['ambient_occlusion_tint'] = tuple(vmt.ambient_occlusion_tint)
    return values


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


def rebuild(row, *names):
    """Rebuild chains ``names`` (with their dependents) of ``row``'s material from the row, but
    a custom one (:func:`chain_state`). Values set in the nodes go onto the new nodes, or go
    with their node when the chain has none of that role now; those of a role with no node
    before go first (a new node takes the row's values, not SourceIO's defaults). The derived
    values are worked out once, for the first chain holding them."""
    settings = row.id_data.sio_character
    values = None
    for name in names:
        if settings.tree is None or row.mat is None:
            return
        nodes = material_nodes(settings.tree, row.mat)
        rebuilt = {name, *DEPENDENTS.get(name, ())}
        if rebuilt & custom_chains(row, nodes):
            continue
        for role, prop in [(o.role, o.prop) for o in row.node_overrides
                           if ROLE_CHAIN.get(o.role) in rebuilt and o.role not in nodes]:
            _drop_override(row, role, prop)
        kept = {(o.role, o.prop): _plain(getattr(nodes[o.role][0], o.prop)) for o in row.node_overrides
                if ROLE_CHAIN.get(o.role) in rebuilt}
        if (values is None and 'vmt' in nodes and not DERIVED_CHAINS.isdisjoint(rebuilt)
                and build.material_sources(row) is not None):
            values = derive.compute(derive.gather(row))
        if rebuild_chain(settings, row, name, values) is None:
            continue
        nodes = material_nodes(settings.tree, row.mat)
        with _paused(row):
            for (role, prop), value in kept.items():
                if role in nodes:
                    setattr(nodes[role][0], prop, value)
                else:
                    _drop_override(row, role, prop)


def _structure(fields, chains, inverse, forward=None):
    """Link of ``fields`` deciding the nodes of ``chains``: its forward rebuilds them."""
    def rebuild_chains(row, nodes):
        rebuild(row, *chains)
    return Link(fields, _chain_roles(*chains), 'structure', forward or rebuild_chains, inverse)


def _phong_forward(row, nodes):
    """The VMT's phong values and every chain the phong path changes (normal brings exponent).
    Off, the VMT drops the metal base values (``derive.PLAIN``) itself: they are the VMT's, so
    a custom base chain (not rebuilt) doesn't keep ``$color2``."""
    vmt = _first(nodes, 'vmt')
    if vmt is None or not _vertexlit(row):
        return
    phong = build.material_sources(row) is not None  # sets the phong values of a new phong row
    with _paused(row):
        build.write_phong(vmt, row, phong)
        if not phong:
            derive.apply(row, {'vmt': [vmt]}, None)
    rebuild(row, 'base', 'normal', 'phongwarp', 'lightwarp')


def _phong_inverse(row, nodes):
    vmt = _first(nodes, 'vmt')
    return {'phong': vmt.phong} if vmt is not None and _vertexlit(row) else {}


def _exponent_forward(row, nodes):
    """Rebuild when ``$phongexponent`` crossed 0: the exponent texture comes or goes, the
    roughness channel's size and the default warp follow it."""
    if _phong(row) and 'pbr_to_phong' in nodes and build._exponent_textured(row) != ('exponent_vtf' in nodes):
        rebuild(row, 'normal', 'phongwarp')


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
    return {'phong_warp_rows': tuple((fresnel, node.ramp) for fresnel, node in _warp_ramps(warp)),
            'use_phong_warp': True}


def _iris_inverse(row, nodes):
    image = _first(nodes, 'iris_image')
    return {} if image is None else {'iris_image': image.image}


def _guarded(link):
    """``link`` with a forward that leaves custom chains (:func:`chain_state`) as they are."""
    def forward(row, nodes):
        link.forward(row, _without(nodes, custom_chains(row, nodes)))
    return dataclasses.replace(link, forward=forward)


# Structure links come after the value links: a merge of their inverses keeps the structure's
# ``phong_warp_rows`` (rows and Fresnels) over the Fresnels alone.
MATERIAL_LINKS = tuple(_guarded(link) for link in (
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
))


# Model Setup and the eye settings. A model link's ``forward(settings, output)`` writes the
# panel's values into the tree of ``output`` (the model output node); its ``inverse(settings,
# output)`` reads them back as ``{(owner, field): value}``, ``owner`` the settings or an Eye row.
# Its ``roles``: ``'output'``, ``'eyeball'`` (the eyeball nodes) or a material node's role.

def _output_copy(field, prop=None):
    """Settings ``field`` ↔ the output node's ``prop`` (the same name by default)."""
    prop = prop or field

    def forward(settings, output):
        setattr(output, prop, getattr(settings, field))

    def inverse(settings, output):
        return {(settings, field): _plain(getattr(output, prop))}
    return Link((field,), ('output',), 'value', forward, inverse, (('output', prop),))


def _material_files(output) -> list:
    """``[(node, property)]``: the tagged VMT nodes' paths and the tagged VTF outputs' names."""
    found = []
    for node in output.id_data.nodes:
        role = node.get(ROLE_TAG) if MATERIAL_TAG in node else None
        if role == 'vmt':
            found.append((node, 'vmt_path'))
        elif role is not None and role.endswith('_vtf'):
            found.append((node, 'vtf_name'))
    return found


def _parts(path) -> PurePosixPath:
    return PurePosixPath(path.replace('\\', '/'))


def _material_dir_forward(settings, output):
    """Every VMT path and VTF name into the Material Folder; the file names stay."""
    for node, prop in _material_files(output):
        path = getattr(node, prop)
        moved = in_folder(settings.material_dir, _parts(path).name)
        if path != moved:
            setattr(node, prop, moved)


def _folder(path) -> str:
    parent = str(_parts(path).parent)
    return '' if parent == '.' else parent


def _material_dir_inverse(settings, output):
    """The VMT paths' folder: one apart from the Material Folder wins (the others follow it)."""
    panel = in_folder(settings.material_dir, '').rstrip('/')
    moved = next((folder for folder in (_folder(node.vmt_path) for node, prop in _material_files(output)
                                        if prop == 'vmt_path') if folder != panel), None)
    return {} if moved is None else {(settings, 'material_dir'): moved}


def _placing(output) -> bool:
    """SourceIO's own Place eye position is in progress: its empty waits for its Store, which
    writes the eye position into the output node."""
    empty = output.eye_position_empty
    scene_objects = sourceio_module('source1.export_graph.scene_objects')
    return (empty is not None and scene_objects is not None
            and bool(empty.get(scene_objects.EYE_POSITION_TAG)))


def _eye_position_forward(settings, output):
    """The panel owns the eye position: an object picked in the node goes, a Place in progress
    stays."""
    output.use_eye_position = settings.use_eye_position
    output.eye_position = settings.eye_position
    if not _placing(output):
        output.eye_position_empty = None


def _eye_position_inverse(settings, output):
    """The node's eye position, or an object picked in the node: its rest-pose world location."""
    empty = output.eye_position_empty
    if empty is not None and not _placing(output):
        return {(settings, 'eye_position'): tuple(eyes._rest_world(empty).translation),
                (settings, 'use_eye_position'): True}
    return {(settings, 'use_eye_position'): output.use_eye_position,
            (settings, 'eye_position'): tuple(output.eye_position)}


def eye_rows(settings) -> list:
    """The Eye rows with a mesh."""
    return [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']


def _eye_nodes(settings, output, bl_idname, attribute) -> list:
    """``[(node, row)]``: the ``bl_idname`` nodes whose material (``attribute``) an Eye row's mesh
    has, with that row."""
    rows = eye_rows(settings)
    found = []
    for node in output.id_data.nodes:
        material = getattr(node, attribute) if node.bl_idname == bl_idname else None
        row = next((r for r in rows if material is not None
                    and any(slot.material == material for slot in r.obj.material_slots)), None)
        if row is not None:
            found.append((node, row))
    return found


def _eyeballs(settings, output):
    return [(node, row) for node, row in _eye_nodes(settings, output, 'SourceIOEyeballNode', 'material')
            if node.diameter > 0]


def _iris_forward(settings, output):
    """The node's iris size is a fraction of its diameter; the row's is in Blender units, scaled
    by Iris Size (%)."""
    for node, row in _eyeballs(settings, output):
        node.iris_size = row.iris_size * settings.iris_scale / 100 / node.diameter


def _iris_inverse(settings, output):
    return {(row, 'iris_size'): node.iris_size * node.diameter * 100 / settings.iris_scale
            for node, row in _eyeballs(settings, output)}


def _refracts(settings, output):
    return _eye_nodes(settings, output, 'SourceIOEyeRefractVMTNode', 'mat')


def _radius_forward(settings, output):
    """EyeRefract's ``$eyeballradius`` is in Source units."""
    for node, row in _refracts(settings, output):
        node.eyeball_radius = row.eye_diameter * settings.model_scale / 2


def _radius_inverse(settings, output):
    return {(row, 'eye_diameter'): node.eyeball_radius * 2 / settings.model_scale
            for node, row in _refracts(settings, output)}


# The Material Folder before the model path: reading both back, the model path's update (the
# folder follows it) wins, as in the panel. ``fields`` after the first: what the forward reads too.
MODEL_LINKS = (
    Link(('material_dir',), ('vmt', *(role for role in ROLE_CHAIN if role.endswith('_vtf'))), 'value',
         _material_dir_forward, _material_dir_inverse,
         (('vmt', 'vmt_path'), *((role, 'vtf_name') for role in ROLE_CHAIN if role.endswith('_vtf')))),
    _output_copy('model_path'),
    _output_copy('content_root'),
    _output_copy('game_root'),
    _output_copy('keep_vmts', 'keep_existing_vmts'),
    _output_copy('model_scale'),
    _output_copy('compiler', 'compiler_backend'),
    _output_copy('compiler_command'),
    _output_copy('bst_engine_root'),
    Link(('use_eye_position', 'eye_position'), ('output',), 'value', _eye_position_forward, _eye_position_inverse,
         (('output', 'use_eye_position'), ('output', 'eye_position'), ('output', 'eye_position_empty'))),
    _output_copy('eye_range'),
    Link(('iris_size', 'iris_scale'), ('eyeball',), 'value', _iris_forward, _iris_inverse,
         (('eyeball', 'iris_size'),)),
    Link(('eye_diameter', 'model_scale'), ('vmt',), 'value', _radius_forward, _radius_inverse,
         (('vmt', 'eyeball_radius'),)),
)
#: The fields of an Eye row among the model links' (the others are the settings').
EYE_ROW_FIELDS = frozenset({'iris_size', 'eye_diameter'})
#: Node values the model links' inverses read apart from those they write, by role.
MODEL_READS = {'eyeball': ('diameter', 'material'), 'vmt': ('mat',)}


def model_fields() -> tuple:
    """Every field of the model links, in their order."""
    return tuple(dict.fromkeys(field for link in MODEL_LINKS for field in link.fields))


def model_props(role) -> tuple:
    """The node values of ``role`` the model links read or write."""
    return tuple(dict.fromkeys((*(prop for link in MODEL_LINKS for each, prop in link.props if each == role),
                                *MODEL_READS.get(role, ()))))


def model_links_for_fields(fields: set) -> list:
    """The model links owning any of ``fields``."""
    return [link for link in MODEL_LINKS if fields.intersection(link.fields)]


def model_inverses(settings, output) -> dict:
    """``{(owner, field): value}`` the model output ``output`` and the eye and material nodes of
    its tree hold, for :func:`apply_model_inverse`."""
    values = {}
    for link in MODEL_LINKS:
        values.update(link.inverse(settings, output))
    return values


def model_differing(settings, output) -> set:
    """The fields the model links' nodes hold apart from the panel: an object picked in the node
    as the eye position is the eye position's."""
    fields = {field for (owner, field), value in model_inverses(settings, output).items()
              if not _same(getattr(owner, field), value)}
    if output.eye_position_empty is not None and not _placing(output):
        fields.add('eye_position')
    return fields


def apply_model_inverse(values: dict) -> None:
    """Write :func:`model_inverses`' values in order; a field already at its value isn't set (its
    update would run)."""
    for (owner, field), value in values.items():
        if not _same(getattr(owner, field), value):
            setattr(owner, field, value)


def owners(role: str, prop: str) -> list:
    """The links owning node property ``prop`` of ``role``'s nodes: those listing it in
    ``props`` (a model link too: the Material Folder, the EyeRefract radius), else (unless
    derived or the material's identity) the structure link of the role's chain, which builds the
    node."""
    listed = [link for link in (*MATERIAL_LINKS, *MODEL_LINKS) if (role, prop) in link.props]
    if listed or (role, prop) in DERIVED_ONLY | IDENTITY or role not in ROLE_CHAIN:
        return listed
    return [link for link in MATERIAL_LINKS if link.kind == 'structure' and role in link.roles]


def links_for_fields(fields: set) -> list:
    """The links owning any of ``fields``."""
    return [link for link in MATERIAL_LINKS if fields.intersection(link.fields)]


def links_for_roles(roles: set) -> list:
    """The links owning nodes of any of ``roles``."""
    return [link for link in MATERIAL_LINKS if roles.intersection(link.roles)]


# "Set in Nodes": overrides.

def is_overridden(row, role: str, prop: str) -> bool:
    """Whether node property ``prop`` of ``row``'s ``role`` nodes was set in the nodes."""
    return any(o.role == role and o.prop == prop for o in row.node_overrides)


def add_override(row, role: str, prop: str) -> None:
    """Record node property ``prop`` of ``role`` as set in the nodes: forward sync leaves it."""
    if not is_overridden(row, role, prop):
        override = row.node_overrides.add()
        override.role, override.prop = role, prop


def clear_overrides(row, role: str | None = None) -> None:
    """Forget ``row``'s overrides of ``role`` (every role when ``None``); the nodes keep their
    values until the next forward sync."""
    for index in reversed(range(len(row.node_overrides))):
        if role is None or row.node_overrides[index].role == role:
            row.node_overrides.remove(index)


def _drop_override(row, role, prop):
    for index, override in enumerate(row.node_overrides):
        if override.role == role and override.prop == prop:
            row.node_overrides.remove(index)
            return


def part_label(role: str) -> str:
    """The panel's name of the part ``role`` nodes are."""
    return PART_LABELS.get(role, role.replace('_', ' ').title())


def _plain(value):
    """A node property's value as plain data (arrays as tuples)."""
    return tuple(value) if hasattr(value, '__len__') and not isinstance(value, str) else value


def _same(value, want) -> bool:
    """Node value ``value`` equals ``want`` (floats within their float32 precision)."""
    if isinstance(want, tuple):
        value = _plain(value)
        return len(value) == len(want) and all(_same(a, b) for a, b in zip(value, want))
    if isinstance(want, float) or isinstance(value, float):
        return abs(value - want) <= 1e-5 * max(1.0, abs(want))
    return value == want


def _default(prop):
    """The value of RNA property ``prop`` on a new node (SourceIO's nodes set none in ``init``)."""
    if prop.type == 'POINTER':
        return None
    if prop.type == 'ENUM':
        return set(prop.default_flag) if prop.is_enum_flag else prop.default
    if getattr(prop, 'is_array', False):
        return tuple(prop.default_array)
    return prop.default


def _unowned(role, prop) -> bool:
    """Whether no link, derived value or Build's own setting writes ``prop`` of ``role``'s nodes
    (the node's own panel toggles, ``show_*``, aren't values)."""
    pair = (role, prop.identifier)
    return (prop.is_runtime and not prop.is_readonly and prop.type != 'COLLECTION'
            and not prop.identifier.startswith('show_')
            and pair not in DERIVED_ONLY | IDENTITY | COMPUTED and not owners(*pair))


def _record_overrides(row, nodes, values):
    """Record as overrides the derived values the nodes hold apart from ``values`` (the row's
    :class:`derive.Values`, ``None`` without phong) and the values no one writes that differ
    from a new node's."""
    for (role, prop), want in derive.node_values(values).items():
        if any(not _same(getattr(node, prop), want) for node in nodes.get(role, ())):
            add_override(row, role, prop)
    for role, role_nodes in nodes.items():
        for node in role_nodes:
            for prop in node.bl_rna.properties:
                if not _unowned(role, prop):
                    continue
                value = getattr(node, prop.identifier)
                if prop.type == 'POINTER' and value is not None and not isinstance(value, bpy.types.ID):
                    continue  # a property group, not a value
                if not _same(value, _default(prop)):
                    add_override(row, role, prop.identifier)


def _warp_ramps(warp) -> list:
    """``[(fresnel, Color Ramp node)]`` of Phong Warp ``warp``'s inputs fed by a Color Ramp."""
    ramps = []
    for index in range(1, warp.ramp_count + 1):
        socket = warp.inputs[f'Ramp {index}']
        source = socket.links[0].from_node if socket.is_linked else None
        if source is not None and source.bl_idname == 'SourceIOColorRampNode' and source.ramp is not None:
            ramps.append((warp.inputs[f'Fresnel {index}'].default_value, source))
    return ramps


def _is_default_ramp(fresnel, node, default) -> bool:
    """Color Ramp ``node`` at ``fresnel`` is the default warp row ``default`` (``(fresnel,
    positions, values)``, as ``build._fill_ramp`` writes it)."""
    want_fresnel, positions, values = default
    ramp = node.ramp.color_ramp
    have = sorted((e.position, *e.color) for e in ramp.elements)
    want = sorted((p, v, v, v, 1.0) for p, v in zip(positions, values))
    return (abs(fresnel - want_fresnel) < 1e-4 and ramp.interpolation == 'B_SPLINE' and len(have) == len(want)
            and all(abs(a - b) < 1e-4 for h, w in zip(have, want) for a, b in zip(h, w)))


def _edited_default_warp(row, nodes, values) -> dict:
    """Unticked at ``$phongexponent`` 0 the Phong Warp node holds Build's default warp
    (``values.default_warp_rows``). Edited in the nodes (a ramp, a view angle, a ramp added or
    taken out), its ramps become the rows and Phong Warp ticks; as Build made it, ``{}``."""
    warp = _first(nodes, 'phongwarp')
    defaults = None if values is None else values.default_warp_rows
    if warp is None or row.use_phong_warp or defaults is None:
        return {}
    ramps = _warp_ramps(warp)
    if warp.ramp_count == len(ramps) == len(defaults) and all(
            _is_default_ramp(fresnel, node, default) for (fresnel, node), default in zip(ramps, defaults)):
        return {}
    return {'phong_warp_rows': tuple((fresnel, node.ramp) for fresnel, node in ramps), 'use_phong_warp': True}


# Chains rewired in the graph.

def custom_chains(row, nodes) -> set:
    """The chains of ``row``'s material ``nodes`` that are ``custom`` (:func:`chain_state`)."""
    found = next((node for role_nodes in nodes.values() for node in role_nodes), None)
    if found is None:
        return set()
    incoming = incoming_links(found.id_data)
    present = {ROLE_CHAIN[role] for role in nodes if role in ROLE_CHAIN}
    custom = set()
    for role, role_nodes in nodes.items():
        for node in role_nodes:
            pointer = node.as_pointer()
            for socket, source in node.get(LINKS_TAG, {}).items():
                source_role, source_socket = source.split('/', 1)
                chain, link = ROLE_CHAIN.get(source_role), incoming.get((pointer, socket))
                if link is None:
                    if chain in present:  # a node of the chain is gone; the whole chain may go
                        custom.add(chain)
                elif (link.from_node.get(MATERIAL_TAG) != node[MATERIAL_TAG]
                      or link.from_node.get(ROLE_TAG) != source_role
                      or link.from_socket.identifier != source_socket):
                    custom.add(chain)
            if role in ROLE_CHAIN:
                for socket in node.inputs:
                    link = incoming.get((pointer, socket.identifier))
                    if link is not None and link.from_node.get(MATERIAL_TAG) != node[MATERIAL_TAG]:
                        custom.add(ROLE_CHAIN[role])  # fed by a node made in the graph
    custom.discard(None)
    return custom


def chain_state(row, nodes, chain: str) -> str:
    """``'custom'`` when ``chain`` of ``row``'s material ``nodes`` was rewired in the graph so
    the table can't read it: a node Build made is missing while others of the chain are there,
    an untagged node sits in a link Build made, or a node not of the material feeds one of the
    chain's. Else ``'linked'`` (a chain wholly gone too: its link reads that it's off)."""
    return 'custom' if chain in custom_chains(row, nodes) else 'linked'


def chain_fields(chains: set) -> set:
    """The fields of the links with nodes in ``chains``: greyed in the panel while custom."""
    return {field for link in MATERIAL_LINKS if chains.intersection(ROLE_CHAIN.get(role) for role in link.roles)
            for field in link.fields}


def _without(nodes, chains):
    """``nodes`` but those of ``chains``."""
    return {role: found for role, found in nodes.items() if ROLE_CHAIN.get(role) not in chains} if chains else nodes


def _inverses(row, readable, custom) -> dict:
    values = {}
    for link in MATERIAL_LINKS:
        if link.kind == 'structure' and custom.intersection(ROLE_CHAIN.get(role) for role in link.roles):
            continue
        values.update(link.inverse(row, readable))
    return values


def inverses(row, nodes) -> dict:
    """The row fields ``row``'s material ``nodes`` hold, ``{field: value}`` for
    :func:`apply_inverse`: the value links' inverses, then the structure links' (their
    ``phong_warp_rows`` win). Custom chains aren't read: their structure links are skipped, the
    others don't see their nodes. Records nothing (see :func:`read_back`)."""
    custom = custom_chains(row, nodes)
    return _inverses(row, _without(nodes, custom), custom)


def read_back(row, nodes, derived=None) -> dict:
    """:func:`inverses` of ``row``'s material ``nodes``. Records as overrides the node values set
    in the nodes that no field holds (see :func:`_record_overrides`, against the derived values
    of the row as it is: ``derived`` when the caller has them, else worked out here), and adopts
    an edited default warp (:func:`_edited_default_warp`)."""
    custom = custom_chains(row, nodes)
    readable = _without(nodes, custom)
    values = _inverses(row, readable, custom)
    if not _phong(row):
        derived = None
    elif derived is None:
        derived = derive.compute(derive.gather(row))
    _record_overrides(row, readable, derived)
    values.update(_edited_default_warp(row, readable, derived))
    return values


def reset_to_panel(row, role: str) -> None:
    """Drop ``row``'s overrides of ``role`` and set those node values from the panel again: the
    derived ones as the row gives them (:func:`derive.apply`), the ones no link writes as a new
    node has them (:func:`read_back` records no other)."""
    pairs = [(o.role, o.prop) for o in row.node_overrides if o.role == role]
    clear_overrides(row, role)
    tree = row.id_data.sio_character.tree
    if tree is None or not tree.get(TREE_TAG) or row.mat is None:
        return
    nodes = material_nodes(tree, row.mat)
    readable = _without(nodes, custom_chains(row, nodes))
    with _paused(row):
        if DERIVED_ONLY.intersection(pairs):
            derive.apply(row, readable, derive.compute(derive.gather(row)) if _phong(row) else None)
        for each, prop in pairs:
            if (each, prop) not in DERIVED_ONLY:
                for node in readable.get(each, ()):
                    setattr(node, prop, _default(node.bl_rna.properties[prop]))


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


def _holds(row, field, value) -> bool:
    """Whether ``row`` holds inverse value ``value`` of ``field`` (see :func:`apply_inverse`)."""
    if field != 'phong_warp_rows':
        return _same(getattr(row, field), value)
    rows = _warp_rows(row)
    if all(isinstance(item, tuple) for item in value):  # (fresnel, ramp) pairs; () too
        return len(rows) == len(value) and all(warp_row.ramp == ramp and _same(warp_row.fresnel, fresnel)
                                               for warp_row, (fresnel, ramp) in zip(rows, value))
    return all(_same(warp_row.fresnel, fresnel) for warp_row, fresnel in zip(rows, value))


def differing(row, values: dict) -> set:
    """The fields of an inverse's ``{field: value}`` (:func:`inverses`) that ``row`` doesn't hold."""
    return {field for field, value in values.items() if not _holds(row, field, value)}


def apply_inverse(row, values: dict) -> None:
    """Write an inverse's ``{field: value}`` into ``row`` in order; a field already at its value
    isn't set (its update would run: ticking Phong Warp with no rows makes the default ones).
    ``phong_warp_rows``: the Fresnel of each row Build linked (value link), or ``(fresnel,
    ramp)`` pairs the linked rows become (structure link; none clears them)."""
    for field, value in values.items():
        if _holds(row, field, value):
            continue
        if field != 'phong_warp_rows':
            with eyes.no_iris_pairing():  # a timer write: no materials made outside an undo step
                setattr(row, field, value)
        elif all(isinstance(item, tuple) for item in value):  # () too: no linked row is left
            _set_warp_rows(row, value)
        else:
            for warp_row, fresnel in zip(_warp_rows(row), value):
                warp_row.fresnel = fresnel
