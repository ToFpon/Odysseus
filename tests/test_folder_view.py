"""Vue propre à chaque dossier (réglage « folder_view », issue #50) : fichier views.json."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from odysseus.backend import folder_colors, folder_columns, folder_prefs, folder_sort, folder_view  # noqa: E402


class FolderViewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "views.json")
        self.patches = [mock.patch.object(folder_view, "PATH", path),
                        mock.patch.object(folder_view, "CONFIG_DIR", self.tmp.name)]
        for p in self.patches:
            p.start()
        folder_view.forget_cache()
        self.path = path

    def tearDown(self):
        for p in self.patches:
            p.stop()
        folder_view.forget_cache()
        self.tmp.cleanup()

    def test_save_and_reload(self):
        folder_view.save("/home/tof/Photos", "grid")
        folder_view.save("/home/tof/Documents", "list")
        folder_view.forget_cache()
        self.assertEqual(folder_view.get("/home/tof/Photos"), "grid")
        self.assertEqual(folder_view.get("/home/tof/Documents"), "list")
        self.assertIsNone(folder_view.get("/home/tof/Musique"))
        self.assertEqual(os.listdir(self.tmp.name), ["views.json"], "aucun temporaire laissé")

    def test_only_list_or_grid_and_local_paths(self):
        folder_view.save("/a", "columns")
        folder_view.save("smb://nas/partage", "grid")
        self.assertFalse(os.path.exists(self.path))

    def test_damaged_file_ignored(self):
        with open(self.path, "w") as fh:
            fh.write("{pas du json")
        self.assertIsNone(folder_view.get("/a"))
        folder_view.forget_cache()
        with open(self.path, "w") as fh:
            json.dump({"/a": "grid", "/b": "mosaïque", "/c": 3}, fh)
        self.assertEqual(folder_view.get("/a"), "grid")
        self.assertIsNone(folder_view.get("/b"))
        self.assertIsNone(folder_view.get("/c"))
        folder_view.forget_cache()
        with open(self.path, "w") as fh:
            json.dump(["/a"], fh)
        self.assertIsNone(folder_view.get("/a"))

    def test_limit_forgets_oldest(self):
        with mock.patch.object(folder_view, "LIMIT", 3):
            for name in ("a", "b", "c", "d"):
                folder_view.save("/" + name, "grid")
            folder_view.save("/b", "list")          # rechoisi : redevient le plus récent
            folder_view.save("/e", "grid")
        folder_view.forget_cache()
        self.assertIsNone(folder_view.get("/a"))
        self.assertIsNone(folder_view.get("/c"))
        self.assertEqual(folder_view.get("/b"), "list")
        self.assertEqual(folder_view.get("/e"), "grid")

    def test_non_utf8_name(self):
        name = os.fsdecode(b"/home/tof/caf\xe9")
        folder_view.save(name, "grid")
        folder_view.forget_cache()
        self.assertEqual(folder_view.get(name), "grid")

    def test_follows_renamed_folder(self):
        folder_view.save("/h/A", "grid")
        folder_view.save("/h/A/Photos", "list")
        folder_view.save("/h/Autre", "grid")
        with mock.patch.multiple(folder_sort, _fallback={"/h/A": {"key": "duration"}}, _fb_save=mock.DEFAULT) as so, \
                mock.patch.multiple(folder_columns, _fallback={"/h/A/Photos": {"visible": []}},
                                    _fb_save=mock.DEFAULT) as co, \
                mock.patch.multiple(folder_colors, _fallback={"/h/B": {}}, _fb_save=mock.DEFAULT) as fc:
            folder_prefs.follow([("/h/A", "/h/Neuf")])
            self.assertEqual(folder_sort._fallback, {"/h/Neuf": {"key": "duration"}})
            self.assertEqual(folder_columns._fallback, {"/h/Neuf/Photos": {"visible": []}})
            self.assertEqual([m["_fb_save"].called for m in (so, co, fc)], [True, True, False])
        folder_view.forget_cache()
        self.assertEqual([folder_view.get(p) for p in ("/h/A", "/h/Neuf", "/h/Neuf/Photos", "/h/Autre")],
                         [None, "grid", "list", "grid"])

    def test_rekey_swap_nested_and_merge(self):
        data = {"/A": 1, "/A/x": 2, "/B": 3}
        self.assertTrue(folder_prefs.rekey(data, [("/A", "/B"), ("/B", "/A")]))
        self.assertEqual(data, {"/B": 1, "/B/x": 2, "/A": 3})
        # parent et enfant renommés dans le même lot : destinations finales, la source la plus précise gagne
        data = {"/A/x/y": 1, "/A": 2}
        folder_prefs.rekey(data, [("/A", "/N"), ("/A/x", "/N/z")])
        self.assertEqual(data, {"/N/z/y": 1, "/N": 2})
        data = {"/A": 1, "/dest/A": 2}                    # fusion : la destination garde les siens
        folder_prefs.rekey(data, [("/A", "/dest/A")])
        self.assertEqual(data, {"/dest/A": 2})
        self.assertFalse(folder_prefs.rekey({"/Abc": 1}, [("/A", "/B")]))


if __name__ == "__main__":
    unittest.main()
