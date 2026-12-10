"""End-to-end smoke test on a copy of the ReVAmped Loona file.

Run on a *copy* of the .blend, never the original::

    blender -b COPY.blend --factory-startup --python-exit-code 1 \
        --python tests/smoke_loona.py -- SANDBOX OUT_DIR [qci=BIP_IFY.qci vrd=HELPERS.vrd] [COMMAND]

Scans, sets up and bakes the eyes, builds, plans with SourceIO, exports and
compiles into ``OUT_DIR``, then reads the eyeballs, the ``eyes`` attachment and
the viewTarget flex controllers back from the compiled ``.mdl`` and compares
them to the scene. With ``qci=`` and ``vrd=`` (e.g. ReVAmped's ``bip_ify.qci`` and
``helperbones_loona.vrd``) it also imports the bone renames and procedural bones
and reads the compiled helpers back.
"""

import re
import sys
import time
from pathlib import Path

args = sys.argv[sys.argv.index('--') + 1:]
sandbox, out = Path(args[0]).resolve(), Path(args[1]).resolve()
options = dict(arg.split('=', 1) for arg in args[2:] if arg.startswith(('qci=', 'vrd=')))
command = next((arg for arg in args[2:] if not arg.startswith(('qci=', 'vrd='))), None)
sys.path[:0] = [str(sandbox), str(Path(__file__).resolve().parents[2])]

import bpy  # noqa: E402
import SourceIO  # noqa: E402
import sourceio_ui as scb  # noqa: E402

SourceIO.register()
scb.register()

from SourceIO.blender_bindings.source1.export_graph.compile import compile_plan  # noqa: E402
from SourceIO.blender_bindings.source1.export_graph.plan import plan_model  # noqa: E402
from SourceIO.blender_bindings.source1.export_graph.write import export_plan  # noqa: E402
from sourceio_ui.build import (  # noqa: E402
    OUTPUT_NODE_NAME, build_tree, flex_controller_count)
from sourceio_ui.flex_plan import HLMV_FLEX_CONTROLLER_LIMIT, plan_flex  # noqa: E402
from sourceio_ui.eyes import bake_iris, eye_centre  # noqa: E402
from sourceio_ui.scan import mesh_shapes, scan_scene  # noqa: E402
from SourceIO.library.models.mdl.v44.mdl_file import MdlV44  # noqa: E402
from SourceIO.library.utils import FileBuffer  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402

scene = bpy.context.scene
scan_scene(scene)
settings = scene.sio_character
settings.model_path = 'models/reVAmped_v5/reVAmped_Loona.mdl'
settings.material_dir = 'models/aeridiccore/loona_v5'
(out / 'game').mkdir(parents=True, exist_ok=True)
(out / 'game' / 'gameinfo.txt').write_text(
    '"GameInfo"\n{\n\tgame "smoke"\n\tFileSystem\n\t{\n\t\tSteamAppId 1840\n'
    '\t\tSearchPaths\n\t\t{\n\t\t\tGame |gameinfo_path|.\n\t\t}\n\t}\n}\n')
settings.content_root = str(out / 'content')
settings.game_root = str(out / 'game')
if command:  # optional: an external compiler command with {game} and {qc}
    settings.compiler = 'COMMAND'
    settings.compiler_command = command
if options:
    from sourceio_ui.procedural import import_vrd  # noqa: E402
    # The ReVAmped VRDs describe the deform skeleton (helpers beside the chain); Rigify's own
    # rig chains the .001 bones, so its parents don't match.
    settings.rig = bpy.data.objects['rig_deform']
    bpy.ops.sio_character.import_qci(filepath=options['qci'])
    # bip_ify.qci renames DEF-eye.L and DEF-eye_master.L both to bip_eye_L; this rig has both.
    lines, targets = [], set()
    for line in settings.bone_table.as_string().splitlines():
        target = line.split('=')[-1].strip() if '=' in line and not line.startswith('#') else None
        if target is None or target not in targets:
            lines.append(line)
        targets.add(target)
    settings.bone_table.from_string('\n'.join(lines) + '\n')
    imported, skipped = import_vrd(settings, Path(options['vrd']).read_text(encoding='utf-8-sig'))
    print(f'SMOKE helpers imported: {imported}')
    print(f'SMOKE helpers skipped: {skipped}')
rows = {row.obj.name: row for row in settings.meshes}
# As in loona.qc: panties share the pants bodygroup, chipped ears share ears
# (a file saved with that grouping already keeps it).
groups = settings.bodygroups
for owner, extra in (('ReVAmped_pants_loona', 'ReVAmped_panties1'),
                     ('ReVAmped_ears_Loona', 'ReVAmped_ears_Loona_chipped')):
    alone = next((i for i, g in enumerate(groups) if [c.obj.name for c in g.choices] == [extra]),
                 None)
    if alone is not None:
        groups.remove(alone)
        group = next(g for g in groups if any(c.obj.name == owner for c in g.choices))
        group.choices.add().obj = bpy.data.objects[extra]
print('SMOKE bodygroups:', [(g.name, [c.obj.name for c in g.choices]) for g in groups])

# Eyes: the rows were scanned before eyes existed, so set them like a user would.
centres = {}
for name in ('Eye.L', 'Eye.R'):
    rows[name].eye_diameter = rows[name].iris_size = 0.0  # measure afresh
    rows[name].role = 'EYE'
    material = bpy.data.objects[name].material_slots[0].material
    next(r for r in settings.materials if r.mat == material).shader = 'EYES'
    start = time.perf_counter()
    image = bake_iris(scene, rows[name])
    image.filepath_raw, image.file_format = str(out / f'{image.name}.png'), 'PNG'
    image.save()
    centres[name] = eye_centre(rows[name].obj)
    print(f'SMOKE eye {name}: bone {rows[name].eye_bone}, diameter {rows[name].eye_diameter:.4f}, '
          f'iris size {rows[name].iris_size:.4f}, bake {time.perf_counter() - start:.1f} s '
          f'-> {image.filepath_raw}')
# The eye position level with the eyes and 3.5 units ahead, like the owner's placed one (their
# loona.qc has its eyes attachment 3.5 units ahead too).
between = (centres['Eye.L'] + centres['Eye.R']) / 2
settings.eye_position = between + Vector((0, -3.5, 0)) / settings.model_scale
settings.use_eye_position = True

flex = plan_flex(mesh_shapes(settings.meshes))
print(f'SMOKE flex: {flex.slider_count} sliders, {flex.mdl_count} controllers, '
      f'{len(flex.rules)} rules, {len(flex.to_mute)} keys to mute')
# SFM's studiomdl crashes above 128 controllers (the eye controllers count too):
# on this copy only, mute the last mono controllers' shape keys until it fits.
for controller in [c for c in reversed(flex.controllers) if not c.stereo]:
    if flex_controller_count(settings, flex) <= HLMV_FLEX_CONTROLLER_LIMIT:
        break
    for row in settings.meshes:
        keys = row.obj.data.shape_keys
        if keys and controller.name in keys.key_blocks:
            keys.key_blocks[controller.name].mute = True
    print('SMOKE muted for the limit:', controller.name)
    flex = plan_flex(mesh_shapes(settings.meshes))
print(f'SMOKE flex after: {flex_controller_count(settings, flex)} controllers with the eyes')
start = time.perf_counter()
tree = build_tree(scene)
print(f'SMOKE build: {time.perf_counter() - start:.1f} s, {len(tree.nodes)} nodes')
start = time.perf_counter()
plan = plan_model(tree.nodes[OUTPUT_NODE_NAME])
print(f'SMOKE plan: {time.perf_counter() - start:.1f} s')
for line in plan.qc_text.splitlines():
    if re.match(r'\s*(\$model|\$bodygroup|studio|blank|\$cdmaterials|\$modelname)', line):
        print('SMOKE qc:', line.strip())
start = time.perf_counter()
export_plan(plan)
log = compile_plan(plan)
print(f'SMOKE compile: {time.perf_counter() - start:.1f} s')
print('SMOKE log tail:', *log.splitlines()[-15:], sep='\n  ')
print('SMOKE mdl exists:', plan.model_file.exists(), plan.model_file)


def bone_to_pose(bone):
    """Model-space matrix of a compiled bone (its pose_to_bone inverted)."""
    rows3x4 = bone.pose_to_bone.transpose()
    return Matrix([list(r) for r in rows3x4] + [[0, 0, 0, 1]]).inverted()


# SourceIO's DMX keeps Blender's axes: the compiled model space is Blender x scale.
scale = settings.model_scale
with FileBuffer(plan.model_file) as buffer:
    mdl = MdlV44.from_buffer(buffer)
eyeballs = [eye for part in mdl.body_parts for model in part.models for eye in model.eyeballs]
for eye in eyeballs:
    pose = bone_to_pose(mdl.bones[eye.bone_index])
    got_org = pose @ Vector(eye.org)
    # SourceIO's reader leaves eyeball names empty: +X is the character's left.
    blender_name = 'Eye.L' if got_org.x > 0 else 'Eye.R'
    want = centres[blender_name] * scale
    got_forward = (pose.to_3x3() @ Vector(eye.forward)).normalized()
    print(f'SMOKE mdl {blender_name}: bone {mdl.bones[eye.bone_index].name}, org {tuple(round(c, 3) for c in got_org)} '
          f'(want {tuple(round(c, 3) for c in want)}), forward {tuple(round(c, 3) for c in got_forward)} '
          f'(want (0, -1, 0)), iris value {1 / eye.iris_scale:.3f} '
          f'(want {rows[blender_name].iris_size * scale:.3f}), radius {eye.radius:.3f}')
target = Vector(settings.eye_position) * scale
aim = (target - between * scale).normalized()
offset = target - between * scale
wanted = {'eyes': target, 'lefteye': centres['Eye.L'] * scale + offset,
          'righteye': centres['Eye.R'] * scale + offset}
for line in plan.qc_text.splitlines():
    if line.startswith('$attachment'):
        print('SMOKE qc', line)
for name, want in wanted.items():
    attachment = next(a for a in mdl.attachments if a.name == name)
    local = Matrix([list(attachment.matrix[i * 4:i * 4 + 4]) for i in range(3)] + [[0, 0, 0, 1]])
    world = bone_to_pose(mdl.bones[attachment.parent_bone]) @ local
    print(f'SMOKE mdl {name} attachment: bone {mdl.bones[attachment.parent_bone].name}, '
          f'pos {tuple(round(c, 3) for c in world.translation)} (want {tuple(round(c, 3) for c in want)}), '
          f'X {tuple(round(c, 3) for c in world.col[0][:3])} (want {tuple(round(c, 3) for c in aim)}), '
          f'Z {tuple(round(c, 3) for c in world.col[2][:3])} (want about (0, 0, 1))')
print(f'SMOKE mdl $eyeposition {tuple(round(c, 3) for c in mdl.header.eye_position)} '
      f'(want {tuple(round(c, 3) for c in target)}, the same frame as the eyeballs)')
for controller in mdl.flex_controllers:
    if controller.name in ('eyes_updown', 'eyes_rightleft'):
        print(f'SMOKE mdl controller {controller.name}: category {controller.group}, '
              f'range {controller.min:g} {controller.max:g} (want eyes, -{settings.eye_range:g} '
              f'{settings.eye_range:g})')
print(f'SMOKE mdl flex controllers: {len(mdl.flex_controllers)}')
for bone in mdl.bones:
    rule = bone.procedural_rule
    if rule is not None and hasattr(rule, 'control_bone_index'):
        print(f'SMOKE mdl helper {bone.name}: control {mdl.bones[rule.control_bone_index].name}, '
              f'{len(rule.triggers)} triggers, first pos {tuple(round(c, 3) for c in rule.triggers[0].pos)}')
