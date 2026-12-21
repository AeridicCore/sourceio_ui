"""Tags on the generated tree's material nodes, and rebuilding one chain of a material.

Build tags each node it makes for a material with the material's name (``MATERIAL_TAG``) and
what the node is for (``ROLE_TAG``). Every role belongs to one chain (or, the VMT, to none):
the nodes feeding one VMT input, which :func:`rebuild_chain` replaces without touching the rest.
"""

from pathlib import PurePosixPath

from . import derive

#: Custom property holding the Blender material's name.
MATERIAL_TAG = 'sio_material'
#: Custom property holding the node's role.
ROLE_TAG = 'sio_role'
#: Custom property set to 1 on a tree whose material nodes are tagged.
TREE_TAG = 'sio_sync'
#: Custom property of a tagged node: the links into it Build made (:func:`record_links`).
LINKS_TAG = 'sio_links'

#: The chains of a material, each built by ``build._chain_<name>``.
CHAINS = ('base', 'normal', 'exponent', 'lightwarp', 'phongwarp', 'iris')

#: Chain of each role. ``*_exp`` are the metalness channel the exponent texture reads.
ROLE_CHAIN = {
    'base_vtf': 'base', 'base_image': 'base', 'base_solid': 'base', 'base_resize': 'base',
    'base_split': 'base', 'metal_image': 'base', 'metal_split': 'base', 'metal_offset': 'base',
    'metal_resize': 'base', 'metal_combine': 'base',
    'normal_vtf': 'normal', 'normal_image': 'normal', 'flip_green': 'normal', 'flat_normal': 'normal',
    'pbr_to_phong': 'normal', 'roughness_image': 'normal', 'roughness_split': 'normal',
    'roughness_offset': 'normal', 'roughness_resize': 'normal',
    'exponent_vtf': 'exponent', 'metal_image_exp': 'exponent', 'metal_split_exp': 'exponent',
    'metal_offset_exp': 'exponent', 'metal_resize_exp': 'exponent',
    'lightwarp_vtf': 'lightwarp', 'lightwarp_ramp': 'lightwarp',
    'phongwarp_vtf': 'phongwarp', 'phongwarp': 'phongwarp', 'phongwarp_ramp': 'phongwarp',
    'phongwarp_solid': 'phongwarp',
    'iris_vtf': 'iris', 'iris_image': 'iris',
}
ROLES = ('vmt', *ROLE_CHAIN)

#: Chains built on another chain's nodes: rebuilt with it (the exponent chain links into the
#: normal chain's PBR to Phong).
DEPENDENTS = {'normal': ('exponent',)}
#: Chains holding derived values (``derive.apply``) or shaped by them (the metal base, the
#: default warp): their rebuild works the values out.
DERIVED_CHAINS = frozenset({'base', 'exponent', 'phongwarp'})


def tag(node, material_name: str, role: str):
    """Mark ``node`` as ``role`` of material ``material_name``; returns ``node``."""
    node[MATERIAL_TAG], node[ROLE_TAG] = material_name, role
    return node


def material_nodes(tree, material) -> dict:
    """``{role: [node, ...]}`` of ``material``'s tagged nodes in ``tree``, in creation order;
    empty when the tree has none."""
    nodes = {}
    for node in tree.nodes:
        if node.get(MATERIAL_TAG) == material.name and ROLE_TAG in node:
            nodes.setdefault(node[ROLE_TAG], []).append(node)
    return nodes


def incoming_links(tree) -> dict:
    """``{(node pointer, input identifier): link}`` of ``tree``'s links: one pass, as each
    ``socket.links`` walks them all."""
    return {(link.to_node.as_pointer(), link.to_socket.identifier): link for link in tree.links}


def record_links(nodes: dict, chains=None):
    """Store on each of a material's ``nodes`` (``{role: [node]}``) the links into it from the
    material's tagged nodes, as ``{input identifier: 'role/output identifier'}`` (``LINKS_TAG``):
    what :func:`links.chain_state` checks the graph against. With ``chains``, only links from
    those chains' roles are taken again (they were just rebuilt); the others' records stay. Links
    from Phong Warp ramps aren't kept: its inverse reads whichever there are."""
    found = next((node for role_nodes in nodes.values() for node in role_nodes), None)
    if found is None:
        return
    incoming = incoming_links(found.id_data)
    for role_nodes in nodes.values():
        for node in role_nodes:
            records = {socket: source for socket, source in node.get(LINKS_TAG, {}).items()
                       if chains is not None and ROLE_CHAIN.get(source.split('/')[0]) not in chains}
            for socket in node.inputs:
                link = incoming.get((node.as_pointer(), socket.identifier))
                source = None if link is None else link.from_node
                role = None if source is None else source.get(ROLE_TAG)
                if (role is None or role == 'phongwarp_ramp' or source.get(MATERIAL_TAG) != node[MATERIAL_TAG]
                        or chains is not None and ROLE_CHAIN.get(role) not in chains):
                    continue
                records[socket.identifier] = f'{role}/{link.from_socket.identifier}'
            node[LINKS_TAG] = records


def rebuild_chain(settings, row, chain: str, values=None):
    """Replace ``chain``'s tagged nodes of ``row``'s material (and its dependents') with ones
    built from the row now, linked to the same VMT input under the same file name; returns the
    VMT node, or ``None`` (nothing changed) when there's no tree, its nodes aren't tagged or it
    doesn't have the material. ``values``: the row's ``derive.compute`` when the caller has them
    (worked out here otherwise, for the chains holding derived values)."""
    from . import build  # build imports this module
    tree = settings.tree
    if tree is None or not tree.get(TREE_TAG) or row.mat is None:
        return None
    nodes = material_nodes(tree, row.mat)
    if 'vmt' not in nodes:
        return None
    vmt = nodes['vmt'][0]
    rebuilt = (chain, *DEPENDENTS.get(chain, ()))
    name, y = PurePosixPath(vmt.vmt_path).stem, vmt.location.y
    sources = build.material_sources(row)
    if sources is None or DERIVED_CHAINS.isdisjoint(rebuilt):
        values = None
    elif values is None:
        values = derive.compute(derive.gather(row))
    with build._updates_paused(tree):
        for role, role_nodes in nodes.items():
            if ROLE_CHAIN.get(role) in rebuilt:
                for node in role_nodes:
                    tree.nodes.remove(node)
        with build.follow(tree, vmt.location.x):
            for each in rebuilt:
                getattr(build, f'_chain_{each}')(tree, row, vmt, name, settings.material_dir, y, sources, values)
        record_links(material_nodes(tree, row.mat), rebuilt)
    build._drop_unused_ramps()
    return vmt
