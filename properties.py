"""Scene-level settings and the editable rows filled by Scan."""

import os
import re
from pathlib import Path

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)

from .eyes import eye_bone, eye_centre, eye_diameter, iris_coverage, no_iris_pairing, pair_other_eye
from .flex_rows import slider_get, slider_set
from .scan import join_bodygroup, leave_bodygroup, trace_base
from .selection import select_only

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
    ('COMMAND', 'Custom Command', 'Run a custom compiler command'),
    ('DIRECT', 'Direct Export', 'Build in memory (no QC files)'),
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
    with no_iris_pairing():
        if eye and row.iris_image is None:
            row.iris_image, row.base_image = row.base_image, None
            row.base_color, row.needs_check = (1.0, 1.0, 1.0, 1.0), False
        elif not eye and row.iris_image is not None and row.base_image is None:
            row.base_image, row.base_color, row.needs_check = trace_base(row.mat)
            row.iris_image = None


def _iris_changed(row, _context):
    """An iris texture picked for one eye: the other eye gets its mirror (eyes.pair_other_eye)."""
    pair_other_eye(row.id_data.sio_character, row)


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
        name='Iris Size', min=0.0, precision=4, subtype='DISTANCE',
        description='Width the iris texture covers on the eye, in Blender units')
    iris_angle: FloatProperty(
        name='Iris Angle', soft_min=-10.0, soft_max=10.0,
        description='Degrees the iris is turned outward from straight ahead (Valve uses 2-4)')
    missing_weights: IntProperty(
        name='Missing Weights', min=0,
        description='Vertices with no weight for a bone of the rig at the last Scan (SourceIO refuses them)')
    both_eyes: BoolProperty(
        name='Holds Both Eyes',
        description='An Eye mesh holding both eyes at the last Scan (SourceIO needs one mesh per eye)')
    eyeball_placed: BoolProperty(
        name='Eyeball Placed',
        description='The eyeball centre and diameter come from a stored sphere (Place Eyeballs), not the eye mesh')
    eyeball_centre: FloatVectorProperty(
        name='Eyeball Centre', size=3, subtype='TRANSLATION',
        description='Stored eyeball sphere centre, in world space with the rig at rest')
    eyeball_sphere: PointerProperty(
        name='Eyeball Sphere', type=bpy.types.Object,
        description='Sphere being placed; Store Eyeballs keeps its centre and size and deletes it')


def _set_lightwarp(row, value):
    """Tick: the ramp back (or a new one with Source's own falloff); untick: put it aside."""
    if value == (row.lightwarp is not None):
        return
    if value:
        from .build import new_lightwarp  # build imports this module
        row.lightwarp = row.lightwarp_off or new_lightwarp(f'{row.mat.name}_lightwarp')
        row.lightwarp_off = None
    else:
        row.lightwarp_off, row.lightwarp = row.lightwarp, None


def _phong_warp_changed(row, _context):
    """Ticked without ramps: the warp the row's values call for (``build.set_default_warp``)."""
    if row.use_phong_warp and not row.phong_warp_rows:
        from .build import set_default_warp  # build imports this module
        set_default_warp(row)


def _slider_get(label):
    """Getter of the Roughness/Metallic slider: the source's mean as the export reads it."""
    def get(row):
        from .phong_preview import source_mean  # phong_preview imports build, which imports this
        from .scan import phong_sources
        return source_mean(phong_sources(row)[label]) if row.mat else 0.0
    return get


def _slider_set(label, offset_name):
    """Setter of the Roughness/Metallic slider: the offset that gives that mean."""
    def set_(row, total):
        from .phong_preview import slider_offset
        from .scan import phong_sources
        if row.mat:
            setattr(row, offset_name, slider_offset(phong_sources(row)[label], total))
    return set_


class SCB_PhongWarpRow(bpy.types.PropertyGroup):
    """One color ramp of the phong warp, at the view angle it applies to (its row)."""
    # Identifier kept as ``fresnel`` so saved files keep their rows; the user sees "View Angle".
    fresnel: FloatProperty(
        name='View Angle', min=0.0, max=1.0, subtype='FACTOR',
        description='Where this ramp sits between facing the camera (0) and edge-on (1), as '
                    '$phongfresnelranges map the angle. Between ramps the colors blend')
    ramp: PointerProperty(
        name='Ramp', type=bpy.types.Texture,
        description='The warp texture across the highlight: left its faint edge, right its '
                    'centre; the color multiplies the highlight (above 1 is cut to 1 when written)')


class SCB_NodeOverride(bpy.types.PropertyGroup):
    """A node value set in the generated tree that no panel field holds: the node's role
    (``chains.ROLE_TAG``) and the property."""
    role: StringProperty()
    prop: StringProperty()


class SCB_MaterialRow(bpy.types.PropertyGroup):
    """One Blender material and the VMT built for it."""
    mat: PointerProperty(name='Material', type=bpy.types.Material)
    shader: EnumProperty(name='Shader', items=_SHADERS, default='VERTEXLIT',
                         update=_shader_changed)
    base_image: PointerProperty(
        name='Base Texture', type=bpy.types.Image,
        description='Empty: a 32x32 texture of the base color')
    base_color: FloatVectorProperty(name='Base Color', subtype='COLOR',
                                    size=4, min=0.0, max=1.0,
                                    default=(0.8, 0.8, 0.8, 1.0))
    normal_image: PointerProperty(name='Normal Map', type=bpy.types.Image)
    normal_color: FloatVectorProperty(
        name='Flat Normal', subtype='COLOR_GAMMA', size=3, min=0.0, max=1.0,
        default=(0.5, 0.5, 1.0),
        description='Without a normal map, the export writes one of this color (as Source '
                    'reads it, DirectX green). (0.5, 0.5, 1) is flat; other colors tilt the '
                    'whole surface the same way')
    flip_green: BoolProperty(
        name='Flip Green',
        description='Convert an OpenGL (Blender) normal map to DirectX (Source)')
    needs_check: BoolProperty(
        name='Check Texture',
        description='The base color or normal mixes several images or adjusts them; '
                    'only the first image is exported unless the material is baked')
    iris_image: PointerProperty(
        name='Iris Texture', type=bpy.types.Image, update=_iris_changed,
        description='Front view of the iris (Eyes shader); bake it from the material if the eye has no '
                    'texture. The other eye gets one too, unless it has its own: the image named as its '
                    'mirror, else a copy under that name (and its own copy of a material both eyes use)')
    # Phong (VertexLitGeneric): the VMT values themselves, set from the material when the row
    # is first scanned (scan.init_phong) and the user's afterwards. SourceIO's PBR to Phong
    # writes the normal map with the phong mask; metal also goes into the base alpha, where
    # $blendtintbybasealpha with $color2 0.3 darkens its diffuse.
    phong: BoolProperty(name='Phong', default=True,
                        description='Shiny highlights in SFM, made from the material\'s roughness, '
                                    'metallic and normal map')
    phong_initialized: BoolProperty(options={'HIDDEN'},
                                    description='The phong values were set from the material')
    phong_exponent: FloatProperty(
        name='$phongexponent', default=1.0, min=0.0, max=150.0,
        description='Highlight size: 1 is a broad sheen, higher is smaller and sharper. 0: from '
                    'the material\'s roughness, per texel ($phongexponenttexture, with a soft '
                    'wide highlight; metal starts here)')
    phong_boost: FloatProperty(name='$phongboost', default=1.0, min=0.0,
                               description='Highlight brightness. Starts at 1 for non-metal and '
                                           '15 for metal, in between by the Metallic value')
    phong_tint: FloatVectorProperty(name='$phongtint', subtype='COLOR', size=3, min=0.0, max=1.0,
                                    default=(1.0, 1.0, 1.0),
                                    description='Highlight color. Starts as the base color on '
                                                'metal and the Specular Tint on non-metal. White '
                                                'on metal with $phongexponent 0: tinted by the '
                                                'base texture ($phongalbedotint)')
    phong_fresnel_ranges: FloatVectorProperty(
        name='$phongfresnelranges', size=3, min=0.0, default=(0.0, 0.5, 8.0),
        description='Highlight strength facing the camera, at the side (73°) and edge-on. With '
                    '$phongexponent 0 they pick the row of the warp texture, which holds the '
                    'material\'s own Fresnel curve')
    rimlight: BoolProperty(name='$rimlight', default=True,
                           description='A light edge around the silhouette, lit by the ambient '
                                       'light. SFM doesn\'t tint it')
    rimlight_boost: FloatProperty(name='$rimlightboost', default=1.0, min=0.0,
                                  description='Rim brightness. Starts at 1 for non-metal and 10 '
                                              'for metal, in between by the Metallic value')
    rimlight_exponent: FloatProperty(name='$rimlightexponent', default=4.0, min=0.0,
                                     description='Higher is a thinner rim')
    use_ambient_occlusion: BoolProperty(name='Ambient Occlusion', default=True,
                                        description="Off: the material takes none of SFM's screen space "
                                                    'ambient occlusion ($ambientocclusion 0)')
    ambient_occlusion: FloatProperty(name='$ambientocclusion', default=1.0, min=0.0, max=1.0,
                                     subtype='FACTOR',
                                     description="How much of SFM's screen space ambient occlusion "
                                                 'the material takes: 1 full, 0 none')
    ambient_occlusion_tint: FloatVectorProperty(
        name='$ambientocclusiontint', size=3, min=0.0, max=1.0, default=(0.0, 0.0, 0.0), subtype='COLOR',
        description="Color SFM's screen space ambient occlusion darkens the material towards. "
                    'Black is the default look')
    lightwarp: PointerProperty(
        name='Light Warp', type=bpy.types.Texture,
        description='$lightwarptexture: this texture\'s color ramp replaces the diffuse falloff. '
                    'Left: light behind, middle: the shadow edge, right: facing the light; '
                    'white is full light')
    lightwarp_off: PointerProperty(
        type=bpy.types.Texture, options={'HIDDEN'},
        description='The light warp ramp while Light Warp is unticked, kept for ticking it again')
    use_lightwarp: BoolProperty(
        name='Light Warp', get=lambda row: row.lightwarp is not None, set=_set_lightwarp,
        description='$lightwarptexture: a color ramp replaces how light falls off across the '
                    'surface. Left: light behind, middle: the shadow edge, right: facing the '
                    'light; white is full light. Ticked first, it starts as Source\'s own falloff')
    use_phong_warp: BoolProperty(
        name='Phong Warp', update=_phong_warp_changed,
        description='$phongwarptexture: color ramps that shape and color the highlight, '
                    'changing with the view angle (iridescence). Each ramp runs across the '
                    'highlight, left its faint edge, right its centre; the square shows the '
                    'texture, edge → centre across, facing → edge-on down. Ticked, the ramps are '
                    'the texture; they start as the warp the material gets anyway (metal: the '
                    'soft highlight, the reference gold\'s at Metallic 1)')
    phong_warp_rows: CollectionProperty(type=SCB_PhongWarpRow)
    roughness_image: PointerProperty(
        name='Baked Roughness', type=bpy.types.Image,
        description='Layered roughness baked by Bake Textures; used instead of tracing the material')
    metallic_image: PointerProperty(
        name='Baked Metallic', type=bpy.types.Image,
        description='Layered metallic baked by Bake Textures; used instead of tracing the material')
    # Export-only adjustments of the material's Roughness and Metallic (the Blender material is
    # never changed): added to the value or to every texel, clamped to 0..1.
    roughness_offset: FloatProperty(options={'HIDDEN'}, min=-1.0, max=1.0)
    metallic_offset: FloatProperty(options={'HIDDEN'}, min=-1.0, max=1.0)
    roughness: FloatProperty(
        name='Roughness', min=0.0, max=1.0, subtype='FACTOR',
        get=_slider_get('Roughness'), set=_slider_set('Roughness', 'roughness_offset'),
        description='The roughness the export uses: the material\'s own (a texture\'s average) '
                    'until you drag it. Only the export changes, never the Blender material; a '
                    'texture is shifted as a whole, every texel by the same amount')
    metallic: FloatProperty(
        name='Metallic', min=0.0, max=1.0, subtype='FACTOR',
        get=_slider_get('Metalness'), set=_slider_set('Metalness', 'metallic_offset'),
        description='The metalness the export uses: the material\'s own (a texture\'s average) '
                    'until you drag it. Only the export changes, never the Blender material; a '
                    'texture is shifted as a whole, every texel by the same amount. Phong from '
                    'material (the refresh button) reads it with this applied')
    # Node values edited in the generated tree that no panel field holds (``links.read_back``):
    # forward sync leaves them as they are until Reset to Panel or Build Nodes.
    node_overrides: CollectionProperty(type=SCB_NodeOverride, options={'HIDDEN'})


def _mesh_picked(settings, context):
    """A Meshes row click selects its mesh in the viewport."""
    if 0 <= settings.mesh_index < len(settings.meshes):
        select_only(context, settings.meshes[settings.mesh_index].obj)


def _choice_picked(group, context):
    """A bodygroup-contents row click selects its mesh in the viewport."""
    if 0 <= group.choice_index < len(group.choices):
        select_only(context, group.choices[group.choice_index].obj)


class SCB_BodygroupChoice(bpy.types.PropertyGroup):
    """One mesh choice of a bodygroup."""
    obj: PointerProperty(name='Mesh', type=bpy.types.Object)


class SCB_Bodygroup(bpy.types.PropertyGroup):
    """A ``$bodygroup``: its ``name``, mesh choices in order, and blank."""
    blank: BoolProperty(name='Blank', default=True,
                        description='Add a switched-off choice after the meshes')
    hidden: BoolProperty(name='Hidden',
                         description='Put the Blank choice first, so the model loads with this bodygroup '
                                     'switched off until it is switched on in SFM')
    bonemerge: BoolProperty(
        name='Create Bonemergeable .MDL',
        description='Also compile each mesh choice as its own model (<choice>.mdl next to the main '
                    'model) with its flexes, jiggle bones and procedural bones, to bonemerge onto '
                    'any character with the same bone names')
    choices: CollectionProperty(type=SCB_BodygroupChoice)
    choice_index: IntProperty(update=_choice_picked)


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
        name='Control Rotation', size=3, subtype='EULER', update=_trigger_changed,
        description='Control bone rotation (XYZ Euler) relative to its rest pose')
    helper_rotation: FloatVectorProperty(
        name='Helper Rotation', size=3, subtype='EULER', update=_trigger_changed,
        description='Helper bone rotation (XYZ Euler) relative to its rest pose at this trigger')
    helper_location: FloatVectorProperty(
        name='Helper Location', size=3, subtype='TRANSLATION', update=_trigger_changed,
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


def _spring(name, description, default=100.0):
    """A stiffness or damping value: studiomdl clamps them to 0..1000."""
    return FloatProperty(name=name, default=default, min=0.0, max=1000.0, soft_max=300.0,
                         description=description)


def _range(name, description, default):
    """A ``min max`` pair (the QC writes both numbers)."""
    return FloatVectorProperty(name=name, size=2, default=default, description=description)


class SCB_JiggleChain(bpy.types.PropertyGroup):
    """A chain of ``$jigglebone``: the start bone and every bone below it up to a split, all
    jiggling alike (see jiggle.chain_recipes). Values are Source units and degrees, as in the QC."""
    uid: StringProperty(options={'HIDDEN'})  # tags this chain's generated nodes
    start_bone: StringProperty(name='Start Bone', description='First bone of the chain; the bones '
                               'below it jiggle too, up to the first bone with more than one child')
    preset: StringProperty(name='Preset', description='Last preset applied')
    motion: EnumProperty(
        name='Motion', default='SPRING',
        items=(('SPRING', 'Spring', 'The bone swings and springs back to its animated pose (is_flexible)'),
               ('SWING', 'Swing', "The bone's tip stays where it is and the bone turns to follow it, "
                                  'held only by the limits. SFM gives it no weight and no swing '
                                  '(is_rigid)'),
               ('OFF', 'Off', 'The bone itself doesn\'t swing; Bounce moves its root (start bone only)')))
    bounce: BoolProperty(name='Bounce', description='The root of the start bone moves on a spring '
                         'of its own (has_base_spring)')
    # The swing about the bone's Z (sideways, toward its X) is the engine's yaw, about its X (toward its Z) the
    # pitch: chains are exported along the bone (jiggle.py _bone_settings has the signs).
    side_stiffness: _spring('Stiffness Around Z', "How hard the bone springs back from swinging around its Z "
                            "axis, toward its X (yaw_stiffness)")
    updown_stiffness: _spring('Stiffness Around X', "How hard the bone springs back from swinging around its X "
                              "axis, toward its Z (pitch_stiffness)")
    side_damping: _spring('Damping Around Z', "How fast swinging around the bone's Z axis dies down "
                          '(yaw_damping)', 0.0)
    updown_damping: _spring('Damping Around X', "How fast swinging around the bone's X axis dies down "
                            '(pitch_damping)', 0.0)
    weight: FloatProperty(name='Weight', min=0.0, soft_max=200.0,
                          description='How much gravity pulls the tip down. Spring only: SFM ignores it '
                                      'on Swing bones (tip_mass)')
    looser_tip: FloatProperty(name='Looser Tip', min=0.0, max=1.0, subtype='FACTOR',
                              description='Stiffness fades along the chain: 0 every bone alike, 1 the '
                                          'last bone has none (scales yaw, pitch and along stiffness)')
    use_bend_limit: BoolProperty(name='Bend Limit', description='Limit how far the bone may bend')
    bend_limit: FloatProperty(name='Bend Limit', default=45.0, min=0.0, max=180.0,
                              description='Largest bend from the animated pose, in degrees (angle_constraint)')
    use_side_limit: BoolProperty(name='Limit Around Z', description="Limit the swing around the bone's Z axis")
    side_limit: _range('Limit Around Z', "How far the bone may turn around its Z axis, in degrees, as Blender "
                       "rotates it (yaw_constraint)", (-30.0, 30.0))
    use_updown_limit: BoolProperty(name='Limit Around X', description="Limit the swing around the bone's X axis")
    updown_limit: _range('Limit Around X', "How far the bone may turn around its X axis, in degrees, as Blender "
                         "rotates it (pitch_constraint)", (-30.0, 30.0))
    side_friction: FloatProperty(name='Friction Around Z', min=0.0,
                                 description='Slows a Spring bone sliding along its Around Z limits; no effect '
                                             'on Swing bones (yaw_friction)')
    updown_friction: FloatProperty(name='Friction Around X', min=0.0,
                                   description='At the Around X limits SFM only slows stretching along the '
                                               'bone (needs Stretch; pitch_friction)')
    side_bounciness: FloatProperty(name='Bounciness Around Z', min=0.0,
                                   description='No effect in SFM: its engine multiplies it by zero '
                                               '(yaw_bounce)')
    updown_bounciness: FloatProperty(name='Bounciness Around X', min=0.0,
                                     description='How much a Spring bone bounces off its Around X limits '
                                                 '(pitch_bounce)')
    allow_stretch: BoolProperty(name='Allow Stretch', description='The bone may stretch and squash along '
                                'its length (allow_length_flex)')
    stretch_stiffness: _spring('Stretch Stiffness', 'How hard the bone springs back to its length '
                               '(along_stiffness)')
    stretch_damping: _spring('Stretch Damping', 'How fast stretching dies down (along_damping)', 0.0)
    bounce_stiffness: _spring('Bounce Stiffness', 'How hard the root springs back (has_base_spring stiffness)')
    bounce_damping: _spring('Bounce Damping', 'How fast the bounce dies down (has_base_spring damping)', 0.0)
    bounce_mass: FloatProperty(name='Bounce Mass', min=0.0, soft_max=200.0,
                               description='How much gravity pulls the root down (base_mass)')
    bounce_range_left: _range('X Range', "How far the root may move along the bone's X axis, in Source "
                              'units (left_constraint)', (-100.0, 100.0))
    bounce_range_up: _range('Z Range', "How far the root may move along the bone's Z axis, in Source units "
                            '(up_constraint)', (-100.0, 100.0))
    bounce_range_forward: _range('Y Range', "How far the root may move along the bone's Y axis (its length), "
                                 'in Source units (forward_constraint)', (-100.0, 100.0))
    bounce_friction_left: FloatProperty(name='X Friction', min=0.0,
                                        description='Slows the root at the X range (left_friction)')
    bounce_friction_up: FloatProperty(name='Z Friction', min=0.0,
                                      description='Slows the root at the Z range (up_friction)')
    bounce_friction_forward: FloatProperty(name='Y Friction', min=0.0,
                                           description='Slows the root at the Y range (forward_friction)')
    # Its nodes were edited in the graph: the sync leaves them until Reset to Panel or Build Nodes.
    node_edited: BoolProperty(options={'HIDDEN'})


def _chain_changed(row, _context):
    from .jiggle import auto_mirror
    auto_mirror(row)


# Every value and the start bone reach the opposite side's chain (Auto-Mirror); not which chain it is.
for _name, _prop in SCB_JiggleChain.__annotations__.items():
    if _name not in ('uid', 'node_edited'):
        _prop.keywords['update'] = _chain_changed


def _jiggle_simulate_changed(settings, context):
    from .jiggle_sim import simulate_toggled
    simulate_toggled(settings, context)


def _is_armature(_self, obj):
    return obj.type == 'ARMATURE'


def game_model_path(path: str) -> str:
    """``path`` the way SourceIO takes it, ``models/…/name.mdl``, whatever of that was left out
    (``models\\char`` → ``models/char.mdl``); ``''`` stays empty."""
    path = re.sub(r'(?i)\.mdl$', '', path.strip().replace('\\', '/').strip('/'))
    path = re.sub(r'(?i)^models(/|$)', '', path)
    return f'models/{path}.mdl' if path else ''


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


def _slider(side, name):
    """A Flexes row slider: reads and writes the row's shape key (``side``) on the meshes, stores nothing."""
    return FloatProperty(
        name=name, min=-10.0, max=10.0, soft_min=0.0, soft_max=1.0,
        get=lambda row: slider_get(row, side), set=lambda row, value: slider_set(row, side, value),
        description='Sets the shape key on every exported mesh that has it, to try the flex')


class SCB_FlexRow(bpy.types.PropertyGroup):
    """One SFM slider of the Flexes panel; ``name`` is its controller."""
    shape: StringProperty(description='Shape key the controller is made from (a stereo one: the name '
                                      'without .L/.R)')
    stereo: BoolProperty()
    mute: BoolProperty(
        name='Export',
        description='Leave this flex, and the correctives it drives, out of Build and the export. The '
                    'shape keys on the meshes stay as they are (muted only while SourceIO runs)')
    value: _slider('', 'Value')
    left: _slider('.L', 'Left')
    right: _slider('.R', 'Right')


class SCB_Settings(bpy.types.PropertyGroup):
    """Everything the Build step needs, stored on the scene."""
    rig: PointerProperty(name='Rig', type=bpy.types.Object, poll=_is_armature)
    bone_table: PointerProperty(
        name='Bone Renames', type=bpy.types.Text,
        description="Text with 'Blender name = exported name' lines (SourceIO's bone "
                    'rename table); empty: bones keep their names')
    # Read through game_model_path, so paths typed (or saved) without models/ or .mdl still compile.
    model_path: StringProperty(name='Model Path', default='models/character.mdl',
                               update=_model_path_changed,
                               get_transform=lambda _settings, value, _is_set: game_model_path(value),
                               description='Path of the compiled .mdl under models/; models/ and '
                                           '.mdl are added when left out (the material folder '
                                           'follows it)')
    material_dir: StringProperty(name='Material Folder', default='models/character',
                                 description='Folder under materials/ for VMT and VTF files')
    content_root: StringProperty(name='Content Root', subtype='DIR_PATH',
                                 description='Folder receiving the compile sources, in '
                                             'sourcefiles/<model name>/ (QC, meshes, export '
                                             'cache), and the packaged model')
    game_root: StringProperty(name='Game Root', subtype='DIR_PATH', update=_game_root_changed,
                              description='Game folder (with gameinfo.txt) receiving '
                                          'materials and the compiled model; sets the content '
                                          'root to the matching SFM content folder')
    keep_vmts: BoolProperty(
        name='Keep Existing VMTs',
        description='Leave VMT files already in the game folder as they are, so hand edits '
                    'survive an export; textures are still written, and missing VMTs created')
    package_to_content: BoolProperty(
        name='Package to Content Root',
        description='After a successful compile, copy the .mdl with its sidecars, VMTs and VTFs '
                    'into the content root (models/ and materials/), ready to share, and write '
                    'the QC and meshes that compile it into sourcefiles/<model name>/')
    model_scale: FloatProperty(name='Scale', default=39.37, min=0.0001,
                               description='Blender units to Source units')
    sfm_rig: BoolProperty(
        name='Create IK Rig Script',
        description="Build an SFM IK rig script named after the .mdl (<mdl name>_rig), with "
                    "its bones found by SourceIO's Detect bones. Needs a Rig")
    compiler: EnumProperty(name='Compiler', items=_COMPILERS, default='DIRECT')
    compiler_command: StringProperty(
        name='Compiler Command',
        description='Custom command: studiomdl with {game} and {qc}, e.g. '
                    '"C:/SFM/game/bin/studiomdl.exe" -nop4 -game {game} {qc}')
    bst_engine_root: StringProperty(
        name='Engine Bin Folder', subtype='DIR_PATH',
        description='Blender Source Tools: folder containing studiomdl.exe')
    tree: PointerProperty(name='Node Tree', type=bpy.types.NodeTree)
    meshes: CollectionProperty(type=SCB_MeshRow)
    mesh_index: IntProperty(update=_mesh_picked)
    materials: CollectionProperty(type=SCB_MaterialRow)
    material_index: IntProperty()
    bodygroups: CollectionProperty(type=SCB_Bodygroup)
    bodygroup_index: IntProperty()
    use_eye_position: BoolProperty(
        name='Eye Position Placed',
        description='The eye position was placed: the eyes attachment sits there, facing it from '
                    'between the eyes, and $eyeposition copies it')
    eye_position: FloatVectorProperty(
        name='Eye Position', size=3, subtype='TRANSLATION',
        description='Where the eyes attachment the viewTarget follows sits (usually the bridge '
                    'of the nose), in world space with the rig at rest')
    eye_position_empty: PointerProperty(
        name='Eye Position Empty', type=bpy.types.Object,
        description='Empty being placed; Store Eye Position keeps where it is and deletes it')
    eye_range: FloatProperty(name='Eye Range', default=90.0, min=1.0, max=180.0,
                             description='How far eyes_updown and eyes_rightleft turn the '
                                         'eyes, ± degrees')
    eyes_shader: EnumProperty(name='Shader', items=_EYE_SHADERS, get=_get_eyes_shader,
                              set=_set_eyes_shader, options=set(),
                              description='Eye shader of both eyes')
    pupil_angle: FloatProperty(
        name='Eyes Convergence Offset', soft_min=-45.0, soft_max=45.0, min=-80.0, max=80.0,
        description='Degrees a pupil looking straight ahead moves toward the outer corners '
                    '(negative: toward the nose), by moving the exported eyeball centres sideways; '
                    'evens out how far the pupils reach when a lattice shapes the eyes')
    eyes_iris_angle: FloatProperty(
        name='Iris Angle', soft_min=-10.0, soft_max=10.0, options=set(), **_both_eyes('iris_angle'),
        description='Degrees both irises are turned outward from straight ahead (Valve uses 2-4)')
    eyes_diameter: FloatProperty(
        name='Diameter', min=0.0, precision=4, subtype='DISTANCE', options=set(),
        **_both_eyes('eye_diameter'), description='Eyeball diameter of both eyes, in Blender units')
    iris_scale: FloatProperty(
        name='Iris Size', default=100.0, min=1.0, soft_max=200.0, subtype='PERCENTAGE',
        description='Size of the iris texture on the eyes; 100%: the measured or baked size')
    helpers: CollectionProperty(type=SCB_Helper)
    helper_index: IntProperty()
    helper_preview: BoolProperty(
        name='Live Preview', update=_helper_preview_changed,
        description="Pose every helper from its control bone the way the game will, muting the "
                    "helpers' constraints until it is turned off. The active bone in Pose Mode "
                    'is left to you, so a helper can be posed by hand and recorded')
    flexes: CollectionProperty(type=SCB_FlexRow)
    flex_index: IntProperty()
    # Controllers whose shape keys move nothing (``flex_rows.skip_static_flexes``): no row, left out like muted ones.
    static_flexes: CollectionProperty(type=bpy.types.PropertyGroup)
    jiggle_chains: CollectionProperty(type=SCB_JiggleChain)
    jiggle_index: IntProperty()
    jiggle_mirror: BoolProperty(
        name='Auto-Mirror', default=True, options=set(),
        description='Copy every change to a .L or .R chain onto the opposite side, adding its chain when '
                    'there is none (sideways limits and the bounce left range are mirrored)')
    jiggle_simulate: BoolProperty(
        name='Simulate', update=_jiggle_simulate_changed, options=set(),
        description="Jiggle the chains live on the rig the way Source does, from the panel's values "
                    '(no Build or compile needed); turning it off puts the simulated bones in the rest pose')


classes = (SCB_MeshRow, SCB_PhongWarpRow, SCB_NodeOverride, SCB_MaterialRow, SCB_BodygroupChoice, SCB_Bodygroup,
           SCB_HelperTrigger, SCB_Helper, SCB_JiggleChain, SCB_FlexRow, SCB_Settings)
