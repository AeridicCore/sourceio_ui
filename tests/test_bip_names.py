"""bip_ names: every rule against the names ReVAmped's bip_ify.qci gives."""

import unittest

from sourceio_ui.bip_names import bip_names

#: Bone → bip_ify.qci's name; together they are one rig, so chains see each other.
QCI = {
    'root': 'root',
    'DEF-spine': 'bip_pelvis', 'DEF-spine.003': 'bip_spine_2', 'DEF-spine.006': 'bip_head',
    'DEF-neck': 'bip_neck',
    'DEF-shoulder.L': 'bip_collar_L', 'DEF-upper_arm.L': 'bip_upperArm_L',
    'DEF-upper_arm.L.001': 'hlp_upperarm_L', 'DEF-forearm.R.001': 'hlp_forearm_R',
    'DEF-thigh.R': 'bip_hip_R', 'DEF-shin.L.001': 'hlp_knee_L', 'DEF-foot.L.001': 'hlp_foot_L',
    'DEF-palm.04.L': 'bip_pinky_0_L', 'DEF-f_ring.03.R': 'bip_ring_3_R',
    'DEF-thumb.01.L': 'bip_thumb_0_L',
    'DEF-toe.L': 'bip_toe_L', 'DEF-toe.L.004': 'bip_toe_2_2_L', 'DEF-toe.L.009': 'bip_toe_5_1_L',
    'DEF-tail.001': 'bip_tail_2', 'DEF-tongue': 'bip_tongue_1', 'DEF-tongue.002': 'bip_tongue_3',
    'DEF-breast.L': 'bip_breast_1_L', 'DEF-breast.L.002': 'bip_breast_3_L',
    'DEF-breast.Inn.L': 'bip_breast_inn_L', 'DEF-butt.T.R': 'bip_butt_T_R',
    'DEF-cheek.L': 'bip_cheek_L', 'DEF-eye_master.R': 'bip_eye_master_R',
    'DEF-lid.B.L': 'bip_lid_B_1_L', 'DEF-lid.B.L.003': 'bip_lid_B_4_L',
    'DEF-lid1.B.L': 'bip_lid_1_B_L', 'DEF-innerlid5.T.R': 'bip_innerlid_5_T_R',
    'DEF-lip.T.L': 'bip_lip_T_1_L', 'DEF-lip2.T.L': 'bip_lip_T_3_L',
    'DEF-NL_T.R': 'bip_NL_1_T_R', 'DEF-NL_T_2.R': 'bip_NL_2_T_R',
    'DEF-wing_3.L': 'bip_wing_3_L', 'DEF-wing_3_4.L': 'bip_wing_3_4_L',
    'DEF-Hair2.L': 'bip_hair_2_L', 'DEF-jiggle_hair3': 'bip_hair_3',
    'DEF-hair_mirrored': 'bip_hair_mirrored_1', 'DEF-hair_mirrored.020': 'bip_hair_mirrored_21',
    'DEF-vag.L': 'bip_pussy_1_L', 'DEF-vag.L.001': 'bip_pussy_2_L',
    'DEF-vag.inner.depth': 'bip_pussy_inner_depth', 'DEF-vag.labia.R.003': 'bip_pussy_labia_4_R',
    'DEF-ThighGap.L': 'bip_thigh_gap_L', 'DEF-Anus.T': 'bip_anus_T', 'DEF-Genitals': 'bip_genitals',
    'DEF-teeth.B': 'bip_teeth_B', 'DEF-teeth.B.L.001': 'bip_teeth_B_2_L',
    'DEF-jaw': 'bip_jaw', 'DEF-jaw_master': 'bip_jaw', 'DEF-nose_master': 'bip_nose_1',
    'DEF-chin.L': 'bip_chin_1_L', 'DEF-temple.R': 'bip_temple_1_R',
}


class BipNamesTest(unittest.TestCase):

    def test_matches_bip_ify_qci(self):
        names = bip_names(list(QCI))
        # The qci gives DEF-jaw's name to DEF-jaw_master too, which SourceIO refuses
        self.assertEqual({bone: names[bone] for bone in QCI if names[bone] != QCI[bone]},
                         {'DEF-jaw_master': 'bip_jaw_master'})

    def test_lone_bone_unnumbered_chain_numbered(self):
        self.assertEqual(bip_names(['DEF-dress.L', 'DEF-dress.L.001', 'DEF-handle.L']),
                         {'DEF-dress.L': 'bip_dress_1_L', 'DEF-dress.L.001': 'bip_dress_2_L',
                          'DEF-handle.L': 'bip_handle_L'})

    def test_legacy_revamped_names(self):
        legacy = {'DEF-LeftClavicle': 'bip_collar_L', 'DEF-RightShoulder': 'bip_upperArm_R',
                  'DEF-LeftShoulder.001': 'hlp_upperarm_L', 'DEF-RightHam.001': 'hlp_calf_R',
                  'DEF-Spine1': 'bip_spine_0', 'DEF-Pelvis': 'bip_pelvis',
                  'DEF-LeftFinger11': 'bip_thumb_0_L', 'DEF-RightFinger43': 'bip_ring_3_R',
                  'DEF-LeftToe32': 'bip_toe_3_2_L', 'DEF-RightWing2': 'bip_wing_2_R',
                  'DEF-PussyFrontLeft': 'bip_pussy_front_L', 'DEF-Tail10': 'bip_tail_10'}
        self.assertEqual(bip_names(list(legacy)), legacy)

    def test_a_clash_goes_to_the_bone_named_so(self):
        # DEF-spine is Valve's pelvis, but the rig has its own DEF-pelvis: in either order
        for bones in (['DEF-pelvis', 'DEF-spine', 'DEF-spine.001'], ['DEF-spine.001', 'DEF-spine', 'DEF-pelvis']):
            self.assertEqual(bip_names(bones), {'DEF-spine': 'bip_spine', 'DEF-pelvis': 'bip_pelvis',
                                                'DEF-spine.001': 'bip_spine_0'})
        for bones in (['DEF-jaw_master', 'DEF-jaw'], ['DEF-jaw', 'DEF-jaw_master']):
            self.assertEqual(bip_names(bones), {'DEF-jaw': 'bip_jaw', 'DEF-jaw_master': 'bip_jaw_master'})

    def test_rig_without_def_bones(self):
        # every bone is renamed; names without a known pattern fall back to the rule
        self.assertEqual(
            bip_names(['root', 'upper_arm_L', 'hair', 'hair.001', 'UpperTeeth.L', 'pompom.R',
                       'bip_head']),
            {'root': 'bip_root', 'upper_arm_L': 'bip_upperArm_L', 'hair': 'bip_hair_1',
             'hair.001': 'bip_hair_2', 'UpperTeeth.L': 'bip_upper_teeth_L',
             'pompom.R': 'bip_pompom_R', 'bip_head': 'bip_head'})


if __name__ == '__main__':
    unittest.main()
