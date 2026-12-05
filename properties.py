"""Scene-level settings and the editable rows filled by Scan."""

import os
import re
from pathlib import Path

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)

from .eyes import eye_bone, eye_centre, eye_diameter, iris_coverage
from .scan import join_bodygroup, leave_bodygroup, trace_base

#: VMT shader choice → SourceIO VMT node type.
SHADER_NODE = {
    'VERTEXLIT': 'SourceIOVertexLitGenericVMTNode',
    'EYEREFRACT': 'SourceIOEyeRefractVMTNode',
    'EYES': 'SourceIOEyesVMTNode',
    'UNLIT': 'SourceIOUnlitGenericVMTNode',
}

# Explicit numbers: .blend files store the number, so existing ones never change
# and new choices get the next free number wherever they appear in the list.
_ROLES = (
    ('MODEL', '$model', 'Always-on part of the model', 'NONE', 0),
    ('BODYGROUP', '$bodygroup', 'Switchable part: a choice in a bodygroup (Bodygroups panel)',
     'NONE', 1),
    ('EYE', 'Eye', 'An eyeball: its own $model with an eyeball (set up in the Eyes panel)',
     'NONE', 3),
    ('SKIP', 'Skip', 'Not exported', 'NONE', 2),
)
_SHADERS = (
    ('VERTEXLIT', 'VertexLitGeneric', 'Standard lit model shader', 'NONE', 0),
    ('EYES', 'Eyes', 'dx8 eye shader most SFM models use (set up in the Eyes panel)',
     'NONE', 4),
    ('EYEREFRACT', 'EyeRefract', 'Refracting eye shader', 'NONE', 2),
    ('UNLIT', 'UnlitGeneric', 'Unlit, full-bright shader', 'NONE', 3),
)
_COMPILERS = (
    ('BUILTIN', 'Built-in studiomdl', "SourceIO's bundled studiomdl"),
    ('STUDIOMDL', 'Blender Source Tools', "Blender Source Tools' studiomdl.exe"),
    ('COMMAND', 'Custom command', 'Run a custom compiler command'),
    ('DIRECT', 'Direct export', 'Build in memory (no QC files)'),
)


def _group_index(settings, obj):
    return next((i for i, g in enumerate(settings.bodygroups)
                 if any(c.obj == obj for c in g.choices)), None)


def _eye_rows(settings):
    return [row for row in settings.meshes if row.obj is not None and row.role == 'EYE']


def _both_eyes(name):
    """Getter and setter of a settings value kept on every Eye row (one field, both eyes)."""
    def get(settings):
        rows = _eye_rows(settings)
        return getattr(rows[0], name) if rows else 0.0

    def set_(settings, value):
        for row in _eye_rows(settings):
            setattr(row, name, value)
    return {'get': get, 'set': set_}


_EYE_SHADERS = (('EYES', 'Eyes', 'dx8 eye shader most SFM models use', 'NONE', 0),
                ('EYEREFRACT', 'EyeRefract', 'Refracting eye shader', 'NONE', 1))


def _eye_material_rows(settings):
    eyes = {slot.material for row in _eye_rows(settings) for slot in row.obj.material_slots}
    return [row for row in settings.materials if row.mat is not None and row.mat in eyes]


def _get_eyes_shader(settings):
    rows = _eye_material_rows(settings)
    return 1 if rows and rows[0].shader == 'EYEREFRACT' else 0


def _set_eyes_shader(settings, value):
    for row in _eye_material_rows(settings):
        row.shader = _EYE_SHADERS[value][0]


def _role_changed(row, _context):
    """A row becomes $bodygroup: it joins the bodygroup named after it; it stops
    being one: it leaves its bodygroup. A row that becomes an Eye: its
    materials get an eye shader (Eyes unless already EyeRefract), and the eye
    is measured the first time (diameter 0)."""
    settings = row.id_data.sio_character
    if row.obj is not None:
        grouped = _group_index(settings, row.obj) is not None
        if row.role == 'BODYGROUP' and not grouped:
            join_bodygroup(settings, row)
        elif row.role != 'BODYGROUP' and grouped:
            leave_bodygroup(settings, row.obj)
    if row.role != 'EYE' or row.obj is None:
        return
    for material_row in settings.materials:
        if (material_row.shader not in ('EYES', 'EYEREFRACT')
                and any(slot.material == material_row.mat for slot in row.obj.material_slots)):
            material_row.shader = 'EYES'
    if row.eye_diameter:
        return
    centre = eye_centre(row.obj)
    row.eye_bone = row.eye_bone or eye_bone(row.obj, settings.rig)
    row.eye_diameter = eye_diameter(row.obj, centre)
    row.iris_size = row.iris_size or iris_coverage(row.obj, centre, settings.rig)


def _shader_changed(row, _context):
    """Switching to an eye shader (Eyes, EyeRefract): the material's picture
    becomes the iris and the eyeball white. Switching back to a non-eye shader
    undoes that, so a mistaken switch costs nothing."""
    eye = row.shader in ('EYES', 'EYEREFRACT')
    if eye and row.iris_image is None:
        row.iris_image, row.base_image = row.base_image, None
        row.base_color, row.needs_check = (1.0, 1.0, 1.0, 1.0), False
    elif not eye and row.iris_image is not None and row.base_image is None:
        row.base_image, row.base_color, row.needs_check = trace_base(row.mat)
        row.iris_image = None


class SCB_MeshRow(bpy.types.PropertyGroup):
    """One exported mesh and what it becomes in the QC."""
    obj: PointerProperty(name='Object', type=bpy.types.Object)
    role: EnumProperty(name='Role', items=_ROLES, default='BODYGROUP', update=_role_changed)
    entry_name: StringProperty(
        name='Name', description='Name written to the QC ($model); a $bodygroup '
                                 "mesh's starting bodygroup name")
    eye_bone: StringProperty(name='Bone', description='Bone the eyeball turns with, usually the head')
    eye_diameter: FloatProperty(name='Diameter', min=0.0, precision=4, subtype='DISTANCE',
                                description='Eyeball diameter in Blender units')
    iris_size: FloatProperty(
        name='Iris size', min=0.0, precision=4, subtype='DISTANCE',
        description='Width the iris texture covers on the eye, in Blender units')
    iris_angle: FloatProperty(
        name='Iris angle', soft_min=-10.0, soft_max=10.0,
        description='Degrees the iris is turned outward from straight ahead (Valve uses 2-4)')


class SCB_MaterialRow(bpy.types.PropertyGroup):
    """One Blender material and the VMT built for it."""
    mat: PointerProperty(name='Material', type=bpy.types.Material)
    shader: EnumProperty(name='Shader', items=_SHADERS, default='VERTEXLIT',
                         update=_shader_changed)
    base_image: PointerProperty(
        name='Base texture', type=bpy.types.Image,
        description='Empty: a 32x32 texture of the base colour')
    base_color: FloatVectorProperty(name='Base colour', subtype='COLOR',
                                    size=4, min=0.0, max=1.0,
                                    default=(0.8, 0.8, 0.8, 1.0))
    normal_image: PointerProperty(name='Normal map', type=bpy.types.Image)
    flip_green: BoolProperty(
        name='Flip green',
        description='Convert an OpenGL (Blender) normal map to DirectX (Source)')
    needs_check: BoolProperty(
        name='Check texture',
        description='The base colour or normal mixes several images or adjusts them; '
                    'only the first image is exported unless the material is baked')
    iris_image: PointerProperty(
        name='Iris texture', type=bpy.types.Image,
        description='Front view of the iris (Eyes shader); bake it from the material if '
                    'the eye has no texture')
    # Phong (VertexLitGeneric): SourceIO's PBR to Phong node turns the material's roughness,
    # metallic and normal map into $phongexponenttexture and a normal map with the phong mask;
    # metal also goes into the base alpha, where $blendtintbybasealpha darkens its diffuse.
    phong: BoolProperty(name='Phong', default=True,
                        description='Shiny highlights in SFM, made from the material\'s roughness, '
                                    'metallic and normal map')
    phong_exponent_mode: EnumProperty(
        name='Exponent', default='PHYSICAL', items=(
            ('PHYSICAL', 'GGX matched', 'Highlight size matching Blender\'s roughness', 'NONE', 0),
            ('LINEAR', 'Linear gloss', 'Exponent straight from 1 - roughness', 'NONE', 1)),
        description='How roughness becomes the highlight size')
    phong_max_exponent: FloatProperty(name='Max exponent', default=150.0, min=1.0, max=150.0,
                                      description='Highlight sharpness of perfectly smooth areas')
    phong_soft: BoolProperty(
        name='Soft highlight', default=True,
        description='Blender\'s highlight shape: wide, with a long soft tail, drawn by a '
                    '$phongwarptexture that also carries the Fresnel curve. Off: Source\'s narrow '
                    'Phong highlight')
    phong_spread: FloatProperty(
        name='Metal spread', default=3.0, min=1.0, soft_max=6.0,
        description='How many times wider than the roughness alone the soft highlight is on '
                    'metal, at the same brightness: it stands in for the large lights and '
                    'environment metal reflects in Blender. On rough materials the highlight '
                    'stops widening sooner')
    phong_spread_dielectric: FloatProperty(
        name='Non-metal spread', default=3.0, min=1.0, soft_max=6.0,
        description='The same for non-metal areas (skin, cloth, plastic), but the same light is '
                    'spread wider, so the highlight also gets dimmer (by spread²), the way '
                    'Blender\'s large lights soften it. 1 is the roughness\'s own highlight: '
                    'small and bright, it looks wet')
    phong_dielectric: FloatProperty(name='Non-metal', default=0.04, min=0.0, max=1.0,
                                    description='Highlight strength of non-metal areas facing the '
                                                'camera (metal is 1, tinted by the base colour). '
                                                '0.04 is real plastic, skin or paint')
    phong_metal_diffuse: FloatProperty(
        name='Metal diffuse', default=0.3, min=0.0, max=1.0,
        description='How much diffuse light metal areas keep: $color2, applied by the metalness '
                    'in the base alpha ($blendtintbybasealpha)')
    phong_mask_gloss_power: FloatProperty(
        name='Rough dimming', default=0.0, min=0.0,
        description='Extra dimming of rough areas: mask × (1 - roughness) ^ this. 0: only the '
                    'energy-conserving falloff (broad highlights are fainter by themselves)')
    phong_boost: FloatProperty(name='Boost', default=1.0, min=0.0,
                               description='Overall highlight brightness. 1: metal at roughness '
                                           '0.25 gets $phongboost 40 with Soft highlight, 15 '
                                           'without ($phongboost is derived from it)')
    phong_tint: FloatVectorProperty(name='Tint', subtype='COLOR', size=3, min=0.0,
                                    default=(1.0, 1.0, 1.0),
                                    description='$phongtint. White: metal highlights take the base '
                                                'colour (a solid colour slightly deepened). Any '
                                                'other colour replaces it everywhere')
    phong_fresnel: BoolProperty(name='Custom Fresnel',
                                description='Off: $phongfresnelranges from the material\'s metalness '
                                            'and base colour (Schlick). On: Facing, Edge and Width')
    fresnel_facing: FloatProperty(
        name='Facing', default=1.0, min=0.0, soft_max=4.0,
        description='Highlight strength where the surface faces the camera (below 1 dims it)')
    fresnel_edge: FloatProperty(
        name='Edge', default=25.0, min=0.0, soft_max=30.0,
        description='Highlight strength at the silhouette, where the surface is seen edge-on')
    fresnel_width: FloatProperty(
        name='Width', default=0.18, min=0.0, max=1.0, subtype='FACTOR',
        description='How far in from the silhouette the rise begins: 0 only the last few degrees, '
                    '1 most of the surface. Real materials (Schlick) are 0.18')
    rimlight: BoolProperty(name='Rim light', default=True,
                           description='$rimlight: a light edge around the silhouette, lit by the '
                                       'ambient light. SFM doesn\'t tint it by the base colour')
    rimlight_boost: FloatProperty(name='Rim boost', default=1.0, min=0.0,
                                  description='Rim brightness on non-metal areas')
    rim_metal_boost: FloatProperty(name='Metal rim boost', default=10.0, min=0.0,
                                   description='Rim brightness on metal areas; $rimlightboost is the '
                                               'larger of the two and $rimmask scales it per texel')
    rimlight_exponent: FloatProperty(name='Rim exponent', default=4.0, min=0.0,
                                     description='$rimlightexponent: higher is a thinner rim')
    lightwarp: PointerProperty(
        name='Light warp', type=bpy.types.Texture,
        description='$lightwarptexture: this texture\'s colour ramp replaces the diffuse falloff. '
                    'Left: light behind, middle: the shadow edge, right: facing the light; '
                    'white is full light')
    roughness_image: PointerProperty(
        name='Baked roughness', type=bpy.types.Image,
        description='Layered roughness baked by Bake textures; used instead of tracing the material')
    metallic_image: PointerProperty(
        name='Baked metallic', type=bpy.types.Image,
        description='Layered metallic baked by Bake textures; used instead of tracing the material')


class SCB_BodygroupChoice(bpy.types.PropertyGroup):
    """One mesh choice of a bodygroup."""
    obj: PointerProperty(name='Mesh', type=bpy.types.Object)


class SCB_Bodygroup(bpy.types.PropertyGroup):
    """A ``$bodygroup``: its ``name``, mesh choices in order, and blank."""
    blank: BoolProperty(name='Blank', default=True,
                        description='Add a switched-off choice after the meshes')
    choices: CollectionProperty(type=SCB_BodygroupChoice)
    choice_index: IntProperty()


def _trigger_changed(trigger, _context):
    from .procedural import auto_mirror, row_of
    auto_mirror(trigger.id_data.sio_character, row_of(trigger))


def _helper_changed(row, _context):
    from .procedural import auto_mirror
    auto_mirror(row.id_data.sio_character, row)


def _trigger_picked(row, context):
    from .procedural import trigger_picked
    trigger_picked(row, context)


class SCB_HelperTrigger(bpy.types.PropertyGroup):
    """One VRD ``<trigger>`` as pose changes from rest (what pose bones show); see
    procedural.vrd_values for what it writes to the VRD. Edits are copied onto the opposite
    side's helper."""
    tolerance: FloatProperty(
        name='Tolerance', default=90.0, min=0.01, max=360.0, soft_max=180.0, precision=1,
        update=_trigger_changed,
        description='Degrees the control may turn away from this trigger before it stops '
                    'having influence')
    control_rotation: FloatVectorProperty(
        name='Control rotation', size=3, subtype='EULER', update=_trigger_changed,
        description='Control bone rotation (XYZ Euler) relative to its rest pose')
    helper_rotation: FloatVectorProperty(
        name='Helper rotation', size=3, subtype='EULER', update=_trigger_changed,
        description='Helper bone rotation (XYZ Euler) relative to its rest pose at this trigger')
    helper_location: FloatVectorProperty(
        name='Helper location', size=3, subtype='TRANSLATION', update=_trigger_changed,
        description='Helper bone location relative to its rest pose, in its rest bone space, '
                    'at this trigger')


def _helper_preview_changed(_settings, context):
    from .procedural import preview_toggled
    preview_toggled(context.scene)


class SCB_Helper(bpy.types.PropertyGroup):
    """A ``$proceduralbones`` quaternion helper: a bone the engine poses from a control bone."""
    bone: StringProperty(name='Helper', description='Bone the engine poses from the triggers',
                         update=_helper_changed)
    control_bone: StringProperty(
        name='Control', description='Bone whose rotation, relative to its parent, selects the triggers',
        update=_helper_changed)
    triggers: CollectionProperty(type=SCB_HelperTrigger)
    trigger_index: IntProperty(update=_trigger_picked)
    # 'bone<TAB>constraint' lines of the constraints this add-on muted on muted_rig, so exactly
    # those are unmuted, whatever the Rig setting is by then.
    muted: StringProperty(options={'HIDDEN'})
    muted_rig: PointerProperty(type=bpy.types.Object, options={'HIDDEN'})


def _is_armature(_self, obj):
    return obj.type == 'ARMATURE'


def _model_path_changed(settings, _context):
    """The material folder follows the model path: ``models/x/name.mdl`` → ``models/x/name``."""
    settings.material_dir = re.sub(r'(?i)\.mdl$', '', settings.model_path.strip())


def content_root_for(game_root: str) -> str | None:
    """SFM's content folder for ``game_root``: the last ``game`` folder in the path becomes
    ``content`` (``…/SourceFilmmaker/game/usermod`` → ``…/SourceFilmmaker/content/usermod``);
    ``None`` when the path has no ``game`` folder."""
    parts = Path(bpy.path.abspath(game_root)).parts
    index = next((i for i in reversed(range(len(parts))) if parts[i].casefold() == 'game'), None)
    return None if index is None else str(Path(*parts[:index], 'content', *parts[index + 1:]))


def _game_root_changed(settings, _context):
    """Picking the game root picks its content root too, created when missing."""
    content = content_root_for(settings.game_root) if settings.game_root else None
    if content is None:
        return
    settings.content_root = os.path.join(content, '')  # trailing separator, as the folder picker writes
    try:
        Path(content).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass  # an unwritable path shows up when exporting, with the OS error


class SCB_Settings(bpy.types.PropertyGroup):
    """Everything the Build step needs, stored on the scene."""
    rig: PointerProperty(name='Rig', type=bpy.types.Object, poll=_is_armature)
    bone_table: PointerProperty(
        name='Bone renames', type=bpy.types.Text,
        description="Text with 'Blender name = exported name' lines (SourceIO's bone "
                    'rename table); empty: bones keep their names')
    model_path: StringProperty(name='Model path', default='models/character.mdl',
                               update=_model_path_changed,
                               description='Path of the compiled .mdl, starting with models/ '
                                           '(the material folder follows it)')
    material_dir: StringProperty(name='Material folder', default='models/character',
                                 description='Folder under materials/ for VMT and VTF files')
    content_root: StringProperty(name='Content root', subtype='DIR_PATH',
                                 description='Folder receiving the QC and meshes')
    game_root: StringProperty(name='Game root', subtype='DIR_PATH', update=_game_root_changed,
                              description='Game folder (with gameinfo.txt) receiving '
                                          'materials and the compiled model; sets the content '
                                          'root to the matching SFM content folder')
    model_scale: FloatProperty(name='Scale', default=39.37, min=0.0001,
                               description='Blender units to Source units')
    sfm_rig: BoolProperty(
        name='Create IK rig script',
        description="Build an SFM IK rig script named after the .mdl (<mdl name>_rig), with "
                    "its bones found by SourceIO's Detect bones")
    compiler: EnumProperty(name='Compiler', items=_COMPILERS, default='DIRECT')
    compiler_command: StringProperty(
        name='Compiler command',
        description='Custom command: studiomdl with {game} and {qc}, e.g. '
                    '"C:/SFM/game/bin/studiomdl.exe" -nop4 -game {game} {qc}')
    bst_engine_root: StringProperty(
        name='Engine bin folder', subtype='DIR_PATH',
        description='Blender Source Tools: folder containing studiomdl.exe')
    tree: PointerProperty(name='Node tree', type=bpy.types.NodeTree)
    meshes: CollectionProperty(type=SCB_MeshRow)
    mesh_index: IntProperty()
    materials: CollectionProperty(type=SCB_MaterialRow)
    material_index: IntProperty()
    bodygroups: CollectionProperty(type=SCB_Bodygroup)
    bodygroup_index: IntProperty()
    use_eye_position: BoolProperty(
        name='Eye position placed',
        description='The eye position was placed: the eyes attachment sits there, facing it from '
                    'between the eyes, and $eyeposition copies it')
    eye_position: FloatVectorProperty(
        name='Eye position', size=3, subtype='TRANSLATION',
        description='Where the eyes attachment the viewTarget follows sits (usually the bridge '
                    'of the nose), in world space with the rig at rest')
    eye_position_empty: PointerProperty(
        name='Eye position empty', type=bpy.types.Object,
        description='Empty being placed; Store eye position keeps where it is and deletes it')
    eye_range: FloatProperty(name='Eye range', default=90.0, min=1.0, max=180.0,
                             description='How far eyes_updown and eyes_rightleft turn the '
                                         'eyes, ± degrees')
    eyes_shader: EnumProperty(name='Shader', items=_EYE_SHADERS, get=_get_eyes_shader,
                              set=_set_eyes_shader, options=set(),
                              description='Eye shader of both eyes')
    pupil_angle: FloatProperty(
        name='Pupil Angle', soft_min=-45.0, soft_max=45.0, min=-80.0, max=80.0,
        description='Degrees a pupil looking straight ahead moves toward the outer corners '
                    '(negative: toward the nose), by moving the exported eyeball centres sideways; '
                    'evens out how far the pupils reach when a lattice shapes the eyes')
    eyes_iris_angle: FloatProperty(
        name='Iris angle', soft_min=-10.0, soft_max=10.0, options=set(), **_both_eyes('iris_angle'),
        description='Degrees both irises are turned outward from straight ahead (Valve uses 2-4)')
    eyes_diameter: FloatProperty(
        name='Diameter', min=0.0, precision=4, subtype='DISTANCE', options=set(),
        **_both_eyes('eye_diameter'), description='Eyeball diameter of both eyes, in Blender units')
    iris_scale: FloatProperty(
        name='Iris size', default=100.0, min=1.0, soft_max=200.0, subtype='PERCENTAGE',
        description='Size of the iris texture on the eyes; 100%: the measured or baked size')
    helpers: CollectionProperty(type=SCB_Helper)
    helper_index: IntProperty()
    helper_preview: BoolProperty(
        name='Live preview', update=_helper_preview_changed,
        description="Pose every helper from its control bone the way the game will, muting the "
                    "helpers' constraints until it is turned off. The active bone in Pose Mode "
                    'is left to you, so a helper can be posed by hand and recorded')


classes = (SCB_MeshRow, SCB_MaterialRow, SCB_BodygroupChoice, SCB_Bodygroup, SCB_HelperTrigger,
           SCB_Helper, SCB_Settings)
