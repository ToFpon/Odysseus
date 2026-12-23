"""Une question (« Remplacer ? », « Fusionner ? », « Supprimer ? ») peut rester ouverte longtemps. Pendant ce temps, une
autre opération ou un autre programme change les fichiers : la réponse ne vaut que pour ce que la question montrait
(rapport de Codex sur la 2.9.16). Vraie classe FileActions, vraie corbeille de GVfs, dossier personnel jetable.

    dbus-run-session -- python3.12 -m unittest tests.test_questions
    dbus-run-session -- python3.12 tests/question_cases.py GRAINE SECONDES [--disque] [--sans-corbeille]    le marathon
"""

import contextlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

import undo_audit_cases as cases
from undo_audit_cases import Win, af, fileops, read, real_disk, tr, write

from odysseus.backend import archive, images, media, pdf, playlist
from odysseus.backend.engine import Job
from odysseus.ui import actions_archives as aa
from odysseus.ui import pdf_dialogs

setUpModule, tearDownModule = cases.setUpModule, cases.tearDownModule
SAID: list = []
DONE: Counter = Counter()                # ce que le marathon a fait, pour savoir ce qu'il éprouve


def tree(top: str) -> dict:
    """{chemin : contenu}, dossiers vides compris."""
    out = {}
    for folder, dirs, files in os.walk(top):
        for name in files + [d for d in dirs if not os.listdir(os.path.join(folder, d))]:
            path = os.path.join(folder, name)
            out[os.path.relpath(path, top)] = read(path) if os.path.isfile(path) else ""
    return out


@contextlib.contextmanager
def stopped_at(count: int):
    """« Annuler » au count-ième endroit où l'opération lancée peut s'arrêter (0 : jamais)."""
    real, first, seen = Job.check_cancel, [], 0

    def check(job):
        nonlocal seen
        first or first.append(job._cancel)              # elle et ses étapes, pas les tâches d'à côté
        if job._cancel is first[0]:
            seen += 1
            if seen == count:
                job.cancel()
        real(job)
    with mock.patch.object(Job, "check_cancel", check):
        yield


def answers(window, *given, meanwhile=lambda: None):
    """Réponses aux questions de cette fenêtre, dans l'ordre ; meanwhile : ce qui se passe pendant la première. Renvoie
    ce que chacune montrait : (contenu du nouveau, de l'existant, déjà reposée)."""
    asked = []

    def ask(c):
        asked.append((read(c.src) or "dossier", read(c.dst) or "dossier", bool(c.again)))
        if len(asked) == 1:
            meanwhile()
        return given[len(asked) - 1], False
    window._ask_conflict = ask
    return asked


class Window(Win):
    """Une fenêtre dont les questions restent ouvertes assez longtemps pour que le relevé, dans un fil, soit fini."""

    def _as_shown(self, *args):
        ours = super()._as_shown(*args)
        ours()
        return ours


class Host(Window, aa.ArchiveActions):
    """Une fenêtre qui sait aussi extraire (« Extraire… », fenêtre d'archive)."""


def extract(path: str, dest: str, ask) -> Job:
    options = archive.ExtractOptions(dest=dest, overwrite="ask", subfolder="never", ask=ask)
    return Job("extraction", lambda j: archive.extract(j, path, options)).run_sync()


class _Quiet(unittest.TestCase):
    def setUp(self):
        if not cases.gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        for name, new in (("manager", cases._Mgr()), ("toast", mock.Mock()), ("finished_toast", mock.Mock()),
                          ("alert", lambda _w, title, text="", **_k: SAID.append(text))):
            for module in af, aa, pdf_dialogs:
                if hasattr(module, name):
                    patch = mock.patch.object(module, name, new)
                    patch.start()
                    self.addCleanup(patch.stop)
        SAID.clear()
        cases.LOG.clear()
        self.d = tempfile.mkdtemp(dir=cases.HOME)          # même disque que la corbeille


class QuestionTest(_Quiet):
    def setUp(self):
        super().setUp()
        for folder, data in (("A", "source"), ("B", "ancien"), ("D", "précieux")):
            write(f"{self.d}/{folder}/doc", data)
        os.mkdir(f"{self.d}/C")
        self.w, self.other = Window(), Window()

    def swap(self, where: str, by: str = "Odysseus"):
        """where/doc part dans C, et le document de D prend sa place."""
        for a, b in ((where, "C"), ("D", where)):
            if by == "Odysseus":
                self.other.run_transfer([f"{self.d}/{a}/doc"], f"{self.d}/{b}", move=True)
            else:
                os.rename(f"{self.d}/{a}/doc", f"{self.d}/{b}/doc")

    def said(self) -> str:
        return " ".join([*SAID, *(entry[2] or "" for entry in cases.LOG if entry[0] == "job")])

    def test_existing_one_replaced(self):
        """« précieux » a pris la place d'« ancien » : la question est reposée, avec lui."""
        for move in (True, False):
            for by in ("Odysseus", "mv"):
                with self.subTest(move=move, by=by):
                    self.setUp()
                    asked = answers(self.w, "replace", "skip", meanwhile=lambda: self.swap("B", by))
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                    self.assertEqual(asked, [("source", "ancien", False), ("source", "précieux", True)])
                    self.assertEqual(tree(self.d), {"A/doc": "source", "B/doc": "précieux", "C/doc": "ancien", "D": ""})

    def test_new_answer_counts(self):
        """Reposée, puis « Remplacer » en connaissance de cause : c'est fait, et Ctrl+Z remet « précieux »."""
        for move in (True, False):
            with self.subTest(move=move):
                self.setUp()
                answers(self.w, "replace", "replace", meanwhile=lambda: self.swap("B"))
                self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                self.assertEqual(read(f"{self.d}/B/doc"), "source")
                self.assertEqual(read(f"{self.d}/A/doc"), None if move else "source")
                self.w.undo()
                self.assertEqual(tree(self.d), {"A/doc": "source", "B/doc": "précieux", "C/doc": "ancien", "D": ""})

    def test_chosen_one_replaced(self):
        """Un autre document a pris le nom de celui qu'on déplace : il n'est ni déplacé ni copié."""
        for move in (True, False):
            for by in ("Odysseus", "mv"):
                with self.subTest(move=move, by=by):
                    self.setUp()
                    if by == "mv":                       # rangé là par un autre programme : il date d'avant
                        old = time.time_ns() - 5 * 10**9
                        self.enterContext(mock.patch.object(fileops, "_born", lambda p, _f: os.lstat(p).st_ino + old))
                    answers(self.w, "replace", meanwhile=lambda: self.swap("A", by))
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                    self.assertEqual(tree(self.d), {"A/doc": "précieux", "B/doc": "ancien", "C/doc": "source", "D": ""})
                    self.assertIn("doc", self.said())

    def test_chosen_one_gone(self):
        """Le document est reparti (Ctrl+Z, autre fenêtre) : l'ancien n'est pas jeté pour rien."""
        for move in (True, False):
            with self.subTest(move=move):
                self.setUp()
                self.other.run_transfer([f"{self.d}/D/doc"], f"{self.d}/C", move=True)
                answers(self.w, "replace", meanwhile=self.other.undo)
                self.w.run_transfer([f"{self.d}/C/doc"], f"{self.d}/B", move=move)
                self.assertEqual(tree(self.d), {"A/doc": "source", "B/doc": "ancien", "C": "", "D/doc": "précieux"})
                self.assertIn("doc", self.said())

    def test_next_one_replaced(self):
        """La question porte sur le premier ; c'est le deuxième élément choisi qu'un autre a remplacé."""
        for move in (True, False):
            with self.subTest(move=move):
                self.setUp()
                write(f"{self.d}/A/un", "un")
                write(f"{self.d}/B/un", "ancien un")
                os.remove(f"{self.d}/B/doc")
                answers(self.w, "replace", meanwhile=lambda: self.swap("A"))
                self.w.run_transfer([f"{self.d}/A/un", f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                left = {} if move else {"A/un": "un"}
                self.assertEqual(tree(self.d), {"A/doc": "précieux", "B/un": "un", "C/doc": "source", "D": "", **left})
                self.assertIn("doc", self.said())

    def test_folders(self):
        """« Fusionner ? » : jamais dans un autre dossier, ni depuis un autre."""
        for which in "BA":
            for move in (True, False):
                with self.subTest(which=which, move=move):
                    self.setUp()
                    for folder in "ABD":
                        os.rename(f"{self.d}/{folder}/doc", f"{self.d}/{folder}/x")
                        write(f"{self.d}/{folder}/doc/{folder}", folder)
                        os.remove(f"{self.d}/{folder}/x")
                    answers(self.w, "merge", "skip", meanwhile=lambda w=which: self.swap(w))
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                    here = {"A/doc/A": "A", "B/doc/D": "D", "C/doc/B": "B"} if which == "B" else \
                        {"A/doc/D": "D", "B/doc/B": "B", "C/doc/A": "A"}
                    self.assertEqual(tree(self.d), {**here, "D": ""})

    def test_destination_folder_replaced(self):
        """Le dossier où l'on range a été remplacé par un autre : tout s'arrête, et c'est dit."""
        write(f"{self.d}/A/un", "un")

        def meanwhile():
            os.rename(f"{self.d}/B", f"{self.d}/C/B")
            os.rename(f"{self.d}/D", f"{self.d}/B")
        answers(self.w, "replace", meanwhile=meanwhile)
        self.w.run_transfer([f"{self.d}/A/doc", f"{self.d}/A/un"], f"{self.d}/B", move=True)
        self.assertEqual(tree(self.d), {"A/doc": "source", "A/un": "un", "B/doc": "précieux", "C/B/doc": "ancien"})
        self.assertIn("B", self.said())

    def test_saved_meanwhile(self):
        """L'existant est ENREGISTRÉ pendant la question, sur place (LibreOffice) ou à côté puis renommé : elle est
        reposée. Un programme qui y écrit sans arrêt ne la repose qu'une fois. Le nouveau, enregistré : toujours lui."""
        def save(where, data, in_place):
            write(f"{self.d}/{where}/{'doc' if in_place else 'tmp'}", data)
            if not in_place:
                os.rename(f"{self.d}/{where}/tmp", f"{self.d}/{where}/doc")
        for in_place in (True, False):
            for move in (True, False):
                with self.subTest(in_place=in_place, move=move):
                    self.setUp()
                    asked = answers(self.w, "replace", "skip", meanwhile=lambda: save("B", "ancien, 2", in_place))
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                    self.assertEqual(asked, [("source", "ancien", False), ("source", "ancien, 2", True)])
                    self.assertEqual(read(f"{self.d}/B/doc"), "ancien, 2")
                    self.setUp()
                    asked = answers(self.w, "replace", meanwhile=lambda: save("A", "source, 2", in_place))
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                    self.assertEqual((len(asked), read(f"{self.d}/B/doc")), (1, "source, 2"))
        self.setUp()
        asked = []

        def ask(c):
            asked.append(bool(c.again))
            write(c.dst, "journal " * len(asked))
            return "replace", False
        self.w._ask_conflict = ask
        self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=True)
        self.assertEqual((asked, read(f"{self.d}/B/doc")), ([False, True], "source"))

    def test_changed_while_copying(self):
        """La question est réglée ; c'est la copie qui dure, et l'existant est enregistré pendant ce temps."""
        asked, real = answers(self.w, "replace", "skip"), fileops._Copier.copy_file

        def copy_file(copier, src, dst, *rest):
            real(copier, src, dst, *rest)
            if len(asked) == 1:
                write(f"{self.d}/B/doc", "ancien, 2")
        with mock.patch.object(fileops._Copier, "copy_file", copy_file):
            self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=False)
        self.assertEqual([again for _new, _old, again in asked], [False, True])
        self.assertEqual(tree(f"{self.d}/B"), {"doc": "ancien, 2"})

    def test_place_taken_at_the_last_moment(self):
        """Un autre programme prend la place juste après le départ de l'ancien : le nouveau rentre chez lui."""
        real = fileops._retire

        def retire(place):
            done = real(place)
            write(place, "intrus")
            return done
        answers(self.w, "replace", "skip")
        with mock.patch.object(fileops, "_retire", retire):
            self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=True)
        self.assertEqual(tree(self.d), {"A/doc": "source", "B/doc": "intrus", "C": "", "D/doc": "précieux"})
        os.remove(f"{self.d}/B/doc")
        self.w.undo()                                    # l'ancien ressort de la corbeille
        self.assertEqual(read(f"{self.d}/B/doc"), "ancien")

    def test_extraction(self):
        """Extraire avec « Remplacer » : l'existant est supprimé, sans corbeille. Pas un autre, pas une autre version."""
        write(f"{self.d}/s/doc", "archive")
        subprocess.run(["7z", "a", "-bso0", "-bsp0", f"{self.d}/x.zip", "./doc"], cwd=f"{self.d}/s", check=True)
        for saved in (False, True):
            with self.subTest(saved=saved):
                asked = []

                def ask(c):
                    asked.append((read(c.dst), bool(c.again)))
                    if len(asked) == 1:
                        write(f"{self.d}/B/doc", "ancien, 2") if saved else self.swap("B")
                    return "replace" if len(asked) == 1 else "skip", False
                job = extract(f"{self.d}/x.zip", f"{self.d}/B", ask)
                new = "ancien, 2" if saved else "précieux"
                self.assertEqual((job.state, read(f"{self.d}/B/doc")), ("done", new))
                self.assertEqual(asked[1], (new, True))
                write(f"{self.d}/B/doc", "ancien")

        def gone(c):
            os.rename(f"{self.d}/B/doc", f"{self.d}/C/parti")
            return "replace", False
        extract(f"{self.d}/x.zip", f"{self.d}/B", gone)
        self.assertEqual((read(f"{self.d}/B/doc"), read(f"{self.d}/C/parti")), ("archive", "ancien"))

    def test_delete_and_trash(self):
        """« Supprimer définitivement ? », « Mettre à la corbeille ? » : seulement ce que la question montrait."""
        self.w.pane = SimpleNamespace(mode="fs", refresh=lambda: None)
        self.w._sel = lambda: [SimpleNamespace(path=f"{self.d}/B/doc", uri="", name="doc")]
        self.w._gio_dir = lambda: ""
        calls = {"delete": self.w.delete, "trash": self.w.trash,
                 "no trash": lambda: self.w._offer_delete([f"{self.d}/B/doc"])}
        for name, call in calls.items():
            # un document tout neuf, posé par un autre programme, ressemble à l'ancien, enregistré : pas de quoi supprimer
            for swapped in ("Odysseus", "") + (("mv",) if name != "trash" else ()):
                with self.subTest(name=name, swapped=swapped):
                    self.setUp()

                    def question(*_a, callback=None, **_k):
                        with mock.patch.object(af, "alert", lambda *a, **_k: SAID.append(a[2])):
                            swapped and self.swap("B", swapped)
                            callback("trash" if name == "trash" else "delete")
                    with mock.patch.object(af, "alert", question), \
                            mock.patch.dict(af.settings.data, {"confirm_trash": True, "confirm_delete": True}):
                        call()
                    self.assertEqual(read(f"{self.d}/B/doc"), "précieux" if swapped else None)
                    self.assertEqual(read(f"{self.d}/C/doc"), "ancien" if swapped else None)

    def test_trash_page(self):
        """Page Corbeille : GVfs redonne l'adresse d'un élément dès qu'il en est sorti."""
        self.w.pane = SimpleNamespace(mode="trash", refresh=lambda: None)
        self.w._trash_paths([f"{self.d}/B/doc"])
        uri = self.w.undo_stack[-1][2][f"{self.d}/B/doc"]
        self.w._sel = lambda: [SimpleNamespace(path="", uri=uri, name="doc")]

        def question(*_a, callback=None, **_k):
            with mock.patch.object(af, "alert", mock.Mock()):
                self.w.undo()                            # « ancien » ressort…
                self.other._trash_paths([f"{self.d}/D/doc"])
                self.assertEqual(self.other.undo_stack[-1][2][f"{self.d}/D/doc"], uri)       # … « précieux » y arrive
                callback("delete")
        with mock.patch.object(af, "alert", question):
            self.w.delete()
        self.other.undo()
        self.assertEqual(read(f"{self.d}/D/doc"), "précieux")

    def test_new_one_leaves_home_first(self):
        """« Remplacer », sans personne d'autre : l'élément n'est jeté qu'une fois le nouveau sorti de chez lui. Refusé
        (dossier où l'on n'a pas le droit d'écrire) : rien ne bouge."""
        real = os.path.realpath(f"{self.d}/A")

        def rename_new(src, dst, _real=fileops._rename_new):
            if os.path.dirname(src) == real:
                raise PermissionError(13, "Permission denied")
            _real(src, dst)
        before = tree(self.d)
        answers(self.w, "replace")
        with mock.patch.object(fileops, "_rename_new", rename_new):
            self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=True)
        self.assertEqual((tree(self.d), self.w.undo_stack), (before, []))
        self.assertIn("doc", self.said())

    def test_refused_at_the_last_moment(self):
        """L'ancien est à la corbeille, et le nouveau ne peut pas prendre sa place (disque qui lâche) : tout revient."""
        def rename_new(src, dst, _real=fileops._rename_new):
            if dst == f"{self.d}/B/doc":
                raise OSError(5, "Input/output error")
            _real(src, dst)
        for move in (True, False):
            with self.subTest(move=move):
                self.setUp()
                before = tree(self.d)
                answers(self.w, "replace")
                with mock.patch.object(fileops, "_rename_new", rename_new):
                    self.w.run_transfer([f"{self.d}/A/doc"], f"{self.d}/B", move=move)
                self.assertEqual((tree(self.d), self.w.undo_stack), (before, []))
                self.assertIn("doc", self.said())

    def test_two_mounts_of_one_disk(self):
        """Même disque, deux montages : le renommage est refusé (EXDEV) alors que les numéros de disque sont les mêmes."""
        os.mkdir(f"{self.d}/vue")
        bind = ["mount", "--bind", f"{self.d}/A", f"{self.d}/vue"]
        if os.geteuid() or subprocess.run(bind, capture_output=True).returncode:
            self.skipTest("montage impossible")
        self.addCleanup(subprocess.run, ["umount", "-l", f"{self.d}/vue"], capture_output=True)
        asked = answers(self.w, "replace")
        self.w.run_transfer([f"{self.d}/vue/doc"], f"{self.d}/B", move=True)
        self.assertEqual((len(asked), read(f"{self.d}/B/doc"), read(f"{self.d}/A/doc")), (1, "source", None))
        self.w.undo()
        self.assertEqual((read(f"{self.d}/B/doc"), read(f"{self.d}/A/doc")), ("ancien", "source"))

    def test_out_of_the_folder_it_replaces(self):
        """Dossier « Film.mkv » contenant « Film.mkv » (torrents) : le film, sorti d'un cran, en prend la place."""
        for where in ("Film.mkv", "Film.mkv/Suite/Film.mkv"):
            with self.subTest(where=where):
                top = tempfile.mkdtemp(dir=self.d)
                film = f"{top}/{where}/Film.mkv" if where == "Film.mkv" else f"{top}/{where}"
                write(film, "le film")
                write(f"{top}/Film.mkv/lisez-moi", "texte")
                before = tree(top)
                answers(self.w, "replace")
                self.w.run_transfer([film], top, move=True)
                self.assertEqual(tree(top), {"Film.mkv": "le film"})
                self.w.undo()
                self.assertEqual((tree(top), SAID), (before, []))

    def test_namesakes_and_what_they_contain(self):
        """Choisis ensemble (Ctrl+A dans le dossier du film, résultats de recherche). Ce qui sort d'un dossier qu'un autre
        va remplacer sort d'abord : il partait à la corbeille avec lui. Ctrl+Z rend tout."""
        film = ["Film.mkv/Film.mkv", "Film.mkv/Film.srt"]
        for chosen, there, wanted in ((film, [], {"Film.mkv": "Film.mkv/Film.mkv", "Film.srt": "Film.mkv/Film.srt"}),
                                      (["D/doc/doc", "D/doc"], [], {"doc/doc": "D/doc/doc"}),
                                      (["B/P/doc", "B/P", "A/doc"], ["doc"], {"doc": "A/doc", "P/doc": "B/P/doc"}),
                                      (["A/doc", "B/doc"], ["doc"], {"doc": "B/doc"}),
                                      (["B/doc", "doc/doc"], [], {"doc": "B/doc"})):
            for move in (True, False):
                with self.subTest(chosen=chosen, move=move):
                    SAID.clear()
                    top = tempfile.mkdtemp(dir=self.d)
                    for name in [*chosen, *there]:
                        if not os.path.isdir(f"{top}/{name}"):
                            write(f"{top}/{name}", name)
                    before = tree(top)
                    self.w._ask_conflict = lambda _c: ("replace", False)
                    self.w.run_transfer([f"{top}/{name}" for name in chosen], top, move=move)
                    now = tree(top)
                    if not (move and chosen[1] == "D/doc"):       # déplacé : il part avec son dossier, une fois
                        self.assertEqual({name: now.get(name) for name in wanted}, wanted)
                    self.w.undo()
                    self.assertEqual((tree(top), SAID), (before, []))


class AllTest(_Quiet):
    """« Appliquer à tous » : personne d'autre n'a rien changé, mais le conflit suivant n'est pas toujours pareil à celui
    que la question montrait. Avant la 2.9.18, un fichier emportait tout le DOSSIER du même nom, et un élément choisi
    l'autre, sans un mot ; sans corbeille (partage réseau), pour de bon."""
    WAYS = [{"move": move, "trash": trash} for move in (True, False) for trash in (True, False)]

    def go(self, files: list, chosen: list, answers: list, move=True, trash=True) -> list:
        """files, chacun contenant son chemin ; chosen va dans B. Rend les destinations des questions posées."""
        self.d, self.w, asked = tempfile.mkdtemp(dir=self.d), Window(), []
        for f in files:
            write(f"{self.d}/{f}", f)

        def ask(c):
            asked.append(os.path.relpath(c.dst, self.d))
            return answers[len(asked) - 1]
        self.w._ask_conflict = ask
        with mock.patch.object(fileops, "_retire", fileops._retire if trash else lambda _place: False):
            self.w.run_transfer([f"{self.d}/{c}" for c in chosen], f"{self.d}/B", move=move)
        self.assertEqual(SAID, [])
        return asked

    def held(self, *places) -> list:
        return [read(f"{self.d}/{p}") for p in places]

    def test_a_file_and_a_folder(self):
        yes, no = ("replace", True), ("skip", False)
        for how in self.WAYS:
            with self.subTest(**how):
                files = ["A/note", "A/Photos", "B/note", "B/Photos/un"]
                self.assertEqual(self.go(files, ["A/note", "A/Photos"], [yes, no], **how), ["B/note", "B/Photos"])
                self.assertEqual(self.held("B/note", "B/Photos/un", "A/Photos"), ["A/note", "B/Photos/un", "A/Photos"])
                files = ["A/note", "A/Photos/un", "B/note", "B/Photos"]
                self.assertEqual(self.go(files, ["A/note", "A/Photos"], [yes, no], **how), ["B/note", "B/Photos"])
                self.assertEqual(self.held("B/note", "B/Photos", "A/Photos/un"), ["A/note", "B/Photos", "A/Photos/un"])
                # au fond d'un dossier fusionné
                files = ["A/P/note", "A/Q/Photos", "B/P/note", "B/Q/Photos/un"]
                asked = self.go(files, ["A/P", "A/Q"], [("merge", True), yes, no], **how)
                self.assertEqual(asked, ["B/P", "B/P/note", "B/Q/Photos"])
                self.assertEqual(self.held("B/Q/Photos/un", "A/Q/Photos"), ["B/Q/Photos/un", "A/Q/Photos"])

    def test_namesakes(self):
        """Homonymes choisis ensemble (résultats de recherche) : celui qu'on vient de poser n'était pas « déjà là »."""
        yes, no = ("replace", True), ("skip", False)
        for how in self.WAYS:
            with self.subTest(**how):
                files = ["A/note", "A/doc", "C/doc", "E/doc", "B/note"]
                chosen = ["A/note", "A/doc", "C/doc", "E/doc"]
                self.assertEqual(self.go(files, chosen, [yes, no, no], **how), ["B/note", "B/doc", "B/doc"])
                self.assertEqual(self.held("B/doc", "C/doc", "E/doc"), ["A/doc", "C/doc", "E/doc"])
                # redit pour ceux-là : ils ne sont pas demandés un par un
                self.assertEqual(self.go(files, chosen, [yes, yes], **how), ["B/note", "B/doc"])
                self.assertEqual(self.held("B/doc"), ["E/doc"])
                # l'un est arrivé dans son dossier, l'autre vient avec le sien, versé dedans
                files = ["A/note", "A/P/doc", "C/P/doc", "B/note"]
                asked = self.go(files, ["A/note", "A/P", "C/P"], [yes, ("merge", True), no], **how)
                self.assertEqual(asked, ["B/note", "B/P", "B/P/doc"])
                self.assertEqual(self.held("B/P/doc", "C/P/doc"), ["A/P/doc", "C/P/doc"])

    def test_nothing_to_lose(self):
        """« Ignorer », « Garder les deux » : dit une fois, pour tous les fichiers, quoi qu'il y ait en face."""
        files = ["A/note", "A/Photos", "A/doc", "C/doc", "B/note", "B/Photos/un"]
        for how in self.WAYS:
            with self.subTest(**how):
                for choice in ("skip", "rename"):
                    self.assertEqual(self.go(files, ["A/note", "A/Photos", "A/doc", "C/doc"], [(choice, True)], **how),
                                     ["B/note"])
                    self.assertEqual(set(tree(self.d).values()) - {""}, set(files), choice)

    def test_undo(self):
        """Tout remplacer, question après question : Ctrl+Z rend tout."""
        files = ["A/note", "A/Photos", "A/doc", "C/doc", "B/note", "B/Photos/un"]
        yes = ("replace", True)
        for move in (True, False):
            asked = self.go(files, ["A/note", "A/Photos", "A/doc", "C/doc"], [yes] * 3, move)
            self.assertEqual(asked, ["B/note", "B/Photos", "B/doc"])
            self.assertEqual(self.held("B/note", "B/Photos", "B/doc"), ["A/note", "A/Photos", "C/doc"])
            self.w.undo()
            self.assertEqual((tree(self.d), SAID), ({f: f for f in files}, []))


class ExtractionTest(_Quiet):
    """Extraire avec « Remplacer » : l'ancien était supprimé pour de bon, et Ctrl+Z défaisait l'opération d'avant."""

    def zip(self, *files) -> str:
        """Une archive dont chaque fichier contient « zip » et son chemin."""
        self.d = tempfile.mkdtemp(dir=self.d)
        for f in files:
            write(f"{self.d}/s/{f}", "zip " + f)
        tops = sorted({f.split("/")[0] for f in files})
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "../x.zip", *tops], cwd=f"{self.d}/s", check=True)
        shutil.rmtree(f"{self.d}/s")
        return f"{self.d}/x.zip"

    def go(self, there: list, **options):
        """Range l'archive dans B, où there est déjà."""
        for f in there:
            write(f"{self.d}/B/{f}", f)
        self.w._extract_one(f"{self.d}/x.zip", archive.ExtractOptions(dest=f"{self.d}/B", **options))
        return tree(f"{self.d}/B")

    def test_replaced_ones_come_back(self):
        yes = ("merge", "replace")
        for mode, options, there in (("question", {"overwrite": "ask"}, ["doc", "P/doc", "P/à moi"]),
                                     ("réglage", {"overwrite": "overwrite"}, ["doc", "P/doc", "P/à moi"]),
                                     ("choisis", {"overwrite": "overwrite", "files": ["doc", "P/neuf"]},
                                      ["doc", "à moi"]),
                                     ("un seul élément", {"overwrite": "overwrite", "subfolder": "smart"},
                                      ["doc", "P/doc"]),
                                     ("renommés", {"overwrite": "rename_existing"}, ["doc", "P/doc"])):
            for trash in (True, False):
                with self.subTest(mode, trash=trash):
                    self.zip(*(["doc"] if mode == "un seul élément" else ["doc", "P/doc", "P/neuf"]))
                    self.w = Host()
                    self.w._ask_conflict = lambda c: (yes[not (c.src_is_dir and c.dst_is_dir)], True)
                    with mock.patch.object(fileops, "_retire", fileops._retire if trash else lambda _place: False):
                        got = self.go(there, **{"subfolder": "never", **options})
                    self.assertEqual((got["doc"], SAID), ("zip doc", []))
                    self.assertEqual({d for d in got.values() if not d.startswith("zip")},
                                     {f for f in there if "à moi" in f or mode == "renommés" or
                                      mode == "un seul élément" and f != "doc"})
                    self.assertEqual(self.w.undo_label(self.w.undo_stack[-1]), tr("Annuler l'extraction"))
                    if trash or mode == "renommés":
                        self.w.undo()
                        self.assertEqual((tree(f"{self.d}/B"), SAID), ({f: f for f in there}, []))
                        self.assertEqual(self.w.redo_stack, [], "un remplacement ne se rejoue pas")

    def test_undo_and_redo(self):
        """Rien à remplacer : ce qui a été posé part à la corbeille (le dossier créé, entier) et en revient. L'opération
        d'avant n'est pas touchée."""
        for options, made in (({"subfolder": "always"}, "x"), ({"subfolder": "smart"}, "x"), ({"files": ["P"]}, "P"),
                              ({"subfolder": "never"}, "")):
            with self.subTest(options):
                self.zip("doc", "P/doc")
                self.w = Host()
                write(f"{self.d}/A/avant", "avant")
                os.mkdir(f"{self.d}/B")
                self.w.run_transfer([f"{self.d}/A/avant"], f"{self.d}/B", move=True)
                self.w._ask_conflict = lambda _c: ("merge", True)
                got = self.go(["P/autre"] if not made else [], **{"overwrite": "ask", **options})
                before = {"avant": "avant", **({} if made else {"P/autre": "P/autre"})}
                self.assertEqual(len(got), len(before) + (1 if made == "P" else 2))
                self.w.undo()
                self.assertEqual((tree(f"{self.d}/B"), SAID), (before, []))
                self.assertEqual(self.w.undo_label(self.w.redo_stack[-1], redo=True), tr("Rétablir l'extraction"))
                self.w.redo()
                self.assertEqual((tree(f"{self.d}/B"), SAID), (got, []))
                self.w.undo()
                self.w.undo()
                self.assertEqual(read(f"{self.d}/A/avant"), "avant")

    def test_stopped_or_refused_midway(self):
        """« Annuler » à la deuxième question, ou deuxième élément refusé par le disque : le premier s'annule."""
        for refused in (False, True):
            with self.subTest(refused=refused):
                self.zip("doc", "note")
                self.w, asked = Host(), []

                def ask(c):
                    asked.append(c.dst)
                    return ("cancel" if len(asked) == 2 and not refused else "replace"), False
                self.w._ask_conflict = ask

                def rename_new(src, dst, _real=fileops._rename_new):
                    if refused and len(asked) == 2 and dst == asked[1]:
                        raise PermissionError(13, "Permission non accordée", src)
                    return _real(src, dst)
                with mock.patch.object(fileops, "_rename_new", rename_new):
                    got = self.go(["doc", "note"], overwrite="ask", subfolder="never")
                first, second = (os.path.basename(p) for p in asked)
                self.assertEqual(got, {first: "zip " + first, second: second})
                self.w.undo()
                self.assertEqual(tree(f"{self.d}/B"), {"doc": "doc", "note": "note"})

    def test_place_taken_at_the_last_moment(self):
        """Quelqu'un pose un fichier pendant que l'ancien part à la corbeille : il est montré à son tour."""
        def retire(place, _real=fileops._retire):
            done = _real(place)
            if not os.path.exists(f"{self.d}/témoin"):
                write(f"{self.d}/témoin", "")
                write(str(place), "précieux")
            return done
        self.zip("doc")
        self.w = Host()
        asked = answers(self.w, "replace", "rename")
        with mock.patch.object(fileops, "_retire", retire):
            got = self.go(["doc"], overwrite="ask", subfolder="never")
        self.assertEqual(([there for _new, there, _again in asked], SAID), (["doc", "précieux"], []))
        self.assertEqual(sorted(got.values()), ["précieux", "zip doc"])
        self.w.undo()
        self.assertEqual(sorted(tree(f"{self.d}/B").values()), ["doc", "précieux"])


def make_pdf(path: str, pages: int = 3):
    """Un PDF plein d'images bruitées : Ghostscript l'allège."""
    import cairo
    page = cairo.PDFSurface(path, 200, 200)
    c = cairo.Context(page)
    for _n in range(pages):
        noise = cairo.ImageSurface.create_for_data(bytearray(os.urandom(500 * 500 * 4)), cairo.FORMAT_RGB24, 500, 500)
        c.save()
        c.scale(0.4, 0.4)
        c.set_source_surface(noise)
        c.paint()
        c.restore()
        c.show_page()
    page.finish()


class ToolTest(_Quiet):
    """Compresser, éclater un PDF, réduire une photo : Ctrl+Z défaisait l'opération d'AVANT, sans un mot."""

    def fresh(self, *files) -> dict:
        """Un dossier neuf ; l'opération d'avant est un renommage. Rend l'arbre."""
        SAID.clear()
        self.d, self.w = tempfile.mkdtemp(dir=cases.HOME), Host()
        for f in files:
            write(f"{self.d}/{f}", os.urandom(20000).hex())
        write(f"{self.d}/rapport", "")
        self.w._push_undo(("rename", f"{self.d}/rapport", fileops.placed(fileops.rename(f"{self.d}/rapport", "final"))))
        return tree(self.d)

    def compress(self, *names, fmt="zip", each=False, **options) -> dict:
        self.w._run_create([f"{self.d}/{n}" for n in names], f"{self.d}/x.{fmt}",
                           archive.CreateOptions(fmt=fmt, **options), each)
        return tree(self.d)

    def undone(self, before: dict, label: str, after=None):
        """Ctrl+Z rend l'arbre d'avant ; Ctrl+Maj+Z celui d'après, s'il n'y avait rien à remplacer (after). Puis encore
        Ctrl+Z : l'opération d'avant."""
        self.assertEqual(self.w.undo_label(self.w.undo_stack[-1]), label)
        self.w.undo()
        self.assertEqual((tree(self.d), SAID), (before, []))
        if after is None:
            self.assertEqual(self.w.redo_stack, [])
        else:
            self.w.redo()
            self.assertEqual((tree(self.d), SAID), (after, []))
            self.w.undo()
            self.assertEqual((tree(self.d), SAID), (before, []))
        self.previous()

    def previous(self):
        self.w.undo()
        self.assertIn("rapport", tree(self.d))
        self.assertEqual(self.w.undo_stack, [])

    def said(self) -> str:
        return " ".join([*SAID, *(entry[2] or "" for entry in cases.LOG if entry[0] == "job")])

    def test_compress(self):
        for fmt, options in (("zip", {}), ("tar.gz", {}), ("7z", {"volume_size": "10k"}),
                             ("tar.gz", {"volume_size": "10k"}), ("zip", {"each": True})):
            for delete in (False, True):
                with self.subTest(fmt, delete=delete, **options):
                    before = self.fresh("note", "P/doc", "P/Q/autre", "x.7z.009")
                    after = self.compress("note", "P", fmt=fmt, delete_after=delete, **options)
                    self.assertEqual(before.keys() - after.keys(), {"note", "P/doc", "P/Q/autre"} if delete else set())
                    self.assertEqual(len(after.keys() - before.keys()) > 1, bool(options))
                    self.undone(before, tr("Annuler la compression"), None if delete else after)

    def test_folder_and_its_content(self):
        """Un élément et le dossier où il est rangé (résultats de recherche), chacun dans son archive."""
        for stop in range(1, 40):
            before = self.fresh("P/doc", "P/Q/note", "P/autre")
            after = self.compress("P/doc", "P", "P/Q", each=True, delete_after=True) if stop % 2 else \
                self.compress("P", "P/doc", delete_after=True)
            self.assertFalse(before.keys() & after.keys() - {"final"})
            with stopped_at(stop):
                self.w.undo()
            if cases.LOG[-1][1] == "cancelled":
                self.w.undo()
            self.assertEqual((tree(self.d), SAID, self.w.redo_stack), (before, [], []))
            self.previous()
            if cases.LOG[-3][1] != "cancelled" and stop > 9:
                break

    def test_only_copy_stays(self):
        """Originaux partis de la corbeille depuis, ou supprimés faute de corbeille : l'archive reste, et c'est dit."""
        for how in ("tout", "un seul", "sans corbeille"):
            with self.subTest(how):
                before = self.fresh("note", "doc")
                with mock.patch.object(fileops, "throw", fileops.throw if how != "sans corbeille" else
                                       lambda _job, paths: list(paths)):
                    after = self.compress("note", "doc", delete_after=True)
                self.assertEqual(after.keys() - before.keys(), {"x.zip"})
                for info, f in fileops.trash_items(None):
                    if (fileops.trash_orig_path(info) or "").startswith(f"{self.d}/" + "doc" * (how == "un seul")):
                        f.delete(None)
                self.w.undo()
                if how == "un seul":
                    after["note"] = before["note"]                       # celui-là revient
                self.assertEqual(tree(self.d), after)
                self.assertIn(tr("Laissé en place : c'est peut-être la seule copie"), self.said())
                self.previous()

    def test_archive_modified(self):
        """L'archive d'avant n'est pas gardée (elle peut être énorme) : Ctrl+Z le dit, sans rien défaire d'autre."""
        def folder(j):
            return archive.new_folder_in_archive(j, f"{self.d}/x.zip", "neuf", "")
        for act in (lambda: self.compress("doc", update_mode="add"), lambda: self.compress("doc", update_mode="update"),
                    lambda: self.w.run_tool("edit", "", folder, lambda _j: None)):
            before = self.fresh("note", "doc")
            self.compress("note")
            act()
            after = tree(self.d)
            self.w.undo()
            self.assertEqual(tree(self.d), after)
            self.assertIn(tr("Sa version d'avant n'existe plus : laissé tel quel"), self.said())
            self.undone(before, tr("Annuler la compression"), after)

    def test_added_then_deleted(self):
        """Ajouter à une archive et supprimer les originaux : ils reviennent, l'archive reste."""
        before = self.fresh("note", "doc")
        self.compress("note")
        after = self.compress("doc", update_mode="add", delete_after=True)
        self.assertNotIn("doc", after)
        self.w.undo()
        self.assertEqual(tree(self.d), {**after, "doc": before["doc"]})
        self.assertIn("x.zip : " + tr("Sa version d'avant n'existe plus : laissé tel quel"), self.said())

    def test_original_stuck(self):
        """Un original que la corbeille refuse : l'archive est bonne, et la raison est dite."""
        self.fresh("note", "doc")

        def refused(_file, _cancellable):
            raise fileops.GLib.Error.new_literal(fileops.Gio.io_error_quark(), "Permission non accordée",
                                                 fileops.Gio.IOErrorEnum.PERMISSION_DENIED)
        with mock.patch.object(fileops.Gio.File, "trash", refused):
            after = self.compress("note", delete_after=True)
        self.assertEqual((sorted(after), SAID), (["doc", "final", "note", "x.zip"], ["note : Permission non accordée"]))

    def test_extract_and_delete(self):
        before = self.fresh("P/note", "P/doc")
        self.compress("P", delete_after=True)
        after = tree(self.d)
        self.w._extract_one(f"{self.d}/x.zip", archive.ExtractOptions(dest=self.d, delete_after=True))
        self.assertEqual(tree(self.d), before)
        self.assertEqual(self.w.undo_label(self.w.undo_stack[-1]), tr("Annuler l'extraction"))
        self.w.undo()
        self.assertEqual((tree(self.d), SAID), (after, []))
        self.undone(before, tr("Annuler la compression"))

    def test_page_restore(self):
        """« Restaurer » dans la page Corbeille."""
        before = self.fresh("note", "P/doc")
        self.w.pane = SimpleNamespace(mode="trash", refresh=lambda: None)
        self.w._trash_paths([f"{self.d}/note", f"{self.d}/P"])
        thrown = tree(self.d)
        uris = list(self.w.undo_stack[-1][2].values())
        self.w._sel = lambda: [SimpleNamespace(uri=u) for u in uris]
        self.w.restore()
        self.assertEqual(tree(self.d), before)
        self.assertEqual(self.w.undo_label(self.w.undo_stack[-1]), tr("Annuler la restauration depuis la corbeille"))
        self.w.undo()
        self.assertEqual((tree(self.d), SAID), (thrown, []))
        self.w.redo()
        self.assertEqual((tree(self.d), SAID), (before, []))

    @unittest.skipUnless(shutil.which("gs") and shutil.which("qpdf"), "ghostscript et qpdf")
    def test_pdf(self):
        go = pdf_dialogs._submit
        for name, act, label, count in (
                ("sur place", lambda src: go(self.w, "", lambda j: pdf.compress_many(j, [(src, src)], "/screen", False),
                                             lambda _j: "", kind="compress"), "Annuler la compression", 0),
                ("éclaté", lambda src: go(self.w, "", lambda j: pdf.split_pages(j, src, self.d), lambda _j: ""),
                 "Annuler la création", 3),
                ("pages", lambda src: go(self.w, "", lambda j: pdf.delete_pages(j, src, "2", f"{self.d}/b.pdf"),
                                         lambda _j: ""), "Annuler la création", 1)):
            with self.subTest(name):
                self.fresh()
                make_pdf(f"{self.d}/a.pdf")
                before = tree(self.d)
                act(f"{self.d}/a.pdf")
                after = tree(self.d)
                self.assertNotEqual(after, before)
                self.assertEqual(len(after) - len(before), count)
                self.undone(before, tr(label), after if count else None)

    @unittest.skipUnless(images.tool(), "ImageMagick")
    def test_images(self):
        for name, options in (("même format", {"rotate": 90}), ("autre format", {"fmt": "jpg"})):
            with self.subTest(name):
                self.fresh()
                for photo in ("un", "deux"):
                    subprocess.run(["convert", "-size", "40x20", "plasma:", f"{self.d}/{photo}.png"], check=True)
                os.symlink("un.png", f"{self.d}/lien.png")               # choisie sous ses deux noms
                before, chosen = tree(self.d), [f"{self.d}/{n}.png" for n in ("un", "lien", "deux")]
                o = images.Options(replace=True, **options)
                chosen = chosen if "rotate" in options else chosen[::2]
                self.w._run("", lambda j: images.process(j, chosen, o),
                            undo=lambda r: ("edit", r.new_items, r.replaced, [], r.thrown))
                self.assertNotEqual(tree(self.d), before)
                self.undone(before, tr("Annuler la modification"))
                self.assertTrue(os.path.islink(f"{self.d}/lien.png"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    def test_sound_and_playlist(self):
        self.fresh()
        for n in "ab":
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", f"{self.d}/{n}.mp3"],
                           check=True)
        before = tree(self.d)
        for func in (lambda j: media.extract_audio(j, [f"{self.d}/a.mp3"], "mp3", "medium", self.d),
                     lambda j: playlist.create(j, [f"{self.d}/a.mp3"], f"{self.d}/l.m3u")):
            self.fresh_stack()
            self.w.run_tool("create", "", func, lambda _j: None)
            after = tree(self.d)
            self.assertEqual(len(after), len(before) + 1, self.said())
            self.w.undo()
            self.assertEqual((tree(self.d), SAID), (before, []))

    def fresh_stack(self):
        self.w.undo_stack.clear()
        self.w.redo_stack.clear()

    def test_stopped_or_failed_anywhere(self):
        """« Annuler » partout où l'opération peut s'arrêter : ce qu'elle a laissé s'annule, et rien d'autre."""
        def broken(*_a):
            raise OSError(5, "Erreur d'entrée/sortie")
        for name, act in (("compresser", lambda: self.compress("note", "P")),
                          ("compresser, supprimer", lambda: self.compress("note", "P", delete_after=True)),
                          ("une par élément", lambda: self.compress("note", "P", each=True, delete_after=True)),
                          ("volumes", lambda: self.compress("P", fmt="tar.gz", volume_size="10k", delete_after=True)),
                          ("images", lambda: self.w._run("", lambda j: images.process(
                              j, [f"{self.d}/{n}.png" for n in "ab"], images.Options(replace=True, fmt="jpg")),
                              undo=lambda r: ("edit", r.new_items, r.replaced, [], r.thrown)))):
            for stop in range(1, 40):
                with self.subTest(name, arrêt=stop):
                    self.fresh("note", "P/doc")
                    if name == "images":
                        for n in "ab":
                            subprocess.run(["convert", "-size", "9x9", "plasma:", f"{self.d}/{n}.png"], check=True)
                    before = tree(self.d)
                    with stopped_at(stop):
                        act()
                    stopped = cases.LOG[-1][1] == "cancelled"
                    if len(self.w.undo_stack) > 1:
                        self.w.undo()
                    self.assertEqual((tree(self.d), SAID), (before, []))
                    self.previous()
                if not stopped:
                    break
            self.assertGreater(stop, 1, name)
        before = self.fresh("note", "doc")
        with mock.patch.object(fileops, "flush_to_disk", broken):                # disque débranché à la fin
            self.assertIn("x.zip", self.compress("note", delete_after=True))
        self.undone(before, tr("Annuler la compression"), {**before, "x.zip": mock.ANY})


class StoppedTest(_Quiet):
    """« Annuler » pendant un Ctrl+Z ou un Ctrl+Maj+Z, partout où l'opération peut s'arrêter : appuyer encore finit le
    travail. Avant la 2.9.18 l'entrée disparaissait : photos remplacées par une copie, toutes à la corbeille, les
    anciennes comme les nouvelles, et la touche suivante défaisait l'opération d'AVANT."""
    NAMES = ("un", "deux", "P/trois", "P/quatre", "P/Q/cinq")

    def transfer(self, dest, move):
        self.w.run_transfer([f"{self.d}/A/{n}" for n in ("un", "deux", "P")], f"{self.d}/{dest}", move=move)

    def throw(self):
        paths = [f"{self.d}/A/{n}" for n in ("un", "deux", "P")]
        self.w._trash_paths(paths, self.w._as_shown(paths))

    def group(self):
        self.w.pane = SimpleNamespace(mode="fs", current_dir=lambda: f"{self.d}/A")
        self.w._sel = lambda: [SimpleNamespace(path=f"{self.d}/A/{n}", name=n, is_dir=n == "P")
                               for n in ("un", "deux", "P")]
        self.w.ask_name = lambda _title, _name, _ok, make, *_a, **_k: make("Groupe")
        self.w.new_folder_with_selection()

    def extract(self, mode, dest="B"):
        self.w._extract_one(self.archive, archive.ExtractOptions(dest=f"{self.d}/{dest}", overwrite=mode,
                                                                 subfolder="never"))

    def compress(self, delete):
        self.w._run_create([f"{self.d}/A/{n}" for n in ("un", "deux", "P")], f"{self.d}/x.zip",
                           archive.CreateOptions(fmt="zip", delete_after=delete), delete is None)

    def start(self, act):
        """Une opération (renommer), puis celle-ci. Rend l'arbre d'avant et d'après."""
        self.d, self.w = tempfile.mkdtemp(dir=self.top), Host()
        self.w._select_in_folder = lambda *_a: None
        self.w._ask_conflict = lambda c, **_k: ("merge" if c.src_is_dir and c.dst_is_dir else "replace", True)
        for n in self.NAMES:
            write(f"{self.d}/A/{n}", "A " + n)
            write(f"{self.d}/B/{n}", "B " + n)
        os.mkdir(f"{self.d}/E")
        write(f"{self.d}/rapport", "")
        self.w._push_undo(("rename", f"{self.d}/rapport", fileops.placed(fileops.rename(f"{self.d}/rapport", "final"))))
        before = tree(self.d)
        act()
        return before, tree(self.d)

    def finish(self, key, stack, size) -> int:
        """Appuie jusqu'à ce que cette pile soit revenue à size ; renvoie combien de fois."""
        for n in range(1, 5):
            if len(stack) <= size:
                return n - 1
            key()
        return n

    def test_every_stop(self):
        self.top = self.d
        write(f"{self.top}/s/un", "zip")
        write(f"{self.top}/s/P/trois", "zip")
        write(f"{self.top}/s/P/neuf", "zip")
        self.archive = f"{self.top}/x.zip"
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "../x.zip", "un", "P"], cwd=f"{self.top}/s", check=True)
        for name, act, redoes in (("copier, remplacer", lambda: self.transfer("B", False), False),
                                  ("copier", lambda: self.transfer("E", False), True),
                                  ("déplacer, remplacer", lambda: self.transfer("B", True), False),
                                  ("déplacer", lambda: self.transfer("E", True), True),
                                  ("jeter", self.throw, True), ("regrouper", self.group, True),
                                  ("extraire, remplacer", lambda: self.extract("overwrite"), False),
                                  ("extraire, renommer", lambda: self.extract("rename_existing"), False),
                                  ("extraire", lambda: self.extract("rename", "E"), True),
                                  ("compresser", lambda: self.compress(False), True),
                                  ("compresser, un par un", lambda: self.compress(None), True),
                                  ("compresser, supprimer", lambda: self.compress(True), False)):
            for at_redo in (False, True)[:1 + redoes]:
                for stop in range(1, 30):
                    with self.subTest(name, rétablir=at_redo, arrêt=stop):
                        SAID.clear()
                        before, after = self.start(act)
                        undo, redo = (self.w.undo, self.w.undo_stack), (self.w.redo, self.w.redo_stack)
                        if at_redo:
                            undo[0]()
                        key, stack = redo if at_redo else undo
                        size = len(stack) - 1
                        with stopped_at(stop):
                            key()
                        stopped = cases.LOG[-1][1] == "cancelled"
                        more = self.finish(key, stack, size)
                        self.assertEqual((tree(self.d), SAID), (after if at_redo else before, []))
                        self.assertLessEqual(more, stopped)
                        self.finish(*(undo if at_redo else redo), 1 if at_redo else 0)
                        self.assertEqual((tree(self.d), SAID), (after if redoes and not at_redo else before, []))
                        self.assertEqual([e[0] for e in self.w.undo_stack][:1], ["rename"], "l'opération d'avant")
                    if not stopped:
                        break
                self.assertGreater(stop, 1, name)


class Marathon:
    """Opérations au hasard, conflits compris, pendant que quelqu'un d'autre (une deuxième fenêtre, un autre programme)
    remplace, emporte ou enregistre ce que les questions montrent. Chaque document a un contenu à lui. À chaque pas :
    aucun ne disparaît (l'arbre et les corbeilles), aucun de ceux que ce quelqu'un vient de poser ne part ni n'est copié
    sans avoir été montré, rien ne reste de caché ; et sans lui, Ctrl+Z rend l'arbre d'avant, Ctrl+Maj+Z celui d'après —
    « Annuler » en route compris, dans l'opération, dans Ctrl+Z, dans Ctrl+Maj+Z.
    trash=False : comme sur un partage réseau, ce qu'on remplace est perdu — la question l'a donc montré, ou « Appliquer à
    tous » portait sur des conflits pareils."""

    def __init__(self, seed: int, top: str, disk: str = "", trash: bool = True):
        self.rnd, self.top, self.seed, self.n, self.trash = random.Random(seed), top, seed, 0, trash
        self.roots = [top] + ([disk] if disk else [])
        self.trashes = [f"{cases.HOME}/.local/share/Trash/files",
                        *(f"{r}/.Trash-{os.getuid()}/files" for r in self.roots)]
        self.w, self.other = Host(), Window()
        self.w._ask_conflict = self.ask
        self.other._ask_conflict = lambda _c: ("skip", False)
        self.w._offer_delete = lambda _left: None
        self.known: set = set()          # tous les documents, sauf ceux qu'on a détruits exprès
        self.fixed: dict = {}            # document -> (où quelqu'un d'autre l'a posé, en combien d'exemplaires)
        self.log: list = []
        self.before: dict = {}           # l'arbre avant l'opération, et où elle va
        self.dest = ""
        self.given: list = []            # ce qu'elle range (`contents`)
        self.gone: set = set()           # ce qu'elle a le droit de détruire
        self.chosen: list = []
        self.busy = False
        self.fill()
        for root in self.roots:
            for i in range(40):
                self.new(f"{root}/réserve/{i}" + ("/doc" if i % 3 == 0 else ""))
            os.mkdir(f"{root}/ailleurs")
        time.sleep(2.2)                  # la réserve date d'AVANT : c'est ce qui distingue d'un document enregistré

    def fill(self):
        """Ce qui manque : au départ, tout ; plus tard, ce que les opérations ont fini par vider."""
        for root in self.roots:
            for folder in "ABCDE":
                if os.path.isfile(f"{root}/{folder}"):              # quelqu'un y a mis un document
                    os.rename(f"{root}/{folder}", f"{root}/ailleurs/{folder}{self.n}")
            for folder in "ABC":
                for name in ("doc", "note", "P/doc", "P/Q/note", "P/Q/doc"):
                    self.new_if_free(f"{root}/{folder}/{name}")
            self.new_if_free(f"{root}/D/doc/doc")       # « Film.mkv » dans « Film.mkv »
            self.new_if_free(f"{root}/D/doc/note")
            self.new_if_free(f"{root}/D/P")             # un fichier là où les autres ont un dossier
            with contextlib.suppress(OSError):
                os.makedirs(f"{root}/E/P")

    def new_if_free(self, path: str):
        if not os.path.lexists(path):
            with contextlib.suppress(OSError):          # un fichier là où il faudrait un dossier
                self.new(path)

    def new(self, path: str) -> str:
        self.n += 1
        doc = f"{self.seed}.{self.n:05}"                # la corbeille est commune à toutes les graines
        write(path, doc)                                # sur place : l'élément reste le même
        self.known.add(doc)
        return doc

    def docs(self, *tops) -> dict:
        """{document : [ses places]}"""
        out: dict = {}
        for top in tops:
            for path in [top] if os.path.isfile(top) else [os.path.join(r, f) for r, _d, fs in os.walk(top) for f in fs]:
                if "/.Trash-" not in path or top in self.trashes:
                    out.setdefault(read(path), []).append(path)
        return out

    def everything(self, trash=False) -> dict:
        return {p: d for d, places in self.docs(*self.roots, *(self.trashes if trash else ())).items() for p in places}

    def paths(self, folders=False) -> list:
        out = []
        for root in self.roots:
            for folder, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in ("réserve", "ailleurs") and not d.startswith(".Trash-"))
                if folder != root or folders:
                    out += [os.path.join(folder, n) for n in dirs + ([] if folders else sorted(files))]
        return out

    # -- quelqu'un d'autre
    def someone(self, c=None):
        """Pendant la question c : remplace, emporte ou enregistre un des éléments en jeu, ou un de leurs dossiers."""
        above = [p + "/" for p in self.chosen] + ([c.dst + "/"] if c is not None else [])
        targets = [p for p in self.chosen if not p.startswith(tuple(above))]         # dedans : il part avec son dossier
        if c is not None:
            targets += [c.src, c.dst, c.dst, os.path.dirname(c.dst), os.path.dirname(c.src)]
        targets = [p for p in targets if os.path.lexists(p) and p not in self.roots and "/.odysseus-" not in p]
        if not targets:
            return
        path, what = self.rnd.choice(targets), self.rnd.choice(["remplace", "remplace", "emporte", "enregistre"])
        root = next(r for r in reversed(self.roots) if path.startswith(r + "/"))
        if what == "enregistre":
            if not os.path.isfile(path):
                return
            self.known.discard(read(path))
            doc = self.new(path if self.rnd.random() < 0.5 else f"{root}/ailleurs/tmp")
            if os.path.exists(f"{root}/ailleurs/tmp"):
                os.rename(f"{root}/ailleurs/tmp", path)
            # enregistré pendant deux questions de suite : la troisième n'est pas posée (`fileops._seen`)
            touched = [path] if c is not None and path == c.dst and c.again != 2 else []
            if c is None:
                self.known.discard(doc)             # la question « Supprimer ? » porte sur le document, quoi qu'il dise
        else:
            touched = [f"{root}/ailleurs/{self.n}-{len(os.listdir(f'{root}/ailleurs'))}"]
            self.move(path, touched[0])
            stock = sorted(os.listdir(f"{root}/réserve"))
            if what == "remplace" and stock and os.path.isdir(os.path.dirname(path)):
                self.move(f"{root}/réserve/{self.rnd.choice(stock)}", path)
                touched.append(path)
        held = self.docs(*self.roots, *self.trashes)
        for doc, places in self.docs(*touched).items():
            # posé dans un dossier choisi, il part avec lui ; double d'un élément choisi, celui-ci est encore à copier
            if not places[0].startswith(tuple(above)) and \
                    not any(p.startswith(tuple(self.chosen)) for p in held[doc] if p not in places):
                self.fixed[doc] = places[0], len(held[doc])
        self.log.append(f"      (pendant ce temps : {what} {self.short(path)})")
        DONE[what] += 1

    def move(self, src: str, dst: str):
        if self.rnd.random() < 0.5:
            os.rename(src, dst)
            return
        folder = os.path.dirname(dst)                   # par une autre fenêtre d'Odysseus
        self.other.run_transfer([src], folder, move=True)
        if os.path.basename(src) != os.path.basename(dst):
            os.rename(os.path.join(folder, os.path.basename(src)), dst)

    def ask(self, c) -> tuple:
        for doc in {**self.docs(c.src), **self.docs(c.dst)}:
            self.fixed.pop(doc, None)                   # montré : la réponse vaut pour lui
        both = c.src_is_dir and c.dst_is_dir
        choice = self.rnd.choices(["merge" if both else "replace", "rename", "skip", "cancel"], [8, 1, 1, 0.3])[0]
        DONE["reposées" if c.again else "questions"] += 1
        for_all = not self.busy and self.rnd.random() < 0.25
        self.log.append(f"      {self.short(c.src)} sur {self.short(c.dst)} ? {choice}" + " (reposée)" * bool(c.again) +
                        " pour tous" * for_all)
        shown = self.docs(c.dst)
        ours = any(self.before.get(p) != d for d, places in shown.items() for p in places)       # posé par l'opération
        if self.busy and self.rnd.random() < 0.7:
            self.someone(c)
            if c.again == 2:
                shown = self.docs(c.dst)                # il change sans arrêt, c'est dit : la réponse vaut quand même
        if choice == "replace" and not self.trash:
            self.gone |= {d for d in shown if d not in self.fixed}
            if for_all:
                self.gone |= self.alike(c.src_is_dir, c.dst_is_dir, ours)
        return choice, for_all

    def alike(self, src_is_dir: bool, dst_is_dir: bool, ours: bool = False) -> set:
        """Ce que remplacent les conflits de ce genre : des éléments qui étaient là avant l'opération ou (ours) un élément
        choisi qu'elle vient de poser, quand un autre porte le même nom."""
        out: set = set()
        for rel, is_dir, path in self.given:
            twins = [p for r, d, p in self.given if r == rel and d == dst_is_dir and p != path]
            for place in twins if ours else [f"{self.dest}/{rel}"]:
                if is_dir == src_is_dir and dst_is_dir != (place in self.before):
                    out |= {d for p, d in self.before.items() if p == place or p.startswith(place + "/")}
        return out

    def short(self, path: str) -> str:
        for i, root in enumerate(self.roots):
            if path.startswith(root):
                return "TU"[i] + path[len(root):]
        return path

    # -- un pas
    def step(self) -> str:
        """Une opération ; renvoie ce qui ne va pas, ou ""."""
        if len(self.paths()) < 20:
            self.fill()
        rnd, paths = self.rnd, self.paths()
        kind = rnd.choices(["move", "copy", "trash", "undo", "redo", "delete", "extract", "compress"],
                           [10, 3, 1, 5, 2, 1, 3, 3])[0]
        self.busy, self.fixed = rnd.random() < 0.6, {}
        dest = rnd.choice(self.paths(folders=True))
        kinds: dict = {}
        self.chosen = [p for p in rnd.sample(paths, min(len(paths), rnd.choice([1, 1, 2, 3])))
                       if not self.tangled(p, dest)
                       and kinds.setdefault(os.path.basename(p), os.path.isdir(p)) == os.path.isdir(p)]
        before, stack = self.everything(), len(self.w.undo_stack)
        self.before, self.dest, self.gone, self.given = before, dest, set(), self.contents(self.chosen)
        held = {doc: os.stat(path).st_ino for path, doc in self.everything(trash=True).items()}
        self.log = [kind if kind in ("undo", "redo") else
                    f"{kind} {[self.short(p) for p in self.chosen]} -> {self.short(dest)}"]
        SAID.clear()
        DONE[kind] += 1
        with mock.patch.object(fileops, "_retire", fileops._retire if self.trash else lambda _place: False), \
                mock.patch.object(fileops, "throw", fileops.throw if self.trash else lambda _j, paths: list(paths)), \
                self.maybe_stopped(kind):
            getattr(self, "do_" + kind)(dest)
        problem = self.check()
        self.renumber(held)
        # sans corbeille, Ctrl+Z ne rend pas ce qu'on a remplacé
        if not problem and kind in ("move", "copy", "extract", "compress") and not (self.busy or self.gone) and \
                len(self.w.undo_stack) > stack:
            after, plain = self.everything(), not any(self.w.undo_stack[-1][2:])     # un remplacement ne se rejoue pas
            self.press(self.w.undo, self.w.undo_stack, len(self.w.undo_stack) - 1)
            problem = self.check() or self.differs(before, "Ctrl+Z")
            if not problem and plain and self.w.redo_stack and rnd.random() < 0.7:
                self.press(self.w.redo, self.w.redo_stack, 0)
                problem = self.check() or self.differs(after, "Ctrl+Maj+Z")
        return problem and problem + "\n   " + "\n   ".join(self.log) + f"\n   dit : {SAID}"

    @contextlib.contextmanager
    def maybe_stopped(self, what: str):
        """« Annuler », une fois sur cinq, n'importe où."""
        stop = 0 if self.busy or self.rnd.random() < 0.8 else self.rnd.randint(1, 12)
        cases.LOG.clear()
        with stopped_at(stop):
            yield
        if stop and any(e[:2] == ("job", "cancelled") for e in cases.LOG):
            self.log.append(f"      ({what} : « Annuler » au point {stop})")
            DONE["arrêtées"] += 1

    def press(self, key, stack: list, size: int):
        """Ctrl+Z ou Ctrl+Maj+Z, et encore si on l'a arrêté en route."""
        with self.maybe_stopped(key.__name__):
            key()
        for _n in range(3):
            if len(stack) > size:
                key()

    @staticmethod
    def contents(paths: list) -> list:
        """(place sous le dossier d'arrivée, dossier ?, chemin) de ces éléments et de tout ce qu'ils contiennent."""
        out = [(os.path.basename(p), os.path.isdir(p), p) for p in paths]
        for p in paths:
            for folder, dirs, files in os.walk(p):
                rel = os.path.relpath(folder, os.path.dirname(p))
                out += [(f"{rel}/{n}", n in dirs, f"{folder}/{n}") for n in dirs + files]
        return out

    @staticmethod
    def tangled(path: str, dest: str) -> bool:
        """Limites connues, écartées ; rien n'y est perdu, mais Ctrl+Z ne range pas tout. « P/P/P », le deuxième versé
        dans le premier : le troisième a pour destination… le deuxième, en train de partir. Et (kinds) un dossier versé
        dans un autre, qu'un fichier du même nom, choisi aussi, remplace ensuite : ses copies y restent."""
        into = f"{dest}/{os.path.basename(path)}/"
        return path.startswith(into) and os.path.lexists(f"{path}/{path[len(into):].split('/')[0]}")

    def renumber(self, held: dict):
        """Une copie est un document de plus : avec le même contenu, sa perte ne se verrait pas."""
        for doc, places in self.docs(*self.roots, *self.trashes).items():
            for path in sorted(places, key=lambda p: os.stat(p).st_ino != held.get(doc))[1:]:       # l'original d'abord
                self.new(path)

    def do_move(self, dest):
        self.w.run_transfer(self.chosen, dest, move=True)

    def do_copy(self, dest):
        self.w.run_transfer(self.chosen, dest, move=False)

    def do_trash(self, _dest):
        ours = self.w._as_shown(self.chosen)
        self.question(lambda: self.w._trash_paths(self.chosen, ours))

    def do_undo(self, _dest):
        self.w.undo_stack and self.w.undo()

    def do_redo(self, _dest):
        self.w.redo_stack and self.w.redo()

    def do_delete(self, _dest):
        shown = self.docs(*self.chosen)
        ours = self.w._as_shown(self.chosen)
        self.question(lambda: Job("", lambda j: fileops.delete(j, ours())).run_sync())
        self.known -= {d for d in shown if d not in self.fixed}

    def do_extract(self, dest):
        source, rnd = tempfile.mkdtemp(dir=cases.BASE), self.rnd
        inside = [self.new(f"{source}/{name}") for name in rnd.choice([("doc", "P/doc"), ("doc", "P"), ("P/doc", "P/Q")])]
        self.given = self.contents([f"{source}/{n}" for n in os.listdir(source)])
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "x.zip", *os.listdir(source)], cwd=source, check=True)
        mode = "ask" if self.busy else rnd.choice(["ask", "ask", "overwrite", "rename", "skip", "rename_existing"])
        o = archive.ExtractOptions(dest=dest, overwrite=mode, subfolder=rnd.choice(["never", "never", "always", "smart"]),
                                   files=rnd.choice([[], [], [], ["P"]]), delete_after=self.trash and rnd.random() < 0.3)
        self.log[0] += f" {mode} {o.subfolder} {o.files}" + " puis supprimer" * o.delete_after
        if mode == "overwrite" and not self.trash:       # sans question : jamais tout un dossier à cause d'un fichier
            self.gone = self.alike(False, False) | self.alike(True, False)
        self.w._extract_one(f"{source}/x.zip", o)
        self.known -= set(inside) - self.docs(*self.roots, *self.trashes).keys()

    def do_compress(self, dest):
        rnd = self.rnd
        o = archive.CreateOptions(fmt=rnd.choice(["zip", "zip", "tar.gz"]), level=1, delete_after=rnd.random() < 0.6,
                                  volume_size=rnd.choice(["", "", "", "100"]))
        each = rnd.random() < 0.3
        self.log[0] += f" {o.fmt} {o.volume_size}" + " une par élément" * each + " puis supprimer" * o.delete_after
        if o.delete_after and not self.trash:            # l'archive en garde la seule copie : pas d'annulation
            self.gone = {"", *self.docs(*self.chosen)}
        self.w._run_create(self.chosen, f"{dest}/lot.{o.fmt}", o, each)

    def question(self, act):
        if self.busy:
            self.someone()
        act()

    # -- ce qui doit toujours être vrai
    def check(self) -> str:
        held = self.docs(*self.roots, *self.trashes)
        lost = self.known - held.keys()
        self.known -= lost & self.gone
        if lost - self.gone:
            return f"perdu : {sorted(lost - self.gone)}"
        for doc, (place, count) in self.fixed.items():
            if doc in self.known and (place not in held[doc] or len(held[doc]) > count):
                return f"touché sans avoir été montré : {doc}, posé en {self.short(place)} ({count} en tout), est en " \
                       f"{[self.short(p) for p in held[doc]]}"
        # le dossier où l'on extrait, emporté ailleurs pendant la question, part avec notre dossier de travail
        hidden = [p for p in self.everything() if "/.odysseus-" in p and "/ailleurs/" not in p]
        return f"resté caché : {hidden}" if hidden else ""

    def differs(self, wanted: dict, what: str) -> str:
        now = self.everything()
        bad = {self.short(p): (wanted.get(p), now.get(p)) for p in sorted({*wanted, *now}) if wanted.get(p) != now.get(p)}
        return f"{what} ne rend pas le même arbre (voulu, obtenu) : {bad}" if bad else ""


class MarathonTest(_Quiet):
    SEED, STEPS = 2917, 150

    def test_marathon(self):
        disk = f"{self.d}/disque"
        for at, where in enumerate(("", disk if real_disk(self, disk) else "", "")):
            top = tempfile.mkdtemp(dir=self.d)
            world = Marathon(self.SEED + at, top, where, trash=at < 2)
            for i in range(self.STEPS):
                problem = world.step()
                self.assertFalse(problem, f"graine {self.SEED + at}, pas {i} : {problem}")


if __name__ == "__main__":
    seed, seconds = int(sys.argv[1]), float(sys.argv[2])
    setUpModule()
    test = MarathonTest()
    test.setUp()
    end, steps, bad = time.monotonic() + seconds, 0, 0
    with contextlib.suppress(KeyboardInterrupt):
        while time.monotonic() < end and bad < 4:
            spot = f"{test.d}/disque{seed}" if "--disque" in sys.argv else ""
            world = Marathon(seed, tempfile.mkdtemp(dir=test.d), spot if spot and real_disk(test, spot) else "",
                             "--sans-corbeille" not in sys.argv)
            for _i in range(200):
                steps += 1
                if problem := world.step():
                    print(f"## graine {seed}, pas {_i} : {problem}\n", flush=True)
                    bad += 1
                    break
            seed += 1
    print(f"== {steps} pas, {bad} en échec ; {dict(DONE)}")
    test.doCleanups()
    tearDownModule()
