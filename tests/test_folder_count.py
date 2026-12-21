"""Vue liste : le nombre d'éléments d'un dossier suit Ctrl+H."""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus.backend.scanner import Rec  # noqa: E402
from odysseus.ui import views  # noqa: E402
from odysseus.ui.model import DirModel  # noqa: E402


class FolderCountTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in ("visible", ".secret"):
            open(os.path.join(tmp.name, name), "w").close()
        self.rec = Rec("dossier", tmp.name, True)
        self.model = DirModel()
        self.model.show_hidden = False
        self.model.all = [self.rec]
        self.pane = SimpleNamespace(model=self.model, mode="list")

    def request(self):
        # Exécuter le vrai comptage, choisir quand livrer son résultat.
        with patch.object(views, "pool_for") as pool:
            views.cell_text("size", self.rec, self.pane)
            pool.return_value.submit.assert_called_once()
            _, work, done = pool.return_value.submit.call_args.args
            n = work()
            return lambda: done(n)

    def test_toggle(self):
        self.model.items = [self.rec]
        changes = []
        self.model.get_item(0).connect("changed", lambda *_: changes.append(self.rec.get("count")))
        for i, (hidden, expected) in enumerate(((False, 1), (True, 2), (False, 1))):
            changes.clear()
            self.model.set_show_hidden(hidden)
            if i:
                self.assertIn(None, changes)
            self.request()()
            self.assertEqual(self.rec.get("count"), expected)

    def test_late_result(self):
        old = self.request()
        self.model.set_show_hidden(True)
        current = self.request()
        current()
        old()
        self.assertEqual(self.rec.get("count"), 2)
