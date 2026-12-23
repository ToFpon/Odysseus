"""Une question (« Remplacer ? », « Fusionner ? », « Supprimer ? ») peut rester ouverte longtemps. Pendant ce temps, une
autre opération ou un autre programme change les fichiers : la réponse ne vaut que pour ce que la question montrait
(rapport de Codex sur la 2.9.16). Vraie classe FileActions, vraie corbeille de GVfs, dossier personnel jetable.

    dbus-run-session -- python3.12 -m unittest tests.test_questions
    dbus-run-session -- python3.12 tests/question_cases.py GRAINE SECONDES [--disque]      le marathon, plus longtemps
"""

import contextlib
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

import undo_audit_cases as cases
from undo_audit_cases import Win, af, fileops, read, real_disk, write

from odysseus.backend import archive
from odysseus.backend.engine import Job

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


def extract(path: str, dest: str, ask) -> Job:
    options = archive.ExtractOptions(dest=dest, overwrite="ask", subfolder="never", ask=ask)
    return Job("extraction", lambda j: archive.extract(j, path, options)).run_sync()


class _Quiet(unittest.TestCase):
    def setUp(self):
        if not cases.gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        for name, new in (("manager", cases._Mgr()), ("toast", mock.Mock()), ("finished_toast", mock.Mock()),
                          ("alert", lambda _w, title, text="", **_k: SAID.append(text))):
            patch = mock.patch.object(af, name, new)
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


class Marathon:
    """Opérations au hasard, conflits compris, pendant que quelqu'un d'autre (une deuxième fenêtre, un autre programme)
    remplace, emporte ou enregistre ce que les questions montrent. Chaque document a un contenu à lui. À chaque pas :
    aucun ne disparaît (l'arbre et les corbeilles), aucun de ceux que ce quelqu'un vient de poser ne part ni n'est copié
    sans avoir été montré, rien ne reste de caché ; et sans lui, Ctrl+Z rend l'arbre d'avant, Ctrl+Maj+Z celui d'après."""

    def __init__(self, seed: int, top: str, disk: str = ""):
        self.rnd, self.top, self.seed, self.n = random.Random(seed), top, seed, 0
        self.roots = [top] + ([disk] if disk else [])
        self.trashes = [f"{cases.HOME}/.local/share/Trash/files",
                        *(f"{r}/.Trash-{os.getuid()}/files" for r in self.roots)]
        self.w, self.other = Window(), Window()
        self.w._ask_conflict = self.ask
        self.other._ask_conflict = lambda _c: ("skip", False)
        self.w._offer_delete = lambda _left: None
        self.known: set = set()          # tous les documents, sauf ceux qu'on a détruits exprès
        self.fixed: dict = {}            # document -> (où quelqu'un d'autre l'a posé, en combien d'exemplaires)
        self.log: list = []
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
        self.log.append(f"      {self.short(c.src)} sur {self.short(c.dst)} ? {choice}" + " (reposée)" * bool(c.again))
        if self.busy and self.rnd.random() < 0.7:
            self.someone(c)
        return choice, not self.busy and self.rnd.random() < 0.15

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
        kind = rnd.choices(["move", "copy", "trash", "undo", "redo", "delete", "extract"], [10, 3, 1, 5, 2, 1, 1])[0]
        self.busy, self.fixed = rnd.random() < 0.6, {}
        dest = rnd.choice(self.paths(folders=True))
        kinds: dict = {}
        self.chosen = [p for p in rnd.sample(paths, min(len(paths), rnd.choice([1, 1, 2, 3])))
                       if not self.tangled(p, dest)
                       and kinds.setdefault(os.path.basename(p), os.path.isdir(p)) == os.path.isdir(p)]
        before, stack = self.everything(), len(self.w.undo_stack)
        held = {doc: os.stat(path).st_ino for path, doc in self.everything(trash=True).items()}
        self.log = [kind if kind in ("undo", "redo") else
                    f"{kind} {[self.short(p) for p in self.chosen]} -> {self.short(dest)}"]
        SAID.clear()
        DONE[kind] += 1
        getattr(self, "do_" + kind)(dest)
        problem = self.check()
        self.renumber(held)
        if not problem and kind in ("move", "copy") and not self.busy and len(self.w.undo_stack) > stack:
            after = self.everything()
            self.w.undo()
            problem = self.check() or self.differs(before, "Ctrl+Z")
            if not problem and self.w.redo_stack and rnd.random() < 0.7:
                self.w.redo()
                problem = self.check() or self.differs(after, "Ctrl+Maj+Z")
        return problem and problem + "\n   " + "\n   ".join(self.log) + f"\n   dit : {SAID}"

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
        source = tempfile.mkdtemp(dir=cases.BASE)
        inside = [self.new(f"{source}/{name}") for name in ("doc", "P/doc")]
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "x.zip", "doc", "P"], cwd=source, check=True)

        def ask(c):
            shown = self.docs(c.dst)
            choice, _for_all = self.ask(c)
            if choice == "replace":                     # l'existant est supprimé : c'est ce que dit cette question
                self.known -= {d for d in shown if d not in self.fixed}
            return choice, False
        extract(f"{source}/x.zip", dest, ask)
        self.known -= set(inside) - self.docs(*self.roots).keys()

    def question(self, act):
        if self.busy:
            self.someone()
        act()

    # -- ce qui doit toujours être vrai
    def check(self) -> str:
        held = self.docs(*self.roots, *self.trashes)
        lost = self.known - held.keys()
        if lost:
            return f"perdu : {sorted(lost)}"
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
        for at, where in enumerate(("", disk if real_disk(self, disk) else "")):
            top = tempfile.mkdtemp(dir=self.d)
            world = Marathon(self.SEED + at, top, where)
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
            world = Marathon(seed, tempfile.mkdtemp(dir=test.d), spot if spot and real_disk(test, spot) else "")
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
