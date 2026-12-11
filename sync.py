"""The sync engine: a panel edit reaches the generated tree's material nodes and a node edit the
panel, live, through the link table (:mod:`links`).

The ``depsgraph_update_post`` handler only marks what may have changed (:func:`mark`). While
something is marked, a :data:`POLL` timer (:func:`tick`) takes two signatures of each marked
material: its row's (:func:`row_signature`) and its tagged nodes' (:func:`node_signature`).
Once both have stayed the same for a tick (a slider drag settles before anything is written)
they are compared with the synced state:

- the row changed: the links of the changed fields run forward, and the derived values go to
  the worker (``derive.submit``), to be written when they come back (an older result is dropped);
- the nodes changed: ``links.read_back`` writes what they hold into the row (not while the
  material's derived values are on the worker: the nodes don't hold them yet);
- both (a script): the panel wins and the console says so.

Then both signatures are taken again as the synced state, so the write doesn't come back as an
edit. A load takes what it restored as synced (:func:`snapshot`) and syncs nothing. Undo and redo
may restore a step saved between an edit and the timer's write: the nodes are brought to the
panel where they hold it apart and the derived values sent again, then that is synced. A tree
built before the nodes were tagged (``chains.TREE_TAG``) isn't synced. A row is found by its
material, whose rename is followed: its nodes are tagged again under the new name.

Model Setup and the eye settings (``links.MODEL_LINKS``) sync the same way, as one more entry
(:func:`_sync_model`) checked whenever the scene is: the panel's model fields
(:func:`model_signature`) against what the model output, eye and material nodes hold of them
(:func:`model_node_signature`).

The Jiggle Bones chains are one more entry (:func:`_sync_jiggle`), per chain: the recipes its row
makes (:func:`jiggle_signature`, Scale and bone lengths included; an edit of the rig's bones marks
the scene) against what its tagged nodes make (:func:`jiggle_node_signature`). A panel change is
written into the chain's nodes; a node change flags the chain (``node_edited``) instead of being
read back (a per-bone edit has no per-chain value to land in), and forward sync leaves a flagged
chain until Reset to Panel (:func:`reset_jiggle_chain`) or Build Nodes. Which nodes a chain has
is Build's (``stale``).

A texture both sides hold (a light or phong warp ramp) counts on the nodes' side only (by its
stops), an image (base, normal, iris) on the row's (its size and unsaved edits, as the derived
values read its pixels): an edit to either isn't taken for an edit of both sides.
"""

import bpy
from bpy.app.handlers import persistent

from . import build, derive, jiggle, links, phong_preview
from .chains import MATERIAL_TAG, ROLE_CHAIN, ROLE_TAG, TREE_TAG, incoming_links, material_nodes, tag
from .scan import phong_sources, shifted, trace_base, trace_specular

#: Seconds between ticks while something is marked.
POLL = 0.3

#: ``(scene pointer, material pointer)`` → ``(row signature, node signature)`` as last synced;
#: ``(scene pointer, MODEL)`` → ``(model signature, model node signature)``; ``(scene pointer,
#: JIGGLE)`` → ``(jiggle signature, jiggle node signature)``.
_snapshots = {}
#: The same as the last tick saw them: a material unchanged since then has settled.
_last = {}
#: Scene name → pointers of its materials to look at, ``None`` for all of them.
_marked = {}
#: Material name → ``(scene name, material pointer, row signature)`` of the derived values on
#: the worker.
_submitted = {}
#: :func:`_key` → ``(row signature, Values)`` of the derived values last applied: what a node
#: edit's read-back compares with while the row is still as they were worked out from.
_derived = {}

#: The row fields each part of ``row_signature``'s sources stands for: the roughness and
#: metalness (their links write the source's value, so a change runs them), the material's base
#: color and specular (only derived values read them).
_SOURCE_FIELDS = ('roughness_offset', 'metallic_offset', 'mat', 'mat')
#: Fields a node edit reads back that decide which nodes exist: their structure links run after.
_SHAPING_FIELDS = frozenset({'phong', 'phong_exponent'})


# Signatures.

def _value(value):
    """A property value as plain data that changes when what it shows does: an ID by its
    ``session_uid`` (a rename isn't a change), an image with its size (``None`` while it isn't
    loaded: reading it would load it), file and unsaved edits, a ramp texture with its stops (no
    pixels)."""
    if isinstance(value, bpy.types.Image):
        return ('image', value.session_uid, tuple(value.size) if value.has_data else None, value.filepath,
                value.is_dirty)
    if isinstance(value, bpy.types.Texture):
        ramp = getattr(value, 'color_ramp', None)
        return ('ramp', value.session_uid, None if ramp is None else
                (ramp.interpolation, tuple((e.position, tuple(e.color)) for e in ramp.elements)))
    if isinstance(value, bpy.types.ID):
        return ('id', value.session_uid)
    if isinstance(value, (set, frozenset)):  # an enum flag
        return tuple(sorted(value))
    if isinstance(value, (tuple, list)):
        return tuple(_value(item) for item in value)
    if hasattr(value, '__len__') and not isinstance(value, str):
        return tuple(value)
    return value


def _row_value(value):
    """:func:`_value` on the row's side: a texture as itself only (its stops are the nodes')."""
    return ('id', value.session_uid) if isinstance(value, bpy.types.Texture) else _value(value)


def _node_value(value):
    """:func:`_value` on the nodes' side: an image as itself only (its edits are the row's)."""
    return ('id', value.session_uid) if isinstance(value, bpy.types.Image) else _value(value)


def _rna_values(item, value=_value, skip=()):
    """``((identifier, value), ...)`` of every property ``item``'s class defines (``is_runtime``)
    but ``skip``, through ``value``: collections item by item, property groups by property."""
    values = []
    for prop in item.bl_rna.properties:
        if not prop.is_runtime or prop.identifier in skip:
            continue
        data = getattr(item, prop.identifier)
        if prop.type == 'COLLECTION':
            data = tuple(_rna_values(entry, value) for entry in data)
        elif prop.type == 'POINTER' and data is not None and not isinstance(data, bpy.types.ID):
            data = _rna_values(data, value)
        else:
            data = value(data)
        values.append((prop.identifier, data))
    return tuple(values)


def row_signature(row) -> tuple:
    """What material row ``row`` makes the export from: ``(((field, value), ...), sources)``, its
    fields but its "Set in Nodes" records (``node_overrides``: reading the nodes back records
    them, not a panel edit) and the Roughness and Metallic sliders (their getters read the
    images' pixels; the sources and offsets they come from are here), and what it reads from its
    Blender material: the roughness and metalness (``scan.phong_sources``, offsets applied), the
    base color and the specular."""
    return (_rna_values(row, _row_value, skip=('node_overrides', 'roughness', 'metallic')),
            _value((*phong_sources(row).values(), trace_base(row.mat), trace_specular(row.mat))))


def node_signature(nodes: dict) -> tuple:
    """What a material's tagged ``nodes`` (``{role: [node]}``) hold: per node its role, type, the
    values its class defines (``is_runtime``) and per input its value or what is linked into it
    (whether a node of the same material, its role, else its name; the output). No pixels, and
    no material names: a rename changes nothing."""
    found = next((node for role_nodes in nodes.values() for node in role_nodes), None)
    if found is None:
        return ()
    incoming = incoming_links(found.id_data)
    signature = []
    for role, role_nodes in nodes.items():
        for node in role_nodes:
            inputs = []
            for socket in node.inputs:
                link = incoming.get((node.as_pointer(), socket.identifier))
                if link is None:
                    inputs.append(_node_value(getattr(socket, 'default_value', None)))
                else:
                    source = link.from_node
                    inputs.append(('link', source.get(MATERIAL_TAG) == node[MATERIAL_TAG],
                                   source.get(ROLE_TAG, source.name), link.from_socket.identifier, link.is_muted))
            signature.append((role, node.bl_idname, _rna_values(node, _node_value), tuple(inputs)))
    return tuple(signature)


def _shape(sources) -> tuple:
    """What of the roughness and metalness sources (``row_signature``'s) decides the nodes of
    the chains reading them: each image (its size too: a resize node), channel and whether an
    offset node shifts it, and whether a metalness value makes the material metal."""
    rough, metal = sources[:2]

    def channel(source):
        image, name, _, offset = source
        return None if image is None else (image[1], image[2], name, offset != 0.0)  # image's uid, size
    return channel(rough), channel(metal), metal[0] is None and float(shifted(metal[2], metal[3])) > 0.0


def _reshaped(before, after) -> bool:
    """Whether :func:`_shape` changed from sources ``before`` to ``after``; an image whose size
    one side doesn't know (not loaded then, :func:`_value`) is taken as the same size."""
    old, new = _shape(before), _shape(after)

    def same(a, b):
        if a is None or b is None:
            return a is b
        return a[0] == b[0] and a[2:] == b[2:] and (a[1] is None or b[1] is None or a[1] == b[1])
    return old[2] != new[2] or not all(same(a, b) for a, b in zip(old[:2], new[:2]))


def _changed(before, after) -> set:
    """The fields that differ between row signatures ``before`` and ``after``; a changed
    roughness or metalness source counts as its field in :data:`_SOURCE_FIELDS`."""
    fields = {field for (field, old), (_, new) in zip(before[0], after[0]) if old != new}
    fields.update(field for field, old, new in zip(_SOURCE_FIELDS, before[1], after[1]) if old != new)
    return fields


def model_signature(settings) -> tuple:
    """What Model Setup and the eye settings make the export from: ``((field, value), ...)`` of
    the model links' fields, an Eye row's as the values of every Eye row."""
    rows = links.eye_rows(settings)
    return tuple((field, _value(tuple(getattr(row, field) for row in rows) if field in links.EYE_ROW_FIELDS
                                else getattr(settings, field)))
                 for field in links.model_fields())


def model_node_signature(output) -> tuple:
    """What the tree of model output ``output`` holds of the model links' fields: per node (the
    output, the eyeballs, the tagged material nodes) its name and the values they read or write."""
    signature = []
    for node in output.id_data.nodes:
        if node == output:
            role = 'output'
        elif node.bl_idname == 'SourceIOEyeballNode':
            role = 'eyeball'
        else:
            role = node.get(ROLE_TAG) if MATERIAL_TAG in node else None
        props = [prop for prop in links.model_props(role) if hasattr(node, prop)] if role else ()
        if props:
            signature.append((node.name, tuple(_node_value(getattr(node, prop)) for prop in props)))
    return tuple(signature)


def jiggle_signature(settings) -> dict:
    """Chain uid → the recipes its row makes now, or why it makes none."""
    signature = {}
    for row in settings.jiggle_chains:
        try:
            signature[row.uid] = jiggle.chain_recipes(row, settings.rig, settings.model_scale)
        except ValueError as exc:
            signature[row.uid] = str(exc)
    return signature


def jiggle_node_signature(tree) -> dict:
    """Chain uid → ``((node name, recipe or why none), ...)`` of its tagged nodes."""
    signature = {}
    for node in tree.nodes:
        uid = node.get(jiggle.JIGGLE_TAG)
        if uid is None:
            continue
        try:
            made = node.recipe()
        except ValueError as exc:
            made = str(exc)
        signature[uid] = (*signature.get(uid, ()), (node.name, made))
    return signature


# The engine.

def _linked(tree) -> bool:
    """``tree`` is a generated tree whose material nodes are tagged."""
    return tree is not None and bool(tree.get(TREE_TAG))


def _phong(row) -> bool:
    return row.shader == 'VERTEXLIT' and row.phong


def _key(scene, row):
    return scene.as_pointer(), row.mat.as_pointer()


def _material_nodes(tree, row) -> dict:
    """``chains.material_nodes`` of ``row``'s material. When the nodes under its name aren't its
    own (the VMT node's material is another: renamed since they were tagged, maybe with another
    material taking the old name), the tree's tags follow the renames first (:func:`_retag`)."""
    nodes = material_nodes(tree, row.mat)
    if 'vmt' in nodes and getattr(nodes['vmt'][0], 'mat', None) == row.mat:
        return nodes
    _retag(tree)
    return material_nodes(tree, row.mat)


def _retag(tree):
    """Tag each material's nodes again with the name of its VMT node's material, where they
    differ: all at once, as two materials may have swapped names. Not when the old name's
    material has no VMT node now (the VMT node was pointed at another material, not renamed), nor
    to a name another VMT node keeps or two of them would take."""
    vmts = [node for node in tree.nodes if node.get(ROLE_TAG) == 'vmt' and MATERIAL_TAG in node]
    pointed = {node.mat for node in vmts if getattr(node, 'mat', None) is not None}
    renames = {node[MATERIAL_TAG]: node.mat.name for node in vmts
               if getattr(node, 'mat', None) is not None and node[MATERIAL_TAG] != node.mat.name
               and bpy.data.materials.get(node[MATERIAL_TAG]) in (None, *pointed)}
    kept = {node[MATERIAL_TAG] for node in vmts} - renames.keys()
    taken = list(renames.values())
    renames = {old: new for old, new in renames.items() if new not in kept and taken.count(new) == 1}
    for node in tree.nodes:
        new = renames.get(node.get(MATERIAL_TAG))
        if new is not None and ROLE_TAG in node:
            tag(node, new, node[ROLE_TAG])


def _take(key, tree, row):
    """``row``'s material as it is now is the synced state."""
    _snapshots[key] = _last[key] = row_signature(row), node_signature(material_nodes(tree, row.mat))


def _forget():
    _snapshots.clear()
    _last.clear()
    _submitted.clear()
    _derived.clear()
    derive.cancel()


#: The key of the model in :data:`_snapshots` and :data:`_last`, beside the materials'.
MODEL = 'model'
#: The key of the jiggle chains, beside the model's.
JIGGLE = 'jiggle'


def _output(settings):
    return settings.tree.nodes.get(build.OUTPUT_NODE_NAME)


def _take_model(scene, settings, output):
    """The model fields as they are now are the synced state."""
    key = scene.as_pointer(), MODEL
    _snapshots[key] = _last[key] = model_signature(settings), model_node_signature(output)


def _take_jiggle(scene, settings):
    """The jiggle chains as they are now are the synced state."""
    key = scene.as_pointer(), JIGGLE
    _snapshots[key] = _last[key] = jiggle_signature(settings), jiggle_node_signature(settings.tree)


def _write_chains(settings, rows):
    """Write each row's recipes into its nodes; a row that makes none is skipped (the panel says why)."""
    tree = settings.tree
    with build._updates_paused(tree):
        for row in rows:
            try:
                recipes = jiggle.chain_recipes(row, settings.rig, settings.model_scale)
            except ValueError:
                continue
            jiggle.fill_nodes(jiggle.chain_nodes(tree, row.uid), recipes, settings.rig)


def _bring_along_the_bone(settings) -> None:
    """Chains of a file saved before chains were exported along the bone (nodes without ``along_bone``):
    an unedited chain gets the panel's values in its signs, an edited one only the flag, so the export
    jiggles as Simulate shows (Simulate always runs them along the bone)."""
    if not build.sourceio_current():
        return
    tree = settings.tree
    stale = [row for row in settings.jiggle_chains
             if any(not node.along_bone for node in jiggle.chain_nodes(tree, row.uid))]
    if not stale:
        return
    _write_chains(settings, [row for row in stale if not row.node_edited])
    with build._updates_paused(tree):
        for row in stale:
            if row.node_edited:
                for node in jiggle.chain_nodes(tree, row.uid):
                    node.along_bone = True


def reset_jiggle_chain(settings, row) -> None:
    """Reset to Panel: the panel's values into ``row``'s nodes, its flag cleared, taken as synced."""
    row.node_edited = False
    if _linked(settings.tree):
        _write_chains(settings, (row,))
        _take_jiggle(settings.id_data, settings)


def snapshot(settings, reconcile=False) -> None:
    """Every material of ``settings`` and its model fields as they are now are the synced state
    (a load, Build Nodes): nothing syncs until the next edit; the worker's pending results are
    dropped. With ``reconcile`` (undo, redo: Blender saves a step at an edit, before the timer
    writes the other side) the nodes are first brought to the panel where they hold it apart, as
    when both changed (:func:`_reconcile`)."""
    _forget()
    tree = settings.tree
    if not _linked(tree):
        return
    scene = settings.id_data
    output = _output(settings)
    if output is not None:
        if reconcile:
            try:
                _forward_model(scene, settings, output, links.model_differing(settings, output))
            except Exception as exc:  # the materials must still be taken
                print(f'SourceIO UI: sync Model Setup: {exc}')
        _take_model(scene, settings, output)
    try:
        _bring_along_the_bone(settings)
        if reconcile:
            _write_chains(settings, [row for row in settings.jiggle_chains if not row.node_edited])
    except Exception as exc:  # the materials must still be taken
        print(f'SourceIO UI: sync Jiggle Bones: {exc}')
    _take_jiggle(scene, settings)
    for row in settings.materials:
        if row.mat is None:
            continue
        nodes = _material_nodes(tree, row)
        if 'vmt' not in nodes:
            continue
        if reconcile:
            try:
                _reconcile(scene, settings, row, nodes)
            except Exception as exc:  # one material must not stop the others
                print(f'SourceIO UI: sync {row.mat.name}: {exc}')
        _take(_key(scene, row), tree, row)


def _reconcile(scene, settings, row, nodes):
    """Run the links of the fields ``row``'s material ``nodes`` hold apart from the row, and send
    a Phong row's derived values to the worker again (the nodes may hold an older row's)."""
    held = links.differing(row, links.inverses(row, nodes))
    if held:
        signature = row_signature(row)
        _forward(scene, settings, row, signature, signature, held)
    if _phong(row) and row.mat.name not in _submitted:
        _submit(scene, row, derive.ROW_FIELDS)


def _note(scene_name, materials):
    """Mark ``materials`` (pointers, ``None`` for all) of scene ``scene_name``."""
    marked = _marked.get(scene_name, set())
    _marked[scene_name] = None if materials is None or marked is None else marked | materials


def mark(scene, depsgraph=None) -> None:
    """Note which of ``scene``'s materials may have changed and start the timer: what the
    ``depsgraph_update_post`` handler calls with its ``depsgraph``; all of them without one. The
    generated tree, the scene (its rows), an image or a texture, or an update the depsgraph lists
    nothing for (a texture outside it) marks every material; a Blender material, or its shader
    node tree, its own; anything else (objects, meshes) none. Nothing either while the tree
    isn't linked."""
    settings = getattr(scene, 'sio_character', None)
    if settings is None or not _linked(settings.tree):
        return
    materials = None
    rig = settings.rig.data if settings.rig is not None else None
    if depsgraph is not None and len(depsgraph.updates):
        materials, bones = set(), False
        for update in depsgraph.updates:
            data = update.id.original
            if data == settings.tree or data == scene or isinstance(data, (bpy.types.Image, bpy.types.Texture)):
                materials = None
                break
            if rig is not None and data == rig:  # bone lengths: the jiggle chains'
                bones = True
            elif isinstance(data, bpy.types.Material):
                materials.add(data.as_pointer())
            elif isinstance(data, bpy.types.NodeTree):
                materials.update(row.mat.as_pointer() for row in settings.materials
                                 if row.mat is not None and row.mat.node_tree == data)
        if materials is not None and not materials and not bones:
            return
    _note(scene.name, materials)
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, first_interval=POLL)


def _submit(scene, row, changed):
    """Send ``row``'s derived values to the worker when ``changed`` fields feed them."""
    if row.shader == 'VERTEXLIT' and not derive.ROW_FIELDS.isdisjoint(changed):
        derive.submit(row.mat.name, derive.gather(row))
        _submitted[row.mat.name] = scene.name, row.mat.as_pointer(), row_signature(row)


def _reshapes(link, row, nodes, changed) -> bool:
    """Whether structure ``link`` has to rebuild for ``changed`` fields: its nodes don't hold the
    row's structure (its inverse differs from the row). Phong Warp: ticked or unticked, or while
    ticked its ramps (their number and textures; the view angles are the value link's). An
    inverse with nothing to compare leaves it to the forward (``$phongexponent`` crossing 0)."""
    held = link.inverse(row, nodes)
    if 'phong_warp_rows' in link.fields:
        if 'use_phong_warp' in changed:
            return True
        ramps = [ramp for _, ramp in held.get('phong_warp_rows', ())]
        return row.use_phong_warp and ramps != [r.ramp for r in row.phong_warp_rows if r.ramp is not None]
    return not held or any(getattr(row, field) != value for field, value in held.items())


def _forward(scene, settings, row, before, after, held=()):
    """Run the links of the fields that changed from row signature ``before`` to ``after``, and
    of ``held`` (fields whose nodes differ from the row): the value links, then the structure
    links whose nodes don't hold the row's structure; the chains reading the roughness and
    metalness when their shape changed; the derived values. A new shader is another VMT node:
    the material is built again (``build.rebuild_material``), its node edits go."""
    changed = _changed(before, after).union(held)
    if 'shader' in changed:
        derive.cancel(row.mat.name)  # of the old shader's row
        if build.rebuild_material(settings, row) is not None:
            links.clear_overrides(row)
        return
    tree = settings.tree
    nodes = material_nodes(tree, row.mat)
    for link in links.links_for_fields(changed):
        if link.kind != 'structure':
            link.forward(row, nodes)
        elif _reshapes(link, row, nodes, changed):
            link.forward(row, nodes)
            nodes = material_nodes(tree, row.mat)
    if _phong(row) and _reshaped(before[1], after[1]):
        links.rebuild(row, 'base', 'normal')
    _submit(scene, row, changed)


def _follow(scene, settings, row, before, after):
    """After the nodes were read into the row (row signature ``before`` → ``after``): the
    structure links of read fields deciding which nodes exist (phong, ``$phongexponent`` crossing
    0) and the derived values of the row as it is now."""
    changed = _changed(before, after)
    for link in links.links_for_fields(changed & _SHAPING_FIELDS):
        if link.kind == 'structure':
            link.forward(row, material_nodes(settings.tree, row.mat))
    _submit(scene, row, changed)


def _sync(scene, settings, row) -> bool:
    """Sync ``row``'s material once its edits have settled; whether it's done (else it stays
    marked)."""
    tree = settings.tree
    nodes = _material_nodes(tree, row)
    if 'vmt' not in nodes:  # not built: a Skip mesh's material, or one new since Build
        return True
    key = _key(scene, row)
    now = row_signature(row), node_signature(nodes)
    if _last.get(key) != now:  # still changing (or first seen): wait a tick
        _last[key] = now
        return False
    synced = _snapshots.get(key)
    if synced is None:  # first seen since the last snapshot: as it is
        _snapshots[key] = now
        return True
    panel, graph = now[0] != synced[0], now[1] != synced[1]
    if panel:
        held = ()
        if graph:  # the panel wins, over every field the nodes hold apart from it
            print(f'SourceIO UI: {row.mat.name}: nodes and panel both changed; kept the panel')
            held = links.differing(row, links.inverses(row, nodes))
        _forward(scene, settings, row, synced[0], now[0], held)
    elif graph:
        if derive.pending(row.mat.name):  # the nodes don't hold its derived values yet
            return False
        cached = _derived.get(key)
        derived = cached[1] if cached is not None and cached[0] == now[0] else None
        links.apply_inverse(row, links.read_back(row, nodes, derived))
        _follow(scene, settings, row, now[0], row_signature(row))
    else:
        return True
    _take(key, tree, row)
    phong_preview.redraw()
    return True


def _forward_model(scene, settings, output, fields):
    """Run the model links of ``fields``. Materials synced before stay synced (the Material
    Folder and the EyeRefract radius are on their nodes, which no material link reads back)."""
    forwards = links.model_links_for_fields(fields)
    if not forwards:
        return
    tree = settings.tree
    rows = [row for row in settings.materials if row.mat is not None]
    synced = [row for row in rows if (_snapshots.get(_key(scene, row)) or (None, None))[1]
              == node_signature(material_nodes(tree, row.mat))]
    with build._updates_paused(tree):
        for link in forwards:
            link.forward(settings, output)
    for row in synced:
        key = _key(scene, row)
        taken = node_signature(material_nodes(tree, row.mat))
        _snapshots[key] = _snapshots[key][0], taken
        if key in _last:
            _last[key] = _last[key][0], taken


def _sync_model(scene, settings) -> bool:
    """:func:`_sync` of Model Setup and the eye settings: a panel edit runs the links of the
    changed fields; a node edit is read back, then the links of fields the nodes don't hold as
    the panel now does run (a model path read back moves the Material Folder, a scale the
    EyeRefract radius; an object picked in the node as the eye position is cleared)."""
    output = _output(settings)
    if output is None:
        return True
    key = scene.as_pointer(), MODEL
    now = model_signature(settings), model_node_signature(output)
    if _last.get(key) != now:
        _last[key] = now
        return False
    synced = _snapshots.get(key)
    if synced is None:
        _snapshots[key] = now
        return True
    panel, graph = now[0] != synced[0], now[1] != synced[1]
    if panel:
        fields = {field for (field, old), (_, new) in zip(synced[0], now[0]) if old != new}
        if graph:
            print('SourceIO UI: Model Setup: nodes and panel both changed; kept the panel')
            fields |= links.model_differing(settings, output)
        _forward_model(scene, settings, output, fields)
    elif graph:
        links.apply_model_inverse(links.model_inverses(settings, output))
        _forward_model(scene, settings, output, links.model_differing(settings, output))
    else:
        return True
    _take_model(scene, settings, output)
    phong_preview.redraw()
    return True


def _sync_jiggle(scene, settings) -> bool:
    """:func:`_sync` of the jiggle chains; ``False`` while not settled. Chains whose nodes changed
    are flagged first, so a panel edit made at the same time never overwrites a hand edit."""
    key = scene.as_pointer(), JIGGLE
    now = jiggle_signature(settings), jiggle_node_signature(settings.tree)
    if _last.get(key) != now:
        _last[key] = now
        return False
    synced = _snapshots.get(key)
    if synced is None:
        _snapshots[key] = now
        return True
    panel = {uid for uid in now[0].keys() | synced[0].keys() if now[0].get(uid) != synced[0].get(uid)}
    graph = {uid for uid in now[1].keys() | synced[1].keys() if now[1].get(uid) != synced[1].get(uid)}
    if not panel and not graph:
        return True
    rows = {row.uid: row for row in settings.jiggle_chains}
    for uid in graph & rows.keys():
        rows[uid].node_edited = True
    if panel & graph:
        print('SourceIO UI: Jiggle Bones: nodes and panel both changed; edited chains kept')
    _write_chains(settings, [rows[uid] for uid in panel & rows.keys() if not rows[uid].node_edited])
    _take_jiggle(scene, settings)
    return True


def _apply_ready():
    """Write the worker's latest results into their materials' nodes (not into custom chains;
    values set in the nodes stay). Into nodes as synced, the result is synced too."""
    for name, _generation, values in derive.ready():
        try:
            scene_name, pointer, signature = _submitted.pop(name, (None, None, None))
            settings = getattr(bpy.data.scenes.get(scene_name or ''), 'sio_character', None)
            if settings is None or not _linked(settings.tree):
                continue
            row = next((r for r in settings.materials if r.mat is not None and r.mat.as_pointer() == pointer), None)
            tree = settings.tree
            nodes = {} if row is None else _material_nodes(tree, row)
            if 'vmt' not in nodes:
                continue
            key = _key(settings.id_data, row)
            synced = _snapshots.get(key)
            as_synced = synced is not None and node_signature(nodes) == synced[1]
            custom = links.custom_chains(row, nodes)
            with build._updates_paused(tree):
                derive.apply(row, {role: found for role, found in nodes.items() if ROLE_CHAIN.get(role) not in custom},
                             values if _phong(row) else None)
            _derived[key] = signature, values
            if as_synced:
                taken = node_signature(material_nodes(tree, row.mat))
                _snapshots[key] = synced[0], taken
                if key in _last:
                    _last[key] = _last[key][0], taken
            phong_preview.redraw()
        except Exception as exc:  # one material must not stop the others, nor the timer
            print(f'SourceIO UI: sync {name}: {exc}')


def tick():
    """The timer: the model fields, each marked material (see the module docstring), then the
    worker's results. Returns the seconds to the next tick, or ``None`` (the timer stops until the
    next :func:`mark`) when nothing is marked or on the worker."""
    for scene_name, marked in list(_marked.items()):
        del _marked[scene_name]
        settings = getattr(bpy.data.scenes.get(scene_name), 'sio_character', None)
        if settings is None or not _linked(settings.tree):
            continue
        try:
            if not _sync_model(settings.id_data, settings):
                _note(scene_name, set())
        except Exception as exc:  # the materials must still sync
            print(f'SourceIO UI: sync Model Setup: {exc}')
        try:
            if not _sync_jiggle(settings.id_data, settings):
                _note(scene_name, set())
        except Exception as exc:  # the materials must still sync
            print(f'SourceIO UI: sync Jiggle Bones: {exc}')
        waiting = set()
        for row in settings.materials:
            if row.mat is None or marked is not None and row.mat.as_pointer() not in marked:
                continue
            name = row.mat.name
            try:
                if not _sync(settings.id_data, settings, row):
                    waiting.add(row.mat.as_pointer())
            except Exception as exc:  # one material must not stop the others, nor the timer
                print(f'SourceIO UI: sync {name}: {exc}')
        if waiting:
            _note(scene_name, waiting)
    _apply_ready()
    return POLL if _marked or derive.pending() else None


# Handlers.

@persistent
def _depsgraph_changed(scene, depsgraph):
    mark(scene, depsgraph)


def _restore(reconcile):
    _marked.clear()
    settings = getattr(getattr(bpy.context, 'scene', None), 'sio_character', None)
    if settings is None:
        _forget()
    else:
        snapshot(settings, reconcile)


@persistent
def _undone(*_args):
    """Undo or redo: Blender saves a step at an edit, before the timer writes the other side, so
    the step it restored may hold the panel and the nodes apart; the panel wins (as when both
    changed), then that is the synced state."""
    _restore(reconcile=True)


@persistent
def _loaded(*_args):
    """A file load: what was saved is the synced state."""
    _restore(reconcile=False)


_HANDLERS = (('depsgraph_update_post', _depsgraph_changed), ('undo_post', _undone),
             ('redo_post', _undone), ('load_post', _loaded))


def register():
    for name, handler in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler not in handlers:
            handlers.append(handler)


def unregister():
    for name, handler in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler in handlers:
            handlers.remove(handler)
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    _marked.clear()
    _forget()
