"""Saved settings keep their meaning across add-on versions."""

import tempfile
import unittest
from pathlib import Path

import bpy

from sourceio_ui.properties import SCB_MaterialRow, SCB_MeshRow


def numbers(cls, prop):
    return {item.identifier: item.value for item in cls.bl_rna.properties[prop].enum_items}


class StoredChoicesTest(unittest.TestCase):
    # .blend files store enum choices as numbers: existing numbers must never change.
    def test_role_numbers(self):
        self.assertEqual(numbers(SCB_MeshRow, 'role'),
                         {'MODEL': 0, 'BODYGROUP': 1, 'SKIP': 2, 'EYE': 3})

    def test_shader_numbers(self):
        # 1 was Teeth (removed: broken in SFM; Scan turns it into VertexLitGeneric)
        self.assertEqual(numbers(SCB_MaterialRow, 'shader'),
                         {'VERTEXLIT': 0, 'EYEREFRACT': 2, 'UNLIT': 3, 'EYES': 4})


class FollowingPathsTest(unittest.TestCase):
    def setUp(self):
        self.settings = bpy.context.scene.sio_character
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_material_folder_follows_the_model_path_only(self):
        self.settings.model_path = 'models/aeridiccore/Sekhmet.mdl'
        self.assertEqual(self.settings.material_dir, 'models/aeridiccore/Sekhmet')
        self.settings.material_dir = 'models/shared'
        self.assertEqual(self.settings.model_path, 'models/aeridiccore/Sekhmet.mdl')

    def test_model_path_gets_what_sourceio_needs(self):
        # A user's 'models/Trawert/TF/ArceeP' stopped SourceIO: "must be game-relative models/.../*.mdl".
        for typed, read in (('models/Trawert/TF/ArceeP', 'models/Trawert/TF/ArceeP.mdl'),
                            (' Models\\a\\b.MDL ', 'models/a/b.mdl'),
                            ('a/b', 'models/a/b.mdl'),
                            ('', '')):
            self.settings.model_path = typed
            self.assertEqual(self.settings.model_path, read)
        self.settings.model_path = 'models/Trawert/TF/ArceeP'
        self.assertEqual(self.settings.material_dir, 'models/Trawert/TF/ArceeP')

    def test_browsed_paths_keep_the_game_relative_part(self):
        game = 'D:/SFM/game/usermod/'
        bpy.ops.sio_character.pick_model_path(filepath=game + 'models/Trawert/TF/ArceeP.mdl')
        self.assertEqual(self.settings.model_path, 'models/Trawert/TF/ArceeP.mdl')
        bpy.ops.sio_character.pick_material_dir(directory=game + 'materials/models/Trawert/shared/')
        self.assertEqual(self.settings.material_dir, 'models/Trawert/shared')
        for op, path in ((bpy.ops.sio_character.pick_model_path, {'filepath': 'D:/elsewhere/x.mdl'}),
                         (bpy.ops.sio_character.pick_material_dir, {'directory': game + 'materials/'})):
            with self.assertRaises(RuntimeError):
                op(**path)
        self.assertEqual(self.settings.material_dir, 'models/Trawert/shared')

    def test_game_root_sets_and_creates_the_sfm_content_root(self):
        sfm = Path(self.tmp.name) / 'SourceFilmmaker'
        (sfm / 'game' / 'usermod').mkdir(parents=True)
        self.settings.game_root = str(sfm / 'game' / 'usermod') + '\\'
        content = sfm / 'content' / 'usermod'
        self.assertEqual(Path(self.settings.content_root), content)
        self.assertTrue(self.settings.content_root.endswith(('\\', '/')))
        self.assertTrue(content.is_dir())

    def test_game_root_without_a_game_folder_keeps_the_content_root(self):
        self.settings.content_root = 'C:/keep/'
        self.settings.game_root = str(Path(self.tmp.name) / 'mods' / 'usermod')
        self.assertEqual(self.settings.content_root, 'C:/keep/')

    def test_new_scenes_compile_with_direct_export(self):
        self.assertEqual(bpy.data.scenes.new('fresh').sio_character.compiler, 'DIRECT')


if __name__ == '__main__':
    unittest.main()
