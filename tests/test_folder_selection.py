"""Tests de « Nouveau dossier contenant la sélection » (préfixe commun, menu, Ctrl+Z / Ctrl+Maj+Z)."""

import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus import i18n  # noqa: E402
from odysseus.backend import fileops  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402
from odysseus.ui import actions_files as af  # noqa: E402
from odysseus.ui import menus  # noqa: E402


def _rec(folder: str, name: str, is_dir: bool = False, with_path: bool = True):
    path = os.path.join(folder, name) if with_path else None
    return SimpleNamespace(
        name=name,
        path=path,
        uri=None if with_path else f"dav://example/{name}",
        is_dir=is_dir,
        is_executable=False,
        is_broken_link=False,
        content_type="inode/directory" if is_dir else "text/plain",
        extra=None,
    )


def _write(path: str, data: str = "x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _menu_actions(menu) -> list[tuple[str, str]]:
    out = []
    for i in range(menu.get_n_items()):
        label = menu.get_item_attribute_value(i, "label")
        action = menu.get_item_attribute_value(i, "action")
        if action is not None:
            out.append((label.get_string() if label is not None else "", action.get_string()))
        for link in ("section", "submenu"):
            sub = menu.get_item_link(i, link)
            if sub is not None:
                out.extend(_menu_actions(sub))
    return out


class _SyncManager:
    def __init__(self):
        self.current = None

    def submit(self, title, func, done):
        job = Job(title, func)
        self.current = job
        job.run_sync()
        done(job)
        return job


class _Sidebar:
    def refresh_trash_count(self):
        pass


class _DummyWin(af.FileActions):
    def __init__(self, pane=None):
        self.undo_stack = []
        self.redo_stack = []
        self.sidebar = _Sidebar()
        self.pane = pane
        self.asked = None
        self.selected_after = []

    def is_dual(self):
        return False

    def is_admin(self):
        return False

    def lookup_action(self, _name):
        return None

    def all_panes(self):
        return [self.pane] if self.pane is not None else []

    def _watch_progress(self, _job):
        pass

    def _ask_conflict(self, _conflict):
        return ("rename", True)

    def ask_name(self, heading, initial, action, callback, folder="", select_stem=True, **_kw):
        self.asked = (heading, initial, action, folder, select_stem, callback)


class FolderSelectionTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="odysseus-foldersel-")
        self.mgr = _SyncManager()
        self.log = []
        self._saved = (af.manager, af.toast, af.alert, af.finished_toast)
        af.manager = self.mgr
        af.toast = lambda _w, msg, *a, **k: self.log.append(("toast", msg))
        af.alert = lambda _w, title, text="", **k: self.log.append(("alert", title, text))
        af.finished_toast = lambda _w, job, _msg: self.log.append(("finished", job.state))

    def tearDown(self):
        af.manager, af.toast, af.alert, af.finished_toast = self._saved
        shutil.rmtree(self.d, ignore_errors=True)

    def _pane(self, recs, mode="fs", folder=None):
        loc = self.d if folder is None else folder
        return SimpleNamespace(
            mode=mode,
            location=loc,
            view_mode="list",
            miller=None,
            model=SimpleNamespace(loading=False, items=list(recs), _monitor=object()),
            current_dir=lambda: loc,
            selected_recs=lambda: list(recs),
            select_soon=lambda names, _delay=300: self.log.append(("select", list(names))),
            place_since=lambda _since: loc,
            follow_move=lambda old, new, _place="": self.log.append(("follow", old, new)),
            open=lambda target, **_kw: self.log.append(("open", target)),
        )

    def test_redo_only_what_was_undone(self):
        """Ctrl+Z en partie refusé puis Ctrl+Maj+Z : le nouveau document au nom repris n'est pas emporté."""
        a, b = os.path.join(self.d, "A"), os.path.join(self.d, "B")
        os.makedirs(b)
        for n in ("un", "deux"):
            _write(f"{a}/{n}", n)
        win = _DummyWin(self._pane([]))
        win.run_transfer([f"{a}/un", f"{a}/deux"], b, move=True)
        os.rename(f"{b}/deux", f"{b}/renommé")
        _write(f"{a}/deux", "tout autre chose")
        win.undo()
        self.assertEqual(_read(f"{a}/un"), "un")
        self.assertEqual(win.redo_stack, [("move", [(f"{a}/un", f"{b}/un")])])
        win.redo()
        self.assertEqual((_read(f"{a}/deux"), _read(f"{b}/un")), ("tout autre chose", "un"))
        self.assertFalse(os.path.exists(f"{b}/deux"))
        # rien n'a pu être annulé : rien à rétablir
        _write(f"{a}/un", "autre")
        win.undo()
        self.assertFalse(win._can_redo())
        self.assertEqual(win.redo_stack, [])

    def _ab(self, *names):
        a, b = os.path.join(self.d, "A"), os.path.join(self.d, "B")
        for p in (a, b):                 # essai précédent d'un subTest raté
            shutil.rmtree(p, ignore_errors=True)
        os.makedirs(b)
        for n in names:
            _write(f"{a}/{n}", n)
        return a, b, _DummyWin(self._pane([]))

    def test_undo_and_redo_leave_foreign_documents(self):
        """Le nom a été repris par un autre document (l'original renommé à côté) : il ne bouge pas."""
        a, b, win = self._ab("doc")
        win.run_transfer([f"{a}/doc"], b, move=True)
        os.rename(f"{b}/doc", f"{b}/archive")
        _write(f"{b}/doc", "étranger")
        win.undo()
        self.assertEqual((_read(f"{b}/doc"), _read(f"{b}/archive"), os.listdir(a)), ("étranger", "doc", []))
        self.assertTrue(any(e[0] == "alert" for e in self.log))
        self.assertFalse(win._can_redo())
        # dans l'autre sens
        os.rename(f"{b}/archive", f"{a}/doc")
        os.remove(f"{b}/doc")
        win.run_transfer([f"{a}/doc"], b, move=True)
        win.undo()
        os.rename(f"{a}/doc", f"{a}/archive")
        _write(f"{a}/doc", "étranger")
        win.redo()
        self.assertEqual((_read(f"{a}/doc"), _read(f"{a}/archive"), os.listdir(b)), ("étranger", "doc", []))

    def test_undo_follows_a_saved_document(self):
        """Enregistré depuis par un éditeur (nouveau fichier renommé, copie « ~ ») : c'est toujours le même."""
        a, b, win = self._ab("doc")
        win.run_transfer([f"{a}/doc"], b, move=True)
        os.link(f"{b}/doc", f"{b}/doc~")
        _write(f"{b}/.tmp", "V2")
        os.replace(f"{b}/.tmp", f"{b}/doc")
        win.undo()
        self.assertEqual(_read(f"{a}/doc"), "V2")

    def test_other_undos_leave_foreign_elements(self):
        """Même règle pour renommer, renommer en lot et copier."""
        a, b, win = self._ab("doc")
        new = fileops.rename(f"{a}/doc", "lettre")
        for entry in (("rename", f"{a}/doc", fileops.placed(new)),
                      ("batch-rename", [(f"{a}/doc", fileops.placed(new))]),
                      ("copy", [fileops.placed(new)]), ("create", [fileops.placed(new)])):
            win.undo_stack = [entry]
            win.redo_stack = []
            os.rename(new, f"{a}/archive")
            _write(new, "étranger")
            with mock.patch.object(fileops, "trash", side_effect=AssertionError("mis à la corbeille")):
                win.undo()
            self.assertEqual((_read(new), sorted(os.listdir(a))), ("étranger", ["archive", "lettre"]), entry[0])
            self.assertFalse(win._can_redo(), entry[0])
            os.replace(f"{a}/archive", new)

    def test_undo_merge_gives_folder_back(self):
        """Fusion : le dossier source retiré revient avec ses droits et sa date, rétablir le retire de nouveau."""
        umask = os.umask(0o022)
        self.addCleanup(os.umask, umask)
        a, b, win = self._ab("Privé/doc", "Privé/sous/x")
        os.makedirs(f"{b}/Privé/sous")
        for d, mode in ((f"{a}/Privé/sous", 0o500), (f"{a}/Privé", 0o700), (f"{b}/Privé", 0o755)):
            os.chmod(d, mode)
            os.utime(d, ns=(10**18, 10**18))
        os.chmod(f"{a}/Privé/sous", 0o750)
        win._ask_conflict = lambda c: ("merge", True)
        for _turn in range(2):
            win.run_transfer([f"{a}/Privé"], b, move=True) if not win.redo_stack else win.redo()
            self.assertEqual(os.listdir(a), [])
            self.assertEqual((_read(f"{b}/Privé/doc"), _read(f"{b}/Privé/sous/x")), ("Privé/doc", "Privé/sous/x"))
            win.undo()
            self.assertEqual((_read(f"{a}/Privé/doc"), _read(f"{a}/Privé/sous/x")), ("Privé/doc", "Privé/sous/x"))
            got = [(os.stat(d).st_mode & 0o777, os.stat(d).st_mtime_ns) for d in (f"{a}/Privé", f"{a}/Privé/sous")]
            self.assertEqual(got, [(0o700, 10**18), (0o750, 10**18)])
            self.assertEqual(os.stat(f"{b}/Privé").st_mode & 0o777, 0o755)
            self.assertEqual(os.listdir(f"{b}/Privé"), ["sous"])

    def _merged(self, *names):
        """A/P fusionné dans B/P (0700), puis annulé si names ne contient pas « garder »."""
        a, b, win = self._ab(*(f"P/{n}" for n in names))
        os.makedirs(f"{a}/P", exist_ok=True)
        os.makedirs(f"{b}/P")
        os.chmod(f"{b}/P", 0o700)
        win._ask_conflict = lambda c: ("merge", True)
        win.run_transfer([f"{a}/P"], b, move=True)
        self.assertEqual(os.listdir(a), [])
        return a, b, win

    def test_redo_merge_only_into_the_same_folder(self):
        """Dossier de destination renommé (et remplacé) depuis : rien n'y est versé, rien n'est recréé."""
        for foreign in (False, True):
            a, b, win = self._merged("doc")
            win.undo()
            os.rename(f"{b}/P", f"{b}/archive")
            if foreign:
                _write(f"{b}/P/tiers", "x")
            win.redo()
            self.assertEqual(_read(f"{a}/P/doc"), "P/doc")
            self.assertEqual(sorted(os.listdir(b)), ["P", "archive"] if foreign else ["archive"])
            if foreign:
                self.assertEqual(os.listdir(f"{b}/P"), ["tiers"])
            self.assertEqual(win.undo_stack, [])
            shutil.rmtree(a), shutil.rmtree(b)

    def _two_homonyms(self, dest):
        a, b = os.path.join(self.d, "A"), os.path.join(self.d, "B")
        _write(f"{a}/P/document", "d")
        _write(f"{b}/P/photo", "p")
        os.makedirs(dest, exist_ok=True)
        win = _DummyWin(self._pane([]))
        return a, b, win

    def test_two_folders_with_the_same_name(self):
        """A/P et B/P ensemble vers C : le second se verse dans le premier. Annuler rend à chacun le sien."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        for case, dest in (("libre", f"{self.d}/C"), ("déjà là", f"{self.d}/D"), ("autre disque", other)):
            for skip in (False, True):
                with self.subTest(case=case, skip=skip):
                    a, b, win = self._two_homonyms(dest)
                    if case == "déjà là":
                        os.makedirs(f"{dest}/P")
                    if skip:
                        _write(f"{b}/P/document", "b")
                    win._ask_conflict = lambda c: ("merge" if c.src_is_dir else "skip", False)
                    win.run_transfer([f"{a}/P", f"{b}/P"], dest, move=True)
                    there = sorted(os.listdir(f"{dest}/P"))
                    self.assertEqual(there, ["document", "photo"])
                    for _turn in range(2):
                        win.undo()
                        self.assertEqual((os.listdir(f"{a}/P"), _read(f"{b}/P/photo"), _read(f"{b}/P/document")),
                                         (["document"], "p", "b" if skip else None))
                        self.assertEqual(os.listdir(dest), ["P"] if case == "déjà là" else [])
                        win.redo()
                        self.assertEqual(sorted(os.listdir(f"{dest}/P")), there)
                        self.assertEqual((os.listdir(a), os.listdir(b)), ([], ["P"] if skip else []))
                    self.assertFalse([e for e in self.log if e[0] == "alert"])
                    for d in (a, b, f"{dest}/P"):
                        shutil.rmtree(d)

    def test_undo_remakes_every_private_parent(self):
        a, b, win = self._ab("Privé/sous/doc")
        os.chmod(f"{a}/Privé", 0o700)
        os.chmod(f"{a}/Privé/sous", 0o755)
        win.run_transfer([f"{a}/Privé/sous/doc"], b, move=True)
        os.rmdir(f"{a}/Privé/sous"), os.rmdir(f"{a}/Privé")
        win.undo()
        self.assertEqual(_read(f"{a}/Privé/sous/doc"), "Privé/sous/doc")
        self.assertEqual([os.stat(f"{a}/{d}").st_mode & 0o777 for d in ("Privé", "Privé/sous")], [0o700, 0o755])

    def test_partial_merge_only_between_the_same_folders(self):
        """Fusion avec un conflit ignoré : le dossier source reste, les deux dossiers sont surveillés pareil."""
        for back in (True, False):
            a, b, win = self._ab("P/même", "P/un", "P/Sous/x")
            _write(f"{b}/P/même", "à moi")
            os.makedirs(f"{b}/P/Sous")
            win._ask_conflict = lambda c: ("merge" if c.src_is_dir else "skip", False)
            win.run_transfer([f"{a}/P"], b, move=True)
            self.assertEqual(os.listdir(f"{a}/P"), ["même"])
            if not back:
                win.undo()
            where = a if back else b                 # le dossier où ça doit retourner
            os.rename(f"{where}/P", f"{where}/archive")
            os.makedirs(f"{where}/P")
            self.log.clear()
            win.undo() if back else win.redo()
            self.assertEqual(os.listdir(f"{where}/P"), [])
            left = b if back else a
            self.assertEqual((_read(f"{left}/P/un"), _read(f"{left}/P/Sous/x")), ("P/un", "P/Sous/x"))
            self.assertTrue([e for e in self.log if e[0] == "alert"])
            shutil.rmtree(a), shutil.rmtree(b)

    def test_folder_and_its_content_selected(self):
        """Un élément et son dossier choisis ensemble (résultats de recherche) : il part avec lui, une seule fois,
        quel que soit l'ordre et même vers un autre disque."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        for dest in (f"{self.d}/B", other):
            for order in (1, -1):
                with self.subTest(dest=dest, order=order):
                    a, win = f"{self.d}/A", _DummyWin(self._pane([]))
                    os.makedirs(dest, exist_ok=True)
                    _write(f"{a}/P/sous/photo", "p"), _write(f"{a}/P/doc", "d")
                    win.run_transfer([f"{a}/P", f"{a}/P/sous/photo", f"{a}/P/sous"][::order], dest, move=True)
                    for _turn in range(2):
                        self.assertEqual((os.listdir(a), os.listdir(dest)), ([], ["P"]))
                        self.assertEqual(sorted(os.listdir(f"{dest}/P")), ["doc", "sous"])
                        win.undo()
                        self.assertEqual((_read(f"{a}/P/sous/photo"), _read(f"{a}/P/doc"), os.listdir(dest)),
                                         ("p", "d", []))
                        win.redo()
                    self.assertFalse([e for e in self.log if e[0] == "alert"])
                    shutil.rmtree(f"{dest}/P")

    def test_content_moved_when_its_folder_stays(self):
        """Le dossier est déjà à destination : son contenu choisi, lui, y monte."""
        a, _b, win = self._ab("P/photo")
        win.run_transfer([f"{a}/P", f"{a}/P/photo"], a, move=True)
        self.assertEqual((sorted(os.listdir(a)), os.listdir(f"{a}/P")), (["P", "photo"], []))

    def test_undo_keeps_folder_holding_what_could_not_return(self):
        """La photo de B ne peut pas revenir : le dossier de A, qui la contient, ne l'emporte pas chez lui."""
        for partial in (False, True):
            dest = f"{self.d}/C"
            a, b, win = self._two_homonyms(dest)
            if partial:
                _write(f"{b}/P/document", "b")
            win._ask_conflict = lambda c: ("merge" if c.src_is_dir else "skip", False)
            win.run_transfer([f"{a}/P", f"{b}/P"], dest, move=True)
            _write(f"{b}/P/photo" if partial else f"{b}/P/autre", "étranger")
            win.undo()
            self.assertEqual((os.listdir(a), sorted(os.listdir(f"{dest}/P"))), ([], ["document", "photo"]))
            self.assertEqual(_read(f"{dest}/P/photo"), "p")
            self.assertTrue([e for e in self.log if e[0] == "alert"])
            for d in (a, b, dest):
                shutil.rmtree(d)

    def _prefs(self, *folders):
        """Signets (nom = dossier parent) et tri sur ces dossiers, dans des fichiers jetables."""
        from odysseus.backend import bookmarks, folder_columns, folder_sort, folder_view
        path = f"{self.d}/bookmarks"
        with open(path, "w") as fh:
            fh.writelines(f"{bookmarks.to_uri(f)} {os.path.basename(os.path.dirname(f))}\n" for f in folders)
        sort = {f: {"key": "size", "reverse": i} for i, f in enumerate(folders)}
        view, cols = dict(sort), dict(sort)
        for p in (mock.patch.object(folder_view, "_cache", view),
                  mock.patch.object(folder_view, "_write", lambda data: None),
                  mock.patch.object(folder_columns, "_fallback", cols),
                  mock.patch.object(folder_columns, "FALLBACK", f"{self.d}/columns.json"),
                  mock.patch.object(bookmarks, "BOOKMARKS_FILE", path),
                  mock.patch.object(folder_sort, "_fallback", sort),
                  mock.patch.object(folder_sort, "FALLBACK", f"{self.d}/sort.json")):
            p.start()
            self.addCleanup(p.stop)

        def state():
            return ([(b.path, b.label) for b in bookmarks.load(path)], {k: v["reverse"] for k, v in sort.items()})
        self.others = lambda: (view, cols)
        self.sort = sort
        return state

    def test_marks_return_to_their_own_folder(self):
        """A/P et B/P fusionnés dans C : à l'annulation, chaque signet et chaque tri retrouve SON dossier."""
        dest = f"{self.d}/C"
        for there in (False, True):
            for marked in ("AB", "B", "A", "BA"):
                with self.subTest(there=there, marked=marked):
                    a, b, win = self._two_homonyms(dest)
                    if there:
                        os.makedirs(f"{dest}/P")
                    state = self._prefs(*(f"{self.d}/{x}/P" for x in marked))
                    before = state()
                    win._ask_conflict = lambda c: ("merge", False)
                    win.run_transfer([f"{a}/P", f"{b}/P"], dest, move=True)
                    for _turn in range(2):
                        marks, sort = state()
                        self.assertEqual(([p for p, _l in marks], list(sort)), ([f"{dest}/P"], [f"{dest}/P"]))
                        win.undo()
                        marks, sort = state()
                        self.assertEqual((sorted(marks), sort), (sorted(before[0]), before[1]))
                        win.redo()
                    for d in (a, b, dest):
                        shutil.rmtree(d)

    def test_marks_of_a_simple_merge(self):
        """Dossier fusionné (vide compris) : son signet revient avec lui ; celui de la destination ne bouge pas."""
        for names in ((), ("doc",)):
            for both in (False, True):
                a, b, win = self._ab(*(f"P/{n}" for n in names))
                os.makedirs(f"{a}/P", exist_ok=True)
                os.makedirs(f"{b}/P")
                state = self._prefs(*([f"{a}/P", f"{b}/P"] if both else [f"{a}/P"]))
                before = state()
                win._ask_conflict = lambda c: ("merge", False)
                win.run_transfer([f"{a}/P"], b, move=True)
                self.assertEqual([p for p, _l in state()[0]], [f"{b}/P"])
                win.undo()
                self.assertEqual(state(), before)
                win.redo()
                from odysseus.backend import bookmarks
                bookmarks.save([], bookmarks.BOOKMARKS_FILE)
                win.undo()                       # signet retiré entre-temps par l'utilisateur : pas ressuscité
                self.assertEqual([p for p, _l in state()[0] if p == f"{a}/P"], [f"{a}/P"] if both else [])
                shutil.rmtree(a), shutil.rmtree(b)

    def test_undo_does_not_turn_a_link_into_a_folder(self):
        """Déplacé à travers un lien symbolique supprimé depuis : pas de vrai dossier 0777 à la place du lien."""
        for inner in ("document", "sous/document"):
            a, b, win = self._ab(f"Privé/{inner}")
            os.chmod(f"{a}/Privé", 0o700)
            os.symlink("Privé", f"{a}/Alias")
            win.run_transfer([f"{a}/Alias/{inner}"], b, move=True)
            os.unlink(f"{a}/Alias")
            if "/" in inner:
                os.rmdir(f"{a}/Privé/sous")
            win.undo()
            self.assertEqual((os.listdir(a), os.listdir(b)), (["Privé"], ["document"]))
            self.assertIn("Alias", str([e for e in self.log if e[0] == "alert"]))
            shutil.rmtree(a), shutil.rmtree(b)

    def _alerts(self):
        return [e for e in self.log if e[0] == "alert"]

    def test_undo_and_redo_refuse_a_redirected_link(self):
        """Lien qui mène ailleurs depuis : rien n'est posé dans le nouveau dossier visé."""
        for inner in ("document", "sous/document"):
            for way in ("undo", "redo"):
                with self.subTest(inner=inner, way=way):
                    a, b, win = self._ab(f"Privé/{inner}")
                    os.makedirs(f"{a}/Autre/sous")
                    os.symlink("Privé", f"{a}/Alias")
                    link, sub = f"{a}/Alias/{inner}", os.path.dirname(f"{a}/Alias/{inner}")
                    if way == "undo":
                        win.run_transfer([link], b, move=True)
                    else:
                        os.rename(f"{a}/Privé/{inner}", f"{b}/document")
                        win.run_transfer([f"{b}/document"], sub, move=True)
                        win.undo()
                    os.unlink(f"{a}/Alias")
                    os.symlink("Autre", f"{a}/Alias")
                    getattr(win, way)()
                    self.assertEqual(os.listdir(b), ["document"])
                    self.assertEqual(os.listdir(f"{a}/Autre/sous") + os.listdir(f"{a}/Autre"), ["sous"])
                    self.assertIn("Alias", str(self._alerts()))
                    self.log.clear()
                    shutil.rmtree(a), shutil.rmtree(b)

    def test_undo_through_a_link_still_right(self):
        """Lien refait à l'identique, ou suivi du dossier visé renommé : c'est toujours le même dossier."""
        for renamed in (False, True):
            a, b, win = self._ab("Privé/document")
            os.symlink("Privé", f"{a}/Alias")
            win.run_transfer([f"{a}/Alias/document"], b, move=True)
            os.unlink(f"{a}/Alias")
            if renamed:
                os.rename(f"{a}/Privé", f"{a}/Archive")
            os.symlink("Archive" if renamed else "Privé", f"{a}/Alias")
            win.undo()
            self.assertEqual((_read(f"{a}/Alias/document"), os.listdir(b), self._alerts()), ("Privé/document", [], []))
            shutil.rmtree(a), shutil.rmtree(b)

    def test_undo_sees_the_target_of_a_link_replaced(self):
        """Lien intact, mais le dossier qu'il vise a été remplacé : le nouveau document n'est pas le nôtre."""
        for redo in (False, True):
            with self.subTest(redo=redo):
                a, b, win = self._ab("Privé/x")
                os.symlink("Privé", f"{a}/Alias")
                if redo:
                    _write(f"{a}/Privé/document", "original")
                    win.run_transfer([f"{a}/Alias/document"], b, move=True)
                    win.undo()
                else:
                    _write(f"{b}/document", "original")
                    win.run_transfer([f"{b}/document"], f"{a}/Alias", move=True)
                os.rename(f"{a}/Privé", f"{a}/Archive")
                _write(f"{a}/Privé/document", "étranger")
                win.redo() if redo else win.undo()
                self.assertEqual((_read(f"{a}/Archive/document"), _read(f"{a}/Privé/document"), os.listdir(b)),
                                 ("original", "étranger", []))
                self.assertTrue(self._alerts())
                self.log.clear()
                shutil.rmtree(a), shutil.rmtree(b)

    def test_undo_through_a_link_sent_to_another_disk(self):
        """Autre numéro de périphérique : pas un « disque remonté », le lien mène ailleurs."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        a, b, win = self._ab("Privé/x")
        os.symlink("Privé", f"{a}/Alias")
        _write(f"{b}/document", "original"), _write(f"{other}/document", "étranger")
        win.run_transfer([f"{b}/document"], f"{a}/Alias", move=True)
        os.unlink(f"{a}/Alias")
        os.symlink(other, f"{a}/Alias")
        win.undo()
        self.assertEqual((_read(f"{other}/document"), _read(f"{a}/Privé/document"), os.listdir(b)),
                         ("étranger", "original", []))
        self.assertTrue(self._alerts())

    def test_return_folder_replaced(self):
        """Ctrl+Z et Rétablir ne remettent un élément que dans le dossier qu'il a quitté : remplacé par un autre du
        même nom (derrière un lien intact ou non), ou devenu un lien vers ailleurs, refus ; le même, déplacé avec un
        lien laissé à sa place : accepté."""
        for way in ("undo", "redo"):
            for through in ("Alias", "Privé"):
                for inner in ("", "sous/"):
                    for now in ("dossier", "lien", "le même"):
                        with self.subTest(way=way, through=through, inner=inner, now=now):
                            a, b, win = self._ab(f"Privé/{inner}x")
                            os.symlink("Privé", f"{a}/Alias")
                            folder = f"{a}/{through}/{inner}".rstrip("/")
                            if way == "undo":
                                _write(f"{folder}/document", "d")
                                win.run_transfer([f"{folder}/document"], b, move=True)
                            else:
                                _write(f"{b}/document", "d")
                                win.run_transfer([f"{b}/document"], folder, move=True)
                                win.undo()
                            self.log.clear()
                            os.rename(f"{a}/Privé", f"{a}/Archive")
                            _write(f"{a}/Autre/{inner}y", "étranger")
                            if now == "dossier":
                                _write(f"{a}/Privé/{inner}y", "étranger")
                            else:
                                os.symlink("Autre" if now == "lien" else "Archive", f"{a}/Privé")
                            getattr(win, way)()
                            if now == "le même":
                                self.assertEqual((_read(f"{a}/Archive/{inner}document"), self._alerts()), ("d", []))
                            else:
                                self.assertEqual(os.listdir(b), ["document"])
                                self.assertEqual(os.listdir(folder), ["y"])
                                self.assertIn(through, self._alerts()[0][2])
                                self.assertEqual(win.undo_stack + win.redo_stack, [])
                            shutil.rmtree(a), shutil.rmtree(b)

    def test_undo_brings_back_the_rest(self):
        """Un seul des dossiers d'origine a été remplacé : ce qui en vient reste en place, expliqué, le reste revient."""
        a, b, win = self._ab("P/un", "P/deux", "P/trois", "autre")
        win.run_transfer([f"{a}/P/un", f"{a}/P/deux", f"{a}/autre", f"{a}/P/trois"], b, move=True)
        os.rename(f"{a}/P", f"{a}/Archive")
        os.mkdir(f"{a}/P")
        win.undo()
        self.assertEqual((sorted(os.listdir(b)), _read(f"{a}/autre")), (["deux", "trois", "un"], "autre"))
        lines = self._alerts()[0][2].splitlines()
        self.assertEqual([line.split(" : ")[0] for line in lines], ["trois", "deux", "un"])
        self.assertEqual(win.redo_stack, [("move", [(f"{a}/autre", f"{b}/autre")])])

    def test_undo_not_under_an_unmounted_disk(self):
        """Disque démonté entre-temps : rien n'est écrit dans le point de montage vide, où le disque le cacherait."""
        a, b, win = self._ab("Disque/sous/document", "Disque/racine")
        win.run_transfer([f"{a}/Disque/sous/document"], b, move=True)
        win.run_transfer([f"{a}/Disque/racine"], b, move=True)
        os.rename(f"{a}/Disque", f"{self.d}/débranché")          # démonté : il reste le dossier vide d'origine
        os.mkdir(f"{a}/Disque")
        win.undo(), win.undo()
        self.assertEqual((os.listdir(f"{a}/Disque"), sorted(os.listdir(b))), ([], ["document", "racine"]))
        self.assertEqual(len(self._alerts()), 2)

    def test_another_disk_at_the_same_place(self):
        """Deux disques de sauvegarde du même nom, échangés : même st_dev, mêmes premiers inodes, et pourtant rien n'est
        remis sur l'autre, ni repris dessus."""
        a, b, win = self._ab("Disque/document", "x")
        win.run_transfer([f"{a}/Disque/document"], b, move=True)
        win.run_transfer([f"{a}/x"], f"{a}/Disque", move=True)
        real = os.statvfs
        with mock.patch.object(os, "statvfs", lambda p: SimpleNamespace(f_fsid=real(p).f_fsid + ("/Disque" in p))):
            win.undo(), win.undo()
        self.assertEqual((os.listdir(f"{a}/Disque"), os.listdir(b)), (["x"], ["document"]))
        self.assertEqual(len(self._alerts()), 2)

    def test_folder_that_went_to_a_disk_without_identities(self):
        """Un dossier passé par une clé FAT en revient sans fiche : l'annulation d'avant y remet quand même ses
        documents."""
        key = tempfile.mkdtemp(prefix="Clé", dir="/dev/shm")
        self.addCleanup(shutil.rmtree, key, True)
        trust = fileops._trust
        with mock.patch.object(fileops, "_trust", lambda p: "loose" if "/Clé" in p else trust(p)):
            a, b, win = self._ab("D/document", "D/reste")
            win.run_transfer([f"{a}/D/document"], b, move=True)
            win.run_transfer([f"{a}/D"], key, move=True)
            for _turn in range(2):
                win.undo(), win.undo()
                self.assertEqual((sorted(os.listdir(f"{a}/D")), os.listdir(b), os.listdir(key)),
                                 (["document", "reste"], [], []))
                win.redo(), win.redo()
                self.assertEqual((_read(f"{key}/D/reste"), _read(f"{b}/document")), ("D/reste", "D/document"))
        self.assertEqual(self._alerts(), [])

    def test_link_to_a_disk_without_identities(self):
        """Lien vers une clé FAT : les inodes n'y sont pas sûrs, son chemin réel suffit à voir qu'il a été redirigé."""
        with mock.patch.object(fileops, "_trust", lambda p: "loose" if "/Clé" in p or "/Autre" in p else "firm"):
            a, b, win = self._ab("Clé/document")
            os.mkdir(f"{a}/Autre")
            os.symlink("Clé", f"{a}/Alias")
            win.run_transfer([f"{a}/Alias/document"], b, move=True)
            win.undo()
            self.assertEqual((_read(f"{a}/Clé/document"), self._alerts()), ("Clé/document", []))
            win.redo()
            os.unlink(f"{a}/Alias")
            os.symlink("Autre", f"{a}/Alias")
            win.undo()
            self.assertEqual((os.listdir(f"{a}/Autre"), os.listdir(b)), ([], ["document"]))
            self.assertIn("Alias", self._alerts()[0][2])

    def test_new_document_where_ours_was(self):
        """A -> B, puis B -> C (ou supprimé) par Odysseus, et un nouveau document du même nom en B : le premier Ctrl+Z est
        refusé (nom pris), le second ne doit pas emporter le nouveau à la place du nôtre. Rouvert et enregistré, puis
        renommé, déplacé et ramené avec son dossier : c'est toujours lui."""
        for then in ("déplacé", "supprimé"):
            with self.subTest(then=then):
                a, b, win = self._ab("x")
                win.run_transfer([f"{a}/x"], b, move=True)
                os.mkdir(f"{self.d}/C")
                if then == "déplacé":
                    win.run_transfer([f"{b}/x"], f"{self.d}/C", move=True)
                else:
                    fileops.delete(Job("suppression", lambda j: None), [f"{b}/x"])
                _write(f"{b}/x", "nouveau")
                while win.undo_stack:
                    win.undo()
                self.assertEqual((os.listdir(a), _read(f"{b}/x")), ([], "nouveau"))
                self.assertEqual(os.listdir(f"{self.d}/C"), ["x"] if then == "déplacé" else [])
                self.assertEqual(len(self._alerts()), 2 if then == "déplacé" else 1)
                self.log.clear()
                shutil.rmtree(f"{self.d}/C")
        a, b, win = self._ab("x")
        win.run_transfer([f"{a}/x"], b, move=True)
        os.mkdir(f"{self.d}/C")
        win.run_transfer([b], f"{self.d}/C", move=True)
        win.run_transfer([f"{self.d}/C/B/x"], f"{self.d}/C", move=True)
        win.undo(), win.undo()
        _write(f"{b}/.x.tmp", "enregistré")
        os.replace(f"{b}/.x.tmp", f"{b}/x")
        win.undo()
        self.assertEqual((_read(f"{a}/x"), self._alerts()), ("enregistré", []))

    def test_saved_document_moved_twice(self):
        """Z -> A -> B, enregistré par un éditeur en B (ou en A, au retour) : ses deux déplacements s'annulent et se
        rétablissent."""
        for where in ("B", "A"):
            with self.subTest(where=where):
                a, b, win = self._ab()
                os.mkdir(a), _write(f"{self.d}/Z/x", "x")
                win.run_transfer([f"{self.d}/Z/x"], a, move=True)
                win.run_transfer([f"{a}/x"], b, move=True)
                if where == "A":
                    win.undo()
                _write(f"{self.d}/{where}/.x.tmp", "enregistré")
                os.replace(f"{self.d}/{where}/.x.tmp", f"{self.d}/{where}/x")
                for _turn in range(2):
                    while win.undo_stack:
                        win.undo()
                    self.assertEqual((_read(f"{self.d}/Z/x"), os.listdir(a), os.listdir(b)), ("enregistré", [], []))
                    while win.redo_stack:
                        win.redo()
                    self.assertEqual((_read(f"{b}/x"), len(win.undo_stack)), ("enregistré", 2))
                self.assertEqual(self._alerts(), [])

    def test_inode_given_to_another_after_a_save(self):
        """Un éditeur enregistre nos documents : l'inode qu'il libère est aussitôt redonné, au suivant qu'on déplace ou qu'il
        enregistre. Ils restent distincts, et reviennent tous (refusés, avant : « l'original est encore à côté »)."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        names = ["un", "deux", "trois"]
        for together, saved in ((True, names), (True, names[::-1]), (False, names)):
            with self.subTest(together=together, saved=saved):
                for n in names:
                    _write(f"{other}/{n}", n)
                _a, b, win = self._ab()
                if together:
                    win.run_transfer([f"{other}/{n}" for n in names], b, move=True)
                for n in saved:
                    if not together:
                        win.run_transfer([f"{other}/{n}"], b, move=True)
                    _write(f"{b}/.tmp", f"{n} enregistré")          # ext4 redonne vraiment l'inode du précédent
                    os.replace(f"{b}/.tmp", f"{b}/{n}")
                while win.undo_stack:
                    win.undo()
                self.assertEqual({n: _read(f"{other}/{n}") for n in os.listdir(other)},
                                 {n: f"{n} enregistré" for n in names})
                self.assertEqual(self._alerts(), [])

    def test_undo_follows_a_document_saved_through_a_link(self):
        """Enregistré par un éditeur (écrit puis renommé) : toujours notre document."""
        a, b, win = self._ab("Privé/x")
        os.symlink("Privé", f"{a}/Alias")
        _write(f"{b}/document", "un")
        win.run_transfer([f"{b}/document"], f"{a}/Alias", move=True)
        _write(f"{a}/Privé/tmp", "deux")
        os.replace(f"{a}/Privé/tmp", f"{a}/Privé/document")
        win.undo()
        self.assertEqual((_read(f"{b}/document"), self._alerts()), ("deux", []))

    def test_link_and_what_it_leads_to(self):
        """Un lien et un fichier choisi À TRAVERS lui, dans les deux ordres, même disque ou non. Aussi quand le lien
        voyage avec le dossier où il est rangé."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        for dest in (f"{self.d}/B", other):
            for order in (1, -1):
                for through in ("Dossier/Alias", "Porte", "Dossier/plus loin/Alias"):
                    with self.subTest(dest=dest, order=order, through=through):
                        a, win = f"{self.d}/A", _DummyWin(self._pane([]))
                        os.makedirs(dest, exist_ok=True)
                        _write(f"{a}/Privé/document", "d"), _write(f"{a}/Dossier/plus loin/x", "x")
                        os.symlink("../Privé", f"{a}/Dossier/Alias")
                        os.symlink("../../Privé", f"{a}/Dossier/plus loin/Alias")
                        os.symlink("Dossier/../Privé", f"{a}/Porte")      # n'est pas choisi, mais passe par Dossier
                        win.run_transfer([f"{a}/Dossier", f"{a}/{through}/document"][::order], dest, move=True)
                        for _turn in range(2):
                            self.assertEqual((sorted(os.listdir(a)), os.listdir(f"{a}/Privé")), (["Porte", "Privé"], []))
                            self.assertEqual(sorted(os.listdir(dest)), ["Dossier", "document"])
                            win.undo()
                            self.assertEqual((_read(f"{a}/Privé/document"), os.listdir(dest)), ("d", []))
                            self.assertEqual(_read(f"{a}/Dossier/plus loin/x"), "x")
                            win.redo()
                        self.assertEqual(self._alerts(), [])
                        shutil.rmtree(a), shutil.rmtree(dest)
                for through in ("Alias", "Détour"):         # Détour -> Alias -> Privé
                    with self.subTest(dest=dest, order=order, through=through):
                        a, win = f"{self.d}/A", _DummyWin(self._pane([]))
                        os.makedirs(dest, exist_ok=True)
                        _write(f"{a}/Privé/document", "d"), _write(f"{a}/Privé/D/photo", "p")
                        _write(f"{dest}/D/déjà", "x")
                        os.symlink("Privé", f"{a}/Alias"), os.symlink("Alias", f"{a}/Détour")
                        win._ask_conflict = lambda c: ("merge", False)
                        win.run_transfer([f"{a}/Alias", f"{a}/{through}/document", f"{a}/{through}/D"][::order],
                                         dest, move=True)
                        for _turn in range(2):
                            self.assertEqual(sorted(os.listdir(a)), ["Détour", "Privé"])
                            self.assertEqual(os.listdir(f"{a}/Privé"), [])
                            self.assertEqual(sorted(os.listdir(dest)), ["Alias", "D", "document"])
                            win.undo()
                            self.assertEqual((_read(f"{a}/Alias/document"), _read(f"{a}/Alias/D/photo")), ("d", "p"))
                            self.assertEqual((os.listdir(dest), os.listdir(f"{dest}/D")), (["D"], ["déjà"]))
                            win.redo()
                        self.assertEqual(self._alerts(), [])
                        shutil.rmtree(a), shutil.rmtree(dest)

    def test_destination_reached_by_a_link_that_leaves(self):
        """Déposé dans un dossier atteint par un lien qui part lui aussi (choisi, ou rangé dans un dossier choisi)."""
        for names, dest in ((["Alias", "x"], "Alias"), (["x", "Alias"], "Alias"), (["Dossier", "x"], "Dossier/Alias")):
            with self.subTest(names=names):
                a, b, win = self._ab("Privé/z", "x", "Dossier/y")
                os.symlink("Privé", f"{a}/Alias"), os.symlink("../Privé", f"{a}/Dossier/Alias")
                win.run_transfer([f"{a}/{n}" for n in names], f"{a}/{dest}", move=True)
                self.assertEqual(sorted(os.listdir(f"{a}/Privé")), sorted([*names, "z"]))
                win.undo()
                self.assertEqual((sorted(os.listdir(a)), os.listdir(f"{a}/Privé")),
                                 (["Alias", "Dossier", "Privé", "x"], ["z"]))
                win.redo()
                self.assertEqual(sorted(os.listdir(f"{a}/Privé")), sorted([*names, "z"]))
                self.assertEqual(self._alerts(), [])
                shutil.rmtree(a), shutil.rmtree(b)

    def test_marks_under_several_names(self):
        """Un dossier choisi sous deux noms (deux liens) : les signets et réglages des deux le suivent. Annuler les rend
        à son vrai chemin si les liens sont partis aussi, sinon à celui qui a servi."""
        for order in (1, -1):
            for links in (True, False):
                with self.subTest(order=order, links=links):
                    a, b, win = self._ab("Privé/D/document")
                    os.symlink("Privé", f"{a}/Alias"), os.symlink("Privé", f"{a}/Lien2")
                    _write(f"{b}/Privé/D/document", "étranger")       # où mènerait B/Lien2/D
                    names = [f"{a}/Alias/D", f"{a}/Lien2/D"][::order]
                    back = f"{a}/Privé/D" if links else names[0]
                    state = self._prefs(f"{a}/Alias/D", f"{a}/Lien2/D")
                    win.run_transfer([f"{a}/Alias", f"{a}/Lien2"][:2 if links else 0] + names, b, move=True)
                    for _turn in range(2):
                        marks, sort = state()
                        self.assertEqual(([p for p, _l in marks], list(sort)), ([f"{b}/D"] * 2, [f"{b}/D"]))
                        win.undo()
                        marks, sort = state()
                        self.assertEqual(([p for p, _l in marks], list(sort)), ([back] * 2, [back]))
                        self.assertEqual(_read(f"{names[0]}/document"), "Privé/D/document")
                        win.redo()
                    self.assertEqual(self._alerts(), [])
                    shutil.rmtree(a), shutil.rmtree(b)

    def test_marks_of_nested_homonyms(self):
        """D fusionné un étage plus bas : celui de A, venu avec son parent, garde ses réglages et son signet."""
        dest = f"{self.d}/C"
        for there in ("", "P", "P/D"):
            for order in (1, -1):
                with self.subTest(there=there, order=order):
                    a, b = f"{self.d}/A", f"{self.d}/B"
                    _write(f"{a}/P/D/document", "d"), _write(f"{b}/P/D/photo", "p")
                    os.makedirs(f"{dest}/{there}")
                    win = _DummyWin(self._pane([]))
                    state = self._prefs(f"{a}/P/D", f"{b}/P/D")
                    before = state()
                    win._ask_conflict = lambda c: ("merge", False)
                    win.run_transfer([f"{a}/P", f"{b}/P"][::order], dest, move=True)
                    for _turn in range(2):
                        marks, sort = state()
                        self.assertEqual(([p for p, _l in marks], list(sort)), ([f"{dest}/P/D"], [f"{dest}/P/D"]))
                        win.undo()
                        marks, sort = state()
                        self.assertEqual((sorted(marks), sort), (sorted(before[0]), before[1]))
                        self.assertEqual(self.others(), (self.sort, self.sort))
                        win.redo()
                    for d in (a, b, dest):
                        shutil.rmtree(d)

    def test_undo_leaves_marks_of_a_foreign_folder(self):
        """Destination remplacée depuis : elle garde son signet et son tri, le dossier recréé reprend les siens."""
        from odysseus.backend import bookmarks, folder_sort
        a, b, win = self._ab()
        os.makedirs(f"{a}/P"), os.makedirs(f"{b}/P")
        state = self._prefs(f"{a}/P")
        win._ask_conflict = lambda c: ("merge", False)
        win.run_transfer([f"{a}/P"], b, move=True)
        os.rename(f"{b}/P", f"{b}/archive")
        os.mkdir(f"{b}/P")
        bookmarks.save([bookmarks.Bookmark(bookmarks.to_uri(f"{b}/P"), "Autre")], bookmarks.BOOKMARKS_FILE)
        folder_sort._fallback[f"{b}/P"] = {"key": "date", "reverse": 5}
        win.undo()
        marks, sort = state()
        self.assertEqual((sorted(marks), sort), ([(f"{a}/P", "A"), (f"{b}/P", "Autre")], {f"{a}/P": 0, f"{b}/P": 5}))

    def test_redo_merge_leaves_foreign_empty_folder(self):
        a, b, win = self._merged()
        win.undo()
        os.rename(f"{a}/P", f"{a}/original")
        os.makedirs(f"{a}/P")
        win.redo()
        self.assertEqual(sorted(os.listdir(a)), ["P", "original"])

    def test_undo_merge_refused_when_folder_came_back(self):
        a, b, win = self._merged("doc")
        _write(f"{a}/P/tiers", "x")
        win.undo()
        self.assertEqual((os.listdir(f"{a}/P"), os.listdir(f"{b}/P")), (["tiers"], ["doc"]))
        self.assertTrue(any(e[0] == "alert" for e in self.log))

    def test_foreign_document_in_a_replaced_folder(self):
        """B/P remplacé par un autre dossier, avec un document du même nom : il ne part pas à la place du nôtre."""
        a, b, win = self._merged("doc")
        os.rename(f"{b}/P", f"{b}/archive")
        _write(f"{b}/P/doc", "étranger")
        win.undo()
        self.assertEqual((_read(f"{b}/P/doc"), _read(f"{b}/archive/doc")), ("étranger", "P/doc"))

    def test_successive_undos_through_a_merge(self):
        """A/P → B/P → fusion dans C/P : chaque Ctrl+Z puis chaque Ctrl+Maj+Z, deux fois de suite."""
        a, b, win = self._ab("P/doc", "P/sous/x")
        c = os.path.join(self.d, "C")
        _write(f"{c}/P/à moi", "x")
        win._ask_conflict = lambda c: ("merge", True)
        win.run_transfer([f"{a}/P/sous"], a, move=True)
        win.run_transfer([f"{a}/P"], b, move=True)
        win.run_transfer([f"{b}/P"], c, move=True)
        for turn in range(2):
            for i in range(50):           # prennent les inodes libérés : le dossier recréé en aura un autre
                _write(f"{self.d}/occupe/{turn}-{i}", "x")
            for back in (win.undo, win.undo):
                back()
            self.assertEqual((_read(f"{a}/P/doc"), _read(f"{a}/P/sous/x") or _read(f"{a}/sous/x")), ("P/doc", "P/sous/x"))
            for again in (win.redo, win.redo):
                again()
            self.assertEqual((_read(f"{c}/P/doc"), os.listdir(a), os.listdir(b)), ("P/doc", ["sous"], []))
        self.assertFalse([e for e in self.log if e[0] == "alert"])

    def test_successive_undos_through_another_disk(self):
        """Un dossier passé par un autre disque revient avec un autre inode : c'est toujours le nôtre."""
        a, b, win = self._ab("P/sous/x")
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        if os.stat(other).st_dev == os.stat(a).st_dev:
            self.skipTest("pas de second système de fichiers")
        win.run_transfer([f"{a}/P/sous"], b, move=True)
        win.run_transfer([f"{a}/P"], b, move=True)
        win.run_transfer([f"{b}/sous", f"{b}/P"], other, move=True)
        for _turn in range(2):
            for _n in range(3):
                win.undo()
            self.assertEqual((_read(f"{a}/P/sous/x"), os.listdir(b), os.listdir(other)), ("P/sous/x", [], []))
            for _n in range(3):
                win.redo()
            self.assertEqual(_read(f"{other}/sous/x"), "P/sous/x")
        self.assertFalse([e for e in self.log if e[0] == "alert"])

    def test_successive_undos_there_and_back(self):
        """Aller sur un autre disque puis retour ailleurs : deux entrées citent le même dossier, les deux suivent."""
        a, b, win = self._ab("P/x")
        c, other = os.path.join(self.d, "C"), tempfile.mkdtemp(dir="/dev/shm")
        os.makedirs(c)
        self.addCleanup(shutil.rmtree, other, True)
        if os.stat(other).st_dev == os.stat(a).st_dev:
            self.skipTest("pas de second système de fichiers")
        for src, dst in ((a, b), (b, other), (other, c), (c, a)):
            win.run_transfer([f"{src}/P"], dst, move=True)
        for _turn in range(2):
            for _n in range(4):
                win.undo()
            self.assertEqual((_read(f"{a}/P/x"), len(win.redo_stack), win.undo_stack), ("P/x", 4, []))
            for _n in range(4):
                win.redo()
            self.assertEqual((_read(f"{a}/P/x"), len(win.undo_stack), win.redo_stack), ("P/x", 4, []))
        self.assertFalse([e for e in self.log if e[0] == "alert"])

    def test_undo_remakes_a_vanished_private_folder(self):
        """Dossier d'origine disparu (vidé puis supprimé) : recréé avec SES droits, pas ceux par défaut."""
        a, b, win = self._ab("doc")
        os.chmod(a, 0o700)
        win.run_transfer([f"{a}/doc"], b, move=True)
        os.rmdir(a)
        win.undo()
        self.assertEqual((_read(f"{a}/doc"), os.stat(a).st_mode & 0o777), ("doc", 0o700))

    def test_folder_with_selection_keeps_rights_and_later_steps(self):
        """« Nouveau dossier avec la sélection » rendu privé puis renommé : tout annuler, tout rétablir."""
        a, b, win = self._ab("un", "deux")
        recs = [_rec(a, "un"), _rec(a, "deux")]
        win.pane = self._pane(recs, folder=a)
        win._sel = lambda: recs
        win.new_folder_with_selection()
        win.asked[-1]("Groupe")
        os.chmod(f"{a}/Groupe", 0o700)
        win._push_undo(("rename", f"{a}/Groupe", fileops.placed(fileops.rename(f"{a}/Groupe", "Lot"))))
        for _turn in range(2):
            win.undo()
            win.undo()
            self.assertEqual(sorted(os.listdir(a)), ["deux", "un"])
            win.redo()
            win.redo()
            self.assertEqual((os.listdir(a), sorted(os.listdir(f"{a}/Lot"))), (["Lot"], ["deux", "un"]))
            self.assertEqual(os.stat(f"{a}/Lot").st_mode & 0o777, 0o700)

    def test_empty_folder_merge_has_its_own_undo(self):
        """Avant : aucune entrée, et Ctrl+Z défaisait le déplacement d'avant."""
        a, b, win = self._ab("doc")
        os.makedirs(f"{a}/Vide", mode=0o700)
        os.makedirs(f"{b}/Vide")
        win._ask_conflict = lambda c: ("merge", True)
        win.run_transfer([f"{a}/doc"], b, move=True)
        win.run_transfer([f"{a}/Vide"], b, move=True)
        self.assertEqual(os.listdir(a), [])
        win.undo()
        self.assertEqual((os.listdir(a), sorted(os.listdir(b))), (["Vide"], ["Vide", "doc"]))
        _write(f"{a}/Vide/ajouté", "x")
        win.redo()                                  # plus vide : il reste
        self.assertEqual(_read(f"{a}/Vide/ajouté"), "x")
        win.undo()
        self.assertEqual(_read(f"{a}/doc"), "doc")

    def test_undo_stopped_midway(self):
        """« Annuler » arrêté en route, puis Ctrl+Maj+Z arrêté en route : chaque pile garde ce qui a bougé, et ce qui
        reste à faire."""
        a, b = os.path.join(self.d, "A"), os.path.join(self.d, "B")
        os.makedirs(b)
        for n in ("un", "deux"):
            _write(f"{a}/{n}", n)
        win = _DummyWin(self._pane([]))
        win.run_transfer([f"{a}/un", f"{a}/deux"], b, move=True)
        real = fileops.move_new

        def once(src, dst, job):
            real(src, dst, job)
            self.mgr.current.cancel()
        with mock.patch.object(fileops, "move_new", once):
            win.undo()
            # le dernier déplacé revient le premier
            self.assertEqual(win.redo_stack, [("move", [(f"{a}/deux", f"{b}/deux")])])
            self.assertEqual(win.undo_stack, [("move", [(f"{a}/un", f"{b}/un")], [])])
            win.redo()
        self.assertEqual(win.undo_stack[1:], [("move", [(f"{a}/deux", f"{b}/deux")])])
        self.assertEqual((os.listdir(a), sorted(os.listdir(b))), ([], ["deux", "un"]))
        win.undo()
        win.undo()
        self.assertEqual((sorted(os.listdir(a)), os.listdir(b), win.undo_stack), (["deux", "un"], [], []))

    def test_common_folder_name(self):
        self.assertEqual(
            af.common_folder_name([_rec(self.d, "Vacances_2026_1.jpg"), _rec(self.d, "Vacances_2026_2.png")]),
            "Vacances_2026",
        )
        self.assertEqual(
            af.common_folder_name([_rec(self.d, "Rapport (1).pdf"), _rec(self.d, "Rapport (2).pdf")]),
            "Rapport",
        )
        self.assertEqual(
            af.common_folder_name([_rec(self.d, "Projet [2026] - 1.pdf"), _rec(self.d, "Projet [2026] - 2.pdf")]),
            "Projet [2026]",
        )
        self.assertEqual(
            af.common_folder_name([_rec(self.d, "sauvegarde-1.tar.gz"), _rec(self.d, "sauvegarde-2.tar.xz")]),
            "sauvegarde",
        )
        self.assertEqual(
            af.common_folder_name([_rec(self.d, "app-1.2", is_dir=True), _rec(self.d, "app-1.2-doc", is_dir=True)]),
            "app-1.2",
        )
        self.assertEqual(af.common_folder_name([_rec(self.d, "ab_1.txt"), _rec(self.d, "ab_2.txt")]), "")
        self.assertEqual(af.common_folder_name([_rec(self.d, "alpha.txt"), _rec(self.d, "bravo.txt")]), "")

    def test_create_undo_and_redo_restores_items_and_folder(self):
        _write(f"{self.d}/Facture_1.pdf", "un")
        _write(f"{self.d}/Facture_2/detail.txt", "deux")
        recs = [_rec(self.d, "Facture_1.pdf"), _rec(self.d, "Facture_2", is_dir=True)]
        w = _DummyWin(self._pane(recs))

        w.new_folder_with_selection()
        self.assertIsNotNone(w.asked)
        heading, initial, action, folder, select_stem, callback = w.asked
        self.assertEqual(initial, "Facture")
        self.assertEqual(folder, self.d)
        self.assertFalse(select_stem)

        callback("Factures 2026")
        dest = f"{self.d}/Factures 2026"
        self.assertEqual(_read(f"{dest}/Facture_1.pdf"), "un")
        self.assertEqual(_read(f"{dest}/Facture_2/detail.txt"), "deux")
        self.assertFalse(os.path.lexists(f"{self.d}/Facture_1.pdf"))
        self.assertFalse(os.path.lexists(f"{self.d}/Facture_2"))
        self.assertEqual(len(w.undo_stack), 1)
        self.assertEqual(w.undo_stack[-1][0], "folder-selection")
        self.assertEqual(w.undo_label(w.undo_stack[-1]), i18n.tr("Annuler la création"))
        self.assertEqual(w.undo_label(w.undo_stack[-1], redo=True), i18n.tr("Rétablir la création"))

        # Ctrl+Z : éléments remis à leur place ET dossier créé retiré.
        w.undo()
        self.assertEqual(_read(f"{self.d}/Facture_1.pdf"), "un")
        self.assertEqual(_read(f"{self.d}/Facture_2/detail.txt"), "deux")
        self.assertFalse(os.path.lexists(dest))
        self.assertEqual(len(w.redo_stack), 1)

        # Une entrée plus ancienne dans redo_stack doit survivre au rétablissement (keep_redo=True).
        older_redo = ("rename", f"{self.d}/x", f"{self.d}/y")
        w.redo_stack.insert(0, older_redo)

        # Ctrl+Maj+Z : dossier recréé et sélection replacée dedans.
        w.redo()
        self.assertEqual(_read(f"{dest}/Facture_1.pdf"), "un")
        self.assertEqual(_read(f"{dest}/Facture_2/detail.txt"), "deux")
        self.assertFalse(os.path.lexists(f"{self.d}/Facture_1.pdf"))
        self.assertEqual(w.redo_stack, [older_redo])
        self.assertEqual(w.undo_stack[-1][0], "folder-selection")
        # Le dossier recréé par Ctrl+Maj+Z a sa propre identité.
        w.undo()
        self.assertFalse(os.path.lexists(dest))
        self.assertEqual(_read(f"{self.d}/Facture_1.pdf"), "un")
        self.assertEqual(_read(f"{self.d}/Facture_2/detail.txt"), "deux")

    def test_undo_preserves_folder_when_not_empty_or_source_taken(self):
        # 1. Un fichier extérieur a été déposé dans le dossier créé avant Ctrl+Z.
        _write(f"{self.d}/a.txt", "A")
        _write(f"{self.d}/b.txt", "B")
        w = _DummyWin(self._pane([_rec(self.d, "a.txt"), _rec(self.d, "b.txt")]))
        w.new_folder_with_selection()
        w.asked[5]("Lot")
        _write(f"{self.d}/Lot/externe.txt", "précieux")
        w.undo()
        self.assertEqual(_read(f"{self.d}/a.txt"), "A")
        self.assertEqual(_read(f"{self.d}/b.txt"), "B")
        self.assertEqual(_read(f"{self.d}/Lot/externe.txt"), "précieux")

        # 2. Un nouveau « a.txt » a été créé dans le dossier parent avant Ctrl+Z.
        shutil.rmtree(f"{self.d}/Lot")
        w2 = _DummyWin(self._pane([_rec(self.d, "a.txt"), _rec(self.d, "b.txt")]))
        w2.new_folder_with_selection()
        w2.asked[5]("Lot2")
        _write(f"{self.d}/a.txt", "NOUVEAU")
        w2.undo()
        self.assertEqual(_read(f"{self.d}/a.txt"), "NOUVEAU")
        self.assertEqual(_read(f"{self.d}/Lot2/a.txt"), "A")
        self.assertEqual(_read(f"{self.d}/b.txt"), "B")
        self.assertEqual(w2.redo_stack[-1], ("folder-selection", f"{self.d}/Lot2",
                                             [(f"{self.d}/b.txt", f"{self.d}/Lot2/b.txt")], True))
        w2.redo()
        self.assertEqual(_read(f"{self.d}/a.txt"), "NOUVEAU")
        self.assertEqual(_read(f"{self.d}/Lot2/a.txt"), "A")
        self.assertEqual(_read(f"{self.d}/Lot2/b.txt"), "B")

    def test_group_with_a_document_saved_after_undo(self):
        """Ctrl+Z, le document est enregistré, Ctrl+Maj+Z : le dossier recréé prend l'inode que l'éditeur vient de
        libérer ; il ne passe pas pour l'original gardé sous un autre nom."""
        a, _b, win = self._ab("un", "deux")
        win.pane = self._pane([_rec(a, "un"), _rec(a, "deux")], folder=a)
        win.new_folder_with_selection()
        win.asked[5]("Lot")
        win.undo()
        _write(f"{a}/.un.tmp", "enregistré")
        os.replace(f"{a}/.un.tmp", f"{a}/un")
        win.redo()
        self.assertEqual((sorted(os.listdir(f"{a}/Lot")), self._alerts()), (["deux", "un"], []))

    def test_group_that_went_to_another_disk(self):
        """Le dossier du lot (ou son parent) passé par un autre disque revient avec un autre inode : c'est le nôtre."""
        other = tempfile.mkdtemp(dir="/dev/shm")
        self.addCleanup(shutil.rmtree, other, True)
        for what in ("A/Lot", "A"):
            with self.subTest(what=what):
                a, _b, win = self._ab("un", "deux")
                win.pane = self._pane([_rec(a, "un"), _rec(a, "deux")], folder=a)
                win.new_folder_with_selection()
                win.asked[5]("Lot")
                win.run_transfer([f"{self.d}/{what}"], other, move=True)
                for _turn in range(2):
                    win.undo(), win.undo()
                    self.assertEqual((sorted(os.listdir(a)), os.listdir(other)), (["deux", "un"], []))
                    win.redo(), win.redo()
                    self.assertEqual(_read(f"{other}/{what.split('/', 1)[-1]}/{'Lot/' * (what == 'A')}un"), "un")
                self.assertEqual((self._alerts(), len(win.undo_stack)), ([], 2))
                shutil.rmtree(f"{other}/{what.split('/', 1)[-1]}")

    def test_group_replaced_before_undo_or_redo(self):
        """Un dossier homonyme ou un lien ne doit ni fournir ni recevoir les fichiers du lot."""
        for action in ("undo", "redo", "partial_redo"):
            for link in (False, True):
                with self.subTest(action=action, link=link):
                    root = os.path.join(self.d, action + str(link))
                    group = f"{root}/Lot"
                    for name in ("a", "b"):
                        _write(f"{root}/{name}", name)
                    w = _DummyWin(self._pane([_rec(root, "a"), _rec(root, "b")], folder=root))
                    w.new_folder_with_selection()
                    w.asked[5]("Lot")
                    if action == "partial_redo":
                        _write(f"{group}/extra", "perso")
                    if action != "undo":
                        w.undo()
                    if os.path.isdir(group):
                        os.rename(group, f"{root}/ancien")
                    if link:
                        os.mkdir(f"{root}/ailleurs")
                        os.symlink(f"{root}/ailleurs", group)
                    else:
                        os.mkdir(group)
                    if action == "undo":
                        for name in ("a", "b"):
                            _write(f"{group}/{name}", "autre")
                        w.undo()
                        for name in ("a", "b"):
                            self.assertEqual(_read(f"{group}/{name}"), "autre")
                            self.assertFalse(os.path.lexists(f"{root}/{name}"))
                            self.assertEqual(_read(f"{root}/ancien/{name}"), name)
                        self.assertFalse(w._can_redo())
                    else:
                        w.redo()
                        self.assertEqual(os.listdir(group), [])
                        for name in ("a", "b"):
                            self.assertEqual(_read(f"{root}/{name}"), name)
                        self.assertFalse(w.undo_stack)
                    self.assertEqual(self.mgr.current.state, "failed")

    def test_cancel_before_or_during_move(self):
        run_sync = Job.run_sync
        rename_new = fileops._rename_new

        def cancel_immediately(job):
            job.cancel()
            return run_sync(job)

        def move_one_then_cancel(src, dst):
            rename_new(src, dst)
            self.mgr.current.cancel()

        for mode in ("before", "partial"):
            with self.subTest(mode=mode):
                sub = os.path.join(self.d, mode)
                _write(f"{sub}/a.txt", "A")
                _write(f"{sub}/b.txt", "B")
                recs = [_rec(sub, "a.txt"), _rec(sub, "b.txt")]
                w = _DummyWin(self._pane(recs, folder=sub))
                previous = ("rename", f"{sub}/ancien", f"{sub}/a.txt")
                w._push_undo(previous)
                w.new_folder_with_selection()
                cb = w.asked[5]
                if mode == "before":
                    with mock.patch.object(Job, "run_sync", cancel_immediately):
                        cb("Groupe")
                    self.assertFalse(os.path.lexists(f"{sub}/Groupe"))
                    self.assertEqual(w.undo_stack, [previous])
                else:
                    with mock.patch.object(fileops, "_rename_new", move_one_then_cancel):
                        cb("Groupe")
                    self.assertEqual(self.mgr.current.state, "cancelled")
                    self.assertTrue(os.path.isdir(f"{sub}/Groupe"))
                    self.assertEqual(w.undo_stack[-1][0], "folder-selection")
                    w.undo()
                    self.assertFalse(os.path.lexists(f"{sub}/Groupe"))
                    self.assertEqual(w.undo_stack, [previous])
                self.assertEqual(_read(f"{sub}/a.txt"), "A")
                self.assertEqual(_read(f"{sub}/b.txt"), "B")

    def test_pending_undo_blocks_redo_until_finished(self):
        _write(f"{self.d}/a.txt", "A")
        _write(f"{self.d}/b.txt", "B")
        w = _DummyWin(self._pane([_rec(self.d, "a.txt"), _rec(self.d, "b.txt")]))
        w.new_folder_with_selection()
        w.asked[5]("Lot")

        queued = []
        real_submit = self.mgr.submit
        self.mgr.submit = lambda *args: queued.append(args)
        w.undo()
        self.mgr.submit = real_submit
        self.assertFalse(w._can_redo())
        w.redo()
        self.assertTrue(os.path.isdir(f"{self.d}/Lot"))

        real_submit(*queued[0])
        self.assertTrue(w._can_redo())
        self.assertFalse(os.path.lexists(f"{self.d}/Lot"))

    def test_context_menu_and_locale_catalogs(self):
        one = [_rec(self.d, "a.txt")]
        two = [_rec(self.d, "a.txt"), _rec(self.d, "b.txt")]
        no_path = [_rec(self.d, "a.txt", with_path=False), _rec(self.d, "b.txt", with_path=False)]

        w = _DummyWin()
        self.assertNotIn("win.new-folder-with-selection",
                         [a for _l, a in _menu_actions(menus.context_menu(w, self._pane(one), True))])
        self.assertNotIn("win.new-folder-with-selection",
                         [a for _l, a in _menu_actions(menus.context_menu(w, self._pane(two, mode="search"), True))])
        self.assertNotIn("win.new-folder-with-selection",
                         [a for _l, a in _menu_actions(menus.context_menu(w, self._pane(no_path, mode="remote"), True))])

        top_menu = menus.context_menu(w, self._pane(two), True)
        first_section = top_menu.get_item_link(0, "section")
        self.assertEqual(_menu_actions(first_section)[0][1], "win.new-folder-with-selection")

        key = (
            "Nouveau dossier contenant la sélection ({0} élément)",
            "Nouveau dossier contenant la sélection ({0} éléments)",
        )
        en = i18n.parse_po(os.path.join(i18n.LOCALE_DIR, "en.po"))
        de = i18n.parse_po(os.path.join(i18n.LOCALE_DIR, "de.po"))
        self.assertEqual(en.get(key), [
            "New Folder with Selection ({0} Item)",
            "New Folder with Selection ({0} Items)",
        ])
        self.assertEqual(de.get(key), [
            "Neuer Ordner mit Auswahl ({0} Element)",
            "Neuer Ordner mit Auswahl ({0} Elemente)",
        ])


if __name__ == "__main__":
    unittest.main()
