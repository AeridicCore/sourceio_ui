"""Flexes panel: one row per SFM slider (``settings.flexes``), sliders that set the shape key on every
exported mesh that has it, and the panel's mutes.

A panel mute leaves the flex (and the correctives it drives) out of Build. SourceIO gives every
unmuted shape key without a rule an automatic controller on export, so :func:`muted_for_run` also
mutes those keys on the meshes while SourceIO runs, and puts them back after.
"""

from contextlib import contextmanager

import numpy as np

from .flex_plan import CorrectiveRule, PlanError, SidedRule, plan_flex, rule_controllers, rule_shapes
from .scan import mesh_shapes

#: Scene name → the shape-key layout :func:`refresh_if_changed` last saw.
_layouts = {}
#: True while :func:`muted_for_run` holds the run mutes: a refresh then would drop the muted rows' mutes.
_running = False


def muted_names(settings) -> frozenset[str]:
    """Controllers left out of Build and the export: muted in the panel, or skipped because they move nothing."""
    return frozenset(row.name for row in settings.flexes if row.mute).union(
        item.name for item in settings.static_flexes)


def scene_flex_plan(settings, rows=None):
    """The flex plan of ``rows`` (every mesh row by default) with the panel's mutes; raises
    :class:`~.flex_plan.PlanError`."""
    return plan_flex(mesh_shapes(settings.meshes if rows is None else rows), muted_names(settings))


def _key_blocks(settings) -> list:
    """``[(object, key_blocks)]`` of every exported mesh with shape keys."""
    return [(row.obj, row.obj.data.shape_keys.key_blocks) for row in settings.meshes
            if row.obj is not None and row.role != 'SKIP' and row.obj.data.shape_keys is not None]


def _shapes(row) -> tuple[str, ...]:
    return (row.shape + '.L', row.shape + '.R') if row.stereo else (row.shape,)


def slider_get(row, side: str) -> float:
    """The value of the row's shape key (``side``: ``''``, ``'.L'`` or ``'.R'``) on the first mesh
    that has it; 0 when none does."""
    for _, blocks in _key_blocks(row.id_data.sio_character):
        key = blocks.get(row.shape + side)
        if key is not None:
            return key.value
    return 0.0


def slider_set(row, side: str, value: float) -> None:
    """Set the row's shape key (``side`` as in :func:`slider_get`) to ``value`` on every exported mesh."""
    for _, blocks in _key_blocks(row.id_data.sio_character):
        key = blocks.get(row.shape + side)
        if key is not None:
            key.value = value


def refresh(settings) -> bool:
    """Rows for the controllers of the flex plan (panel mutes aside), keeping each name's mute and
    the selected row; returns whether the rows changed. A plan error leaves the rows alone."""
    try:
        plan = plan_flex(mesh_shapes(settings.meshes))
    except PlanError:
        return False
    sources = dict(plan.sources)
    skipped = {item.name for item in settings.static_flexes}
    wanted = [(controller.name, controller.stereo, sources[controller.name]) for controller in plan.controllers
              if controller.name not in skipped]
    if wanted == [(row.name, row.stereo, row.shape) for row in settings.flexes]:
        return False
    muted = muted_names(settings)
    index = settings.flex_index
    selected = settings.flexes[index].name if 0 <= index < len(settings.flexes) else None
    settings.flexes.clear()
    for name, stereo, shape in wanted:
        row = settings.flexes.add()
        row.name, row.stereo, row.shape, row.mute = name, stereo, shape, name in muted
    settings.flex_index = next((i for i, (name, _, _) in enumerate(wanted) if name == selected), 0)
    return True


def refresh_if_changed(scene) -> bool:
    """:func:`refresh` when a mesh row, its role or its shape keys' names or mutes changed since the
    last call (the ``depsgraph_update_post`` handler calls this on every update)."""
    settings = getattr(scene, 'sio_character', None)
    if settings is None or _running:
        return False
    layout = tuple((row.obj.name, row.role, tuple((key.name, key.mute) for key in row.obj.data.shape_keys.key_blocks)
                    if row.obj.data.shape_keys else ())
                   for row in settings.meshes if row.obj is not None)
    if _layouts.get(scene.name) == layout:
        return False
    _layouts[scene.name] = layout
    return refresh(settings)


def rule_targets(rule) -> tuple[tuple[str, str], ...]:
    """The ``(object, shape key)`` pairs ``rule`` drives: one flex key each in the compiled model."""
    return tuple((rule.object_name, shape) for shape in rule_shapes(rule))


def static_keys(settings, targets) -> set[tuple[str, str]]:
    """The ``(object, shape key)`` pairs of ``targets`` that move no vertex from their reference key,
    measured like SourceIO: under 1e-6 once the object's scale and the Model Scale apply."""
    objects = {row.obj.name: row.obj for row in settings.meshes if row.obj is not None}
    static = set()
    for object_name, shape in targets:
        obj = objects[object_name]
        key = obj.data.shape_keys.key_blocks[shape]
        moved, reference = (np.empty(len(obj.data.vertices) * 3, np.float32) for _ in range(2))
        key.data.foreach_get('co', moved)
        key.relative_key.data.foreach_get('co', reference)
        scale = settings.model_scale * max(map(abs, obj.matrix_world.to_scale()))
        if np.abs(moved - reference).max(initial=0.0) * scale <= 1e-6:
            static.add((object_name, shape))
    return static


def skip_static_flexes(settings) -> list[str]:
    """Store the controllers whose shape keys, and the correctives they drive, move nothing on every mesh
    in ``settings.static_flexes`` (no row, left out like a muted one) and refresh the rows; returns their
    names. Scan and Build call this, so a key that starts moving gets its row back."""
    try:
        plan = plan_flex(mesh_shapes(settings.meshes))
    except PlanError:
        return []
    stereo = {controller.name for controller in plan.controllers if controller.stereo}
    driven = {}
    for rule in plan.rules:
        for controller in rule_controllers(rule, stereo):
            driven.setdefault(controller, []).extend(rule_targets(rule))
    static = static_keys(settings, {target for targets in driven.values() for target in targets})
    names = [controller.name for controller in plan.controllers
             if driven.get(controller.name) and static.issuperset(driven[controller.name])]
    if names != [item.name for item in settings.static_flexes]:
        settings.static_flexes.clear()
        for name in names:
            settings.static_flexes.add().name = name
    refresh(settings)
    return names


def row_info(settings, row, plan) -> tuple[list[str], list[str]]:
    """``(meshes, correctives)`` of ``row``: the exported meshes with its shape keys, and the
    correctives of ``plan`` (made without panel mutes) it drives, as ``'shape (mesh)'``."""
    shapes = _shapes(row)
    meshes = [obj.name for obj, blocks in _key_blocks(settings) if any(blocks.get(name) for name in shapes)]
    stereo = {controller.name for controller in plan.controllers if controller.stereo}
    correctives = [f'{rule.shape} ({rule.object_name})' for rule in plan.rules
                   if (isinstance(rule, CorrectiveRule) or isinstance(rule, SidedRule) and len(rule.factors) > 1)
                   and row.name in rule_controllers(rule, stereo)]
    return meshes, correctives


@contextmanager
def muted_for_run(settings):
    """Mute the shape keys the panel's mutes leave out (``FlexPlan.run_mutes``, all unmuted) while
    the body runs SourceIO, then unmute them, also when it raises."""
    try:
        pairs = scene_flex_plan(settings).run_mutes
    except PlanError:
        pairs = ()  # SourceIO reports what's wrong
    objects = {row.obj.name: row.obj for row in settings.meshes if row.obj is not None}

    def set_mute(value):
        for object_name, shape in pairs:
            objects[object_name].data.shape_keys.key_blocks[shape].mute = value

    global _running
    set_mute(True)
    _running = True  # SourceIO's capture updates the depsgraph, which runs refresh_if_changed
    try:
        yield
    finally:
        set_mute(False)
        _running = False
