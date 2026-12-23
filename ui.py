"""3D Viewport sidebar tab *SFM Export*: settings, lists, flex summary, build."""

import re
from collections import Counter
from pathlib import Path

import bpy
from bpy_extras.io_utils import ImportHelper

from .bake import is_baked, layered_rows
from .bip_names import bip_names
from .build import (OUTPUT_NODE_NAME, PIECE_TAG, TREE_TYPE, apply_output_settings, apply_piece_settings,
                    eyeball_qc_lines, flag_flex_limit, flex_controller_count, flex_key_problem, new_warp_ramp,
                    other_armatures,
                    package_rig_script,
                    piece_flex_plan, piece_outputs, sourceio_available, sourceio_current)
from .model_plan import default_entry_name
from . import derive, hlmv_preview, jiggle_sim, links, live_preview, phong_preview, sync
from .chains import CHAINS, TREE_TAG, material_nodes
from .eyes import eye_centre, eye_side, eyes_centred_pupil_angle
from .flex_plan import HLMV_FLEX_CONTROLLER_LIMIT, PlanError, plan_flex
from .flex_rows import muted_for_run, row_info, scene_flex_plan
from .jiggle import auto_chains, chain_bones, chain_problem, import_qc, mirror_chain, new_uid, no_mirroring
from .jiggle_presets import ITEMS as JIGGLE_PRESETS, PRESETS as JIGGLE_PRESET_DATA, apply_preset, chain_values
from .phong_warp_presets import ITEMS as PHONG_WARP_PRESETS, preset_data
from .procedural import active_helper, bone_names, posed_by_hand, preview_shares, trigger_shares, vrd_line
from .scan import (assign_to_bodygroup, clear_phong_warp, drop_textures, init_phong, mesh_shapes,
                   remove_bodygroup, trace_scalar, split_into_own_bodygroup, unique_bodygroup_name)
from .selection import quietly
from .stale import changed_parts
from .sourceio_api import sourceio_module

_LIST_PREVIEW = 5


def _exported_materials(settings):
    return {slot.material for row in settings.meshes
            if row.obj is not None and row.role != 'SKIP'
            for slot in row.obj.material_slots if slot.material}


def _eye_materials(settings):
    """Materials of Eye meshes: they only take the Eyes or EyeRefract shader."""
    return {slot.material for row in settings.meshes
            if row.obj is not None and row.role == 'EYE'
            for slot in row.obj.material_slots if slot.material}


def _bodygroup_of(settings, obj):
    return next((group for group in settings.bodygroups
                 if any(choice.obj == obj for choice in group.choices)), None)


class SCB_UL_meshes(bpy.types.UIList):
    """Mesh rows: object, role and, for a $bodygroup, its bodygroup."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        if item.obj is None:
            layout.label(text='(deleted, scan again)', icon='ERROR')
            return
        split = layout.split(factor=0.45, align=True)
        split.label(text=item.obj.name, icon='ERROR' if item.missing_weights or item.both_eyes else 'MESH_DATA')
        split = split.split(factor=0.45, align=True)
        split.prop(item, 'role', text='')
        group = _bodygroup_of(data, item.obj) if item.role == 'BODYGROUP' else None
        split.label(text=group.name if group else '', icon='GROUP' if group else 'NONE')


class SCB_UL_materials(bpy.types.UIList):
    """Material rows: material, VMT shader; only the ones an exported mesh uses."""

    def filter_items(self, context, data, propname):
        exported = _exported_materials(data)
        return [self.bitflag_filter_item if item.mat is None or item.mat in exported else 0
                for item in getattr(data, propname)], []

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        if item.mat is None:
            layout.label(text='(deleted, scan again)', icon='ERROR')
            return
        row = layout.row(align=True)
        layered = item.needs_check and not is_baked(item)  # baked: exported as Blender shows it
        row.label(text=item.mat.name, icon='ERROR' if layered else 'MATERIAL')
        if item.mat in _eye_materials(data):  # chosen once for both eyes in the Eyes panel
            row.label(text='Eyes' if item.shader == 'EYES' else 'EyeRefract')
        else:
            row.prop(item, 'shader', text='')


class SCB_UL_bodygroups(bpy.types.UIList):
    """Bodygroups: name (double-click to rename) and how many objects it holds."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        row = layout.row()
        row.prop(item, 'name', text='', emboss=False, icon='GROUP')
        number = len(item.choices)
        row.label(text=f'{number} object' if number == 1 else f'{number} objects')


class SCB_UL_choices(bpy.types.UIList):
    """A bodygroup's meshes in choice order."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        layout.label(text=item.obj.name if item.obj else '(deleted, scan again)',
                     icon='MESH_DATA' if item.obj else 'ERROR')

    def draw_filter(self, context, layout):
        """No filter or sort options: the list must show the exported order."""


class SCB_UL_helpers(bpy.types.UIList):
    """Helper bones: helper and trigger count; an error icon when the rig lacks the helper or
    control bone or the live preview can't pose it."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        rig = data.rig
        missing = rig is not None and any(name.strip() not in rig.data.bones
                                          for name in (item.bone, item.control_bone))
        error = data.helper_preview and preview_shares(item)[1]
        split = layout.split(factor=0.8)
        split.label(text=item.bone or '(pick the helper)',
                    icon='ERROR' if missing or error else 'BONE_DATA')
        split.label(text=str(len(item.triggers)))

    def draw_filter(self, context, layout):
        """No filter or sort options: Build writes the list order."""


def jiggle_line(row, rig) -> tuple:
    """``(text, icon)`` under a chain's start bone: which bones jiggle and where the chain stopped
    early, or why it makes no jiggle bones (ERROR)."""
    problem = chain_problem(row, rig)
    if problem is not None:
        return problem, 'ERROR'
    if row.motion == 'OFF':
        return 'Bounce only: start bone', 'BONE_DATA'
    names, note = chain_bones(rig, row.start_bone)
    text = f'{names[0]} → {names[-1]} ({len(names)} bones)' if len(names) > 1 else f'{names[0]} (1 bone)'
    return (f'{text}, {note}', 'INFO') if note else (text, 'BONE_DATA')


class SCB_UL_jiggle_chains(bpy.types.UIList):
    """Jiggle chains: start bone, the preset last applied, how many bones jiggle."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        rig = data.rig
        problem = chain_problem(item, rig)
        split = layout.split(factor=0.5)
        split.label(text=item.start_bone or '(pick the start bone)', icon='ERROR' if problem else 'BONE_DATA')
        split = split.split(factor=0.65)
        split.label(text=JIGGLE_PRESET_DATA[item.preset][0] if item.preset in JIGGLE_PRESET_DATA else '')
        count = 0 if problem else 1 if item.motion == 'OFF' else len(chain_bones(rig, item.start_bone)[0])
        split.label(text=str(count))

    def draw_filter(self, context, layout):
        """No filter or sort options."""


class SCB_UL_triggers(bpy.types.UIList):
    """A helper's triggers and each one's part of the blend for the current pose."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property,
                  index=0, flt_flag=0):
        rig = context.scene.sio_character.rig
        shares = trigger_shares(data, rig) if rig is not None else None
        split = layout.split(factor=0.6)
        split.label(text=f'Trigger {index + 1}')
        if shares is not None and index < len(shares):
            split.label(text=f'{shares[index]:.0%}', icon='KEYFRAME_HLT' if shares[index] else 'KEYFRAME')

    def draw_filter(self, context, layout):
        """No filter or sort options: trigger numbers must match the VRD."""


def _selected_objects(context):
    """Objects selected in the viewport or in an Outliner of any window (which
    can select hidden and viewport-disabled objects, common for bodygroup
    alternatives). Only Outliners whose selection follows the viewport count:
    View Layer or Scenes mode with Sync Selection on."""
    objects = set(context.selected_objects)
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            space = area.spaces.active
            if (area.type != 'OUTLINER' or not space.use_sync_select
                    or space.display_mode not in {'VIEW_LAYER', 'SCENES'}):
                continue
            region = next(r for r in area.regions if r.type == 'WINDOW')
            with context.temp_override(window=window, area=area, region=region):
                objects.update(i for i in getattr(context, 'selected_ids', ())
                               if isinstance(i, bpy.types.Object))
    return objects


class SCB_OT_BodygroupEdit(bpy.types.Operator):
    """Edit the bodygroups with the meshes selected in the viewport or Outliner"""
    bl_idname = 'sio_character.bodygroup_edit'
    bl_label = 'Edit Bodygroups'
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    action: bpy.props.EnumProperty(items=(
        ('ADD', 'New Bodygroup', 'Add a bodygroup with the selected $bodygroup meshes '
                                 '(empty if none is selected)'),
        ('DELETE', 'Delete Bodygroup', 'Delete the bodygroup; its meshes each get one of '
                                       'their own'),
        ('ASSIGN', 'Assign', 'Move the selected $bodygroup meshes to this bodygroup'),
        ('REMOVE', 'Remove', 'Take the selected meshes out of this bodygroup; each gets '
                             'one of its own'),
        ('SELECT', 'Select', "Select this bodygroup's meshes"),
        ('DESELECT', 'Deselect', "Deselect this bodygroup's meshes"),
        ('UP', 'Move Up', 'Move the selected choice up; the first is the default choice'),
        ('DOWN', 'Move Down', 'Move the selected choice down'),
        ('GROUP_UP', 'Move Bodygroup Up', "Move the bodygroup up in SFM's bodygroup list"),
        ('GROUP_DOWN', 'Move Bodygroup Down', "Move the bodygroup down in SFM's bodygroup list"),
    ))

    @classmethod
    def description(cls, _context, properties):
        return bpy.types.UILayout.enum_item_description(properties, 'action', properties.action)

    def execute(self, context):
        with quietly():  # Assign and the moves set the indices; the viewport selection stays
            return self._edit(context)

    def _edit(self, context):
        settings = context.scene.sio_character
        groups = settings.bodygroups
        selected = _selected_objects(context)
        rows = [row for row in settings.meshes if row.obj in selected and row.role == 'BODYGROUP']
        skipped = len(selected) - len(rows)
        if self.action == 'ADD':
            name = unique_bodygroup_name(settings, 'bodygroup')
            groups.add().name = name
            settings.bodygroup_index = len(groups) - 1
            assign_to_bodygroup(settings, rows, settings.bodygroup_index)
            return {'FINISHED'}
        if not rows and 0 <= settings.mesh_index < len(settings.meshes):
            # Nothing usable selected (hidden meshes can't be): the Models-list row.
            active = settings.meshes[settings.mesh_index]
            rows = [active] if active.obj is not None and active.role == 'BODYGROUP' else []
        if not 0 <= settings.bodygroup_index < len(groups):
            return {'CANCELLED'}
        group = groups[settings.bodygroup_index]
        if self.action == 'ASSIGN':
            moved = assign_to_bodygroup(settings, rows, settings.bodygroup_index)
            self.report({'INFO'}, f'{moved} assigned' + (f', {skipped} skipped (not $bodygroup)'
                                                         if skipped else ''))
        elif self.action == 'REMOVE':
            members = {choice.obj for choice in group.choices}
            for row in [row for row in rows if row.obj in members]:
                split_into_own_bodygroup(settings, row)
        elif self.action == 'DELETE':
            members = {choice.obj for choice in group.choices if choice.obj is not None}
            rows = [row for row in settings.meshes if row.obj is not None and row.obj in members]
            remove_bodygroup(settings, settings.bodygroup_index)
            for row in rows:
                split_into_own_bodygroup(settings, row)
        elif self.action in {'GROUP_UP', 'GROUP_DOWN'}:
            current = settings.bodygroup_index
            target = current - 1 if self.action == 'GROUP_UP' else current + 1
            if 0 <= target < len(groups):
                groups.move(current, target)
                settings.bodygroup_index = target
        elif self.action in {'SELECT', 'DESELECT'}:
            for choice in group.choices:
                if choice.obj is not None and choice.obj.name in context.view_layer.objects:
                    choice.obj.select_set(self.action == 'SELECT')
        else:
            current = group.choice_index
            target = current - 1 if self.action == 'UP' else current + 1
            if 0 <= current < len(group.choices) and 0 <= target < len(group.choices):
                group.choices.move(current, target)
                group.choice_index = target
        return {'FINISHED'}


class _Panel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'SFM Export'


class _RigPanel(_Panel):
    """A panel only shown once Model Setup has a Rig (a static prop has no bones to set up)."""

    @classmethod
    def poll(cls, context):
        return context.scene.sio_character.rig is not None


class SCB_PT_setup(_Panel, bpy.types.Panel):
    """Rig, bone names, where the model goes, how it compiles; and the Scan button."""
    bl_label = 'Model Setup'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(settings, 'rig')
        row = layout.row(align=True)
        row.prop(settings, 'bone_table')
        row.operator('sio_character.auto_bone_table', text='', icon='AUTO')
        row.operator('sio_character.import_qci', text='', icon='FILEBROWSER')
        layout.prop(settings, 'game_root')
        layout.prop(settings, 'content_root')
        for name, browse in (('model_path', 'pick_model_path'), ('material_dir', 'pick_material_dir')):
            row = layout.row(align=True)
            row.prop(settings, name)
            row.operator(f'sio_character.{browse}', text='', icon='FILEBROWSER')
        layout.prop(settings, 'model_scale')
        layout.prop(settings, 'compiler')
        if settings.compiler == 'COMMAND':
            layout.prop(settings, 'compiler_command')
        elif settings.compiler == 'STUDIOMDL':
            layout.prop(settings, 'bst_engine_root')
        for name in ('keep_vmts', 'package_to_content'):
            layout.prop(settings, name)
        row = layout.row()
        row.enabled = settings.rig is not None  # Build ignores it without a rig
        row.prop(settings, 'sfm_rig')
        layout.operator('sio_character.scan', icon='VIEWZOOM')


def _read_table(table):
    """``{Blender name: exported name}`` from a rename Text (``None``: empty)."""
    renames = {}
    for line in table.as_string().splitlines() if table is not None else ():
        if line.count('=') == 1 and not line.strip().startswith(('#', '//')):
            source, target = (part.strip() for part in line.split('='))
            renames[source] = target
    return renames


def _write_table(settings, pairs):
    """Replace the rename Text's lines with ``pairs``, creating the Text if needed."""
    table = settings.bone_table
    if table is None:
        table = settings.bone_table = bpy.data.texts.new(f'{settings.rig.name} bone names')
    lines = ['# Blender bone name = exported bone name',
             '# Edit the right side; lines may be removed.']
    lines += [f'{source} = {target}' for source, target in pairs]
    table.from_string('\n'.join(lines) + '\n')
    return table


_QCI_RENAME = re.compile(r'\s*\$renamebone\s+("[^"]*"|\S+)\s+("[^"]*"|\S+)', re.IGNORECASE)


def parse_qci_renames(text):
    """``$RenameBone old new`` lines of a QC/QCI → ``{old: new}``; a later line wins."""
    renames = {}
    for line in text.splitlines():
        match = _QCI_RENAME.match(line.split('//', 1)[0])
        if match:
            source, target = (name.strip('"') for name in match.groups())
            renames[source] = target
    return renames


class SCB_OT_AutoBoneTable(bpy.types.Operator):
    """Fill the bone rename table with SFM's bip_ names for the bones it recognizes
    (on a Rigify rig only the DEF- bones); renames already in the table are kept"""
    bl_idname = 'sio_character.auto_bone_table'
    bl_label = 'Auto bip_ Names'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        settings = context.scene.sio_character
        if settings.rig is None:
            self.report({'ERROR'}, 'Pick the rig first')
            return {'CANCELLED'}
        bones = [bone.name for bone in settings.rig.data.bones]
        existing, auto = _read_table(settings.bone_table), bip_names(bones)
        # A line mapping a bone to itself is not a rename: auto-name it
        names = {bone: existing.get(bone, bone) for bone in bones}
        names = {bone: auto[bone] if name == bone else name for bone, name in names.items()}
        table = _write_table(settings, names.items())
        clashes = sorted(name for name, count in Counter(names.values()).items() if count > 1)
        if clashes:
            self.report({'WARNING'}, f'{table.name}: several bones export as {", ".join(clashes)}')
        else:
            self.report({'INFO'}, f'{table.name}: {len(bones)} bones')
        return {'FINISHED'}


def _below(path, folder):
    """``path`` below its last folder named ``folder``, with ``/`` separators; ``None`` when it is
    not inside one or is that folder."""
    parts = Path(path).parts
    index = next((i for i in reversed(range(len(parts))) if parts[i].casefold() == folder), None)
    if index is None:
        return None
    return '/'.join(parts[index + 1:]) or None


def _existing(path):
    """``path``, or its nearest folder that exists (the browser can't open a missing one)."""
    return next((folder for folder in (path, *path.parents) if folder.is_dir()), path)


class SCB_OT_PickModelPath(bpy.types.Operator):
    """Pick the .mdl in a models folder (a new name is fine); the path from models/ on is kept"""
    bl_idname = 'sio_character.pick_model_path'
    bl_label = 'Use as Model Path'
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    filter_glob: bpy.props.StringProperty(default='*.mdl', options={'HIDDEN'})

    def invoke(self, context, _event):
        settings = context.scene.sio_character
        if settings.game_root:
            target = Path(bpy.path.abspath(settings.game_root), settings.model_path)
            self.filepath = str(_existing(target.parent) / target.name)
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        below = None if self.filepath.endswith(('/', '\\')) else _below(self.filepath, 'models')
        if below is None:
            self.report({'ERROR'}, 'Pick or name a .mdl inside a models folder')
            return {'CANCELLED'}
        context.scene.sio_character.model_path = f'models/{below}'
        return {'FINISHED'}


class SCB_OT_PickMaterialDir(bpy.types.Operator):
    """Pick a folder inside a materials folder (it may be new); the path below materials/ is kept"""
    bl_idname = 'sio_character.pick_material_dir'
    bl_label = 'Use as Material Folder'
    bl_options = {'REGISTER', 'UNDO'}

    directory: bpy.props.StringProperty(subtype='DIR_PATH', options={'SKIP_SAVE'})
    filter_folder: bpy.props.BoolProperty(default=True, options={'HIDDEN'})

    def invoke(self, context, _event):
        settings = context.scene.sio_character
        if settings.game_root:
            self.directory = str(_existing(Path(bpy.path.abspath(settings.game_root), 'materials',
                                                settings.material_dir)))
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        below = _below(self.directory, 'materials')
        if below is None:
            self.report({'ERROR'}, 'Pick a folder inside a materials folder')
            return {'CANCELLED'}
        context.scene.sio_character.material_dir = below
        return {'FINISHED'}


class SCB_OT_ImportQci(bpy.types.Operator, ImportHelper):
    """Add the $RenameBone lines of a .qci to the bone rename table; bones the
    rig doesn't have are skipped, renames already in the table are kept"""
    bl_idname = 'sio_character.import_qci'
    bl_label = 'Import .qci Renames'
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = '.qci'
    filter_glob: bpy.props.StringProperty(default='*.qci;*.qc', options={'HIDDEN'})

    def execute(self, context):
        settings = context.scene.sio_character
        if settings.rig is None:
            self.report({'ERROR'}, 'Pick the rig first')
            return {'CANCELLED'}
        try:
            text = Path(self.filepath).read_text(encoding='utf-8-sig', errors='replace')
        except OSError as exc:
            self.report({'ERROR'}, f'Cannot read {self.filepath}: {exc}')
            return {'CANCELLED'}
        imported = parse_qci_renames(text)
        bones = [bone.name for bone in settings.rig.data.bones]
        # studiomdl matches $renamebone names in any case (DEF-Head is DEF-head); a line in the
        # rig's own case wins over one that only matches ignoring case.
        names, by_case = set(bones), {name.casefold(): name for name in bones}
        exact, used = set(), 0
        renames = _read_table(settings.bone_table)
        for source, target in imported.items():
            bone = source if source in names else by_case.get(source.casefold())
            if bone is None:
                continue
            used += 1
            if bone == source:
                exact.add(bone)
            elif bone in exact:
                continue
            renames[bone] = target
        table = _write_table(settings, [(name, renames[name]) for name in bones
                                        if name in renames])
        self.report({'INFO'}, f'{table.name}: {used} renames imported, '
                              f'{len(imported) - used} skipped (not in {settings.rig.name})')
        return {'FINISHED'}


class SCB_PT_meshes(_Panel, bpy.types.Panel):
    """Which meshes become $model entries, bodygroup choices or eyes."""
    bl_label = 'Models'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        if not settings.meshes:
            layout.label(text='Press Scan Scene first')
            return
        layout.template_list('SCB_UL_meshes', '', settings, 'meshes',
                             settings, 'mesh_index', rows=6)
        if not 0 <= settings.mesh_index < len(settings.meshes):
            return
        row = settings.meshes[settings.mesh_index]
        if row.obj is None:
            return
        if row.missing_weights:
            box = layout.box()
            box.label(text=f'{row.missing_weights} vertices have no bone weights', icon='ERROR')
            box.operator('sio_character.fix_missing_weights', icon='MOD_VERTEX_WEIGHT')
        if row.both_eyes and row.role == 'EYE':
            box = layout.box()
            box.label(text='This mesh holds both eyes: SourceIO needs one mesh per eye', icon='ERROR')
            box.operator('sio_character.split_eye_mesh', icon='MOD_MIRROR')
        if row.role == 'SKIP':
            return
        col = layout.column()
        col.use_property_split = True
        col.label(text=row.obj.name, icon='MESH_DATA')
        if row.role == 'BODYGROUP':
            group = _bodygroup_of(settings, row.obj)
            col.label(text=f'Bodygroup: {group.name if group else "(none, scan again)"}',
                      icon='GROUP')
        else:
            col.prop(row, 'entry_name', text='QC Name')


class SCB_PT_bodygroups(_Panel, bpy.types.Panel):
    """Bodygroups: names, which meshes (by viewport selection), order, Blank."""
    bl_label = 'Bodygroups'
    bl_parent_id = 'SCB_PT_meshes'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        edit = 'sio_character.bodygroup_edit'
        line = layout.row()
        line.template_list('SCB_UL_bodygroups', '', settings, 'bodygroups',
                           settings, 'bodygroup_index', rows=4)
        col = line.column(align=True)
        col.operator(edit, text='', icon='ADD').action = 'ADD'
        col.operator(edit, text='', icon='REMOVE').action = 'DELETE'
        if len(settings.bodygroups) > 1:
            col.separator()
            col.operator(edit, text='', icon='TRIA_UP').action = 'GROUP_UP'
            col.operator(edit, text='', icon='TRIA_DOWN').action = 'GROUP_DOWN'
        if not 0 <= settings.bodygroup_index < len(settings.bodygroups):
            return
        group = settings.bodygroups[settings.bodygroup_index]
        line = layout.row()
        sub = line.row(align=True)
        sub.operator(edit, text='Assign').action = 'ASSIGN'
        sub.operator(edit, text='Remove').action = 'REMOVE'
        sub = line.row(align=True)
        sub.operator(edit, text='Select').action = 'SELECT'
        sub.operator(edit, text='Deselect').action = 'DESELECT'
        layout.label(text=f'Contents of "{group.name}"')
        line = layout.row()
        line.template_list('SCB_UL_choices', '', group, 'choices', group, 'choice_index', rows=2)
        if len(group.choices) > 1:
            col = line.column(align=True)
            col.operator(edit, text='', icon='TRIA_UP').action = 'UP'
            col.operator(edit, text='', icon='TRIA_DOWN').action = 'DOWN'
        line = layout.row()
        line.prop(group, 'blank')
        if group.blank:
            line.prop(group, 'hidden')
        layout.prop(group, 'bonemerge')


class SCB_PT_materials(_Panel, bpy.types.Panel):
    """VMT shader and textures per material."""
    bl_label = 'Materials'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        if not settings.materials:
            layout.label(text='Press Scan Scene first')
            return
        exported = _exported_materials(settings)
        layered = [row for row in layered_rows(settings) if row.mat in exported]
        if layered:
            layout.operator('sio_character.bake_all_materials', icon='RENDER_STILL',
                            text=f'Bake All Layered ({len(layered)})')
        layout.template_list('SCB_UL_materials', '', settings, 'materials',
                             settings, 'material_index', rows=6)
        _draw_preview_button(layout, settings)
        if not 0 <= settings.material_index < len(settings.materials):
            return
        row = settings.materials[settings.material_index]
        if row.mat not in exported:  # selected, then its mesh was skipped: hidden from the list
            return
        custom, greyed = _node_state(settings, row)
        for text, icon in sync_notes(settings, row):
            layout.label(text=text, icon=icon)
        if row.shader in ('EYES', 'EYEREFRACT'):
            _draw_eye_material(layout, settings, row, custom, greyed)
            return
        col = layout.column()
        col.use_property_split = True
        _field(col, row, 'base_image', greyed)
        if row.base_image is None:
            _field(col, row, 'base_color', greyed, text='Solid Color')
        _field(col, row, 'normal_image', greyed)
        if row.normal_image is not None:
            _field(col, row, 'flip_green', greyed)
        elif row.shader == 'VERTEXLIT' and row.phong:  # only phong writes a normal map
            _field(col, row, 'normal_color', greyed)
        if row.needs_check:
            baked = is_baked(row)
            if baked:
                col.label(text="Baked from the material's layers", icon='CHECKMARK')
            else:
                col.label(text='Several images or color changes: only the '
                               'first image is exported', icon='ERROR')
            col.operator('sio_character.bake_material', text='Bake Again' if baked else 'Bake Textures',
                         icon='RENDER_STILL').material_name = row.mat.name
        _draw_node_state(layout, row, custom)
        if row.shader == 'VERTEXLIT':
            # Roughness sets the phong mask (and the exponent at 0); Metallic the metal base alpha.
            # The sliders show what the export reads (offset included) and move only the export.
            info = layout.column(align=True)
            for name, prop, baked in (('Roughness', 'roughness', row.roughness_image),
                                      ('Metallic', 'metallic', row.metallic_image)):
                _field(info, row, prop, greyed, field=f'{prop}_offset', slider=True)
                text, icon = _phong_source(row, name, baked)
                if text:
                    info.label(text=text, icon=icon)
            _draw_phong(layout, row, greyed)


def sync_notes(settings, row) -> list:
    """``[(text, icon)]`` on how the panel and the generated nodes are linked: not, in a tree
    built before the nodes were tagged; ``row``'s derived values still on the sync worker."""
    if settings.tree is not None and not settings.tree.get(TREE_TAG):
        return [('Build Nodes Again to Link the Panel and the Nodes', 'INFO')]
    if row.mat is not None and derive.pending(row.mat.name):
        return [('Updating Nodes…', 'TIME')]
    return []


def _node_state(settings, row):
    """``(chains, fields)``: the chains of ``row``'s material built from nodes in the generated
    tree (``links.chain_state``) and the fields they hold; empty without a linked tree."""
    tree = settings.tree
    if tree is None or not tree.get(TREE_TAG) or row.mat is None:
        return set(), set()
    custom = links.custom_chains(row, material_nodes(tree, row.mat))
    return custom, links.chain_fields(custom)


def _field(layout, row, name, greyed, field=None, **kwargs):
    """``layout.prop`` of ``row``'s ``name``, greyed while a chain built from nodes holds it
    (its ``field``, when that's another property)."""
    if (field or name) in greyed:
        layout = layout.column()
        layout.active = False
    layout.prop(row, name, **kwargs)


def _draw_node_state(layout, row, custom):
    """A line per part of ``row``'s nodes set in the graph, with Reset to Panel, and per chain
    in ``custom`` (built from nodes)."""
    for role in dict.fromkeys(override.role for override in row.node_overrides):
        line = layout.row()
        line.label(text=f'{links.part_label(role)}: Set in Nodes', icon='NODETREE')
        reset = line.operator('sio_character.reset_node_override')
        reset.material_name, reset.role = row.mat.name, role
    for chain in CHAINS:
        if chain in custom:
            layout.label(text=f'{links.CHAIN_LABELS[chain]}: Built from Nodes, Edit It in the Graph',
                         icon='NODETREE')


def _draw_preview_button(layout, settings):
    """Preview Source Materials, greyed with the reason when there's no compiled model to show."""
    output = settings.tree.nodes.get(OUTPUT_NODE_NAME) if settings.tree is not None else None
    on = output is not None and output.show_compiled_preview
    reason = '' if on else live_preview.unavailable(settings)
    row = layout.row()
    row.enabled = not reason
    row.operator('sio_character.preview_materials', icon='HIDE_OFF', depress=on)
    if reason:
        layout.label(text=reason, icon='ERROR')
    elif output is not None and output.compiled_preview_error:
        layout.label(text=output.compiled_preview_error, icon='ERROR')

def _phong_source(row, name, baked):
    """``(text, icon)`` saying where PBR to Phong reads ``name`` (Roughness, Metallic) from when
    it isn't a plain value (the slider shows that), else ``(None, None)``."""
    image, channel, value, layered = trace_scalar(row.mat, name)
    if baked is not None and layered:  # as build.phong_sources: a stale bake is ignored
        return f'From {baked.name} (baked), average', 'CHECKMARK'
    if image is not None:
        return f'From {image.name} ({channel}), average', 'IMAGE_DATA'
    if layered:
        return f'Layered: press Bake Textures ({value:.2f} until then)', 'ERROR'
    return None, None


def _split(panel):
    col = panel.column()
    col.use_property_split = True
    col.use_property_decorate = False
    return col


def _draw_phong(layout, row, greyed):
    """Source Material Settings: the VMT values written, by the part of the look they set:
    Phong (with a sphere showing them), rim light, ambient occlusion, light warp, phong warp.
    Rim light and the warps need Phong, so they grey out without it; the warps also while their
    chain is built from nodes (their fields in ``greyed``)."""
    header, body = layout.panel(f'sio_source_material_{row.mat.name}', default_closed=False)
    header.label(text='Source Material Settings')
    header.operator('sio_character.copy_material_settings', text='', icon='COPYDOWN',
                    emboss=False).material_name = row.mat.name
    header.operator('sio_character.paste_material_settings', text='', icon='PASTEDOWN',
                    emboss=False).material_name = row.mat.name
    if body is None:
        return
    header, panel = body.panel(f'sio_highlight_{row.mat.name}', default_closed=False)
    header.prop(row, 'phong')
    header.operator('sio_character.phong_from_material', text='', icon='FILE_REFRESH',
                    emboss=False).material_name = row.mat.name
    if panel is not None:
        panel.active = row.phong
        col = _split(panel)
        for name in ('phong_exponent', 'phong_boost', 'phong_tint', 'phong_fresnel_ranges'):
            col.prop(row, name)
        preview = panel.box().row()
        preview.alignment = 'CENTER'
        # Left the numpy sphere (the reference), right SFM's own shader through HLMV when it can run.
        # Both render in the background: the last ones stay until the new ones are done.
        hlmv = (row.shader == 'VERTEXLIT' and row.phong
                and hlmv_preview.available(bpy.context.scene.sio_character))
        for icon in (phong_preview.icon(row), hlmv_preview.icon(row) if hlmv else ...):
            if icon is ...:
                continue
            if icon is None:
                preview.label(text='Rendering…', icon='TIME')
            else:
                preview.template_icon(icon_value=icon, scale=6.0 if hlmv else 8.0)
    header, panel = body.panel(f'sio_rim_{row.mat.name}', default_closed=False)
    header.active = row.phong
    header.prop(row, 'rimlight', text='Rim Light')
    if panel is not None:
        panel.active = row.phong and row.rimlight
        col = _split(panel)
        for name in ('rimlight_boost', 'rimlight_exponent'):
            col.prop(row, name)
    header, panel = body.panel(f'sio_ao_{row.mat.name}', default_closed=False)
    header.prop(row, 'use_ambient_occlusion')
    if panel is not None:
        panel.active = row.use_ambient_occlusion
        col = _split(panel)
        col.prop(row, 'ambient_occlusion', slider=True)
        col.prop(row, 'ambient_occlusion_tint')
    lightwarp = row.phong and 'use_lightwarp' not in greyed
    header, panel = body.panel(f'sio_lightwarp_{row.mat.name}', default_closed=row.lightwarp is None)
    header.active = lightwarp
    header.prop(row, 'use_lightwarp')
    if panel is not None and row.lightwarp is not None:
        panel.active = lightwarp
        panel.template_color_ramp(row.lightwarp, 'color_ramp', expand=True)
    phongwarp = row.phong and 'use_phong_warp' not in greyed
    header, panel = body.panel(f'sio_phongwarp_{row.mat.name}', default_closed=not row.use_phong_warp)
    toggle = header.row()
    toggle.active = phongwarp
    toggle.prop(row, 'use_phong_warp')
    header.operator_menu_enum('sio_character.phong_warp_preset', 'preset',
                              text='Presets').material_name = row.mat.name
    if panel is not None and row.use_phong_warp:
        panel.active = phongwarp
        strip = panel.box().row()
        strip.alignment = 'CENTER'
        strip.template_icon(icon_value=phong_preview.warp_icon(row), scale=6.0)
        # Shown by view angle, top to bottom like the texture; remove takes the stored index.
        for index, warp_row in sorted(enumerate(row.phong_warp_rows), key=lambda item: item[1].fresnel):
            box = panel.box()
            line = box.row(align=True)
            line.prop(warp_row, 'fresnel')
            remove = line.operator('sio_character.phong_warp_remove', text='', icon='X')
            remove.material_name, remove.index = row.mat.name, index
            if warp_row.ramp is not None:
                box.template_color_ramp(warp_row.ramp, 'color_ramp', expand=True)
        panel.operator('sio_character.phong_warp_add', text='Add Ramp',
                       icon='ADD').material_name = row.mat.name


def _material_row(context, name):
    return next((r for r in context.scene.sio_character.materials
                 if r.mat is not None and r.mat.name == name), None)


class SCB_OT_PhongFromMaterial(bpy.types.Operator):
    """Set $phongexponent, $phongboost, $phongtint and $rimlightboost from the material again
    (its Metallic, base color and Specular Tint), as when it was first scanned, and the phong
    warp: ticked with the warp for its Metallic value on metal, unticked on non-metal"""
    bl_idname = 'sio_character.phong_from_material'
    bl_label = 'Phong from Material'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        init_phong(row)
        sync.mark(context.scene)  # writes from Python tag nothing the depsgraph handler sees
        return {'FINISHED'}


class SCB_OT_ResetNodeOverride(bpy.types.Operator):
    """Drop the edit made in the nodes and set this part from the panel again"""
    bl_idname = 'sio_character.reset_node_override'
    bl_label = 'Reset to Panel'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()
    role: bpy.props.StringProperty()

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        links.reset_to_panel(row, self.role)
        sync.mark(context.scene)
        return {'FINISHED'}


#: Source Material Settings copied with the copy button: the row's values, the light warp ramp
#: and the phong warp rows as data (``None`` when off), so the source can change or go afterwards.
_copied_settings = None
#: The row values copy and paste carry.
MATERIAL_SETTINGS = ('phong', 'phong_exponent', 'phong_boost', 'phong_tint',
                     'phong_fresnel_ranges', 'rimlight', 'rimlight_boost', 'rimlight_exponent',
                     'use_ambient_occlusion', 'ambient_occlusion', 'ambient_occlusion_tint')


def _ramp_data(ramp):
    """A color ramp as plain data, for :func:`_set_ramp`."""
    return {'color_mode': ramp.color_mode, 'interpolation': ramp.interpolation,
            'hue_interpolation': ramp.hue_interpolation,
            'elements': [(e.position, tuple(e.color)) for e in ramp.elements]}


def _set_ramp(ramp, data):
    """Make ``ramp`` the one :func:`_ramp_data` gave ``data`` for."""
    ramp.color_mode, ramp.interpolation = data['color_mode'], data['interpolation']
    ramp.hue_interpolation = data['hue_interpolation']
    elements = ramp.elements
    while len(elements) > 1:
        elements.remove(elements[-1])
    (position, color), *rest = data['elements']
    elements[0].position, elements[0].color = position, color
    for position, color in rest:
        elements.new(position).color = color


def _add_warp_row(row, fresnel, data):
    """A phong warp row at ``fresnel`` with a ramp of its own, made from ``data`` (white: ``None``)."""
    warp_row = row.phong_warp_rows.add()
    warp_row.fresnel, warp_row.ramp = fresnel, new_warp_ramp(f'{row.mat.name}_phongwarp')
    if data is not None:
        _set_ramp(warp_row.ramp.color_ramp, data)
    return warp_row


class SCB_OT_CopyMaterialSettings(bpy.types.Operator):
    """Copy this material's Source Material Settings, light and phong warp ramps included"""
    bl_idname = 'sio_character.copy_material_settings'
    bl_label = 'Copy Source Material Settings'

    material_name: bpy.props.StringProperty()

    def execute(self, context):
        global _copied_settings
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        values = {name: getattr(row, name) for name in MATERIAL_SETTINGS}
        values = {name: tuple(v) if hasattr(v, '__len__') else v for name, v in values.items()}
        ramp = _ramp_data(row.lightwarp.color_ramp) if row.lightwarp is not None else None
        warp = ([(r.fresnel, _ramp_data(r.ramp.color_ramp)) for r in row.phong_warp_rows if r.ramp]
                if row.use_phong_warp else None)
        _copied_settings = {'values': values, 'ramp': ramp, 'warp': warp, 'source': row.mat.name}
        self.report({'INFO'}, f'Copied the Source Material Settings of {row.mat.name}')
        return {'FINISHED'}


class SCB_OT_PasteMaterialSettings(bpy.types.Operator):
    """Paste the copied Source Material Settings onto this material, light and phong warp ramps
    included"""
    bl_idname = 'sio_character.paste_material_settings'
    bl_label = 'Paste Source Material Settings'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return _copied_settings is not None

    @classmethod
    def description(cls, context, properties):
        if _copied_settings is None:
            return 'Copy a material\'s Source Material Settings first'
        return f'Paste the Source Material Settings copied from {_copied_settings["source"]}'

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        for name, value in _copied_settings['values'].items():
            setattr(row, name, value)
        row.phong_initialized = True  # a rescan must not set them from the material again
        ramp = _copied_settings['ramp']
        row.use_lightwarp = ramp is not None  # unticking keeps this row's own ramp aside
        if ramp is not None:
            _set_ramp(row.lightwarp.color_ramp, ramp)  # this row's own texture, never the source's
        warp = _copied_settings['warp']
        if warp is None:
            row.use_phong_warp = False  # this row's own rows are kept for ticking again
        else:
            clear_phong_warp(row)
            for fresnel, data in warp:
                _add_warp_row(row, fresnel, data)
            row.use_phong_warp = True
        sync.mark(context.scene)
        return {'FINISHED'}


class SCB_OT_PhongWarpPreset(bpy.types.Operator):
    """Replace this material's Phong Warp ramps and Fresnel ranges"""
    bl_idname = 'sio_character.phong_warp_preset'
    bl_label = 'Phong Warp Preset'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()
    preset: bpy.props.EnumProperty(items=PHONG_WARP_PRESETS)

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        ranges, rows = preset_data(self.preset)
        clear_phong_warp(row)
        for fresnel, data in rows:
            _add_warp_row(row, fresnel, data)
        row.phong = row.use_phong_warp = row.phong_initialized = True
        row.phong_fresnel_ranges = ranges
        sync.mark(context.scene)
        return {'FINISHED'}


class SCB_OT_PhongWarpAdd(bpy.types.Operator):
    """Add a phong warp ramp in the middle of the widest view angle gap, a copy of the nearest one"""
    bl_idname = 'sio_character.phong_warp_add'
    bl_label = 'Add Phong Warp Ramp'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None:
            self.report({'ERROR'}, f'{self.material_name}: no such material row')
            return {'CANCELLED'}
        rows = [r for r in row.phong_warp_rows if r.ramp is not None]
        stops = [0.0] + sorted(r.fresnel for r in rows) + [1.0]
        low, high = max(zip(stops, stops[1:]), key=lambda gap: gap[1] - gap[0])
        fresnel = (low + high) / 2.0
        nearest = min(rows, key=lambda r: abs(r.fresnel - fresnel), default=None)
        _add_warp_row(row, fresnel, _ramp_data(nearest.ramp.color_ramp) if nearest else None)
        sync.mark(context.scene)
        return {'FINISHED'}


class SCB_OT_PhongWarpRemove(bpy.types.Operator):
    """Remove this phong warp ramp"""
    bl_idname = 'sio_character.phong_warp_remove'
    bl_label = 'Remove Phong Warp Ramp'
    bl_options = {'REGISTER', 'UNDO'}

    material_name: bpy.props.StringProperty()
    index: bpy.props.IntProperty()

    def execute(self, context):
        row = _material_row(context, self.material_name)
        if row is None or not 0 <= self.index < len(row.phong_warp_rows):
            self.report({'ERROR'}, f'{self.material_name}: no such phong warp ramp')
            return {'CANCELLED'}
        texture = row.phong_warp_rows[self.index].ramp
        row.phong_warp_rows.remove(self.index)
        drop_textures([texture])
        sync.mark(context.scene)
        return {'FINISHED'}


def unregister():
    """Free the sphere previews and the HLMV viewer."""
    hlmv_preview.unregister()
    phong_preview.unregister()


def _eye_rows(settings):
    """``(side, row, material row)`` of the Eye rows, left eye first."""
    materials = {row.mat: row for row in settings.materials if row.mat}
    eyes = [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']
    sided = sorted(((eye_side(row.obj, eye_centre(row.obj)), row) for row in eyes), key=lambda item: item[0])
    return [(side, row, materials.get(next((slot.material for slot in row.obj.material_slots if slot.material),
                                            None)))
            for side, row in sided]


class SCB_PT_eyes(_RigPanel, bpy.types.Panel):
    """Eyes: the viewTarget eye position and the settings shared by both eyes."""
    bl_label = 'Eyes'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        eyes = _eye_rows(settings)
        if not eyes:
            layout.label(text='Set the eye meshes to Eye in Models', icon='INFO')
            return
        rows = [row for _, row, _ in eyes]
        spheres = layout.box()  # first: the spheres set the default eye position
        spheres.label(text='Eyeballs', icon='SPHERE')
        sphere_placing = any(row.eyeball_sphere is not None for row in rows)
        sphere_placed = any(row.eyeball_placed for row in rows)
        line = spheres.row(align=True)
        line.operator('sio_character.place_eyeballs', icon='CHECKMARK' if sphere_placing else 'SPHERE',
                      text='Store Eyeballs' if sphere_placing else 'Move Eyeballs' if sphere_placed
                      else 'Place Eyeballs')
        if sphere_placing:
            line.operator('sio_character.reset_eyeballs', text='', icon='LOOP_BACK')
            spheres.label(text='Move and scale the sphere over the eyeball (the other eye mirrors it), '
                               'then Store', icon='INFO')
        elif sphere_placed:
            line.operator('sio_character.clear_eyeballs', text='', icon='X')
            spheres.label(text='Centre and diameter from the stored spheres', icon='INFO')
        else:
            spheres.label(text='Centre and diameter measured from the eye meshes', icon='INFO')
        box = layout.box()
        box.label(text='Eye Position (viewTarget)', icon='EMPTY_AXIS')
        placing = settings.eye_position_empty is not None
        line = box.row(align=True)
        line.operator('sio_character.place_eye_position', icon='CHECKMARK' if placing else 'EMPTY_AXIS',
                      text='Store Eye Position' if placing
                      else 'Move Eye Position' if settings.use_eye_position else 'Place Eye Position')
        if placing:
            line.operator('sio_character.reset_eye_position', text='', icon='LOOP_BACK')
            box.label(text='Move the empty (e.g. to the bridge of the nose), then Store', icon='INFO')
        elif settings.use_eye_position:
            x, y, z = settings.eye_position
            box.label(text=f'Stored at x {x:.4f}, y {y:.4f}, z {z:.4f}', icon='INFO')
        else:
            box.label(text='Not placed: SourceIO puts the attachment between the eyes', icon='ERROR')
        col = box.column()
        col.use_property_split = True
        col.row().prop(settings, 'eyes_shader', expand=True)
        col.prop(settings, 'eye_range')
        col.prop(settings, 'pupil_angle')
        col.label(text=f'Optimal convergence angle: {eyes_centred_pupil_angle(settings):.1f}°', icon='INFO')
        col.prop(settings, 'eyes_iris_angle')
        col.prop(settings, 'eyes_diameter')
        col.prop(settings, 'iris_scale')
        for line in eyeball_qc_lines(settings):  # as the QC's eyeball lines will read
            col.label(text=line, icon='INFO')
        no_iris = [row.obj.name for _, row, material_row in eyes
                   if material_row is not None and material_row.iris_image is None]
        if any(material_row is None for _, _, material_row in eyes):
            layout.label(text='Press Scan Scene', icon='ERROR')
        elif no_iris:
            layout.label(text=f'{", ".join(no_iris)}: no iris texture, pick or bake one in Materials',
                         icon='ERROR')


def _draw_eye_material(layout, settings, row, custom, greyed):
    """An eye material: the bone of the eye mesh using it, the iris (picked, baked from that
    mesh, or split from a picture with the eyeball in it) and, for Eyes, the eyeball; chains
    built from nodes (``custom``, the fields they hold ``greyed``) and parts set in the nodes."""
    eye = next((r for r in settings.meshes if r.obj is not None and r.role == 'EYE'
                and any(slot.material == row.mat for slot in r.obj.material_slots)), None)
    col = layout.column()
    col.use_property_split = True
    if eye is not None:
        if settings.rig is not None:
            col.prop_search(eye, 'eye_bone', settings.rig.data, 'bones', text='Eye Bone')
        else:
            col.prop(eye, 'eye_bone', text='Eye Bone')
    _field(col, row, 'iris_image', greyed)
    if eye is not None:
        col.operator('sio_character.bake_iris', icon='RENDER_STILL').object_name = eye.obj.name
    if row.iris_image is not None:
        col.operator('sio_character.separate_eyeball', icon='IMAGE_RGB_ALPHA').material_name = row.mat.name
    else:
        col.label(text='No iris texture: pick one' + (', or bake it' if eye is not None else
                                                       ', or choose another shader'), icon='ERROR')
    if row.shader == 'EYES':  # EyeRefract has no base texture
        _field(col, row, 'base_image', greyed, text='Eyeball Texture')
        if row.base_image is None:
            _field(col, row, 'base_color', greyed, text='Eyeball Color')
    _draw_node_state(layout, row, custom)


class SCB_UL_flexes(bpy.types.UIList):
    """SFM sliders: name, the slider (a stereo one split in Left and Right), export checkbox."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property, index=0, flt_flag=0):
        line = layout.row(align=True)
        split = line.split(factor=0.45, align=True)
        split.label(text=item.name, icon='SHAPEKEY_DATA')
        sliders = split.row(align=True)
        sliders.active = not item.mute
        if item.stereo:
            sliders.prop(item, 'left', text='L', slider=True)
            sliders.prop(item, 'right', text='R', slider=True)
        else:
            sliders.prop(item, 'value', text='', slider=True)
        line.separator(factor=0.5)
        # As Blender's shape key list: an icon toggle sits flush with the row's right edge.
        line.prop(item, 'mute', text='', emboss=False, icon='CHECKBOX_DEHLT' if item.mute else 'CHECKBOX_HLT')


class SCB_PT_flexes(_Panel, bpy.types.Panel):
    """Flex counts, the SFM sliders (try them, leave them out), and what Build will mute or rename."""
    bl_label = 'Flexes'

    def draw(self, context):
        layout = self.layout
        settings = context.scene.sio_character
        try:
            unmuted = plan_flex(mesh_shapes(settings.meshes))
            plan = scene_flex_plan(settings)
        except PlanError as exc:
            layout.label(text=str(exc), icon='ERROR')
            return
        layout.template_list('SCB_UL_flexes', '', settings, 'flexes', settings, 'flex_index', rows=5)
        if 0 <= settings.flex_index < len(settings.flexes):
            row = settings.flexes[settings.flex_index]
            meshes, correctives = row_info(settings, row, unmuted)
            layout.label(text='On: ' + (', '.join(meshes) or 'no exported mesh'), icon='INFO')
            self._list(layout, 'Correctives it drives' + (' (left out with it):' if row.mute else ':'),
                       correctives)
        total = flex_controller_count(settings, plan)
        eyes = total - plan.mdl_count
        layout.label(text=f'{plan.slider_count} sliders, {total} flex controllers (stereo counts '
                          f'twice{f", eyes add {eyes}" if eyes else ""})')
        if total > HLMV_FLEX_CONTROLLER_LIMIT:
            box = layout.box()
            box.alert = True
            box.label(text=f'Over {HLMV_FLEX_CONTROLLER_LIMIT}: SFM\'s studiomdl '
                           'fails to compile', icon='ERROR')
            box.label(text=f'Untick flexes above to remove {total - HLMV_FLEX_CONTROLLER_LIMIT} '
                           'controllers (stereo counts as 2)')
        mutes = Counter(shape for _, shape in plan.to_mute)
        self._list(layout, 'Will be muted (muted elsewhere or a divider):',
                   [f'{name}: on {count} mesh{"es" if count > 1 else ""}'
                    for name, count in mutes.items()])
        self._list(layout, 'Renamed controllers:',
                   [f'{source} → {target}' for source, target in plan.renamed])

    @staticmethod
    def _list(layout, title, lines):
        if not lines:
            return
        box = layout.box()
        box.label(text=title)
        for line in lines[:_LIST_PREVIEW]:
            box.label(text=line)
        if len(lines) > _LIST_PREVIEW:
            box.label(text=f'and {len(lines) - _LIST_PREVIEW} more')


class SCB_PT_procedural(_RigPanel, bpy.types.Panel):
    """$proceduralbones helpers: import a .vrd, or record triggers from poses; Build writes them."""
    bl_label = 'Procedural Bones'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        edit = 'sio_character.helper_edit'
        rig = settings.rig
        line = layout.row(align=True)
        line.prop(settings, 'helper_preview', toggle=True,
                  icon='HIDE_OFF' if settings.helper_preview else 'HIDE_ON')
        sub = line.row(align=True)
        sub.enabled = settings.helper_preview or any(row.muted for row in settings.helpers)
        sub.operator(edit, text='Restore', icon='CONSTRAINT_BONE').action = 'RESTORE'
        line = layout.row()
        line.template_list('SCB_UL_helpers', '', settings, 'helpers', settings, 'helper_index', rows=3)
        col = line.column(align=True)
        col.operator(edit, text='', icon='ADD').action = 'ADD'
        col.operator(edit, text='', icon='REMOVE').action = 'REMOVE'
        col.separator()
        col.operator('sio_character.helper_trigger', text='', icon='REC').action = 'RECORD'
        col.operator('sio_character.import_vrd', text='', icon='FILEBROWSER')
        col.operator('sio_character.auto_helpers', text='', icon='AUTO')
        row = active_helper(settings)
        if row is None:
            return
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        for name in ('bone', 'control_bone'):
            col.prop_search(row, name, rig.data, 'bones')
        _, error = preview_shares(row)
        shares = trigger_shares(row, rig)
        if settings.helper_preview and error:
            layout.label(text=error, icon='ERROR')
        elif settings.helper_preview and posed_by_hand(row, rig):
            layout.label(text='Posed by hand: Record stores it', icon='HAND')
        elif shares and not any(shares):
            layout.label(text='No trigger in range: the game uses trigger 1', icon='INFO')
        trigger_op = 'sio_character.helper_trigger'
        line = layout.row()
        line.template_list('SCB_UL_triggers', '', row, 'triggers', row, 'trigger_index', rows=3)
        col = line.column(align=True)
        col.operator(trigger_op, text='', icon='ADD').action = 'ADD'
        col.operator(trigger_op, text='', icon='REMOVE').action = 'REMOVE'
        if not 0 <= row.trigger_index < len(row.triggers):
            return
        trigger = row.triggers[row.trigger_index]
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        for name in ('control_rotation', 'helper_rotation', 'helper_location', 'tolerance'):
            col.prop(trigger, name)
        layout.label(text=vrd_line(trigger), icon='INFO')


def _pair(layout, row, label, names):
    """``label`` and two values side by side: about the bone's Z (sideways), about its X (up/down)."""
    split = layout.split(factor=0.35)
    split.label(text=label)
    pair = split.row(align=True)
    for name, text in zip(names, ('Around Z', 'Around X')):
        pair.prop(row, name, text=text)


def _limit(layout, row, name, text):
    """A limit's checkbox with its value beside it, greyed while off."""
    line = layout.row()
    line.prop(row, f'use_{name}', text='')
    sub = line.row()
    sub.active = getattr(row, f'use_{name}')
    sub.prop(row, name, text=text)


class SCB_PT_jiggle(_RigPanel, bpy.types.Panel):
    """$jigglebone chains: a start bone, a preset and a few plain controls; Build makes the nodes,
    the sync keeps them as the panel has them."""
    bl_label = 'Jiggle Bones'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        rig = settings.rig
        line = layout.row(align=True)
        line.prop(settings, 'jiggle_simulate', toggle=True, icon='FORCE_HARMONIC')
        skipped = jiggle_sim.skipped(context.scene) if settings.jiggle_simulate else 0
        if skipped:
            layout.label(text=f'{skipped} bones not simulated: constraints drive them', icon='INFO')
        line = layout.row()
        line.template_list('SCB_UL_jiggle_chains', '', settings, 'jiggle_chains', settings, 'jiggle_index', rows=3)
        col = line.column(align=True)
        col.operator('sio_character.jiggle_edit', text='', icon='ADD').action = 'ADD'
        col.operator('sio_character.jiggle_edit', text='', icon='REMOVE').action = 'REMOVE'
        col.separator()
        col.prop(settings, 'jiggle_mirror', text='', toggle=True, icon='MOD_MIRROR')
        col.operator('sio_character.import_jiggle_qc', text='', icon='FILEBROWSER')
        col.operator('sio_character.jiggle_auto', text='', icon='AUTO')
        if not 0 <= settings.jiggle_index < len(settings.jiggle_chains):
            return
        row = settings.jiggle_chains[settings.jiggle_index]
        line = layout.row(align=True)
        line.prop_search(row, 'start_bone', rig.data, 'bones', text='')
        label = JIGGLE_PRESET_DATA[row.preset][0] if row.preset in JIGGLE_PRESET_DATA else 'Preset'
        line.operator_menu_enum('sio_character.jiggle_preset', 'preset', text=label, icon='PRESET')
        line.operator('sio_character.jiggle_copy', text='', icon='COPYDOWN')
        line.operator('sio_character.jiggle_paste', text='', icon='PASTEDOWN')
        line.separator()
        line.operator('sio_character.jiggle_preset_reset', text='', icon='FILE_REFRESH')
        text, icon = jiggle_line(row, rig)
        note = layout.row()
        note.alert = icon == 'ERROR'
        note.label(text=text, icon=icon)
        if row.node_edited:
            box = layout.box()
            box.alert = True
            box.label(text='Edited in nodes: Build Nodes or Reset to Panel overwrites them', icon='NODETREE')
            box.operator('sio_character.jiggle_reset', icon='LOOP_BACK')
        line = layout.row(align=True)
        line.prop(row, 'motion', expand=True)
        line.prop(row, 'bounce', toggle=True)
        # Settings a motion (or Bounce off) doesn't use are hidden, not greyed.
        if row.motion == 'SPRING':
            _pair(layout, row, 'Stiffness', ('side_stiffness', 'updown_stiffness'))
            _pair(layout, row, 'Damping', ('side_damping', 'updown_damping'))
            col = layout.column()
            col.use_property_split = True
            col.use_property_decorate = False
            col.prop(row, 'weight')  # SFM ignores it on Swing
            col.prop(row, 'looser_tip')
        if row.motion != 'OFF':
            header, panel = layout.panel('sio_jiggle_limits', default_closed=True)
            header.label(text='Limits')
            if panel is not None:
                _limit(panel, row, 'bend_limit', 'Bend Limit')
                _limit(panel, row, 'side_limit', 'Around Z')
                _limit(panel, row, 'updown_limit', 'Around X')
                _pair(panel, row, 'Friction', ('side_friction', 'updown_friction'))
                _pair(panel, row, 'Bounciness', ('side_bounciness', 'updown_bounciness'))
        if row.motion == 'SPRING':
            header, panel = layout.panel('sio_jiggle_stretch', default_closed=True)
            header.prop(row, 'allow_stretch')
            if panel is not None:
                panel.active = row.allow_stretch
                panel.prop(row, 'stretch_stiffness', text='Stiffness')
                panel.prop(row, 'stretch_damping', text='Damping')
        if row.bounce:
            header, panel = layout.panel('sio_jiggle_bounce', default_closed=True)
            header.label(text='Bounce')
            if panel is not None:
                for name, text in (('bounce_stiffness', 'Stiffness'), ('bounce_damping', 'Damping'),
                                   ('bounce_mass', 'Mass')):
                    panel.prop(row, name, text=text)
                for side in ('left', 'forward', 'up'):  # the bone's X, Y (along it) and Z
                    line = panel.split(factor=0.65, align=True)
                    line.prop(row, f'bounce_range_{side}')
                    line.prop(row, f'bounce_friction_{side}', text='Friction')


class SCB_OT_JiggleEdit(bpy.types.Operator):
    """Add or remove a jiggle chain"""
    bl_idname = 'sio_character.jiggle_edit'
    bl_label = 'Edit Jiggle Chains'
    bl_options = {'REGISTER', 'UNDO'}

    action: bpy.props.EnumProperty(items=(
        ('ADD', 'Add', 'Add a Hair chain starting at the active bone of the rig (Pose or Edit Mode), and '
                       'its opposite side with Auto-Mirror on'),
        ('REMOVE', 'Remove', 'Remove the selected chain, and its opposite side with Auto-Mirror on'),
    ))

    @classmethod
    def description(cls, context, properties):
        return next(item.description for item in cls.bl_rna.properties['action'].enum_items
                    if item.identifier == properties.action)

    def execute(self, context):
        settings = context.scene.sio_character
        chains = settings.jiggle_chains
        if self.action == 'ADD':
            with no_mirroring():
                row = chains.add()
                index = len(chains) - 1
                row.uid = new_uid()
                obj = context.active_object
                if obj is not None and obj == settings.rig and obj.mode in {'POSE', 'EDIT'} and obj.data.bones.active:
                    row.start_bone = obj.data.bones.active.name
                apply_preset(row, 'hair')
            settings.jiggle_index = index
            if settings.jiggle_mirror:
                mirror_chain(settings, chains[index])
        elif 0 <= settings.jiggle_index < len(chains):
            start = chains[settings.jiggle_index].start_bone
            opposite = bpy.utils.flip_name(start) if settings.jiggle_mirror and start else start
            gone = sorted({settings.jiggle_index} | {index for index, row in enumerate(chains)
                                                     if opposite != start and row.start_bone == opposite})
            for index in reversed(gone):
                chains.remove(index)
            kept = settings.jiggle_index - sum(index < settings.jiggle_index for index in gone)
            settings.jiggle_index = max(0, min(kept, len(chains) - 1))
        else:
            self.report({'ERROR'}, 'Select a jiggle chain')
            return {'CANCELLED'}
        sync.mark(context.scene)
        return {'FINISHED'}


class SCB_OT_ImportJiggleQc(bpy.types.Operator, ImportHelper):
    """Set jiggle chains from the $jigglebone blocks of a .qc or .qci (names through the bone
    rename table): a chain per run of jiggle bones, its values from its first bone; a chain already
    listed with the same start bone is replaced"""
    bl_idname = 'sio_character.import_jiggle_qc'
    bl_label = 'Import Jiggle Bones from .qc'
    bl_options = {'REGISTER', 'UNDO'}

    filter_glob: bpy.props.StringProperty(default='*.qc;*.qci', options={'HIDDEN'})

    def execute(self, context):
        settings = context.scene.sio_character
        try:
            text = Path(self.filepath).read_text(encoding='utf-8-sig', errors='replace')
            imported, skipped = import_qc(settings, text, bone_names(settings))
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        sync.mark(context.scene)
        message = f'{len(imported)} jiggle chains imported'
        if skipped:
            message += f'; skipped (not in {settings.rig.name}): {", ".join(skipped)}'
        self.report({'WARNING'} if skipped else {'INFO'}, message)
        return {'FINISHED'}


class SCB_OT_JiggleAuto(bpy.types.Operator):
    """Add a chain with its preset for every bone named like hair, tail, ears, breasts, butt or
    cloth that starts one; bones already in a chain are left alone"""
    bl_idname = 'sio_character.jiggle_auto'
    bl_label = 'Auto Jiggle Chains'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.scene.sio_character.rig is not None

    def execute(self, context):
        settings = context.scene.sio_character
        rig, chains = settings.rig, settings.jiggle_chains
        taken = set()
        for row in chains:
            if rig.data.bones.get(row.start_bone) is not None:
                taken.update(chain_bones(rig, row.start_bone)[0])
        found = auto_chains(rig, taken)
        if not found:
            self.report({'INFO'}, 'No new chains: every bone named for a preset is in a chain already')
            return {'CANCELLED'}
        with no_mirroring():  # both sides are found by name
            for start, key in found:
                row = chains.add()
                row.uid, row.start_bone = new_uid(), start
                apply_preset(row, key)
        settings.jiggle_index = len(chains) - len(found)
        sync.mark(context.scene)
        counts = Counter(JIGGLE_PRESET_DATA[key][0] for _, key in found)
        self.report({'INFO'}, f'{len(found)} chains added: '
                              + ', '.join(f'{count} {label}' for label, count in counts.items()))
        return {'FINISHED'}


def _active_chain(context):
    settings = context.scene.sio_character
    index = settings.jiggle_index
    return settings.jiggle_chains[index] if 0 <= index < len(settings.jiggle_chains) else None


class SCB_OT_JigglePreset(bpy.types.Operator):
    """Replace the selected chain's values with a preset"""
    bl_idname = 'sio_character.jiggle_preset'
    bl_label = 'Jiggle Preset'
    bl_options = {'REGISTER', 'UNDO'}

    preset: bpy.props.EnumProperty(items=JIGGLE_PRESETS)

    @classmethod
    def poll(cls, context):
        return _active_chain(context) is not None

    def execute(self, context):
        apply_preset(_active_chain(context), self.preset)
        sync.mark(context.scene)
        return {'FINISHED'}


class SCB_OT_JigglePresetReset(bpy.types.Operator):
    """Put every value of the selected chain back to its preset's"""
    bl_idname = 'sio_character.jiggle_preset_reset'
    bl_label = 'Reset to Preset'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        row = _active_chain(context)
        return row is not None and row.preset in JIGGLE_PRESET_DATA

    @classmethod
    def description(cls, context, properties):
        row = _active_chain(context)
        if row is None or row.preset not in JIGGLE_PRESET_DATA:
            return 'Pick a preset first'
        return f"Put every value of the selected chain back to the {JIGGLE_PRESET_DATA[row.preset][0]} preset's"

    def execute(self, context):
        row = _active_chain(context)
        apply_preset(row, row.preset)
        sync.mark(context.scene)
        return {'FINISHED'}


#: Jiggle chain values copied with the copy button: ``{'values': chain_values, 'source': start bone}``.
_copied_chain = None


class SCB_OT_JiggleCopy(bpy.types.Operator):
    """Copy the selected chain's values (everything but its start bone)"""
    bl_idname = 'sio_character.jiggle_copy'
    bl_label = 'Copy Jiggle Values'

    @classmethod
    def poll(cls, context):
        return _active_chain(context) is not None

    def execute(self, context):
        global _copied_chain
        row = _active_chain(context)
        _copied_chain = {'values': chain_values(row), 'source': row.start_bone or 'the chain'}
        self.report({'INFO'}, f'Copied the jiggle values of {_copied_chain["source"]}')
        return {'FINISHED'}


def _paste_targets(context) -> list:
    """The selected chain, and in Pose Mode on the rig every chain with a selected bone."""
    settings, active = context.scene.sio_character, _active_chain(context)
    rows = [active] if active is not None else []
    rig = settings.rig
    if rig is None or rig.mode != 'POSE':
        return rows
    selected = {pose_bone.name for pose_bone in rig.pose.bones if pose_bone.select}
    for row in settings.jiggle_chains:
        if (row != active and rig.data.bones.get(row.start_bone) is not None
                and selected.intersection(chain_bones(rig, row.start_bone)[0])):
            rows.append(row)
    return rows


class SCB_OT_JigglePaste(bpy.types.Operator):
    """Paste the copied jiggle values onto the selected chain, and in Pose Mode onto every chain
    with a selected bone"""
    bl_idname = 'sio_character.jiggle_paste'
    bl_label = 'Paste Jiggle Values'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _copied_chain is not None and _active_chain(context) is not None

    @classmethod
    def description(cls, context, properties):
        if _copied_chain is None:
            return "Copy a chain's jiggle values first"
        return (f'Paste the jiggle values copied from {_copied_chain["source"]} onto the selected chain, and '
                'in Pose Mode onto every chain with a selected bone')

    def execute(self, context):
        rows = _paste_targets(context)
        for row in rows:
            for name, value in _copied_chain['values'].items():
                setattr(row, name, value)
        sync.mark(context.scene)
        self.report({'INFO'}, f'Pasted onto {len(rows)} chain{"s" if len(rows) != 1 else ""}')
        return {'FINISHED'}


class SCB_OT_JiggleReset(bpy.types.Operator):
    """Write the panel's values into this chain's nodes, replacing the edits made there"""
    bl_idname = 'sio_character.jiggle_reset'
    bl_label = 'Reset to Panel'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _active_chain(context) is not None

    def execute(self, context):
        sync.reset_jiggle_chain(context.scene.sio_character, _active_chain(context))
        return {'FINISHED'}


def build_note(settings) -> tuple:
    """``(text, icon)`` of the line under Build Nodes: the panels changed since Build (ERROR),
    else what rebuilding does (INFO)."""
    parts = changed_parts(settings)
    if parts:
        return f'{", ".join(parts)} Changed since Build: Build Nodes Again', 'ERROR'
    return 'Rebuilding replaces the generated node tree', 'INFO'


def armature_notes(settings) -> list:
    """``[(text, icon)]`` under Build Nodes: per armature other than Model Setup's rig that
    exported meshes are on (:func:`build.other_armatures`), how many, and that the rig wins."""
    rig = settings.rig.name if settings.rig is not None else ''
    return [(f"{len(meshes)} {'mesh is' if len(meshes) == 1 else 'meshes are'} on '{name}', not "
             f"'{rig}': they export with '{rig}'", 'ERROR')
            for name, meshes in other_armatures(settings).items()]


class SCB_PT_build(_Panel, bpy.types.Panel):
    """Build the node tree and run SourceIO's export buttons."""
    bl_label = 'Build'

    def draw(self, context):
        settings = context.scene.sio_character
        layout = self.layout
        if not sourceio_available():
            layout.label(text='Enable the SourceIO add-on first', icon='ERROR')
            return
        if not sourceio_current():
            layout.label(text='Update SourceIO (needs the ambient occlusion tint)', icon='ERROR')
            return
        layout.operator('sio_character.build', icon='NODETREE')
        text, icon = build_note(settings)
        line = layout.row()
        line.alert = icon == 'ERROR'
        line.label(text=text, icon=icon)
        for text, icon in armature_notes(settings):
            layout.label(text=text, icon=icon)
        pieces = [default_entry_name(choice.obj.name) for group in settings.bodygroups if group.bonemerge
                  for choice in group.choices if choice.obj is not None]
        if pieces:
            layout.label(text=f'+ {len(pieces)} bonemergeable models: {", ".join(pieces)}', icon='MOD_ARMATURE')
        if settings.tree is None:
            return
        layout.operator('sio_character.open_tree', icon='WINDOW')
        row = layout.row(align=True)
        for action, text, icon in (('PREVIEW', 'Preview', 'HIDE_OFF'),
                                   ('EXPORT', 'Export', 'EXPORT'),
                                   ('COMPILE', 'Compile', 'PLAY')):
            row.operator('sio_character.run', text=text, icon=icon).action = action


def _node_editor(context, tree):
    """``(window, area)`` of a node editor, preferring one showing ``tree``."""
    areas = [(window, area) for window in context.window_manager.windows
             for area in window.screen.areas if area.type == 'NODE_EDITOR']
    for window, area in areas:
        if area.spaces.active.node_tree == tree:
            return window, area
    return areas[0] if areas else (None, None)


def _show_tree(context, tree):
    window, area = _node_editor(context, tree)
    if area is None:
        bpy.ops.wm.window_new()
        window = context.window_manager.windows[-1]
        area = window.screen.areas[0]
        area.type = 'NODE_EDITOR'
    space = area.spaces.active
    space.tree_type = TREE_TYPE
    space.node_tree = tree
    return window, area


class SCB_OT_OpenTree(bpy.types.Operator):
    """Show the generated SourceIO node tree in a node editor"""
    bl_idname = 'sio_character.open_tree'
    bl_label = 'Open Node Tree'

    @classmethod
    def poll(cls, context):
        return context.scene.sio_character.tree is not None

    def execute(self, context):
        _show_tree(context, context.scene.sio_character.tree)
        return {'FINISHED'}


_SOURCEIO_ACTIONS = {
    'PREVIEW': 'preview_export_graph',
    'EXPORT': 'export_model_graph',
    'COMPILE': 'compile_model_graph',
}


class SCB_OT_RunSourceIO(bpy.types.Operator):
    """Run SourceIO's preview, export or compile on the generated tree"""
    bl_idname = 'sio_character.run'
    bl_label = 'Run SourceIO'

    action: bpy.props.EnumProperty(items=(
        ('PREVIEW', 'Preview', 'Write the QC and manifest to a Text, nothing to disk'),
        ('EXPORT', 'Export', 'Write meshes, materials and the QC'),
        ('COMPILE', 'Compile', 'Export, then compile the .mdl'),
    ))

    @classmethod
    def poll(cls, context):
        tree = context.scene.sio_character.tree
        return tree is not None and OUTPUT_NODE_NAME in tree.nodes

    def execute(self, context):
        settings = context.scene.sio_character
        if self.action == 'COMPILE' and (problem := flex_key_problem(settings)):
            self.report({'ERROR'}, problem)
            return {'CANCELLED'}
        output = settings.tree.nodes[OUTPUT_NODE_NAME]
        apply_output_settings(output, settings)  # edits made after Build apply
        pieces = piece_outputs(settings.tree)
        for piece in pieces:
            apply_piece_settings(piece, output)
        window, area = _show_tree(context, settings.tree)
        region = next(r for r in area.regions if r.type == 'WINDOW')
        operator = getattr(bpy.ops.sourceio, _SOURCEIO_ACTIONS[self.action])
        # Panel-muted flexes: muted on the meshes for the run, or SourceIO gives them automatic controllers.
        with muted_for_run(settings), context.temp_override(window=window, area=area, region=region):
            for node in (output, *pieces):  # the main model, then each bonemergeable piece
                result = operator(output_node=node.name)
                if result == {'FINISHED'} and self.action == 'COMPILE' and settings.package_to_content:
                    result = self._package(settings, node)
                if result != {'FINISHED'}:
                    self.report({'ERROR'}, f'{self.action.title()} stopped at {node.name}')
                    return result
        return result

    def _package(self, settings, output):
        """Fill sourcefiles/<model name>/ with the QC route's sources (QC, DMX meshes), then copy
        the compiled model into the content root."""
        try:
            if PIECE_TAG in output:
                row = next((row for row in settings.meshes if row.obj and row.obj.name == output[PIECE_TAG]), None)
                if row is None:
                    raise PlanError(f'{output.name}: mesh {output[PIECE_TAG]} was renamed or removed; '
                                    'press Build Nodes again')
                count = piece_flex_plan(settings, row).mdl_count
            else:
                count = flex_controller_count(settings, scene_flex_plan(settings))
        except PlanError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if output.compiler_backend == 'DIRECT':  # it compiled from memory: no QC or meshes on disk yet
            result = bpy.ops.sourceio.export_model_graph(output_node=output.name)
            if result != {'FINISHED'}:
                return result
        plan = sourceio_module('source1.export_graph.plan')
        flag_flex_limit(plan.source_qc_path(plan.root(output.content_root, 'content root'),
                                            output.model_path), count)
        result = bpy.ops.sourceio.package_model(output_node=output.name, directory=settings.content_root)
        if result == {'FINISHED'} and settings.sfm_rig and PIECE_TAG not in output:
            try:
                package_rig_script(output)
            except FileNotFoundError as exc:
                self.report({'WARNING'}, str(exc))
        return result


classes = (SCB_UL_meshes, SCB_UL_materials, SCB_UL_bodygroups, SCB_UL_choices, SCB_UL_helpers, SCB_UL_flexes,
           SCB_UL_triggers, SCB_UL_jiggle_chains, SCB_OT_BodygroupEdit, SCB_PT_setup, SCB_OT_AutoBoneTable,
           SCB_OT_ImportQci, SCB_OT_PickModelPath, SCB_OT_PickMaterialDir, SCB_PT_meshes, SCB_PT_bodygroups,
           SCB_PT_materials, SCB_PT_eyes,
           SCB_PT_flexes, SCB_PT_procedural, SCB_PT_jiggle, SCB_PT_build, SCB_OT_OpenTree, SCB_OT_RunSourceIO,
           SCB_OT_PhongFromMaterial, SCB_OT_CopyMaterialSettings, SCB_OT_PasteMaterialSettings,
           SCB_OT_PhongWarpAdd, SCB_OT_PhongWarpRemove, SCB_OT_PhongWarpPreset, SCB_OT_ResetNodeOverride,
           SCB_OT_JiggleEdit, SCB_OT_JiggleAuto, SCB_OT_ImportJiggleQc, SCB_OT_JigglePreset,
           SCB_OT_JigglePresetReset, SCB_OT_JiggleCopy, SCB_OT_JigglePaste, SCB_OT_JiggleReset)
