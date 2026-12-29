"""Une question (« Remplacer ? », « Fusionner ? », « Supprimer ? ») peut rester ouverte longtemps. Pendant ce temps, une
autre opération ou un autre programme change les fichiers : la réponse ne vaut que pour ce que la question montrait
(rapport de Codex sur la 2.9.16). Vraie classe FileActions, vraie corbeille de GVfs, dossier personnel jetable.

    dbus-run-session -- python3.12 -m unittest tests.test_questions
    dbus-run-session -- python3.12 tests/question_cases.py GRAINE SECONDES [--disque] [--sans-corbeille] [--simple]
        [--comme=cifs|vfat|barre]                                                                           le marathon
"""

import builtins
import contextlib
import ctypes
import errno
import io
import itertools
import mmap
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gi.repository import Gio, GLib

import undo_audit_cases as cases
from undo_audit_cases import Win, af, fileops, read, real_disk, tr, write

from odysseus.backend import archive, batchrename, folder_prefs, fsinfo, images, keep, media, pdf, photometa, playlist  # noqa: E501
from odysseus.backend import search, tools
from odysseus.backend.engine import Job, Original, ToolError, normal_mode, settle_date
from odysseus.ui import actions_archives as aa
from odysseus.ui import pdf_dialogs, properties

setUpModule, tearDownModule = cases.setUpModule, cases.tearDownModule
SAID: list = []
DONE: Counter = Counter()                # ce que le marathon a fait, pour savoir ce qu'il éprouve


def tree(top: str) -> dict:
    """{chemin : contenu}, dossiers vides compris. NAS, noyau récent : un fichier supprimé à l'instant où il le referme reste
    là, une seconde au plus, sous un nom que le noyau lui donne ; on attend qu'il parte."""
    for _try in range(50):
        out = {}
        for folder, dirs, files in os.walk(top):
            for name in files + [d for d in dirs if not os.listdir(os.path.join(folder, d))]:
                path = os.path.join(folder, name)
                out[os.path.relpath(path, top)] = read(path) if os.path.isfile(path) else ""
        if not any(os.path.basename(path).startswith(".__smb") for path in out):
            break
        time.sleep(0.1)
    return out


def replace_in(window, paths: list, old: str, new: str, backup: bool = False, meanwhile=lambda: None):
    """F8, « Remplacer les lignes cochées » : toutes celles de ces fichiers qui contiennent old."""
    shown = {p: {i: line for i, line in enumerate(read(p).split("\n"), 1) if old in line} for p in paths}
    meanwhile()
    query = search.Query(pattern=old, folder="/", case=True)
    window.run_tool("kept", "", lambda j: search.apply_replace(query, shown, new, backup, None, j), lambda _j: None)


def kept_versions() -> list:
    return [os.path.join(d, n) for d, _dirs, names in os.walk(keep.UNDO_DIR) for n in names]


def change_rights(window, folder: str, files: int, folders: int):
    """Propriétés, « Changer les permissions des fichiers inclus »."""
    window._run("", lambda j: properties.chmod_tree(j, folder, files, 0o666, folders, 0o777),
                undo=lambda r: ("chmod", r.kept) if r.kept else None)


def rights(top: str) -> dict:
    out = {}
    for folder, dirs, files in os.walk(top):
        for path in [folder] + [os.path.join(folder, n) for n in files]:
            with contextlib.suppress(PermissionError):              # le propriétaire s'est retiré l'accès
                s = os.lstat(path)
                out[os.path.relpath(path, top)] = oct(s.st_mode & 0o7777), s.st_gid
    return out


@contextlib.contextmanager
def no_privilege():
    """root passe outre la lecture seule : privé de ce droit (ce fil, et ce qu'il lance : 7-Zip), il est arrêté comme
    tout le monde. Il ne peut plus monter de disque non plus."""
    libc, head, caps = ctypes.CDLL(None), (ctypes.c_uint32 * 2)(0x20080522, 0), (ctypes.c_uint32 * 6)()
    libc.capget(head, caps)
    before, bits = caps[0], libc.prctl(27)              # PR_GET_SECUREBITS
    caps[0] &= ~0b110                                   # CAP_DAC_OVERRIDE, CAP_DAC_READ_SEARCH
    libc.capset(head, caps)
    libc.prctl(28, bits | 1)                            # SECBIT_NOROOT : lancer un programme ne rend rien
    try:
        yield
    finally:
        libc.prctl(28, bits)
        caps[0] = before
        libc.capset(head, caps)


@contextlib.contextmanager
def opened(*paths):
    """Ces éléments et leurs dossiers, modifiables le temps d'agir : quelqu'un d'autre en a le droit, lui."""
    held = []
    for path in {p: 1 for path in paths for p in (os.path.dirname(path), path)}:
        if os.path.exists(path) and not os.access(path, os.W_OK, effective_ids=True):
            held.append((os.open(path, os.O_PATH), os.stat(path).st_mode & 0o7777))
            os.chmod(path, held[-1][1] | 0o200)
    try:
        yield
    finally:
        for fd, mode in held:
            os.chmod(f"/proc/self/fd/{fd}", mode)
            os.close(fd)


@contextlib.contextmanager
def taken_for(kind: str, where: str):
    """Odysseus croit que where est un support d'un autre genre : « cifs », un NAS monté par fstab ; « vfat », une clé ;
    « barre », un NAS ouvert par la barre latérale, qui peut encore tout perdre (`fsinfo.unsure`). Rien n'y est sûr que la
    taille et la date. (Les vrais ont été essayés dans une machine virtuelle : voir CLAUDE.md.)"""
    mounts, where, unsure = fsinfo.mounts, os.path.realpath(where), kind == "barre"

    @contextlib.contextmanager
    def alone(path, name="", **at):          # un vrai NAS pris pour une clé : pas de bail à y demander, Samba le refuse parfois
        yield not fsinfo._written_here(path, name, **at)
    alone = alone if fsinfo.trust(where + "/") == "network" else fsinfo.alone
    with mock.patch.object(fsinfo, "mounts", lambda: [(where, "cifs" if unsure else kind)] + mounts()), \
            mock.patch.object(fsinfo, "alone", alone), \
            mock.patch.object(fsinfo, "unsure", lambda p: unsure and f"{os.path.realpath(p)}/".startswith(where + "/")), \
            mock.patch.object(fileops, "ASIDE_S", 0), mock.patch.object(fileops, "_exchange", lambda _a, _b: False):
        yield


def shortcut(folder: str) -> str:
    """Un raccourci du dossier personnel vers ce dossier, comme « ~/Vidéos » vers un NAS."""
    link = f"{tempfile.mkdtemp(dir=cases.HOME)}/Vidéos"
    os.symlink(folder, link)
    return link


REMEMBERED: dict = {}                    # chemin -> ce que le noyau en garde en mémoire ; None : rien de ce nom
NUMBERS: dict = {}                       # le même, un fichier : l'ancien lui-même, que le noyau ouvrirait
ENTRUSTED: set = set()                   # chemins dont le noyau tient le nom pour garanti : ouverts, périmés, confiés
SHORTCUTS: dict = {}                     # raccourci d'ici -> dossier du NAS où il mène (`ShortcutTest`)
RECENT = SimpleNamespace(on=False)       # imiter un noyau récent


def on_nas(path: str) -> str:
    return next((to + path[len(link):] for link, to in SHORTCUTS.items() if f"{path}/".startswith(link + "/")), path)


@contextlib.contextmanager
def remembering(where: str):
    """Odysseus croit que where est un NAS monté en NFS. Le noyau y répond de mémoire, jusqu'à une minute, sauf si on lui
    demande exprès d'interroger le serveur (statx) : ce que fait un `colleague` ne se voit pas. Et rien n'y est renommé
    « sans écraser ». Un fichier s'y ouvre par son numéro : l'ancien, rangé ailleurs ; confié alors à ce PC, sauf en
    O_DIRECT, son ancien nom passe pour bon quoi qu'on demande, tant qu'on ne relit pas son dossier. RECENT : le nom d'un
    dossier aussi, comme Linux 6.19 et suivants. (Mesuré sur de vrais NFS et Samba ; là, on_support n'imite rien.)"""
    ask, rename, looks, scandir = getattr(fsinfo, "full_stat", None), fileops._rename2, (os.lstat, os.stat), os.scandir
    rmdir, open_fd = os.rmdir, os.open

    def moved(path) -> bool:
        """Un dossier que ce nom ne désigne plus."""
        held = REMEMBERED[path]
        with contextlib.suppress(FileNotFoundError):
            return bool(held) and stat.S_ISDIR(held.st_mode) and looks[0](path).st_ino != held.st_ino
        return bool(held) and stat.S_ISDIR(held.st_mode)

    def full_stat(path, flags, mask):
        for p in [p for p in REMEMBERED if flags & 0x2000 and path in (p, os.path.dirname(p))]:
            if not (RECENT.on and moved(p) or p in ENTRUSTED):
                del REMEMBERED[p]
        return ask(path, flags, mask)

    def reread(path="."):
        for p in [p for p in REMEMBERED if on_nas(str(path)) == os.path.dirname(p)]:
            del REMEMBERED[p]
            ENTRUSTED.discard(p)
        return scandir(path)

    def by_number(path, flags, *more, **at):
        p = on_nas(path) if isinstance(path, str) else None
        old = REMEMBERED.get(p) and not flags & (os.O_CREAT | os.O_PATH) and NUMBERS.get(p)
        if not old:
            return open_fd(path, flags, *more, **at)
        now = looks[0](p) if os.path.lexists(p) else None
        if not os.fstat(old.fd).st_nlink or now and now.st_ino == REMEMBERED[p].st_ino:
            del REMEMBERED[p]                       # l'ancien n'existe plus, ou c'est lui : tout est redemandé
            return open_fd(path, flags, *more, **at)
        if not flags & os.O_DIRECT:
            ENTRUSTED.add(p)
        return open_fd(f"/proc/self/fd/{old.fd}", flags & ~os.O_NOFOLLOW)

    def opened(path, mode="r", *more, **how):
        return io.open(path, mode, *more, **{"opener": by_number, **how} if isinstance(path, str) else how)

    def remove(path, **more):
        """Le noyau y voit encore un dossier ; le serveur, lui, retire ce qui porte ce nom, fichier compris."""
        held = isinstance(path, str) and REMEMBERED.get(on_nas(path))
        there = held and stat.S_ISDIR(held.st_mode) and looks[0](path)
        (os.remove if there and not stat.S_ISDIR(there.st_mode) else rmdir)(path, **more)

    def from_memory(real):
        def look(path, *args, **more):
            held = REMEMBERED.get(on_nas(path), 0) if isinstance(path, str) else 0
            if held is None:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
            return held or real(path, *args, **more)
        return look
    REMEMBERED.clear(), NUMBERS.clear(), ENTRUSTED.clear()
    with taken_for("nfs4", where), mock.patch.object(fsinfo, "full_stat", full_stat, create=True), \
            mock.patch.object(os, "open", by_number), mock.patch.object(builtins, "open", opened), \
            mock.patch.object(fsinfo, "delegates", lambda _kind: RECENT.on, create=True), \
            mock.patch.object(os, "scandir", reread), mock.patch.object(os, "rmdir", remove), \
            mock.patch.object(fileops, "_rename2", lambda a, b, how: where not in on_nas(b) and rename(a, b, how)), \
            mock.patch.object(os, "lstat", from_memory(looks[0])), mock.patch.object(os, "stat", from_memory(looks[1])):
        yield


@contextlib.contextmanager
def colleague(path: str):
    """Ce qu'un collègue fait à path depuis un autre PC. Rend ce chemin, vu de chez lui."""
    held = {}
    for p in on_nas(path), os.path.dirname(on_nas(path)):
        held[p] = None
        with contextlib.suppress(FileNotFoundError):
            held[p] = os.lstat(p)
            NUMBERS[p] = fileops._Held(p) if stat.S_ISREG(held[p].st_mode) else None
    ENTRUSTED.difference_update(held)          # le serveur les reprend d'abord
    yield path
    REMEMBERED.update(held)
    fsinfo._asked = "", 0.0                    # il ne le fait pas dans le dixième de seconde qui suit notre regard


@contextlib.contextmanager
def ignoring_case(root: str):
    """Un NAS Windows, ou un TrueNAS réglé pour eux : « photo » y désigne « Photo », et le nom est pris."""
    listdir, patches = os.listdir, []

    def plain(name):
        return unicodedata.normalize("NFC", name.casefold())       # et « é » s'écrit de deux façons

    def real(path):
        if not str(path).startswith(root + "/"):
            return path
        folder, name = os.path.split(path)
        folder = real(folder)
        with contextlib.suppress(OSError):
            names = listdir(folder)
            name = name if name in names else next((n for n in names if plain(n) == plain(name)), name)
        return os.path.join(folder, name)
    for name in ("stat", "lstat", "mkdir"):
        patches.append(mock.patch.object(os, name, lambda p, *a, _f=getattr(os, name), **k: _f(real(p), *a, **k)))
    rename = fileops._rename2
    patches.append(mock.patch.object(fileops, "_rename2", lambda a, b, how: rename(real(a), real(b), how)))
    with contextlib.ExitStack() as all_of_them:
        for patch in patches:
            all_of_them.enter_context(patch)
        yield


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
        self.d = self.support = tempfile.mkdtemp(dir=cases.HOME)       # même disque que la corbeille ; voir on_support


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
    slow = None

    def go(self, files: list, chosen: list, answers: list, move=True, trash=True, meanwhile=lambda: None, during=1,
           said=0) -> list:
        """files, chacun contenant son chemin ; chosen va dans B. Rend les destinations des questions posées. meanwhile :
        ce qui se passe pendant la première (during : la deuxième…). said : ce qui est dit à la fin, combien de fois."""
        self.d, self.w, asked = tempfile.mkdtemp(dir=self.d), Window(), []
        for f in files:
            write(f"{self.d}/{f}", f)
        time.sleep(0.02)                             # écrits à l'instant, on les croirait arrivés pendant la question

        def ask(c):
            asked.append(os.path.relpath(c.dst, self.d))
            if len(asked) == during:
                meanwhile()
            return answers[len(asked) - 1]
        self.w._ask_conflict = ask
        with mock.patch.object(fileops, "_retire", self.slow or (fileops._retire if trash else lambda _place: False)):
            self.w.run_transfer([f"{self.d}/{c}" for c in chosen], f"{self.d}/B", move=move)
        self.assertEqual(len(SAID), said, SAID)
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

    def test_saved_over_a_namesake(self):
        """« Remplacer » pour tous, dit d'homonymes choisis ensemble : il vaut pour ceux que cette opération pose, pas pour ce
        qu'un autre programme enregistre à leur place, pendant la question ou plus tard. Avant, perdu sans corbeille."""
        real = fileops._Copier.decide
        for how in self.WAYS:
            for during in (True, False):
                for again, last in (("skip", False), "enregistré"), (("replace", True), "E/doc"):
                    def saved():
                        time.sleep(0.02)                 # le noyau date à 4 ou 10 ms près
                        write(f"{self.d}/B/doc", "enregistré")

                    def decide(copier, c, *more):
                        if not during and c.src.endswith("E/doc") and not c.again:
                            saved()
                        return real(copier, c, *more)
                    with self.subTest(during=during, again=again, **how), mock.patch.object(fileops._Copier, "decide", decide):
                        asked = self.go(["A/note", "A/doc", "C/note", "C/doc", "E/doc", "B/autre"],
                                        ["A/note", "A/doc", "C/note", "C/doc", "E/doc"], [("replace", True), again, again],
                                        **how, meanwhile=saved if during else lambda: None)
                        self.assertEqual(asked, ["B/note", "B/doc"] + ["B/doc"] * (during and not again[1]))
                        self.assertEqual(self.held("B/note", "B/doc"), ["C/note", last])

    def test_nothing_to_lose(self):
        """« Ignorer », « Garder les deux » : dit une fois, pour tous les fichiers, quoi qu'il y ait en face."""
        files = ["A/note", "A/Photos", "A/doc", "C/doc", "B/note", "B/Photos/un"]
        for how in self.WAYS:
            with self.subTest(**how):
                for choice in ("skip", "rename"):
                    self.assertEqual(self.go(files, ["A/note", "A/Photos", "A/doc", "C/doc"], [(choice, True)], **how),
                                     ["B/note"])
                    self.assertEqual(set(tree(self.d).values()) - {""}, set(files), choice)

    def test_saved_after_the_answer(self):
        """Ce qu'un autre programme enregistre, ou pose là, APRÈS « Remplacer » pour tous n'existait pas quand on l'a
        dit : la question est reposée pour lui. Avant, il partait à la corbeille ; sans corbeille, pour de bon. Redit
        « pour tous » : plus rien n'est demandé, un programme qui écrit sans arrêt ne la repose pas à chaque fichier."""
        names, real = ("un", "deux", "trois", "quatre", "cinq"), fileops._Copier.decide
        files = [f"{folder}/{n}" for folder in "AB" for n in names] + ["C/deux"]

        def saved(name):
            write(f"{self.d}/B/{name}", "enregistré")

        def moved_in(name):                      # il date d'avant : seul son inode a changé
            os.rename(f"{self.d}/C/deux", f"{self.d}/B/{name}")
        for how in self.WAYS:
            for change in (saved, moved_in):
                for again, left, kept in ((("skip", False), ["quatre"], {"deux", "quatre"}),
                                          (("replace", True), [], set()), (("skip", True), [], set(names[1:]))):
                    with self.subTest(change=change.__name__, again=again, **how):
                        def decide(copier, c, *more):
                            name = os.path.basename(c.dst)
                            if name == "deux" and not c.again:
                                change(name)
                            if name == "quatre" and not c.again:
                                saved(name)
                            return real(copier, c, *more)
                        with mock.patch.object(fileops._Copier, "decide", decide):
                            asked = self.go(files, [f"A/{n}" for n in names], [("replace", True), again, ("skip", False)],
                                            **how)
                        self.assertEqual(asked, [f"B/{n}" for n in ["un", "deux", *left]])
                        self.assertEqual({n for n in names if read(f"{self.d}/B/{n}") != f"A/{n}"}, kept)
                        self.assertEqual({n for n in names if read(f"{self.d}/A/{n}")},
                                         kept if how["move"] else set(names))

    def test_saved_during_the_question(self):
        """Un des suivants, enregistré pendant que la première question attend : elle ne le montrait pas. Même aussitôt : le noyau, qui
        ne change d'heure que toutes les 4 ms, le date alors d'un peu avant la question."""
        now = time.time_ns
        for how, ahead in itertools.product(self.WAYS, (0, 3 * 10**6)):
            with self.subTest(ahead=ahead, **how), mock.patch.object(fileops.time, "time_ns", lambda: now() + ahead):
                asked = self.go(["A/un", "A/deux", "A/trois", "B/un", "B/deux", "B/trois"], ["A/un", "A/deux", "A/trois"],
                                [("replace", True), ("skip", False)], **how,
                                meanwhile=lambda: write(f"{self.d}/B/deux", "enregistré"))
                self.assertEqual(asked, ["B/un", "B/deux"])
                self.assertEqual(self.held("B/un", "B/deux", "B/trois"), ["A/un", "enregistré", "A/trois"])

    def test_swapped_for_a_folder_like_ours(self):
        """Deux dossiers posés par nous, puis deux fichiers du même nom ; pendant la question sur le premier, le second est échangé
        contre un autre dossier, ou reçoit un document. Ils avaient le même « état » : il partait tout entier (rapport de Codex)."""
        for how, swapped in itertools.product(self.WAYS, (True, False)):
            if fsinfo.trust(self.d) == "loose" and not how["move"]:
                continue                                 # clé, en copie : homonymes, « (2) » sans question, rien ne part
            def meanwhile():
                time.sleep(0.02)
                if swapped:
                    os.rename(f"{self.d}/B/deux", f"{self.d}/parti")
                    os.rename(f"{self.d}/X", f"{self.d}/B/deux")
                else:
                    write(f"{self.d}/B/deux/unique", "X/unique")
            with self.subTest(swapped=swapped, **how):
                asked = self.go(["A/note", "A/un/a", "A/deux/b", "C/un", "C/deux", "B/note", "X/unique"],
                                ["A/note", "A/un", "A/deux", "C/un", "C/deux"],
                                [("replace", True), ("replace", True), ("skip", False)], **how, meanwhile=meanwhile, during=2)
                self.assertEqual((asked, self.held("B/un", "B/deux/unique")), (["B/note", "B/un", "B/deux"], ["C/un", "X/unique"]))

    def test_saved_between_the_answer_and_the_swap(self):
        """La réponse donnée, il faut encore trouver un nom libre, essayer la corbeille, échanger. Un document enregistré ou posé
        pendant l'un de ces gestes partait, sans corbeille, pour de bon (rapport de Codex, 7 000 homonymes) ; il est montré."""
        def saved():
            write(f"{self.d}/B/doc", "enregistré depuis")

        def other():
            write(f"{self.d}/neuf", "enregistré depuis")
            os.replace(f"{self.d}/neuf", f"{self.d}/B/doc")
        when = {"nom": (fileops._Copier, "_free_name"), "corbeille": (fileops, "_retire"), "échange": (fileops, "_exchange")}
        if fsinfo.trust(self.d) == "network":                    # pas d'échange : au moment de le mettre de côté
            when["échange"] = fileops, "_tmp_name"
        for how, step, act, folder in itertools.product(self.WAYS, when, (saved, other), (False, True)):
            if step == "nom" and not how["move"] or step == "échange" and (how["trash"] or act is saved and not folder):
                continue                                 # pas de nom à chercher ; pas d'échange ; `saved`, voir plus bas
            place, name = when[step]
            real, done = getattr(place, name), []

            def slow(*args):
                if step == "échange" and args[-1] == "copie":
                    return real(*args)
                if not done and not folder:
                    done.append(act())
                elif not done:
                    done.append(os.rename(f"{self.d}/B/doc", f"{self.d}/parti"))
                    os.rename(f"{self.d}/X", f"{self.d}/B/doc")
                return real(*args)
            with self.subTest(step=step, act=act.__name__, folder=folder, **how):
                old = ["B/doc/d"] if folder else ["B/doc"]
                if step == "corbeille" and not how["trash"]:
                    real, self.slow = (lambda _place: False), slow
                with contextlib.nullcontext() if self.slow else mock.patch.object(place, name, slow):
                    asked = self.go(["A/doc", *old, "X/unique"], ["A/doc"], [("replace", False), ("skip", False)], **how)
                self.slow = None
                if step == "corbeille" and how["trash"]:
                    continue                             # il est à la corbeille, d'où Ctrl+Z le sort : rien de perdu
                self.assertEqual((asked, bool(done)), (["B/doc"] * 2, True))
                self.assertEqual(self.held("A/doc", "B/doc/unique" if folder else "B/doc"),
                                 ["A/doc", "X/unique" if folder else "enregistré depuis"])
                self.assertEqual(sorted(os.listdir(f"{self.d}/B")), ["doc"])

    def everyone(self, act, answers=(("replace", False),), way="copier", folder=False) -> tuple:
        """A/doc remplace B/doc, là où il n'y a pas de corbeille, pendant que act agit. Rend (ce qui est demandé, l'arbre de B)."""
        self.d, asked = tempfile.mkdtemp(dir=self.d), []
        old = "doc/d" if folder else "doc"
        for f in "A/doc", f"B/{old}", "X":
            write(f"{self.d}/{f}", f)
        time.sleep(0.02)

        def ask(c):
            asked.append(c.again)
            return answers[min(len(asked), len(answers)) - 1]
        with mock.patch.object(fileops, "_retire", lambda _place: False), act(f"{self.d}/B/{old}"):
            if way == "extraire":
                arc = f"{self.d}/a.zip"
                Job("t", lambda j: archive.create(j, [f"{self.d}/A/doc"], arc, archive.CreateOptions(fmt="zip"))).run_sync()
                j = Job("t", lambda j: archive.extract(j, arc, archive.ExtractOptions(
                    dest=f"{self.d}/B", subfolder="never", overwrite="ask", ask=ask))).run_sync()
                self.said = [m for _p, m in getattr(j, "kept_both", [])]
            else:
                j = Job("t", lambda j: fileops.transfer(j, [f"{self.d}/A/doc"], f"{self.d}/B", ask, move=way == "déplacer")).run_sync()
                self.said = [m for _p, m in j.result.errors] if j.state == "done" else [str(j.error)]
        here = tree(self.d)
        self.assertFalse([n for n in here if ".odysseus" in n], here)
        self.assertIn("A/doc", here.values())                    # le nouveau n'est jamais perdu non plus
        return asked, {n: text for n, text in here.items() if n.startswith("B/")}

    def test_way_back_refused(self):
        """L'échange a sorti le document d'un autre, il faut le remettre, et ce second échange échoue (disque), ou la place vient
        d'être vidée : il était supprimé comme une copie à nous (rapport de Codex). Il reste, à côté s'il le faut."""
        if fsinfo.trust(self.d) != "firm":
            self.skipTest("pas d'échange")
        real = fileops._exchange
        for way, folder, trouble in itertools.product(("copier", "déplacer", "extraire"), (False, True), ("disque", "emporté")):
            @contextlib.contextmanager
            def act(path):
                calls, top = [], path[:-2] if folder else path

                def exchange(a, b):
                    calls.append(b)
                    if len(calls) == 1:                          # à l'instant même : un autre y pose le sien
                        os.rename(top, f"{self.d}/parti")
                        write(path, "unique")
                    elif len(calls) == 2 and trouble == "disque":
                        raise OSError(errno.EIO, os.strerror(errno.EIO), a)
                    elif len(calls) == 2:
                        os.rename(b, f"{self.d}/emporté")
                    return real(a, b)
                with mock.patch.object(fileops, "_exchange", exchange):
                    yield
            with self.subTest(way=way, folder=folder, trouble=trouble):
                _asked, here = self.everyone(act, (("replace", False), ("skip", False)), way, folder)
                self.assertIn("unique", here.values())
                if trouble == "disque":
                    self.assertEqual((sorted(here), len(self.said)), (["B/doc", "B/doc (2)" + "/d" * folder], 1))

    def test_still_written_there(self):
        """Un programme écrit encore dans ce qu'on accepte de remplacer (téléchargement) : la suite partait avec l'ancien, sans
        une erreur (rapport de Codex). Ouvert avant ou pendant la question, partagé en mémoire, ou dans le dossier remplacé."""
        for way, folder, when in itertools.product(("copier", "déplacer", "extraire"), (False, True), ("avant", "pendant", "mémoire")):
            @contextlib.contextmanager
            def act(path):
                with open(path, "r+") as program:
                    shared = mmap.mmap(program.fileno(), 0) if when == "mémoire" else None
                    if shared:
                        program.close()
                    fsinfo._writers = (0.0, 0.0, {}, {})         # NAS : relu une fois par rafale
                    yield
                    if shared:
                        shared[:3] = b"FIN"
                        shared.close()
                    else:
                        program.seek(0, 2)
                        program.write(", et la suite")
            with self.subTest(way=way, folder=folder, when=when):
                _asked, here = self.everyone(act, way=way, folder=folder)
                old = "B/doc/d" if folder else "B/doc"
                self.assertEqual(here[old], "FIN" + old[3:] if when == "mémoire" else old + ", et la suite")
                self.assertEqual(len(self.said), 1)
                self.assertIn(tr("Encore ouvert dans un programme : laissé tel quel"), self.said[0])
                self.assertEqual("B/doc (2)" in here, way == "extraire")

    def test_saved_while_it_leaves(self):
        """Sans échange (NAS, FAT) : l'ancien mis de côté et contrôlé, un programme y finit son enregistrement pendant que le
        nouveau prend sa place (rapport de Codex). Il était supprimé avec."""
        for way, folder in itertools.product(("copier", "déplacer", "extraire"), (False, True)):
            @contextlib.contextmanager
            def act(path):
                real, done = fileops._rename_new, []

                def rename(a, b):
                    if ".odysseus-ancien" in b and not done:
                        real(a, b)
                        done.append(b)
                        return
                    if len(done) == 1 and os.path.basename(b) == "doc":
                        done.append(b)
                        with open(done[0] + "/d" * folder, "r+") as f:       # Samba ne laisse pas vider un nom caché
                            f.write("enregistré pendant ce temps")
                    real(a, b)
                # pas de bail : c'est le même fil qui écrit, il s'attendrait lui-même
                with mock.patch.object(fileops, "_exchange", lambda _a, _b: False), \
                        mock.patch.object(fileops, "_rename_new", rename), \
                        mock.patch.object(fsinfo, "alone", lambda *_a, **_k: contextlib.nullcontext(True)):
                    yield
            with self.subTest(way=way, folder=folder):
                _asked, here = self.everyone(act, (("replace", False), ("skip", False)), way, folder)
                self.assertIn("enregistré pendant ce temps", here.values(), self.said)

    def test_why_it_is_asked_again(self):
        """Enregistré entre la réponse et le remplacement : la question revient, et dit pourquoi (rapport de Codex)."""
        for way in "copier", "déplacer", "extraire":
            @contextlib.contextmanager
            def act(path):
                real, done = fileops._Copier.take_place, []

                def take_place(*args, **more):
                    if not done:
                        done.append(write(path, "enregistré depuis"))
                    return real(*args, **more)
                with mock.patch.object(fileops._Copier, "take_place", take_place):
                    yield
            with self.subTest(way):
                asked, here = self.everyone(act, (("replace", False), ("skip", False)), way)
                self.assertEqual((len(asked), asked[0], bool(asked[1]), here["B/doc"]), (2, 0, True, "enregistré depuis"))

    def test_dropped_with_another_name(self):
        """Pendant la question, un document qui a aussi un autre nom ailleurs (lien physique) est posé, avec sa vieille date :
        son ctime ne comptait pas, et il était remplacé sans être montré (rapport de Codex)."""
        if fsinfo.fs_type(self.d) in ("vfat", "exfat"):
            self.skipTest("pas de liens physiques")
        for how in self.WAYS:
            def drop():
                time.sleep(0.02)
                os.utime(f"{self.d}/X", (1e9, 1e9))
                os.link(f"{self.d}/X", f"{self.d}/Y")
                os.replace(f"{self.d}/X", f"{self.d}/B/deux")
            with self.subTest(**how):
                asked = self.go(["A/un", "A/deux", "B/un", "B/deux", "X"], ["A/un", "A/deux"],
                                [("replace", True), ("skip", False)], **how, meanwhile=drop)
                self.assertEqual((asked, self.held("B/un", "B/deux")), (["B/un", "B/deux"], ["A/un", "X"]))

    def test_folder_arrived_after_the_answer(self):
        """« Remplacer » pour tous ; puis un autre dossier, rempli de longue date, prend la place de celui où l'on va verser :
        avant son tour, ou pendant sa propre question. Ce qu'il contient n'a jamais été montré : c'est demandé, et une seule
        fois si l'on redit « pour tous ». Avant, perdu pour de bon là où il n'y a pas de corbeille."""
        def swap():
            time.sleep(0.02)                         # le noyau date à 4 ou 10 ms près
            os.rename(f"{self.d}/B/P", f"{self.d}/D")
            os.rename(f"{self.d}/C", f"{self.d}/B/P")
        files, merge = ["A/note", "A/P/doc", "A/P/Q/un", "B/note", "B/P/doc", "C/doc", "C/Q/un"], ("merge", True)
        inside = "B/P/doc", "B/P/Q/un"
        for how in self.WAYS:
            for during, before in (1, ["B/note", "B/P"]), (2, ["B/note", "B/P", "B/P"]):
                for again, held in (("skip", False), ["C/doc", "C/Q/un"]), (("replace", True), ["A/P/doc", "A/P/Q/un"]):
                    with self.subTest(during=during, again=again, **how):
                        asked = self.go(files, ["A/note", "A/P"], [("replace", True), *[merge] * (len(before) - 1), again, again],
                                        **how, meanwhile=swap, during=during)
                        self.assertEqual(asked[:-1 if again[1] else -2], before)
                        self.assertLessEqual(set(asked[len(before):]), set(inside))           # dans l'ordre du disque
                        self.assertEqual(self.held("B/note", *inside), ["A/note", *held])

    def test_folder_swapped_while_it_fills(self):
        """« Remplacer » pour tous ; puis le dossier où l'on verse, celui d'arrivée ou un dossier fusionné, est échangé contre
        un autre entre deux de ses fichiers. Ce que contient cet autre n'a jamais été montré : tout s'arrête, et c'est dit. Sur
        un NAS, où aucun numéro ne dure, la question est reposée ; dans un dossier fusionné, rien ne le dit (limite)."""
        real, firm = fileops._Copier.decide, fsinfo.trust(self.d) == "firm"
        for how in self.WAYS:
            for folder, chosen, answers in [("B", "A/doc", []), ("B/P", "A/P", [("merge", True)])][:1 + firm]:
                def decide(copier, c, *more):
                    if c.dst.endswith("/doc") and not os.path.lexists(f"{self.d}/D"):
                        os.rename(f"{self.d}/{folder}", f"{self.d}/D")
                        os.rename(f"{self.d}/C", f"{self.d}/{folder}")
                    return real(copier, c, *more)
                doc = "P/doc" if answers else "doc"
                with self.subTest(folder=folder, **how), mock.patch.object(fileops._Copier, "decide", decide):
                    asked = self.go(["A/note", f"A/{doc}", "B/note", f"B/{doc}", "C/doc"], ["A/note", chosen],
                                    [("replace", True), *answers, ("skip", False)], **how, said=int(firm))
                    self.assertEqual(asked, ["B/note", *["B/P"] * len(answers), *[f"B/{doc}"] * (not firm)])
                    self.assertEqual(self.held(f"{folder}/doc", "D/doc", f"A/{doc}"), ["C/doc", f"B/{doc}", f"A/{doc}"])
                    if firm:
                        self.assertIn(tr("Le dossier « {0} » n'est plus le même : laissé en place").format(folder[-1]), SAID.pop())

    def test_saved_while_its_copy_goes_on(self):
        """La copie d'un gros fichier dure : l'existant, enregistré pendant ce temps, n'est pas échangé sans un mot."""
        real = fileops._Copier.copy_file

        def copy_file(copier, src, dst, *rest):
            real(copier, src, dst, *rest)
            if src.endswith("deux") and not done:
                done.append(write(f"{self.d}/B/deux", "enregistré"))
        for trash in (True, False):
            done = []
            with self.subTest(trash=trash), mock.patch.object(fileops._Copier, "copy_file", copy_file):
                asked = self.go(["A/un", "A/deux", "A/trois", "B/un", "B/deux", "B/trois"], ["A/un", "A/deux", "A/trois"],
                                [("replace", True), ("skip", False)], move=False, trash=trash)
                self.assertEqual(asked, ["B/un", "B/deux"])
                self.assertEqual(self.held("B/un", "B/deux", "B/trois"), ["A/un", "enregistré", "A/trois"])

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


class RefusedTest(_Quiet):
    """L'ancien que la corbeille refuse RESTE, et c'est dit. Jusqu'à la 2.9.18, « Remplacer » le supprimait alors pour de
    bon, sans un mot. Dossier en lecture seule : Nautilus ne le jette pas non plus (GVfs ne saurait plus l'en sortir)."""

    def check(self, there: str, reason: str, trash=None, **modes):
        """« there », dans B, est à remplacer par son homonyme de A : copié, déplacé, extrait, tout reste comme avant."""
        for how in ("copier", "déplacer", "extraire"):
            with self.subTest(how, there=there):
                SAID.clear(), cases.LOG.clear()
                d, w = tempfile.mkdtemp(dir=self.d), Host()
                a, b, top = f"{d}/A", f"{d}/B", there.split("/")[0]
                write(f"{a}/{there}", "nouveau"), write(f"{b}/{there}", "ancien")
                subprocess.run(["7z", "a", "-bso0", "-bsp0", "../x.zip", top], cwd=a, check=True)
                for folder, mode in modes.items():
                    os.chmod(f"{b}/{folder}", mode)
                before, w._ask_conflict = (rights(d), tree(d)), lambda _c: ("replace", False)
                kind = type(Gio.File.new_for_path("/"))
                with no_privilege(), mock.patch.object(kind, "trash", trash or kind.trash, create=True):
                    if how == "extraire":
                        w._extract_one(f"{d}/x.zip", archive.ExtractOptions(dest=b, overwrite="ask", subfolder="never"))
                    else:
                        w.run_transfer([f"{a}/{top}"], b, move=how == "déplacer")
                self.assertEqual((rights(d), tree(d)), before)
                self.assertIn(reason, " ".join([*SAID, *(e[2] or "" for e in cases.LOG if e[0] == "job")]))
                self.assertEqual(w.undo_stack, [])

    @staticmethod
    def refusal(message: str, code):
        def trash(*_a):
            raise GLib.Error.new_literal(Gio.io_error_quark(), message, code)
        return trash

    def test_read_only_folder(self):
        for trash in (None, self.refusal("pas de corbeille ici", Gio.IOErrorEnum.NOT_SUPPORTED)):
            self.check("Photos/un", os.strerror(errno.EACCES), trash, Photos=0o555)

    def test_full_disk(self):
        for there in ("doc", "Photos/un"):
            self.check(there, "disque plein", self.refusal("disque plein", Gio.IOErrorEnum.NO_SPACE))

    @unittest.skipUnless(pdf.qpdf(), "qpdf")
    def test_tools(self):
        """Pivoter ou convertir une photo en la remplaçant, retirer une page d'un PDF, « Supprimer après compression »."""
        kind = type(Gio.File.new_for_path("/"))
        for name, new in (("pivoter", []), ("convertir", ["a.jpg"]), ("pdf", []), ("compresser", ["x.zip"])):
            with self.subTest(name):
                SAID.clear(), cases.LOG.clear()
                d, w = tempfile.mkdtemp(dir=self.d), Host()
                make_pdf(f"{d}/a.pdf")
                subprocess.run(["convert", "-size", "9x7", "xc:red", f"{d}/a.png"], check=True)
                before = tree(d)
                refused = self.refusal("disque plein", Gio.IOErrorEnum.NO_SPACE)
                with mock.patch.object(kind, "trash", refused, create=True):
                    if name == "pdf":
                        w._run("", lambda j: pdf.delete_pages(j, f"{d}/a.pdf", "2", f"{d}/a.pdf"))
                    elif name == "compresser":
                        o = archive.CreateOptions(fmt="zip", delete_after=True)
                        w._run_create([f"{d}/a.png"], f"{d}/x.zip", o, False)
                    else:
                        o = images.Options(replace=True, rotate=90) if name == "pivoter" else \
                            images.Options(replace=True, fmt="jpg")
                        w._run("", lambda j: images.process(j, [f"{d}/a.png"], o))
                after = tree(d)
                self.assertEqual(({k: after.get(k) for k in before}, sorted(after.keys() - before.keys())), (before, new))
                self.assertIn("disque plein", " ".join([*SAID, *(e[2] or "" for e in cases.LOG if e[0] == "job")]))


class SupportTest(_Quiet):
    """Sur un NAS monté par fstab ou une clé, rien n'est sûr que la taille et la date (`taken_for`). Défauts de la 2.9.19,
    trouvés sur un vrai partage Samba monté par le vrai noyau d'Ubuntu."""
    KINDS = "cifs", "vfat"

    def folder(self, *files) -> tuple:
        """(dossier où chaque fichier contient son chemin, fenêtre qui remplace tout)."""
        SAID.clear(), cases.LOG.clear()
        d, w = tempfile.mkdtemp(dir=self.d), Host()
        for f in files:
            write(f"{d}/{f}", f)
        w._ask_conflict = lambda _c: ("replace", False)
        return d, w

    def test_undo_namesakes(self):
        """Deux homonymes (résultats de recherche) prennent tour à tour la place du même fichier. Ctrl+Z laissait celui-ci
        à la corbeille, sans un mot, ou rendait à sa place la copie du premier."""
        files = ["A/doc", "B/doc", "C/doc"]
        for kind in self.KINDS:
            for move in (True, False):
                with self.subTest(kind, move=move):
                    d, w = self.folder(*files)
                    with taken_for(kind, d):
                        w.run_transfer([f"{d}/A/doc", f"{d}/C/doc"], f"{d}/B", move=move)
                        self.assertNotEqual(read(f"{d}/B/doc"), "B/doc")
                        w.undo()
                    self.assertEqual((tree(d), SAID), ({f: f for f in files}, []))

    def test_undo_twins(self):
        """Le même document rangé dans douze dossiers (même taille, même date) : chacun prend la place du précédent. Le
        même élément de la corbeille servait pour plusieurs, et Ctrl+Z s'arrêtait au premier."""
        files = [f"{n}/doc.txt" for n in range(12)]
        for kind in self.KINDS:
            for move in (True, False):
                with self.subTest(kind, move=move):
                    d, w = self.folder()
                    for n, f in enumerate(files):
                        write(f"{d}/{f}", f"{n:02}")
                        os.utime(f"{d}/{f}", (10**9, 10**9))
                    before = tree(d)
                    with taken_for(kind, d):
                        w.run_transfer([f"{d}/{f}" for f in files[1:]], f"{d}/0", move=move)
                        w.undo()
                    self.assertEqual((tree(d), SAID), (before, []))

    def test_deleted_for_good(self):
        """« Supprimer définitivement ? », la question de tout NAS sans corbeille : un autre a pris ce nom, il reste."""
        for kind in self.KINDS:
            with self.subTest(kind):
                d, w = self.folder("A/doc", "A/note", "B/doc")
                with taken_for(kind, d):
                    ours = w._as_shown([f"{d}/A/doc", f"{d}/A/note"])
                    os.rename(f"{d}/A/doc", f"{d}/C")
                    os.rename(f"{d}/B/doc", f"{d}/A/doc")
                    j = Job("", lambda j: fileops.delete(j, ours())).run_sync()
                self.assertEqual(tree(d), {"C": "A/doc", "A/doc": "B/doc", "B": ""})
                self.assertEqual(j.result.errors, [(f"{d}/A/doc", fileops._foreign().strerror)])

    def test_folder_touched_meanwhile(self):
        """Un dossier s'y reconnaît à sa date, qui change dès qu'on y range quelque chose. « Remplacer le dossier » et
        « Supprimer définitivement » emportaient ce qu'un autre programme venait d'y mettre, ou un tout autre dossier."""
        def put_in(d):
            write(f"{d}/B/P/neuf", "neuf")

        def swapped(d):
            os.rename(f"{d}/B/P", f"{d}/C")
            os.rename(f"{d}/D", f"{d}/B/P")
        touched = tr("Modifié depuis : laissé tel quel")
        for kind in (*self.KINDS, "nfs4"):
            for change, move in ((put_in, True), (put_in, False), (swapped, True)):
                with self.subTest(kind, change=change.__name__, move=move), contextlib.ExitStack() as fake:
                    d, w = self.folder("A/P", "B/P/doc", "D/autre", "E/doc")
                    fake.enter_context(taken_for(kind, d))
                    fake.enter_context(mock.patch.object(fsinfo, "delegates", lambda k: k == "nfs4", create=True))
                    asked = []

                    def frozen(d=d, kind=kind):          # NFS, noyaux récents : sa date ne dit rien de ce qu'on y met d'ici
                        kind == "nfs4" and os.utime(f"{d}/B/P", (10**9, 10**9))

                    def ask(c):
                        asked.append(c.again)
                        if len(asked) == 1:
                            change(d)
                            frozen()
                        return "replace" if len(asked) == 1 else "skip", False
                    frozen()
                    w._ask_conflict = ask
                    w.run_transfer([f"{d}/A/P"], f"{d}/B", move=move)
                    self.assertEqual((asked, SAID), ([0, 1 if change is swapped else 2], []))
                    ours = w._as_shown([f"{d}/B/P", f"{d}/E"])
                    ours()
                    w.run_transfer([f"{d}/A/P"], f"{d}/B/P", move=move)
                    frozen()
                    after = tree(d)
                    j = Job("", lambda j: fileops.delete(j, ours())).run_sync()
                    self.assertEqual(after.pop("E/doc"), "E/doc")
                    self.assertEqual((tree(d), j.result.errors), (after, [(f"{d}/B/P", touched)]))

    def merge(self, kind: str, during, wrong: bool = False, move: bool = True) -> tuple:
        """« Fusionner « P » ? », de A dans B, sur ce genre de support ; during(dossier) à chaque question. wrong : le
        noyau prend l'autre dossier pour le même. Rend (ce que chaque question disait, les fichiers à la fin)."""
        d, w = self.folder("A/P/neuf", "B/P/ancien", "D/autre")
        for folder in "A/P", "B/P", "D":
            os.utime(f"{d}/{folder}", (10**9, 10**9))
        asked = []

        def ask(c):
            asked.append(c.again)
            during(d, len(asked))
            return "merge" if c.again != 1 else "skip", False
        w._ask_conflict = ask
        with taken_for(kind, d), mock.patch.object(os.path, "samestat", lambda *_: True) if wrong else \
                contextlib.nullcontext():
            w.run_transfer([f"{d}/A/P"], f"{d}/B", move=move)
        held = [os.readlink(f"/proc/self/fd/{n}") for n in os.listdir("/proc/self/fd") if
                os.path.exists(f"/proc/self/fd/{n}")]
        self.assertEqual([path for path in held if path.startswith(d)], [], "une clé ne s'éjecterait plus")
        return asked, tree(d)

    def test_another_folder(self):
        """« Fusionner ? », et un autre dossier prend ce nom pendant la question : rien n'y était reconnu, on versait dans
        cet autre, ou l'on déplaçait cet autre. Tenu par une référence (idée de Codex), il l'est, même si l'autre a sa
        date. Sur un partage dont le noyau a perdu les numéros (SMB : un collègue y a renommé un dossier), par sa date."""
        for kind in "vfat", "exfat", "fuseblk", "cifs", "nfs4", "fuse.sshfs":
            for which in "BA":
                for dated, wrong, move in ((True, False, True), (True, False, False), (False, True, True)):
                    if wrong and kind in ("vfat", "exfat", "fuseblk"):
                        continue                         # tout y passe par ce noyau : il ne s'y trompe pas

                    def swap(d, n, which=which, dated=dated):
                        if n == 1:
                            os.rename(f"{d}/{which}/P", f"{d}/C")
                            os.rename(f"{d}/D", f"{d}/{which}/P")
                            dated or os.utime(f"{d}/{which}/P")
                    with self.subTest(kind, which=which, dated=dated, wrong=wrong, move=move):
                        if wrong:
                            asked, _after = self.merge(kind, swap, True, move)
                            self.assertEqual(asked, [0, 2])
                            continue
                        asked, after = self.merge(kind, swap, False, move)
                        self.assertEqual((asked, SAID), ([0, 1], []))
                        there = {"A/P/neuf": "A/P/neuf", "C/ancien": "B/P/ancien", "B/P/autre": "D/autre"} \
                            if which == "B" else \
                            {"C/neuf": "A/P/neuf", "B/P/ancien": "B/P/ancien", "A/P/autre": "D/autre"}
                        self.assertEqual(after, there)

    def test_same_folder_still(self):
        """Un autre programme range quelque chose dans ce dossier pendant la question. Clé : c'est lui, à coup sûr, rien
        n'est redemandé. Partage : le noyau s'y trompe parfois, et sa date a changé ; redemandé, une seule fois."""
        def put_in(d, n):
            write(f"{d}/B/P/{n}", "autre programme")
        for kind, wanted in (("vfat", [0]), ("fuseblk", [0]), ("cifs", [0, 2]), ("nfs4", [0, 2]),
                             ("fuse.sshfs", [0, 2])):
            with self.subTest(kind):
                asked, after = self.merge(kind, put_in)
                self.assertEqual((asked, SAID), (wanted, []))
                self.assertEqual({f: after.get(f) for f in ("B/P/neuf", "B/P/ancien", "B/P/1")},
                                 {"B/P/neuf": "A/P/neuf", "B/P/ancien": "B/P/ancien", "B/P/1": "autre programme"})

    def test_few_references(self):
        """Une référence par photo choisie : à « Supprimer définitivement ? », mille photos d'une clé auraient épuisé tout
        ce qu'un programme peut ouvrir (1024). « Remplacer » pour tous : une à la fois."""
        names, most = [str(n) for n in range(30)], []

        def count(*_args):
            most.append(sum(1 for n in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{n}")))
            return 0
        d, w = self.folder(*(f"{folder}/{n}" for folder in "AB" for n in names))
        count()
        with taken_for("vfat", d), mock.patch.object(fileops, "_moved_on", count):
            w._as_shown([f"{d}/A/{n}" for n in names])()
            count()
            w._ask_conflict = lambda _c: ("replace", True)
            w.run_transfer([f"{d}/A/{n}" for n in names], f"{d}/B", move=False)
        self.assertGreater(len(most), len(names))
        self.assertLess(max(most) - most[0], 10)
        left = [os.path.realpath(f"/proc/self/fd/{n}") for n in os.listdir("/proc/self/fd")]
        self.assertEqual([p for p in left if p.startswith(d)], [])            # sinon la clé ne s'éjecterait plus

    def test_two_of_a_kind(self):
        """Clé : deux photos de la même taille, prises dans les mêmes 2 secondes (FAT ne tient pas mieux la date). Un
        autre programme met la seconde à la place de celle que montre « Remplacer ? » : elle partait."""
        for kind in "vfat", "fuseblk":
            for which in "BA":
                with self.subTest(kind, which=which):
                    d, w = self.folder("A/x", "B/x", "D/x")
                    for f in "ABD":
                        os.utime(f"{d}/{f}/x", (10**9, 10**9))

                    def swap(which=which, d=d):
                        os.rename(f"{d}/{which}/x", f"{d}/C")
                        os.rename(f"{d}/D/x", f"{d}/{which}/x")
                    asked = answers(w, "replace", "skip", meanwhile=swap)
                    with taken_for(kind, d):
                        w.run_transfer([f"{d}/A/x"], f"{d}/B", move=True)
                    first = ("A/x", "B/x", False)
                    self.assertEqual(asked, [first, ("A/x", "D/x", True) if which == "B" else ("D/x", "B/x", True)])
                    self.assertEqual(tree(d), {"A/x": "A/x", "C": "B/x", "B/x": "D/x", "D": ""} if which == "B" else
                                     {"C": "A/x", "B/x": "B/x", "A/x": "D/x", "D": ""})

    def test_chosen_one_and_all(self):
        """« Pour tous », et pendant cette question-là un autre prend le nom de l'élément choisi. Reposée pour lui, la
        question trouvait déjà sa réponse : cet autre partait à sa place, sans avoir été montré."""
        for kind in (*self.KINDS, "nfs4"):
            for what, choice in (("x", "replace"), ("P", "merge")):
                for twin in (False, True):               # l'existant vient d'être posé par cette même opération
                    with self.subTest(kind, what=what, twin=twin):
                        inside = "/doc" if what == "P" else ""
                        d, w = self.folder(f"A/{what}{inside}", f"B/{what}{inside}", f"D/{what}{inside}", f"E/{what}{inside}")
                        if twin:
                            shutil.rmtree(f"{d}/B")
                            os.mkdir(f"{d}/B")
                        asked = []

                        def ask(c, d=d, what=what, choice=choice):
                            asked.append(c.again)
                            if len(asked) == 1:
                                os.rename(f"{d}/A/{what}", f"{d}/C")
                                os.rename(f"{d}/D/{what}", f"{d}/A/{what}")
                            return (choice, True) if len(asked) == 1 else ("skip", False)
                        w._ask_conflict = ask
                        with taken_for(kind, d):
                            w.run_transfer([f"{d}/E/{what}"] * twin + [f"{d}/A/{what}"], f"{d}/B", move=True)
                        self.assertEqual((asked, SAID), ([0, 1], []))
                        self.assertEqual((read(f"{d}/A/{what}{inside}"), read(f"{d}/C{inside}")),
                                         (f"D/{what}{inside}", f"A/{what}{inside}"))

    def test_names(self):
        """Noyaux récents, NFS (`fsinfo.check_names`) : à ne pas prendre pour un dossier rangé ailleurs par un collègue."""
        real, hidden = SimpleNamespace(stat=os.stat, lstat=os.lstat, scandir=os.scandir), set()
        d = self.folder("A/P/x", "A/Q/x", "A/.zfs/x", "A/Été/x")[0]
        path, up, then = f"{d}/A/P", f"{d}/A", os.stat(f"{d}/A")

        def scandir(folder):
            if None in hidden:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), folder)
            return contextlib.nullcontext([e for e in real.scandir(folder) if e.name not in hidden])

        def other_share(p):
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=-1, st_ino=2) if p == path else real.lstat(p)
        with taken_for("nfs4", d), mock.patch.object(fsinfo, "delegates", lambda _kind: True, create=True), \
                mock.patch.object(os, "scandir", scandir), \
                mock.patch.object(os, "stat", lambda p, *a, **k: then if p == up else real.stat(p, *a, **k)):
            fsinfo.check_names(path)
            os.rename(path, f"{d}/A/R")                      # par nous : la date du dossier peut n'en rien dire
            os.rename(f"{d}/A/Q", path)
            fsinfo.check_names(path)
            with mock.patch.object(os, "lstat", other_share):    # un autre partage monté là
                fsinfo.check_names(path)
            with ignoring_case(d):                           # pour un TrueNAS réglé comme Windows, c'est le même nom
                for name in "a/p", "a/" + unicodedata.normalize("NFD", "été"):
                    fsinfo.check_names(f"{d}/{name}")
            hidden.add(".zfs")                               # les instantanés d'un TrueNAS : là, mais pas montrés
            fsinfo.check_names(f"{d}/A/.zfs")
            fsinfo.check_names(f"{d}/A/personne")            # rien de ce nom : ce n'est pas à lui de le dire
            hidden.add("P")                                  # rangé ailleurs, et le noyau soutient qu'il est là
            with self.assertRaises(OSError) as e:
                fsinfo._listed.clear()
                fsinfo.check_names(path)
            self.assertEqual((e.exception.errno, e.exception.filename), (errno.ESTALE, path))
            hidden.add(None)                                 # pas le droit de lister : on ne sait pas
            fsinfo.check_names(path)

    def test_written_without_end(self):
        """Clé : un programme écrit sans arrêt dans l'existant, ou dans celui qu'on y met. Ils se reconnaissent à la
        référence tenue ; la question n'est reposée qu'une fois, comme sur un disque ordinaire (quatre, puis « Échec »)."""
        for which in "BA":
            with self.subTest(which):
                d, w = self.folder("A/x", "B/x")
                asked = []

                def ask(c, d=d, which=which):
                    asked.append(c.again)
                    with open(f"{d}/{which}/x", "a") as f:
                        f.write(" encore")
                    return "replace", False
                w._ask_conflict = ask
                with taken_for("vfat", d):
                    w.run_transfer([f"{d}/A/x"], f"{d}/B", move=False)
                self.assertEqual((asked, SAID), ([0, 2], []))
                self.assertEqual(read(f"{d}/B/x"), "A/x" + " encore encore" * (which == "A"))

    def test_old_version_put_back(self):
        """« Remplacer » pour tous. Pendant la question, un collègue remet la vieille version d'un des fichiers suivants,
        ou dépose là les siens : ils gardent leur date d'origine, et partaient sans un mot. Clé, NAS : reconnus à ce que
        contenait le dossier. Dans un autre, versé dans le sien : NFS note le changement (ctime), pas les autres."""
        for kind, place in (("cifs", "deux"), ("vfat", "deux"), ("nfs4", "deux"), ("nfs4", "P/deux")):
            with self.subTest(kind, place=place):
                d, w = self.folder("C", "A/un", f"A/{place}", "B/un", f"B/{place}")
                os.utime(f"{d}/C", (10**9, 10**9))
                time.sleep(2.2 * ("/" in place))        # l'horloge du serveur : à 2 secondes près
                asked = []

                def ask(c):
                    if c.src_is_dir:
                        return "merge", False
                    asked.append((os.path.relpath(c.dst, f"{d}/B"), c.again))
                    if len(asked) == 1:
                        os.rename(f"{d}/C", f"{d}/B/{place}")
                    return ("replace", True) if len(asked) == 1 else ("skip", False)
                w._ask_conflict = ask
                with taken_for(kind, d), mock.patch.object(fileops, "_retire", lambda _place: False):
                    w.run_transfer([f"{d}/A/un", f"{d}/A/{place.split('/')[0]}"], f"{d}/B", move=False)
                self.assertEqual(asked, [("un", 0), (place, 2)])
                self.assertEqual((read(f"{d}/B/un"), read(f"{d}/B/{place}")), ("A/un", "C"))

    def test_seen_leaving_the_trash(self):
        """Le noyau rend l'ancienne date d'un dossier d'où l'on vient de renommer sans écraser. GVfs ne voyait pas
        l'élément quitter la corbeille : jeté de nouveau, il « n'était plus dans la corbeille » pour Ctrl+Z."""
        d, w = self.folder("doc")
        with taken_for("cifs", cases.HOME), mock.patch.object(fsinfo, "full_stat", wraps=fsinfo.full_stat) as stat:
            w._trash_paths([f"{d}/doc"])
            w.undo()
        self.assertEqual(tree(d), {"doc": "doc"})
        self.assertIn((f"{cases.HOME}/.local/share/Trash/files", fsinfo.FORCE_SYNC),
                      [c.args[:2] for c in stat.call_args_list])

    def test_back_as_it_was(self):
        """Tout prend les mêmes droits sur une clé ou un NAS, et des noms y changent. Ctrl+Z rendait un fichier privé
        lisible par tous, « a:b » sous le nom « a_b », et laissait là-bas le dossier d'un lien qui n'a pas pu partir."""
        if not real_disk(self, nas := f"{self.d}/nas"):
            self.skipTest("montage impossible")
        modes = {"P": 0o700, "P/clé": 0o600, "P/10:30": 0o640, "P/Photo": 0o644, "P/photo": 0o444, "P/s/x": 0o755}
        for kind in self.KINDS:
            for link in (False, True):
                with self.subTest(kind, link=link):
                    d, w = self.folder(*(p for p in modes if p != "P"))
                    for p, mode in modes.items():
                        os.chmod(f"{d}/{p}", mode)
                    link and os.symlink("x", f"{d}/P/s/lien")
                    before, left = tree(d), {"P/s/lien": "P/s/x"} if link else {}
                    with taken_for(kind, nas), ignoring_case(nas), \
                            mock.patch.object(fileops, "_symlink", mock.Mock(side_effect=OSError(5, "non"))):
                        w.run_transfer([f"{d}/P"], nas, move=True)
                        for again in range(1 if link else 2):
                            again and w.redo()
                            self.assertEqual(sorted(tree(d)), sorted(left))
                            self.assertEqual(len(tree(f"{nas}/P")), 5)           # « photo (2) » : aucune question
                            subprocess.run(["chmod", "-R", "755", f"{nas}/P"], check=True)
                            w.undo()
                            self.assertEqual({p: os.stat(f"{d}/{p}").st_mode & 0o777 for p in modes}, modes)
                            self.assertEqual((tree(d), os.path.exists(f"{nas}/P")), (before, False))
                    self.assertEqual(len(SAID), link)

    def test_protected_but_not_hidden(self):
        """Un NAS Windows dit « caché » un nom en point, et le noyau le réécrit avec « lecture seule » : document protégé
        rendu par Ctrl+Z, dossier protégé qui en remplace un autre, introuvables ensuite depuis un PC Windows."""
        chmod, name, read_only, hidden = os.chmod, "user.cifs.dosattrib", 1, 2

        def bits(path) -> int:
            return os.getxattr(path, name)[0] if name in os.listxattr(path) else 0

        def server(path, mode, **k):
            now = bits(path) & ~read_only
            if not mode & 0o222:
                now |= read_only | (hidden if os.path.basename(path).startswith(".") else 0)
            chmod(path, mode | 0o200, **k)
            os.setxattr(path, name, bytes([now, 0, 0, 0]))
            chmod(path, mode, **k)
        d, w = self.folder("doc", "A/P/x", "P/x")
        with taken_for("cifs", d), mock.patch.object(os, "chmod", server):
            os.chmod(f"{d}/doc", 0o444)
            os.chmod(f"{d}/A/P", 0o555)
            replace_in(w, [f"{d}/doc"], "doc", "neuf")
            for text, key in (("neuf", w.undo), ("doc", w.redo), ("neuf", w.undo)):
                self.assertEqual((read(f"{d}/doc"), bits(f"{d}/doc")), (text, read_only))
                key()
            w.run_transfer([f"{d}/A/P"], d, move=False)
            self.assertEqual((read(f"{d}/P/x"), bits(f"{d}/P"), SAID), ("A/P/x", read_only, []))
            os.chmod(f"{d}/A/P", 0o755)
            os.chmod(f"{d}/P", 0o755)

    def test_archive_with_one_impossible_name(self):
        """Un seul nom interdit sur une clé (« 10:30 »), un seul lien sur un NAS, et RIEN n'était extrait de l'archive."""
        d, w = self.folder("s/10:30/a?", "s/10:30/b", "s/c", "nas/x")
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "../12:15.zip", "10:30", "c"], cwd=f"{d}/s", check=True)
        real, said = archive._extract_raw, "ERROR: Cannot open output file : errno=22 : Invalid argument : {0}/10:30/a?"

        def refused(job, path, det, o, dest):
            real(job, path, det, o, dest)
            if dest.startswith(f"{d}/nas/"):             # ce que dit 7-Zip sur une vraie clé FAT, exFAT ou NTFS
                raise ToolError("", said.format(dest), 2)
        for sub, chosen, there in (("never", [], ["10_30/a_", "10_30/b", "c"]), ("never", ["10:30/a?", "c"], ["a_", "c"]),
                                   ("always", [], ["12_15/10_30/a_", "12_15/10_30/b", "12_15/c"])):
            with self.subTest(sub, chosen=chosen), taken_for("vfat", f"{d}/nas"):
                with mock.patch.object(archive, "_extract_raw", refused):
                    o = archive.ExtractOptions(dest=f"{d}/nas", subfolder=sub, files=chosen, delete_after=not chosen)
                    w._extract_one(f"{d}/12:15.zip", o)
                self.assertEqual((sorted(tree(f"{d}/nas")), SAID), (sorted([*there, "x"]), []))
                w.undo()
                self.assertEqual((tree(f"{d}/nas"), os.path.exists(f"{d}/12:15.zip")), ({"x": "nas/x"}, True))
        said = "ERROR: Cannot create symbolic link : errno=5 : Input/output error : /nas/.odysseus-extract-a1/P/lien"
        self.assertEqual(archive.skipped_links(ToolError("", said, 2)), [("P/lien", "")])

    def test_dates_that_settle(self):
        """La date d'un fichier qu'on vient d'écrire sur un NAS y bouge toute seule dans la seconde (celle d'ici, puis
        celle du serveur), sauf posée exprès. « Modifié depuis », à tort : compresser en volumes y échouait toujours."""
        utime, flush = os.utime, fileops.flush_to_disk
        for fmt, size in (("tar.gz", "100"), ("tar.gz", ""), ("zip", "100"), ("zip", "")):
            with self.subTest(fmt, size=size):
                d, w = self.folder("ici/a/un", "ici/b/deux", "nas/x")
                write(f"{d}/ici/a/gros", os.urandom(300).hex())
                nas, chosen = f"{d}/nas", set()

                def server(path):
                    for f in {e.path for e in os.scandir(nas)} - chosen:
                        utime(f, ns=(os.stat(f).st_atime_ns, os.stat(f).st_mtime_ns + 2 * 10**6))
                    flush(path)
                with taken_for("cifs", nas), mock.patch.object(fileops, "flush_to_disk", server), \
                        mock.patch.object(os, "utime", lambda p, *a, **k: chosen.add(p) or utime(p, *a, **k)):
                    o = archive.CreateOptions(fmt=fmt, volume_size=size, delete_after=True)
                    w._run_create([f"{d}/ici/a"], f"{nas}/a.{fmt}", o, False)
                self.assertEqual([e[1:] for e in cases.LOG if e[0] == "job"], [("done", "")])
                self.assertEqual(os.listdir(f"{d}/ici"), ["b"])           # originaux retirés : tout a été vérifié
                self.assertTrue(os.path.exists(f"{nas}/a.{fmt}" + ".001" * bool(size)))

    def test_full(self):
        """NAS plein : l'échec d'un fichier, annoncé en retard, retenait ici les originaux de ceux qui y étaient bien
        arrivés, et Ctrl+Z défaisait l'opération d'avant au lieu de retirer leurs copies."""
        if not real_disk(self, disk := f"{self.d}/plein"):
            self.skipTest("montage impossible")
        real, late = fileops._Copier.copy_file, []

        def copy_file(copier, src, *a, **k):
            if os.path.basename(src) == "gros":
                late.append(1)
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return real(copier, src, *a, **k)

        def flush(_path):
            if late:
                stuck or late.clear()        # dit une fois ; stuck : la panne dure
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        for stuck in (False, True):
            with self.subTest(stuck=stuck):
                late.clear()
                d, w = self.folder("ici/gros", "ici/un", "ici/P/deux", "ici/avant")
                write(f"{(nas := f'{disk}/{stuck}')}/un", "ancien")
                with taken_for("cifs", nas), mock.patch.object(fileops._Copier, "copy_file", copy_file), \
                        mock.patch.object(fileops, "flush_to_disk", flush):
                    w.run_transfer([f"{d}/ici/avant"], nas, move=True)
                    w.run_transfer([f"{d}/ici/{n}" for n in ("un", "gros", "P")], nas, move=True)
                    self.assertEqual(sorted(tree(d)), ["ici/P/deux", "ici/gros", "ici/un"] if stuck else ["ici/gros"])
                    self.assertEqual(sorted(tree(nas)), ["P/deux", "avant", "un"])
                    late.clear()
                    w.undo()
                self.assertEqual(sorted(tree(d)), ["ici/P/deux", "ici/gros", "ici/un"])
                self.assertEqual((tree(nas), SAID[1:]), ({"avant": "ici/avant", "un": "ancien"}, []))

    def test_direct_refused(self):
        """NAS, un noyau qui refuserait O_DIRECT (`fsinfo.create`), le fichier déjà créé : tout y est copié quand même."""
        d, w = self.folder("un", "P/deux")
        nas, before, real, refused = tempfile.mkdtemp(dir=self.d), tree(d), os.open, []

        def opened(path, flags, *a, **k):
            fd = real(path, flags & ~os.O_DIRECT, *a, **k)
            if flags & os.O_DIRECT:
                os.close(fd)
                refused.append(path)
                raise OSError(errno.EINVAL, "Invalid argument")
            return fd
        with taken_for("nfs4", nas), mock.patch.object(os, "open", opened):
            w.run_transfer([f"{d}/un", f"{d}/P"], nas, move=False)
        self.assertEqual((tree(nas), SAID, len(refused)), (before, [], 2))

    def test_two_in_the_same_second(self):
        """GVfs ne relit une corbeille que si la date de son dossier a changé. Une clé FAT la tient à 2 secondes près ; un
        NAS en NFS, Linux 6.19 et suivants, la laisse en arrière sur nos propres changements. Deux remplacements de
        suite : le second fichier remplacé « n'était plus dans la corbeille »."""
        if not real_disk(self, key := f"{self.d}/clé"):
            self.skipTest("montage impossible")

        def same_date(call):
            def after(*a):
                out = call(*a)
                if os.path.isdir(f"{key}/.Trash-0/files"):
                    os.utime(f"{key}/.Trash-0/files", (5 * 10**8,) * 2)
                return out
            return after
        for kind in ("vfat", "nfs4"):
            for move in (True, False):
                with self.subTest(kind, move=move):
                    d, w = self.folder("un", "deux", "trois")
                    before = tree(d)
                    for f in before:
                        write(f"{key}/{f}", f"ancien {f}")
                    with taken_for(kind, key), mock.patch.object(fileops, "_retire", same_date(fileops._retire)), \
                            mock.patch.object(fsinfo, "delegates", lambda k: k == "nfs4", create=True), \
                            mock.patch.object(fileops, "_rename_new", same_date(fileops._rename_new)):
                        for f in before:
                            w.run_transfer([f"{d}/{f}"], key, move=move)
                        for _f in before:
                            w.undo()
                    self.assertEqual((tree(d), SAID), (before, []))
                    self.assertEqual({f: read(f"{key}/{f}") for f in before}, {f: f"ancien {f}" for f in before})

    def test_ghosts_in_the_trash(self):
        """GVfs relit la corbeille avant chaque départ, mais seulement si sa date a changé (toutes les 4 ms au mieux avant
        Linux 6.13, toutes les 2 s sur une clé) : il gardait un fantôme du dernier parti, et le même nom jeté de nouveau
        restait invisible. Ctrl+Z : « n'est plus dans la corbeille ». Laissé par un autre programme : GVfs est relancé."""
        kind = type(Gio.File.new_for_uri("trash:///"))
        delete, items, clock, restarts = kind.delete, fileops.trash_items, [10**9], []

        def folder_of(f) -> str:
            with contextlib.suppress(GLib.Error):
                uri = f.query_info("standard::target-uri", 0, None).get_attribute_string("standard::target-uri")
                return os.path.dirname(Gio.File.new_for_uri(uri).get_path())
            return ""                        # d'autres essais, en même temps, vident la leur

        def ours(job):
            return [(info, f) for info, f in items(job) if folder_of(f) == files]

        def same_date(f, cancel):
            out = delete(f, cancel)
            os.utime(files, (clock[0],) * 2)
            return out

        def wait(seconds):
            clock[0] += 2 * (seconds > 0.004)

        def another_program():
            for _info, f in fileops.trash_items(None):
                same_date(f, None)

        def from_the_page():
            self.w._sel = lambda: [SimpleNamespace(uri=f.get_uri(), name="") for _info, f in fileops.trash_items(None)]
            self.w.pane = SimpleNamespace(mode="trash", refresh=lambda: None)
            self.w.delete()

        def restart():
            restarts.append(1)
            return cases.restart_ours()
        for name, empty, disk in (("autre programme", another_program, "ext4"),
                                  *((n, act, d) for n, act in (("vider", lambda: self.w.empty_trash()),
                                                               ("supprimer", from_the_page)) for d in ("ext4", "vfat"))):
            with self.subTest(name, disk=disk):
                d, self.w = self.folder(*"abc")
                before, paths = tree(d), [f"{d}/{n}" for n in "abc"]
                self.w._trash_paths(paths)
                files = folder_of(Gio.File.new_for_uri(self.w.undo_stack[-1][2][paths[0]]))
                with mock.patch.object(af, "alert", lambda *a, callback=None, **_k: callback(
                        "empty" if name == "vider" else "delete") if callback else SAID.append(a[2])), \
                        taken_for(disk, files), \
                        mock.patch.object(kind, "delete", same_date, create=True), \
                        mock.patch.object(fileops, "trash_items", ours), \
                        mock.patch.object(fileops.time, "sleep", wait if disk == "ext4" else time.sleep):
                    empty()
                self.assertEqual(os.listdir(files), [])
                for p in paths:
                    write(p, os.path.basename(p))
                restarts.clear()
                with mock.patch.object(cases.trashwatch, "restart_gvfs_trash", restart):
                    self.w._trash_paths(paths)
                    self.w.undo()
                self.assertEqual((tree(d), SAID), (before, []))
                self.assertEqual(len(restarts), name == "autre programme" and not cases.DOCK)

    def test_not_hidden_from_windows(self):
        """Samba note « caché » un fichier renommé vers un nom à point, et il le reste sous son vrai nom ensuite :
        remplacé, renommé (casse, échange), ramené par Ctrl+Z, il avait disparu pour un PC Windows."""
        d, w = self.folder("ici/doc", "ici/P/note", "nas/doc", "nas/P/note", "nas/Un.txt", "nas/a", "nas/b", "nas/loin")
        nas, hidden, rename = f"{d}/nas", set(), fileops._rename_new

        def samba(a, b):
            if a.startswith(nas) != b.startswith(nas):
                raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
            rename(a, b)
            if os.path.basename(b).startswith(".") and os.path.isfile(b):
                hidden.add(os.stat(b).st_ino)
        with taken_for("cifs", nas), mock.patch.object(fileops, "_rename_new", samba):
            w.run_transfer([f"{d}/ici/doc", f"{d}/ici/P"], nas, move=False)
            fileops.rename(f"{nas}/Un.txt", "un.txt")
            batchrename.apply([(f"{nas}/a", f"{nas}/b"), (f"{nas}/b", f"{nas}/a")])
            w.run_transfer([f"{nas}/loin"], f"{d}/ici", move=True)
            w.undo()
        self.assertEqual({p: t for p, t in tree(d).items() if p.startswith("nas/")}, {
            "nas/doc": "ici/doc", "nas/P/note": "ici/P/note", "nas/un.txt": "nas/Un.txt", "nas/a": "nas/b",
            "nas/b": "nas/a", "nas/loin": "nas/loin"})
        self.assertEqual([p for p in tree(nas) if os.stat(f"{nas}/{p}").st_ino in hidden], [])


class ColleagueTest(_Quiet):
    """Un NAS monté par fstab, et un collègue qui y travaille depuis un autre PC. Le noyau d'ici répond de mémoire : en
    NFS, pendant une minute, ce que le collègue venait d'enregistrer, de ranger ou de retirer ne se voyait pas, et partait
    pour de bon (un NAS n'a pas de corbeille)."""
    WAYS = "sur place", "renommé", "vieille version", "échangé"      # comment son logiciel enregistre un fichier
    viewer = False                       # un autre programme d'ici ouvre ensuite ce fichier (`ViewerTest`)

    def setUp(self):
        super().setUp()
        self.enterContext(remembering(self.support))
        self.enterContext(mock.patch.object(fileops, "_retire", lambda _place: False))

    def fresh(self, nas: str, here: str = "") -> Host:
        """Des fichiers sur le NAS, d'autres ici ; chacun dit d'où il vient. Nous venons de regarder ceux du NAS."""
        SAID.clear(), cases.LOG.clear()
        self.nas, self.here = tempfile.mkdtemp(dir=self.support), tempfile.mkdtemp(dir="/dev/shm")   # un autre disque
        self.addCleanup(shutil.rmtree, self.here, True)
        for top, where, files in (self.nas, "nas", nas), (self.here, "ici", here):
            for f in files.split():
                write(f"{top}/{f}", f"{where} {f}")
                os.utime(f"{top}/{f}", (time.time() - 60,) * 2)
        return Host()

    def test_open_here(self):
        """Un programme de CE PC écrit encore dans un fichier du NAS qu'on déplace, ou qu'un outil réécrit : /proc le dit, le
        noyau n'y accorde aucun bail (idée de Codex ; vérifié sur de vrais Samba et NFS)."""
        for name in "doc", "P/note":
            self.w = self.fresh("doc P/note autre")
            path = f"{self.nas}/{name}"
            program = subprocess.Popen([sys.executable, "-c", "import sys; f = open(sys.argv[1], 'a'); print(1, flush=True); input();"
                                        "f.write(', la suite')", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            program.stdout.read(1)
            fsinfo._writers = (0.0, 0.0, {}, {})
            self.w.run_transfer([f"{self.nas}/{n}" for n in ("doc", "P", "autre")], self.here, move=True)
            program.communicate(b"\n")
            with colleague(self.nas) as nas:
                self.assertEqual(tree(nas), {name: f"nas {name}, la suite"})
            self.assertEqual(sorted(tree(self.here)), ["P/note", "autre", "doc"])
            self.assertIn(tr("Encore ouvert dans un programme : original gardé"), str(SAID))

    def saves(self, name: str, how: str):
        """Le collègue enregistre (ou retire) ce fichier du NAS."""
        with colleague(f"{self.nas}/{name}") as path:
            if how == "retiré":
                return os.remove(path)
            new = path if how == "sur place" else f"{path}.tmp"
            write(new, "collègue")
            if how == "vieille version":
                os.utime(new, (10**9, 10**9))
            if how == "échangé":                         # l'ancien existe toujours, rangé plus loin
                os.rename(path, f"{path}.ancien")
            if new != path:
                os.rename(new, path)
        if self.viewer:
            read(f"{self.nas}/{name}")

    def transfer(self, names: str, back: bool = False, move: bool = True, answers=(), during=lambda: None) -> list:
        """Copie ou déplace ces fichiers vers le NAS (back : du NAS vers ici). Pendant la première question, during. Rend
        ce que montrait chaque question."""
        w, asked = self.w, []

        def ask(c):
            asked.append(read(c.dst))
            if len(asked) == 1:
                during()
            return answers[len(asked) - 1]
        w._ask_conflict = ask
        src, dest = (self.nas, self.here) if back else (self.here, self.nas)
        w.run_transfer([f"{src}/{n}" for n in names.split()], dest, move=move)
        return asked

    def test_during_the_question(self):
        """« Remplacer « doc » ? », et il l'enregistre : la question est reposée, avec sa version."""
        for how in self.WAYS:
            for move in (True, False):
                with self.subTest(how, move=move):
                    self.w = self.fresh("doc", "doc")
                    asked = self.transfer("doc", move=move, answers=[("replace", False), ("skip", False)],
                                          during=lambda: self.saves("doc", how))
                    self.assertEqual((asked, SAID), (["nas doc", "collègue"], []))
                    self.assertEqual((read(f"{self.nas}/doc"), read(f"{self.here}/doc")), ("collègue", "ici doc"))

    def test_folder_moved_away(self):
        """« Fusionner « P » ? » ; il range P ailleurs et met un autre dossier à sa place. En NFS, le nôtre y était versé
        quand même, ou le sien vidé là où il venait de le ranger. Linux 6.19 et suivants tiennent même ce nom pour bon quoi
        qu'on leur demande (`fsinfo.delegates`), du moment que nous venons d'écrire dans ce dossier."""
        for recent in (False, True):
            for back in (False, True):
                with self.subTest(recent=recent, back=back), mock.patch.object(RECENT, "on", recent):
                    self.w = self.fresh("P/un P/deux Q/trois", "P/un P/quatre")
                    os.listdir(self.nas), os.listdir(f"{self.nas}/P")

                    def swap():
                        for a, b in ("P", "ailleurs"), ("Q", "P"):
                            with colleague(f"{self.nas}/{a}") as path:
                                os.rename(path, os.path.join(os.path.dirname(path), b))
                    asked = self.transfer("P", back=back, answers=[("merge", False), ("skip", False)], during=swap)
                    with colleague(self.nas) as nas:
                        now = tree(nas)
                    self.assertEqual(now, {"ailleurs/un": "nas P/un", "ailleurs/deux": "nas P/deux",
                                           "P/trois": "nas Q/trois"})
                    self.assertEqual((len(asked), tree(self.here), SAID),
                                     (2, {"P/un": "ici P/un", "P/quatre": "ici P/quatre"}, []))

    def test_folder_replaced_by_a_file(self):
        """Déplacer DEPUIS le NAS : pendant une question sur « doc », il range ailleurs un dossier choisi aussi, et met un
        fichier à sa place. « Retire ce dossier » : en NFS, le serveur retire ce qui porte ce nom. Son fichier, que rien
        n'avait montré ni copié, était supprimé pour de bon."""
        for recent in (False, True):
            for names in ("P doc", "doc P"):
                for inside in ("P/x", ""):
                    with self.subTest(names, recent=recent, inside=inside), mock.patch.object(RECENT, "on", recent):
                        self.w = self.fresh(f"doc {inside}", "doc")
                        os.makedirs(f"{self.nas}/P", exist_ok=True)
                        os.listdir(self.nas), os.listdir(f"{self.nas}/P")

                        def swap():
                            with colleague(f"{self.nas}/P") as path:
                                os.rename(path, f"{os.path.dirname(path)}/ailleurs")
                                write(path, "collègue")
                        self.transfer(names, back=True, answers=[("skip", False)], during=swap)
                        with colleague(self.nas) as nas:
                            now = [*tree(nas).values(), *tree(self.here).values()]
                        self.assertEqual(now.count("collègue"), 1)
                        self.assertTrue(not inside or "nas P/x" in now)

    def test_date_he_sees(self):
        """La date d'origine de ce que nous copions là-bas, ou que Ctrl+Z y remet. En NFS, PC et serveur récents, elle restait
        ici, et tout y prenait la date du jour (avec cp -p et Nautilus aussi) : `fsinfo.create`."""
        self.w, real, direct = self.fresh("doc", "photo"), os.open, []

        def opened(path, flags, *args, **more):
            if flags & os.O_EXCL and "/.odysseus-" in str(path) and "-noms-" not in path:        # `keep_names` : vide
                direct.append(bool(flags & os.O_DIRECT))
            return real(path, flags, *args, **more)
        wanted = [round(os.stat(f).st_mtime) for f in (f"{self.here}/photo", f"{self.nas}/doc")]
        with mock.patch.object(os, "open", opened):
            self.transfer("photo", move=False)
            kept = keep.Backups("essai").keep(f"{self.nas}/doc")
            write(f"{self.nas}/neuf", "autre")
            os.replace(f"{self.nas}/neuf", f"{self.nas}/doc")
            keep.restore(kept, f"{self.nas}/doc")
        with colleague(self.nas) as nas:
            now = [round(os.stat(f"{nas}/{n}").st_mtime) for n in ("photo", "doc")]
        self.assertEqual(now, wanted)
        self.assertEqual(direct, [fsinfo.fs_type(f"{self.nas}/doc") == "nfs4"] * 2)

    def test_protected_he_sees(self):
        """Un document en lecture seule : copié là-bas, réécrit, rendu par Ctrl+Z, il le reste, à sa date. Sur un NAS Windows, il
        prenait la date du jour, et ne pouvait pas être réécrit."""
        self.w = self.fresh("doc ancien", "photo")
        for path in f"{self.here}/photo", f"{self.nas}/doc", f"{self.nas}/ancien":
            os.chmod(path, 0o444)
            os.utime(path, (10**9, 10**9))               # en dernier, et le temps que le serveur en convienne
        time.sleep(2.2)
        self.transfer("photo", move=False)
        kept, start = keep.Backups("essai").keep(f"{self.nas}/ancien"), time.time()
        for name in "doc", "ancien":
            keep.rewrite(f"{self.nas}/{name}", lambda tmp: write(tmp, "réécrit"))
        keep.restore(kept, f"{self.nas}/ancien")
        time.sleep(1.5)                                  # la date, elle, changeait une seconde après
        with colleague(self.nas) as nas:
            seen = {n: os.stat(f"{nas}/{n}") for n in ("photo", "doc", "ancien")}
            self.assertEqual([read(f"{nas}/{n}") for n in seen], ["ici photo", "réécrit", "nas ancien"])
        self.assertEqual([bool(s.st_mode & 0o222) for s in seen.values()], [False] * 3)
        self.assertEqual([round(seen[n].st_mtime) for n in ("photo", "ancien")], [10**9] * 2)
        self.assertGreater(seen["doc"].st_mtime, start - 60)

    def test_replace_all(self):
        """« Remplacer » pour tous, et il enregistre un des suivants : la question est reposée pour lui."""
        for how in self.WAYS:
            with self.subTest(how):
                self.w = self.fresh("un deux trois", "un deux trois")
                time.sleep(2.2)                          # l'horloge du serveur : à 2 secondes près
                asked = self.transfer("un deux trois", move=False, answers=[("replace", True), ("skip", False)],
                                      during=lambda: self.saves("trois", how))
                self.assertEqual((asked, SAID), (["nas un", "collègue"], []))
                now = [read(f"{self.nas}/{n}") for n in ("un", "deux", "trois")]
                self.assertEqual(now, ["ici un", "ici deux", "collègue"])

    def test_deleted_for_good(self):
        """« Supprimer définitivement ? », la question de tout NAS."""
        for how in self.WAYS:
            with self.subTest(how):
                w = self.fresh("doc note")
                ours = w._as_shown([f"{self.nas}/doc", f"{self.nas}/note"])
                ours()
                self.saves("doc", how)
                j = Job("", lambda j: fileops.delete(j, ours())).run_sync()
                self.assertEqual(j.result.errors, [(f"{self.nas}/doc", fileops._foreign().strerror)])
                self.assertEqual((read(f"{self.nas}/doc"), os.path.exists(f"{self.nas}/note")), ("collègue", False))

    def test_deleted_one_by_one(self):
        """En supprimer beaucoup prend du temps : il enregistre l'un des suivants pendant que les premiers partent."""
        for how in self.WAYS:
            with self.subTest(how):
                w, real = self.fresh("doc note"), os.remove
                ours = w._as_shown([f"{self.nas}/doc", f"{self.nas}/note"])
                ours()

                def remove(path, *args, real=real, how=how, **more):
                    real(path, *args, **more)
                    if str(path) == f"{self.nas}/doc":
                        self.saves("note", how)
                with mock.patch.object(os, "remove", remove):
                    j = Job("", lambda j: fileops.delete(j, ours())).run_sync()
                self.assertEqual(j.result.errors, [(f"{self.nas}/note", fileops._foreign().strerror)])
                self.assertEqual((read(f"{self.nas}/note"), os.path.exists(f"{self.nas}/doc")), ("collègue", False))

    def test_undo_from_there(self):
        """Ctrl+Z ramène un dossier du NAS : il y range un document, en enregistre un autre, pendant qu'on l'y vide."""
        for how in (*self.WAYS, "rangé"):
            with self.subTest(how):
                names, real, done = ("P/a", "P/Q/b", "P/z"), os.unlink, []
                w = self.fresh("", " ".join(names))
                w.run_transfer([f"{self.here}/P"], self.nas, move=True)
                look = os.open(self.nas, os.O_RDONLY)
                self.addCleanup(os.close, look)

                def unlink(path, *args, dir_fd=None, real=real, done=done, how=how):
                    where = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}") if dir_fd else "", path)
                    real(path, *args, dir_fd=dir_fd)
                    if os.path.basename(where) in "abz" and "/P" in where and not done and not where.startswith(self.here):
                        done.append(where)
                        left = [n for n in names if os.path.basename(n) != os.path.basename(where)]
                        self.saves(left[0], how) if how != "rangé" else write(f"{self.nas}/P/Q/neuf", "collègue")
                with mock.patch.object(os, "unlink", unlink), mock.patch.object(os, "remove", unlink):
                    w.undo()
                self.assertTrue(done)
                self.assertEqual(tree(f"{self.here}/P"), {n[2:]: f"ici {n}" for n in names})
                self.assertIn("collègue", tree(self.nas).values())
                self.assertEqual(len(SAID), 1)

    def test_original_there(self):
        """Déplacer DEPUIS le NAS : il enregistre un document déjà copié ici, dont l'original allait être retiré."""
        for how in self.WAYS:
            with self.subTest(how):
                self.w = self.fresh("un deux", "deux")
                self.transfer("un deux", back=True, answers=[("replace", False)], during=lambda: self.saves("un", how))
                self.assertEqual((read(f"{self.nas}/un"), os.path.exists(f"{self.nas}/deux")), ("collègue", False))
                self.assertIn(tr("Modifié depuis : laissé tel quel"), str(cases.LOG) + str(SAID))

    def test_original_to_come(self):
        """Déplacer DEPUIS le NAS : il enregistre un document dont ce n'est pas encore le tour. En NFS, le noyau l'ouvre de
        mémoire : l'ancien, rangé ailleurs. Il était copié, et le nouveau effacé là-bas, sans un mot."""
        for how in self.WAYS:
            with self.subTest(how):
                self.w = self.fresh("un P/deux trois", "un")
                self.transfer("un P/deux trois", back=True, answers=[("replace", False)],
                              during=lambda: self.saves("P/deux", how))
                self.assertIn("collègue", [read(f) for f in (f"{self.nas}/P/deux", f"{self.here}/deux")])
                self.assertEqual((read(f"{self.here}/trois"), os.path.exists(f"{self.nas}/trois")), ("nas trois", False))

    def test_wiped_elsewhere(self):
        """Effacement sécurisé : il range un document plus loin avant son tour. Le noyau l'ouvrait encore : écrasé là-bas."""
        self.fresh("un deux")

        def work(job):
            job.progress = lambda *_a: None if os.path.exists(f"{self.nas}/deux.ancien") else self.saves("deux", "échangé")
            tools.secure_delete(job, [f"{self.nas}/un", f"{self.nas}/deux"], passes=1)
        Job("", work).run_sync()
        self.assertEqual((read(f"{self.nas}/deux.ancien"), os.path.exists(f"{self.nas}/un")), ("nas deux", False))

    def test_copy_there(self):
        """Déplacer VERS le NAS : il modifie ou retire la copie avant que l'original d'ici ne parte."""
        for how in (*self.WAYS, "retiré"):
            with self.subTest(how):
                self.w = self.fresh("deux", "un deux")
                self.transfer("un deux", answers=[("replace", False)], during=lambda: self.saves("un", how))
                self.assertEqual((read(f"{self.here}/un"), os.path.exists(f"{self.here}/deux")), ("ici un", False))

    def test_name_taken(self):
        """Il range un fichier sous le nom que le nôtre allait prendre, pendant la copie ; ou à l'instant même où nous le
        posons (deux PC copient au même endroit). Le sien était écrasé, sans un mot."""
        for when in ("_rename_new", "_second_name"):
            with self.subTest(when):
                self.w, real, put = self.fresh("autre", "doc"), getattr(fileops, when), []

                def place(src, dst):
                    if not put:
                        put.append(dst)
                        with colleague(dst) as path:
                            write(path, "collègue")
                    return real(src, dst)
                with mock.patch.object(fileops, when, place):
                    asked = self.transfer("doc", move=False, answers=[("rename", False)])
                if when == "_second_name" and not put:
                    continue                             # vrai SMB : le serveur sait refuser de lui-même
                self.assertEqual((asked, SAID, put), (["collègue"], [], [f"{self.nas}/doc"]))
                self.assertEqual(tree(self.nas), {"autre": "nas autre", "doc": "collègue", "doc (2)": "ici doc"})

    def test_tools(self):
        """Tout outil qui réécrit un fichier (F8, étiquettes, PDF, images…) vérifie qu'il est encore tel qu'il l'a lu."""
        for how in (*self.WAYS, "retiré"):
            with self.subTest(how):
                self.fresh("doc")
                original = Original.read(f"{self.nas}/doc")
                self.saves("doc", how)
                with self.assertRaises(OSError):
                    original.check(f"{self.nas}/doc")

    def test_undo_a_rewrite(self):
        """Ctrl+Z après F8 : il a enregistré le document depuis, sa version reste."""
        for how in self.WAYS:
            with self.subTest(how):
                w = self.fresh("doc")
                replace_in(w, [f"{self.nas}/doc"], "nas", "NAS")
                self.assertEqual(read(f"{self.nas}/doc"), "NAS doc")
                self.saves("doc", how)
                w.undo()
                self.assertEqual(read(f"{self.nas}/doc"), "collègue")

    def test_delete_after(self):
        """« Supprimer après » : compresser, découper, extraire durent. Il enregistre un des originaux pendant ce temps,
        ou retire ce que nous venons d'écrire."""
        real = fileops.flush_to_disk
        for what, how in [(w, h) for w in ("compresser", "découper", "extraire") for h in ("sur place", "échangé")] + \
                [("découper", "retiré")]:
            with self.subTest(what, how=how):
                w = self.fresh("un deux")
                name = "x.zip" if what == "extraire" else "un.002" if how == "retiré" else "un"
                if what == "extraire":
                    subprocess.run(["7z", "a", "-bso0", "-bsp0", "x.zip", "un"], cwd=self.nas, check=True)

                def flush(path):
                    real(path)
                    self.saves(name, how)
                with mock.patch.object(fileops, "flush_to_disk", flush):
                    if what == "compresser":
                        w._run_create([f"{self.nas}/un", f"{self.nas}/deux"], f"{self.here}/x.zip",
                                      archive.CreateOptions(fmt="zip", level=1, delete_after=True), False)
                    elif what == "découper":
                        Job("", lambda j: tools.split_file(j, f"{self.nas}/un", 4, remove_original=True)).run_sync()
                    else:
                        w._extract_one(f"{self.nas}/x.zip", archive.ExtractOptions(dest=self.here, delete_after=True))
                left = f"{self.nas}/{'un' if how == 'retiré' else name}"
                self.assertEqual(read(left), "nas un" if how == "retiré" else "collègue")


class ViewerTest(ColleagueTest):
    """Les mêmes, quand un programme d'ici (visionneuse, éditeur, miniatures) ouvre le fichier juste après que le collègue l'a
    échangé. En NFS, le noyau tient dès lors l'ancien nom pour garanti (`fsinfo.ask_server`)."""
    viewer = True
    test_folder_moved_away = test_folder_replaced_by_a_file = test_date_he_sees = test_protected_he_sees = None
    test_name_taken = None


class ShortcutTest(ColleagueTest):
    """Les mêmes, quand on entre dans le NAS par un raccourci (« ~/Vidéos » → /mnt/nas/Vidéos). Odysseus s'y croyait sur
    un disque ordinaire : rien n'était redemandé au serveur, rien n'y était traité comme sur un NAS."""

    def fresh(self, *files) -> Host:
        w, link = super().fresh(*files), shortcut(self.nas)
        SHORTCUTS[link], self.nas = self.nas, link
        return w


class SidebarNasTest(_Quiet):
    """NAS de la barre latérale (`fsinfo.unsure`), imité par un dossier d'un autre disque. Il garde un moment en mémoire ce qu'on
    lui envoie, et rien ne peut lui demander de l'écrire : rien d'ici ne part pour de bon avant deux minutes, ni sans qu'il ait
    toujours les copies. Avant, son courant coupé une seconde après « terminé » emportait tout. (De vrais : `share_cases`, et
    `kernel_vm.sh epreuve apres … smb`.)"""

    def setUp(self):
        super().setUp()
        if os.stat("/dev/shm").st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second disque")
        self.nas, self.later, self.w = tempfile.mkdtemp(dir="/dev/shm"), [], Window("merge")
        self.addCleanup(shutil.rmtree, self.nas, True)
        self.w._let_go_later = self.later.extend                 # la fenêtre, elle, attend
        self.trash = f"{os.environ['XDG_DATA_HOME']}/Trash/files"
        self.others = set(os.listdir(self.trash)) if os.path.isdir(self.trash) else set()
        for module, name, new in ((fsinfo, "unsure", lambda p: p.startswith(self.nas)), (fileops, "ASIDE_S", 1)):
            patch = mock.patch.object(module, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def move(self, *names):
        self.w.run_transfer([f"{self.d}/{n}" for n in names], self.nas, move=True)

    def test_waiting_is_shown(self):
        """Deux minutes sans que rien bouge : on croirait Odysseus planté. La barre va au bout, avec le vrai temps restant (il
        était estimé d'après elle : « ≈ 4 s »)."""
        job, seen = Job("", None), []
        job.subscribe(lambda j: seen.append((round(j.fraction, 2), j.left)))
        step = job.part(0.5, 0.5)
        step.fraction = 0.5
        with mock.patch.object(fileops, "ASIDE_S", 4), mock.patch.object(job._cancel, "wait", lambda _s: False):
            fileops.outwait(step)
        self.assertEqual(seen, [(0.75, 4), (0.81, 3), (0.88, 2), (0.94, 1)])
        job.progress(1.0)
        self.assertIsNone(job.left)

    def waiting(self) -> dict:
        """Ce qui attend à la corbeille, sous son nom d'avant (elle numérote les homonymes)."""
        out = {}
        for path, data in tree(self.trash).items():
            name, *below = path.split("/")
            if name not in self.others:
                note = GLib.KeyFile()
                note.load_from_file(f"{os.path.dirname(self.trash)}/info/{name}.trashinfo", GLib.KeyFileFlags.NONE)
                out["/".join([os.path.basename(note.get_string("Trash Info", "Path")), *below])] = data
        return out

    def let_go(self) -> list:
        """Deux minutes après : ceux qui y restent."""
        aside, self.later[:] = list(self.later), []
        return [os.path.basename(p) for p in fileops.let_go(Job("", None), aside)]

    def test_merged(self):
        """Fusionné avec celui du NAS : ses sous-dossiers nouveaux là-bas partent chacun d'un bloc, le reste un par un."""
        files = ["Photos/a", "Photos/2025/b", "Photos/2026/Noël/c", "Photos/2026/d"]
        for f in files:
            write(f"{self.d}/{f}", f)
        write(f"{self.nas}/Photos/2025/z", "là-bas")
        before = tree(self.d)
        self.move("Photos")
        self.assertEqual((tree(self.d), SAID), ({}, []))
        self.assertEqual(self.waiting(), {"a": files[0], "b": files[1], "2026/Noël/c": files[2], "2026/d": files[3]})
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))
        self.w.undo()
        self.assertEqual((tree(self.d), tree(self.nas)), (before, {"Photos/2025/z": "là-bas"}))

    def test_undo_and_redo(self):
        """Pareil quand c'est Ctrl+Z ou Ctrl+Maj+Z qui envoie au NAS."""
        write(f"{self.nas}/Films/x", "x")
        self.w.run_transfer([f"{self.nas}/Films"], self.d, move=True)
        self.assertEqual(self.later, [])                          # vers ce PC : rien à attendre
        self.w.undo()
        self.assertEqual((tree(self.d), tree(self.nas), self.waiting()), ({}, {"Films/x": "x"}, {"Films/x": "x"}))
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))
        write(f"{self.d}/doc", "doc")
        self.move("doc")
        self.w.undo()                                             # avant la fin des deux minutes
        self.assertEqual((read(f"{self.d}/doc"), self.waiting()), ("doc", {"doc": "doc"}))
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))
        self.w.redo()
        self.assertEqual((read(f"{self.nas}/doc"), self.waiting()), ("doc", {"doc": "doc"}))
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))

    def test_what_it_lost(self):
        """Ce que laisse une coupure de courant : la copie manque, elle est vide, coupée, ou pleine de zéros à la bonne taille.
        La même chose pour ce PC, quand il n'a pas de corbeille et qu'il attend lui-même."""
        data, size = os.urandom(200_000), 200_000
        ways = {"rien": None, "manque": os.remove, "vide": lambda p: os.truncate(p, 0), "coupée": lambda p: os.truncate(p, 150_000)}
        for way, at in ("début", 0), ("fin", size - 1000):
            def zeros(p, at=at):
                with open(p, "r+b") as f:
                    f.seek(at)
                    f.write(bytes(1000))
            ways["zéros, " + way] = zeros
        refuse = GLib.Error.new_literal(Gio.io_error_quark(), "pas de corbeille", Gio.IOErrorEnum.NOT_SUPPORTED)
        for way, spoil in ways.items():
            for trash in (True, False):
                with self.subTest(way, trash=trash):
                    with open(f"{self.d}/film", "wb") as f:
                        f.write(data)
                    seal = os.stat(f"{self.d}/film")

                    def outwait(_job):
                        if spoil:
                            spoil(f"{self.nas}/film")
                            if os.path.exists(f"{self.nas}/film"):
                                os.utime(f"{self.nas}/film", ns=(seal.st_atime_ns, seal.st_mtime_ns))
                    if trash:
                        self.move("film")
                        outwait(None)
                        self.assertEqual(self.let_go(), ["film"] if spoil else [])
                    else:
                        with mock.patch.object(fileops, "outwait", outwait), \
                                mock.patch.object(fileops, "_to_trash", side_effect=refuse), \
                                mock.patch.object(fileops, "_trust", lambda _p: "loose"):
                            self.move("film")
                        self.assertEqual(os.path.exists(f"{self.d}/film"), bool(spoil))
                    shutil.rmtree(self.nas), os.mkdir(self.nas)

    def test_never_copied(self):
        """Un téléchargement arrive dans le dossier à l'instant où il part ; un programme enregistre encore dans un fichier qu'il
        tenait ouvert ; un sous-dossier ne se laisse pas lire. Le serveur n'en a rien : ils partaient avec le reste."""
        write(f"{self.d}/Dossier/a", "a"), write(f"{self.d}/doc", "doc"), write(f"{self.d}/Autre/fermé/secret", "secret")
        real = fileops._to_trash

        def arriving(place):
            if place.endswith("/Dossier"):
                write(f"{place}/film.part", "jamais copié")
            real(place)
        with open(f"{self.d}/doc", "a") as editor, mock.patch.object(fileops, "_to_trash", arriving):
            self.move("Dossier", "doc")
            editor.write(", et la suite")
        self.assertEqual(self.let_go(), ["Dossier", "doc"])
        self.assertEqual(self.waiting(), {"Dossier/a": "a", "Dossier/film.part": "jamais copié", "doc": "doc, et la suite"})
        os.chmod(f"{self.d}/Autre/fermé", 0)
        with no_privilege():
            self.move("Autre")
        os.chmod(f"{self.d}/Autre/fermé", 0o700)
        self.assertEqual((self.let_go(), read(f"{self.d}/Autre/fermé/secret")), ([], "secret"))

    def test_folder_that_cannot_leave(self):
        """Rangé dans un dossier en lecture seule : lui reste, et c'est dit ; ce qu'il contient part."""
        write(f"{self.d}/Fermé/Dossier/a", "a")
        os.chmod(f"{self.d}/Fermé", 0o555)
        with no_privilege():
            self.move("Fermé/Dossier")
        os.chmod(f"{self.d}/Fermé", 0o755)
        self.assertEqual((tree(self.d), self.waiting(), len(SAID)), ({"Fermé/Dossier": ""}, {"a": "a"}, 1))
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))

    def test_no_trash(self):
        """Téléphone, autre NAS, disque plein : c'est l'opération qui attend, une fois pour tous, puis regarde encore."""
        for code in (Gio.IOErrorEnum.NOT_SUPPORTED, Gio.IOErrorEnum.NO_SPACE):
            for lost in (False, True):
                with self.subTest(code, lost=lost):
                    SAID.clear()
                    write(f"{self.d}/Dossier/Sous/a", "a"), write(f"{self.d}/Dossier/b", "b"), write(f"{self.d}/doc", "doc")
                    waited = []

                    def outwait(_job):
                        waited.append(sorted(tree(self.d)))
                        if lost:
                            write(f"{self.nas}/Dossier/b", "")          # il a redémarré : il n'en a que le nom

                    def refuse(_place):
                        raise GLib.Error.new_literal(Gio.io_error_quark(), "pas de corbeille", code)
                    with mock.patch.object(fileops, "outwait", outwait), mock.patch.object(fileops, "_to_trash", refuse):
                        self.move("Dossier", "doc")
                    self.assertEqual((waited, self.later), ([["Dossier/Sous/a", "Dossier/b", "doc"]], []))
                    self.assertEqual((tree(self.d), len(SAID)), ({"Dossier/b": "b"}, 1) if lost else ({}, 0))
                    shutil.rmtree(self.nas), os.mkdir(self.nas)

    def test_stopped_while_waiting(self):
        """« Annuler » pendant cette attente : les originaux restent, leurs copies aussi, et c'est dit."""
        write(f"{self.d}/doc", "doc")
        refuse = GLib.Error.new_literal(Gio.io_error_quark(), "pas de corbeille", Gio.IOErrorEnum.NOT_SUPPORTED)
        real = fileops.outwait
        with mock.patch.object(fileops, "_to_trash", side_effect=refuse), \
                mock.patch.object(fileops, "outwait", lambda job: job.cancel() or real(job)):
            self.move("doc")
        self.assertEqual((tree(self.d), tree(self.nas), len(SAID)), ({"doc": "doc"}, {"doc": "doc"}, 1))
        self.assertEqual(cases.LOG[-1][1], "cancelled")

    def test_tool_deletes_last(self):
        """Compresser ou extraire sur ce NAS en supprimant l'original, qui y est aussi : pas de corbeille, il partait pour de bon
        alors que ce qu'on en avait tiré n'était encore que dans la mémoire du serveur. Une seule attente par tâche."""
        mute = GLib.Error.new_literal(Gio.io_error_quark(), "il ne répond plus", Gio.IOErrorEnum.TIMED_OUT)
        for what in ("gardé", "perdu", "retouché", "retouché après", "muet", "annulé"):
            for tool in ("compresser", "une par élément", "extraire"):
                d, waited = tempfile.mkdtemp(dir=self.nas), []
                for f in ("note", "P/doc"):
                    write(f"{d}/{f}", os.urandom(75_000).hex())
                names = [f"{d}/note", f"{d}/P"]
                if tool == "une par élément":
                    names.append(f"{d}/P/doc")           # dossier et contenu, choisis ensemble (résultats de recherche)
                if tool == "extraire":
                    Host()._run_create(names, f"{d}/x.zip", archive.CreateOptions(fmt="zip", level=1), False)
                    shutil.rmtree(f"{d}/P"), os.remove(f"{d}/note")
                before = set(tree(d))

                def outwait(_job):
                    waited.append(before <= set(tree(d)))
                    if what == "annulé":
                        raise fileops.Cancelled
                    if what == "muet":
                        fileops.children = mock.Mock(side_effect=mute)               # remise à la sortie du « with »
                    for p in sorted(set(tree(d)) - before)[-1:] if what in ("perdu", "retouché") else ():
                        size = os.path.getsize(f"{d}/{p}")
                        with open(f"{d}/{p}", "r+b") as f:
                            if what == "perdu":                                          # la bonne taille, et rien
                                f.write(bytes(size))
                            else:                                                        # le même début, la même fin
                                f.seek(size // 2)
                                f.write(b"un collegue")
                        if what == "retouché":
                            os.utime(f"{d}/{p}", (time.time() + 60,) * 2)
                marks = fileops._marks

                def looked(job, made, marks=marks):                    # tout vient d'être relu : il en retouche un
                    out = marks(job, made)
                    if what == "retouché après" and waited:
                        os.utime(sorted(made)[-1], (time.time() + 60,) * 2)
                    return out
                cases.LOG.clear()
                with self.subTest(what, tool=tool), mock.patch.object(fileops, "outwait", outwait), \
                        mock.patch.object(fileops, "_marks", looked), \
                        mock.patch.object(fileops, "children", fileops.children):
                    if tool == "extraire":
                        Host()._extract_one(f"{d}/x.zip", archive.ExtractOptions(dest=d, delete_after=True))
                    else:
                        Host()._run_create(names, f"{d}/x.zip", archive.CreateOptions(fmt="zip", level=1, delete_after=True),
                                           tool == "une par élément")
                    self.assertEqual((waited, before & set(tree(d))), ([True], set() if what == "gardé" else before))
                    state, said = [e[1:] for e in cases.LOG if e[0] == "job"][-1]
                    self.assertEqual((state, tr("Rien n'a été supprimé.") in said),
                                     {"gardé": ("done", False), "annulé": ("cancelled", False)}.get(what, ("failed", True)))

    def test_put_elsewhere_there(self):
        """Renommées par nous sur le NAS pendant ces deux minutes, les copies sont suivies."""
        write(f"{self.d}/Vacances/a", "a"), write(f"{self.d}/Vacances/b", "b")
        self.move("Vacances")
        folder_prefs.followed.append([copies for *_who, copies in self.later])
        self.addCleanup(folder_prefs.followed.clear)
        for old, new in (("Vacances", "Été"), ("Été/a", "Été/c")):
            os.rename(f"{self.nas}/{old}", f"{self.nas}/{new}")
            folder_prefs.follow([(f"{self.nas}/{old}", f"{self.nas}/{new}")])
        self.assertEqual((self.let_go(), self.waiting()), ([], {}))

    def test_silent_server(self):
        """Il ne répond plus : tout reste, sans l'attendre pour chacun."""
        for n in "abc":
            write(f"{self.d}/{n}", n)
        self.move("a", "b", "c")
        mute = GLib.Error.new_literal(Gio.io_error_quark(), "", Gio.IOErrorEnum.CANCELLED)
        with mock.patch.object(fileops, "really_there", side_effect=mute) as asked:
            self.assertEqual(self.let_go(), ["a", "b", "c"])
        self.assertEqual((asked.call_count, len(self.waiting())), (1, 3))

    def meanwhile(self, act, at: int = 1) -> list:
        """`let_go`, pendant lequel act() est fait : quand la at-ième copie est relue sur le serveur."""
        real, asked = fileops.really_there, []

        def there(*args):
            asked.append(args)
            if len(asked) == at:
                act()
            return real(*args)
        with mock.patch.object(fileops, "really_there", there):
            return self.let_go()

    def test_saved_while_the_others_are_read(self):
        """Relire toutes les copies prend des minutes sur un NAS lent. Un original déjà contrôlé, qu'un programme tenait ouvert,
        y est enregistré pendant ce temps : il partait quand même, avec ce travail (rapport de Codex sur la 3.0.2)."""
        for n, (what, inside) in enumerate((what, inside) for inside in (False, True)
                                           for what in ("enregistré", "date remise", "encore ouvert", "nouveau", "remplacé")):
            if inside or what not in ("nouveau", "remplacé"):
                with self.subTest(what, dossier=inside):
                    top = f"{n}" if inside else f"a{n}"
                    one, other = (f"{top}/a", f"{top}/z") if inside else (top, f"z{n}")
                    write(f"{self.d}/{one}", "avant"), write(f"{self.d}/{other}", "z")
                    with open(f"{self.d}/{one}", "r+") as program:
                        seen = os.fstat(program.fileno())
                        self.move(*dict.fromkeys(p.split("/")[0] for p in (one, other)))
                        if what in ("nouveau", "remplacé"):
                            program.close()

                        def act(n=n, what=what, top=top, one=one):
                            if what == "nouveau":
                                write(f"{self.trash}/{top}/neuf", "travail")
                            elif what == "remplacé":
                                write(f"{self.d}/{n}.tmp", "travail")
                                os.rename(f"{self.d}/{n}.tmp", f"{self.trash}/{one}")
                            elif what != "encore ouvert":
                                program.write("APRÈS"), program.flush()
                            if what == "date remise":
                                os.utime(program.fileno(), ns=(seen.st_atime_ns, seen.st_mtime_ns))
                        left = self.meanwhile(act, 2)
                        if what == "encore ouvert":
                            program.write("APRÈS"), program.flush()
                    self.assertEqual(left, [top])
                    kept = self.waiting()
                    self.assertIn("travail" if what in ("nouveau", "remplacé") else "APRÈS", kept.values())
                    for path in kept if inside else (one,):          # tout, ou rien : il n'est pas entamé
                        self.assertIn(path, kept)

    def test_another_thrown_under_its_name(self):
        """Pendant qu'on relit sa copie, l'utilisateur ressort l'original de la corbeille, puis y jette un autre fichier du même
        nom : GVfs supprimait celui-là, pour de bon."""
        write(f"{self.d}/doc", "doc"), write(f"{self.d}/ailleurs/doc", "précieux")
        self.move("doc")

        def act():
            fileops.restore_from_trash(Job("", None), [uri for _place, uri, *_rest in self.later_ones])
            fileops.trash(Job("", None), [f"{self.d}/ailleurs/doc"])
        self.later_ones = list(self.later)
        self.assertEqual((self.meanwhile(act), self.waiting(), read(f"{self.d}/doc")), ([], {"doc": "précieux"}, "doc"))

    def test_link_changed_there(self):
        """La copie d'un lien n'était pas regardée : un lien vers ailleurs, un fichier de ce nom suffisaient (Codex)."""
        for n, (way, spoil) in enumerate({"intact": None, "vers ailleurs": lambda p: os.symlink("ailleurs", p),
                                          "un fichier": lambda p: write(p, "x"), "un dossier": os.mkdir,
                                          "rien": lambda p: None}.items()):
            with self.subTest(way):
                os.symlink("ma/cible", f"{self.d}/lien{n}")
                self.move(f"lien{n}")
                if spoil:
                    os.remove(f"{self.nas}/lien{n}")
                    spoil(f"{self.nas}/lien{n}")
                self.assertEqual(self.let_go(), [f"lien{n}"] if spoil else [])
                self.assertEqual(os.path.islink(f"{self.trash}/lien{n}"), bool(spoil))

    def test_copy_changed_there(self):
        """La copie allongée, ou changée au milieu : seuls le début et la fin d'avant étaient relus (Codex). Redatée, et rien
        d'autre : tout est relu, et l'original peut partir. La même chose sans corbeille, où l'opération attend elle-même."""
        refuse = GLib.Error.new_literal(Gio.io_error_quark(), "pas de corbeille", Gio.IOErrorEnum.NOT_SUPPORTED)
        for n, (size, trash, way) in enumerate(
                (size, trash, way) for size in (300, 200_000, 3_000_000) for trash in (True, False)
                for way in ("intacte", "allongée", "allongée, et le milieu", "le milieu", "redatée")):
            with self.subTest(way, taille=size, corbeille=trash):
                name = f"film{n}"
                write(f"{self.d}/{name}", "x" * size)
                os.utime(f"{self.d}/{name}", (10**9, 10**9))

                def change(_job=None, there=f"{self.nas}/{name}", way=way, size=size):
                    with open(there, "r+b") as f:
                        if "milieu" in way:
                            f.seek(size // 2)
                            f.write(b"un collegue")
                        if "allongée" in way:
                            f.seek(0, 2)
                            f.write(b"la suite")
                    if way == "redatée":
                        os.utime(there)
                kept = [] if way in ("intacte", "redatée") else [name]
                if trash:
                    self.move(name)
                    change()
                    self.assertEqual((self.let_go(), [p for p in self.waiting() if p == name]), (kept, kept))
                else:                                    # WebDAV : une copie n'y est reconnue qu'à sa taille
                    with mock.patch.object(fileops, "outwait", change), mock.patch.object(fileops, "_to_trash", side_effect=refuse), \
                            mock.patch.object(fsinfo, "copies_by_gio", lambda p: p.startswith(self.nas)):
                        self.move(name)
                    self.assertEqual((os.path.exists(f"{self.d}/{name}"), len(SAID)), (bool(kept), len(kept)))
                    SAID.clear()

    def test_copy_changed_while_the_others_are_read(self):
        """Pendant qu'on relit une copie, un collègue en retouche une autre au milieu, date nouvelle. On la jugeait sur la liste
        du dossier lue au début, et l'original partait (rapport de Codex sur la 3.0.3 à venir)."""
        refuse = GLib.Error.new_literal(Gio.io_error_quark(), "pas de corbeille", Gio.IOErrorEnum.NOT_SUPPORTED)

        def touch(path):
            with open(path, "r+b") as f:
                f.seek(100_000)
                f.write(b"un collegue")
            os.utime(path, (time.time() + 60,) * 2)
        there = mock.patch.object(fsinfo, "is_gvfs", lambda p: p.startswith(self.nas))       # vu par GIO, liste du dossier
        for n, (inside, at, other) in enumerate(((False, 1, "b"), (True, 1, "b"), (True, 2, "a"))):
            with self.subTest(dossier=inside, pendant=at):
                names = [f"{n}/a", f"{n}/b"] if inside else [f"{n}a", f"{n}b"]
                for name in names:
                    write(f"{self.d}/{name}", "x" * 200_000)
                self.move(*dict.fromkeys(name.split("/")[0] for name in names))
                with there:
                    left = self.meanwhile(lambda n=n, inside=inside, other=other: touch(
                        f"{self.nas}/{n}{'/' if inside else ''}{other}"), at)
                self.assertEqual(left, [f"{n}"] if inside else [f"{n}{other}"])
        with self.subTest("sans corbeille"):             # l'opération attend elle-même, et relit chaque copie
            write(f"{self.d}/ya", "x" * 200_000), write(f"{self.d}/yb", "x" * 200_000)
            real, asked = fileops.really_there, []

            def really_there(*args):
                asked.append(args)
                if len(asked) == 1:
                    touch(f"{self.nas}/yb")
                return real(*args)
            with mock.patch.object(fileops, "outwait", lambda _job: None), mock.patch.object(fileops, "_to_trash", side_effect=refuse), \
                    mock.patch.object(fsinfo, "copies_by_gio", lambda p: p.startswith(self.nas)), \
                    mock.patch.object(fileops.Listing, "stale", True, create=True), mock.patch.object(fileops, "really_there", really_there):
                self.move("ya", "yb")
            self.assertEqual([os.path.exists(f"{self.d}/{name}") for name in ("ya", "yb")], [False, True])
            SAID.clear()

    def test_undo_from_there(self):
        """Ctrl+Z ramène un dossier du NAS : l'y vider prend des minutes. Le document qu'un collègue y range pendant ce temps,
        celui qu'il enregistre partaient avec le reste, pour de bon."""
        for way in ("rangé", "enregistré", "un seul"):
            with self.subTest(way):
                for name in ("P/a", "P/Q/b", "P/z"):
                    write(f"{self.d}/{way}/{name}", name)
                self.move(way)
                real, done = os.unlink, []

                def unlink(path, *args, dir_fd=None, real=real, done=done, way=way):
                    where = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}") if dir_fd else "", path)
                    real(path, *args, dir_fd=dir_fd)
                    if where.startswith(f"{self.nas}/{way}/") and not done:
                        done.append(where)
                        if way != "un seul":
                            left = [p for p in ("P/a", "P/Q/b", "P/z") if os.path.exists(f"{self.nas}/{way}/{p}")]
                            write(f"{self.nas}/{way}/" + ("P/Q/neuf" if way == "rangé" else left[-1]), "du collègue")
                with mock.patch.object(os, "unlink", unlink), mock.patch.object(os, "remove", unlink):
                    self.w.undo()
                self.assertTrue(done)
                self.assertEqual(tree(f"{self.d}/{way}"), {p: p for p in ("P/a", "P/Q/b", "P/z")})
                self.assertEqual(("du collègue" in tree(self.nas).values(), len(SAID)), (way != "un seul",) * 2)
                SAID.clear()
                shutil.rmtree(f"{self.nas}/{way}", True)

    def test_thrown_again_by_the_user(self):
        """Sorti de la corbeille, puis jeté de nouveau par l'utilisateur, à la même adresse : c'est à lui d'en décider."""
        write(f"{self.d}/doc", "doc")
        self.move("doc")
        time.sleep(1.1)                                           # la corbeille note l'heure à la seconde
        fileops.restore_from_trash(Job("", None), [uri for _place, uri, *_rest in self.later])
        self.assertEqual(read(f"{self.d}/doc"), "doc")
        fileops.trash(Job("", None), [f"{self.d}/doc"])
        self.assertEqual((self.let_go(), self.waiting()), ([], {"doc": "doc"}))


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
        time.sleep(0.02)                             # voir AllTest.go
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

    def test_saved_after_the_answer(self):
        """« Remplacer » pour tous ne vaut pas pour ce qu'un autre programme enregistre depuis (voir AllTest)."""
        for trash in (True, False):
            with self.subTest(trash=trash):
                self.zip("a", "b", "c")
                self.w, asked = Host(), []

                def ask(c):
                    asked.append(os.path.basename(c.dst))
                    if len(asked) == 2:
                        return "skip", False
                    write(f"{self.d}/B/{'b' if asked == ['a'] else 'a'}", "enregistré")
                    return "replace", True
                self.w._ask_conflict = ask
                with mock.patch.object(fileops, "_retire", fileops._retire if trash else lambda _place: False):
                    got = self.go(["a", "b", "c"], overwrite="ask", subfolder="never")
                self.assertEqual((len(asked), got.pop(asked[-1])), (2, "enregistré"))
                self.assertEqual(got, {f: "zip " + f for f in got})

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
        self.d, self.w = tempfile.mkdtemp(dir=self.support), Host()
        for f in files:
            write(f"{self.d}/{f}", os.urandom(20000).hex())
        write(f"{self.d}/rapport", "")
        self.w._push_undo(("rename", f"{self.d}/rapport", fileops.placed(fileops.rename(f"{self.d}/rapport", "final"))))
        return tree(self.d)

    @contextlib.contextmanager
    def if_possible(self):
        """Liens, droits : l'essai est sans objet sur un support qui n'en a pas (clé, NAS : voir on_support)."""
        try:
            yield
        except OSError as exc:
            self.skipTest(str(exc))

    def link(self, target: str, name: str) -> str:
        """Un lien vers target ; sa cible elle-même sur un support qui n'en a pas."""
        try:
            os.symlink(target, f"{self.d}/{name}")
        except OSError:
            return target
        return name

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

    def test_finished_means_written(self):
        """Clé, NAS monté : « terminé » veut dire écrit là-bas, noms compris ; on débranche parfois aussitôt. Avant, rien
        n'était attendu après un outil, et le dernier fichier copié restait sur la clé sous un nom caché."""
        def draw(name):
            return images.write_safely(name, lambda tmp: write(tmp, "dessin"), Original.read(name))
        flush = fileops.flush_to_disk
        for name, act in (("copier", lambda: self.w.run_transfer([f"{self.d}/note", f"{self.d}/P"], f"{self.d}/Q")),
                          ("compresser", lambda: self.compress("note", "P")),
                          ("volumes", lambda: self.compress("note", fmt="7z", volume_size="10k")),
                          ("extraire", lambda: self.w._extract_one(f"{self.d}/a.zip", archive.ExtractOptions())),
                          ("images", lambda: self.w._run("", lambda j: images.process(
                              j, [f"{self.d}/a.png"], images.Options(fmt="jpg")))),
                          ("pivoter", lambda: self.w._run("", lambda j: images.process(
                              j, [f"{self.d}/a.png"], images.Options(rotate=90, replace=True)))),
                          ("annoter", lambda: draw(f"{self.d}/a.png")),
                          ("F8", lambda: replace_in(self.w, [f"{self.d}/note"], "a", "Z")),
                          ("liste", lambda: self.w.run_tool("create", "", lambda j: playlist.create(
                              j, [f"{self.d}/a.mp3"], f"{self.d}/x.m3u"), lambda _j: None))):
            with self.subTest(name):
                self.fresh("note", "P/doc", "Q/autre", "a.mp3")
                subprocess.run(["convert", "-size", "9x9", "plasma:", f"{self.d}/a.png"], check=True)
                subprocess.run(["7z", "a", "-bso0", f"{self.d}/a.zip", f"{self.d}/P"], check=True)
                before, seen = tree(self.d), []
                with taken_for("vfat", self.d), mock.patch.object(
                        fileops, "flush_to_disk", lambda path: (flush(path), seen.append(tree(self.d)))):
                    act()
                self.assertNotEqual(tree(self.d), before, SAID)
                self.assertEqual(seen[-1:], [tree(self.d)])

    def test_folder_and_its_content(self):
        """Un élément et le dossier où il est rangé (résultats de recherche), chacun dans son archive."""
        for stop in range(1, 40):
            before = self.fresh("P/doc", "P/Q/note", "P/autre")
            after = self.compress("P/doc", "P", "P/Q", each=True, delete_after=True) if stop % 2 else \
                self.compress("P", "P/doc", delete_after=True)
            self.assertFalse(before.keys() & after.keys() - {"final"}, SAID)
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
                    if (fileops.trash_orig_path(info) or "").startswith(tuple(
                            f"{d}/" + "doc" * (how == "un seul") for d in (self.d, os.path.realpath(self.d)))):
                        f.delete(None)
                self.w.undo()
                if how == "un seul":
                    after["note"] = before["note"]                       # celui-là revient
                self.assertEqual(tree(self.d), after, self.said())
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
                link = self.link("un.png", "lien.png")                   # choisie sous ses deux noms
                before, chosen = tree(self.d), [f"{self.d}/{n}" for n in ("un.png", link, "deux.png")]
                o = images.Options(replace=True, **options)
                chosen = chosen if "rotate" in options else chosen[::2]
                self.w._run("", lambda j: images.process(j, chosen, o),
                            undo=lambda r: ("edit", r.new_items, r.replaced, [], r.thrown))
                self.assertNotEqual(tree(self.d), before)
                self.undone(before, tr("Annuler la modification"))
                self.assertEqual(os.path.islink(f"{self.d}/{link}"), link == "lien.png")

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

    def test_replace_in_files(self):
        """F8 : chaque fichier reprend sa version d'avant, date, droits et étiquettes compris ; les .bak s'en vont."""
        def states():
            return {n: (os.stat(f"{self.d}/{n}").st_mtime_ns, os.stat(f"{self.d}/{n}").st_mode,
                        sorted(os.listxattr(f"{self.d}/{n}"))) for n in ("note", "P/doc")}
        for backup in (False, True):
            with self.subTest(backup=backup):
                self.fresh("note", "P/doc", "P/autre")
                link = self.link("P/doc", "lien")
                with contextlib.suppress(OSError):
                    os.chmod(f"{self.d}/note", 0o640)
                    os.setxattr(f"{self.d}/note", "user.note", b"important")
                before, was = tree(self.d), states()
                replace_in(self.w, [f"{self.d}/{n}" for n in ("note", link)], "a", "Z", backup)
                after = tree(self.d)
                self.assertEqual((len(after) - len(before), after["P/autre"]), (2 * backup, before["P/autre"]))
                self.assertEqual([after["note"], after[link]], [before[n].replace("a", "Z") for n in ("note", "P/doc")])
                self.assertEqual({n: s[1:] for n, s in states().items()}, {n: s[1:] for n, s in was.items()})
                self.undone(before, tr("Annuler la modification"), after)
                self.assertEqual(states(), was)
                self.assertEqual(os.path.islink(f"{self.d}/{link}"), link == "lien")

    def test_replace_changed_since(self):
        """Fichier enregistré depuis par un autre programme : il garde cette version, et sa sauvegarde ; les autres
        reviennent. Sauvegarde retouchée : elle reste, « Rétablir » en refait une à côté."""
        before = self.fresh("note", "doc", "autre")
        replace_in(self.w, [f"{self.d}/{n}" for n in ("note", "doc", "autre")], "a", "Z", backup=True)
        after = tree(self.d)
        time.sleep(0.01)
        write(f"{self.d}/doc", "le travail d'un autre")
        write(f"{self.d}/autre.bak", "retouchée")
        self.w.undo()
        left = {"doc": "le travail d'un autre", "doc.bak": before["doc"], "autre.bak": "retouchée"}
        self.assertEqual(tree(self.d), {**before, **left})
        self.assertIn(tr("Modifié depuis : laissé tel quel"), self.said())
        self.w.redo()
        again = tree(self.d)
        self.assertEqual([again.pop(n) for n in sorted(again.keys() - after.keys())], [before["autre"]])
        self.assertEqual(again, {**after, **left})

    def test_replace_refused(self):
        """Un fichier que le disque refuse : il reste, sans sauvegarde .bak de trop, et le reste s'annule."""
        before = self.fresh("note", "doc")

        def swap(tmp, original, path, job=None, _real=fileops.swap_in):
            if path.endswith("/doc"):
                raise PermissionError(13, "Permission non accordée")
            return _real(tmp, original, path, job)
        with mock.patch.object(fileops, "swap_in", swap):
            replace_in(self.w, [f"{self.d}/doc", f"{self.d}/note"], "a", "Z", backup=True)
        self.assertEqual(tree(self.d).keys() - before.keys(), {"note.bak"})
        self.undone(before, tr("Annuler la modification"), mock.ANY)

    def test_replace_other_name(self):
        """Fichier qui a un autre nom ailleurs (lien dur) : ce qu'on y écrit ensuite ne change pas la version gardée."""
        self.fresh("note")
        with self.if_possible():
            os.link(f"{self.d}/note", f"{self.d}/autre")
        before = tree(self.d)
        replace_in(self.w, [f"{self.d}/note"], "a", "Z")
        with open(f"{self.d}/autre", "r+") as fh:
            fh.write("sur place")
        now = read(f"{self.d}/autre")
        self.w.undo()
        self.assertEqual((tree(self.d), SAID), ({**before, "autre": now}, []))

    def test_replace_not_kept(self):
        """Fichier d'un autre disque, trop gros pour être gardé, ou plus de place dans le dossier personnel : il est
        remplacé quand même, c'est dit tout de suite, et redit par Ctrl+Z, qui ne s'en prend pas à l'opération d'avant."""
        full = OSError(28, "No space left on device")

        def half(_src, dst):
            write(dst, "un bout")
            raise full
        for why in (mock.patch.object(keep, "COPY_LIMIT", 10), mock.patch.object(keep.fileops, "copy2", half),
                    mock.patch.object(keep.os, "makedirs", side_effect=full)):
            before = self.fresh("note")
            with why, mock.patch.object(keep.os, "link", side_effect=OSError(18, "")):
                replace_in(self.w, [f"{self.d}/note"], "a", "Z")
            after = tree(self.d)
            self.assertEqual(after, {**before, "note": before["note"].replace("a", "Z")})
            self.assertIn("Ctrl+Z", self.said())
            self.assertNotIn("un bout", [read(p) for p in kept_versions()])
            self.w.undo()
            self.assertEqual(tree(self.d), after)
            self.assertIn(tr("Version gardée introuvable"), self.said())
            self.previous()

    def test_undo_without_room(self):
        """Ctrl+Z alors que la version d'après ne peut plus être gardée : celle d'avant revient quand même."""
        before = self.fresh("note")
        replace_in(self.w, [f"{self.d}/note"], "a", "Z")
        with mock.patch.object(keep.Backups, "keep", return_value=None):
            self.w.undo()
        self.assertEqual((tree(self.d), SAID), (before, []))
        self.w.redo()
        self.assertEqual(tree(self.d), before)
        self.assertIn(tr("Version gardée introuvable"), self.said())

    def test_protected_file_rewritten(self):
        """Un document en lecture seule se réécrit, et le reste. Notre copie de travail, elle, s'écrit, et n'est lue que par
        nous : passée un instant en lecture seule sous son nom caché, un NAS Windows refusait qu'exiv2 la vide pour la
        récrire, et la position de la photo n'était pas retirée."""
        self.fresh("note")
        note, photo, seen = f"{self.d}/note", f"{self.d}/photo.jpg", []
        os.chmod(note, 0o444)
        settle_date(note)                        # écrit à l'instant : NAS, sa date change encore dans la seconde

        def edit(tmp):
            seen.append(os.stat(tmp).st_mode & 0o777)
            write(tmp, "réécrit")
        keep.rewrite(note, edit)
        self.assertEqual((read(note), os.stat(note).st_mode & 0o222), ("réécrit", 0))
        self.assertEqual(seen, [0o600] if fsinfo.keeps_rights(note) else [seen[0] | 0o200])
        if not (images.tool() and photometa.available()):
            return
        subprocess.run(["convert", "-size", "40x20", "plasma:", photo])
        md = photometa._open(photo)
        md.try_set_gps_info(2.35, 48.85, 30)
        md.save_file(photo)
        os.chmod(photo, 0o444)
        settle_date(photo)
        for out in photometa.write(photo, dest=f"{self.d}/copie.jpg", strip_gps=True), photometa.write(photo, strip_gps=True):
            with self.subTest(out):
                self.assertEqual((photometa.leaks(out, True, False), os.stat(out).st_mode & 0o222), ([], 0))

    def test_rewritten_file_stays_shared(self):
        """Réécrit par un outil, un fichier d'un dossier partagé garde son groupe, ses droits partagés (ACL) et ses
        étiquettes (xattr), et Ctrl+Z les lui laisse. Avant, il les perdait : les autres n'y avaient plus accès."""
        self.fresh("note")
        paths = [f"{self.d}/{n}" for n in ("note", "photo.png", "a.pdf", "x.zip", "l.m3u")]
        self.compress("note")
        write(paths[4], "#EXTM3U\n")
        with contextlib.suppress(OSError):
            subprocess.run(["convert", "-size", "40x20", "plasma:", paths[1]])
        make_pdf(paths[2])
        query = search.Query(pattern="a", folder=self.d)
        acts = [("F8", 0, lambda j: search.apply_replace(query, {paths[0]: [1]}, "Z", job=j)),
                ("liste", 4, lambda j: playlist.append(j, paths[4], [f"{self.d}/b.mp3"])),
                ("archive", 3, lambda j: archive.new_folder_in_archive(j, paths[3], "neuf", ""))]
        if images.tool():
            acts += [("Annoter", 1, lambda _j: images.write_safely(paths[1], lambda tmp: write(tmp, "dessin"),
                                                                   Original.read(paths[1]))),
                     ("photo", 1, lambda j: images.process(j, [paths[1]], images.Options(rotate=90, replace=True)))]
        if pdf.qpdf():
            acts.append(("PDF", 2, lambda j: pdf.delete_pages(j, paths[2], "2", paths[2])))

        def state(path):
            s = os.stat(path)
            return oct(s.st_mode & 0o7777), s.st_gid, {n: os.getxattr(path, n) for n in os.listxattr(path)}
        for name, n, act in acts[::-1]:
            with self.subTest(name):
                path = paths[n]
                if shutil.which("setfacl"):
                    subprocess.run(["setfacl", "-m", "u:1234:rw", path], stderr=subprocess.DEVNULL)
                with contextlib.suppress(OSError):
                    os.setxattr(path, "user.note", b"important")
                with contextlib.suppress(PermissionError):
                    os.chown(path, -1, 1234)
                before, data = state(path), Path(path).read_bytes()
                job = Job("", act).run_sync()
                self.assertEqual((job.state, state(path)), ("done", before), job.error)
                self.assertNotEqual(Path(path).read_bytes(), data)
        step = keep.replay(fileops.trail(job).kept[0], False, keep.Backups("essai"))
        self.assertEqual((state(paths[0]), step[0]), (before, paths[0]))
        write(f"{self.d}/neuf", "neuf")                       # étiquette que le disque refuse : le reste suit quand même
        date = os.stat(f"{self.d}/neuf").st_mtime_ns
        with mock.patch.object(shutil, "_copyxattr", side_effect=OSError(28, "No space left on device")):
            normal_mode(f"{self.d}/neuf", like=paths[0])
        self.assertEqual((state(f"{self.d}/neuf")[:2], os.stat(f"{self.d}/neuf").st_mtime_ns), (before[:2], date))

    def test_annotated_image(self):
        """Annoter : « Enregistrer » garde l'image d'avant ; « Enregistrer sous » un nom libre est une création."""
        for name, label in (("photo.png", "Annuler la modification"), ("neuve.png", "Annuler la création")):
            before, path = self.fresh("photo.png"), f"{self.d}/{name}"
            original = Original.read(path) if name in before else None
            self.w._push_undo(images.write_safely(path, lambda tmp: write(tmp, "annotée"), original))
            after = tree(self.d)
            self.assertEqual(after[name], "annotée")
            self.undone(before, tr(label), after)

    def test_permissions(self):
        """« Changer les permissions des fichiers inclus », arrêté partout où il peut l'être : Ctrl+Z refait le chemin à
        l'envers, dossiers dont le propriétaire a perdu l'accès compris."""
        self.fresh()
        with self.if_possible():
            os.chmod(self.d, 0o2750)
        for files, folders in ((0o666, 0o777), (0o600, 0o700), (0, 0), (0o444, 0o444)):
            for stop in range(40):
                with self.subTest(fichiers=oct(files), dossiers=oct(folders), arrêt=stop):
                    self.fresh("P/note", "P/Q/doc", "P/Q/R/autre", "P/S/image")
                    for name, mode in (("Q/R/autre", 0o755), ("note", 0o640), ("Q/R", 0o500), ("Q", 0o2750)):
                        os.chmod(f"{self.d}/P/{name}", mode)
                    before = rights(self.d)
                    with stopped_at(stop):
                        change_rights(self.w, f"{self.d}/P", files, folders)
                    stopped, after = cases.LOG[-1][1] == "cancelled", rights(self.d)
                    if len(self.w.undo_stack) > 1:
                        self.assertEqual(self.w.undo_label(self.w.undo_stack[-1]),
                                         tr("Annuler les modifications de permissions"))
                        done = [step[0] for step in self.w.undo_stack[-1][1]]
                        with stopped_at(stop):
                            self.w.undo()
                        if cases.LOG[-1][1] == "cancelled":
                            self.w.undo()
                        self.assertEqual((rights(self.d), SAID), (before, []))
                        if stop == 0:
                            self.assertEqual([step[0] for step in self.w.redo_stack[-1][1]], done[::-1])
                            self.w.redo()
                            self.assertEqual((rights(self.d), SAID), (after, []))
                            self.w.undo()
                    self.assertEqual(rights(self.d), before)
                    self.previous()
                if stop and not stopped:
                    break
            self.assertGreater(stop, 1)

    def test_permissions_changed_since(self):
        """Droits changés par quelqu'un d'autre, lien apparu en chemin : laissés. Document enregistré depuis par un
        éditeur (autre inode, mêmes droits) : il les reprend."""
        self.fresh("P/note", "P/doc", "P/Q/autre", "ailleurs/autre")
        with self.if_possible():
            os.symlink(f"{self.d}/ailleurs", f"{self.d}/lien")
            os.chmod(f"{self.d}/ailleurs/autre", 0o600)
        if os.stat(f"{self.d}/ailleurs/autre").st_mode & 0o777 != 0o600:
            self.skipTest("droits ignorés sur ce support (ntfs-3g)")
        change_rights(self.w, f"{self.d}/P", 0o600, 0o700)
        os.chmod(f"{self.d}/P/note", 0o666)
        write(f"{self.d}/P/neuf", "enregistré")
        os.chmod(f"{self.d}/P/neuf", 0o600)
        os.rename(f"{self.d}/P/neuf", f"{self.d}/P/doc")
        shutil.rmtree(f"{self.d}/P/Q")
        os.rename(f"{self.d}/lien", f"{self.d}/P/Q")
        self.w.undo()
        self.assertEqual([oct(os.stat(f"{self.d}/{n}").st_mode & 0o777) for n in ("P/note", "P/doc", "ailleurs/autre")],
                         ["0o666", "0o644", "0o600"])
        self.assertIn(tr("Modifié depuis : laissé tel quel"), self.said())

    def test_stopped_or_failed_anywhere(self):
        """« Annuler » partout où l'opération peut s'arrêter : ce qu'elle a laissé s'annule, et rien d'autre."""
        def broken(*_a):
            raise OSError(5, "Erreur d'entrée/sortie")
        for name, act in (("compresser", lambda: self.compress("note", "P")),
                          ("compresser, supprimer", lambda: self.compress("note", "P", delete_after=True)),
                          ("une par élément", lambda: self.compress("note", "P", each=True, delete_after=True)),
                          ("volumes", lambda: self.compress("P", fmt="tar.gz", volume_size="10k", delete_after=True)),
                          ("F8", lambda: replace_in(self.w, [f"{self.d}/note", f"{self.d}/P/doc"], "a", "Z", True)),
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
                                  ("compresser, supprimer", lambda: self.compress(True), False),
                                  ("F8", lambda: replace_in(self.w, [f"{self.d}/A/{n}" for n in self.NAMES], "A", "Z",
                                                            backup=True), True)):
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
    « Annuler » en route compris, dans l'opération, dans Ctrl+Z, dans Ctrl+Maj+Z. F8 change le « . » de leur contenu en
    « : », et retour : c'est toujours le même document (`docs`), dans une autre version (`state`).
    trash=False : comme sur un partage réseau, ce qu'on remplace est perdu — la question l'a donc montré, ou « Appliquer à
    tous » portait sur des conflits pareils, d'éléments qui étaient déjà là. plain : simple utilisateur, que les dossiers
    en lecture seule arrêtent
    (`no_privilege`) ; un refus est permis, mais dit. like : le dernier disque passe pour un NAS ou une clé (`taken_for`) ;
    « barre » : les originaux déplacés là-bas attendent à la corbeille, et en sortent un peu plus tard (do_let_go).
    Limites connues, là : un élément choisi, échangé pendant une question sur un AUTRE, part à la place du premier (sauf
    pour supprimer) ; clé seulement : un vieux document rangé après « pour tous », dans un autre dossier que celui de la
    question, ne se voit pas."""

    def __init__(self, seed: int, top: str, disk: str = "", trash: bool = True, plain: bool = bool(os.getuid()),
                 like: str = ""):
        self.rnd, self.top, self.seed, self.n, self.trash = random.Random(seed), top, seed, 0, trash
        self.plain, self.like = plain, like
        self.roots = [top] + ([disk] if disk else [])
        self.trashes = [f"{cases.HOME}/.local/share/Trash/files",
                        *(f"{r}/.Trash-{os.getuid()}/files" for r in self.roots)]
        self.w, self.other = Host(), Window()
        self.w._ask_conflict = self.ask
        self.other._ask_conflict = lambda _c: ("skip", False)
        self.w._offer_delete = lambda left: SAID.append(f"supprimer ? {left}")
        self.w._let_go_later = self.other._let_go_later = self.put_off
        self.later: list = []            # originaux à la corbeille, NAS de la barre latérale : (Result.aside, leurs copies)
        self.known: set = set()          # tous les documents, sauf ceux qu'on a détruits exprès
        self.fixed: dict = {}            # document -> (où quelqu'un d'autre l'a posé, en combien d'exemplaires)
        self.log: list = []
        self.before: dict = {}           # l'arbre avant l'opération, et où elle va
        self.dest = ""
        self.given: list = []            # ce qu'elle range (`contents`), et ses documents
        self.sources: set = set()
        self.gone: set = set()           # ce qu'elle a le droit de détruire
        self.said: list = []             # où l'on a dit « pour tous » ; redit, il vaudrait pour ce qui arrive ensuite
        self.all: list = []              # et « Remplacer », à quel genre de conflits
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
                    with opened(f"{root}/{folder}", f"{root}/ailleurs/x"):
                        os.rename(f"{root}/{folder}", f"{root}/ailleurs/{folder}{self.n}")
            for folder in "ABC":
                for name in ("doc", "note", "P/doc", "P/Q/note", "P/Q/doc"):
                    self.new_if_free(f"{root}/{folder}/{name}")
            self.new_if_free(f"{root}/D/doc/doc")       # « Film.mkv » dans « Film.mkv »
            self.new_if_free(f"{root}/D/doc/note")
            self.new_if_free(f"{root}/D/P")             # un fichier là où les autres ont un dossier
            with contextlib.suppress(OSError), opened(f"{root}/E"):
                os.makedirs(f"{root}/E/P")

    def new_if_free(self, path: str):
        if not os.path.lexists(path):
            with contextlib.suppress(OSError):          # un fichier là où il faudrait un dossier
                self.new(path)

    def new(self, path: str) -> str:
        self.n += 1
        doc = f"{self.seed}.{self.n:05}"                # la corbeille est commune à toutes les graines
        with opened(path):
            write(path, doc)                            # sur place : l'élément reste le même
        self.known.add(doc)
        return doc

    def docs(self, *tops) -> dict:
        """{document : [ses places]}"""
        out: dict = {}
        for top in tops:
            for path in [top] if os.path.isfile(top) else [os.path.join(r, f) for r, _d, fs in os.walk(top) for f in fs]:
                if "/.Trash-" not in path or top in self.trashes:
                    out.setdefault((read(path) or "").replace(":", "."), []).append(path)
        return out

    def state(self) -> dict:
        return {p: (read(p), oct(os.stat(p).st_mode & 0o777)) for p in self.everything()}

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
            # les conflits d'après : « pour tous » ne vaut pas pour ce qui y arrive maintenant (un dossier entier : si)
            later = [p for p in (f"{self.dest}/{rel}" for rel, _d, _p in self.given) if os.path.isfile(p) and
                     not p.startswith(tuple(above))]
            targets += self.rnd.sample(later, min(3, len(later)))
        targets = [p for p in targets if os.path.lexists(p) and p not in self.roots and "/.odysseus-" not in p]
        if not targets:
            return
        path, what = self.rnd.choice(targets), self.rnd.choice(["remplace", "remplace", "emporte", "enregistre"])
        root = next(r for r in reversed(self.roots) if path.startswith(r + "/"))
        if what == "enregistre":
            if not os.path.isfile(path):
                return
            self.known -= self.docs(path).keys()
            doc = self.new(path if self.rnd.random() < 0.5 else f"{root}/ailleurs/tmp")
            if os.path.exists(f"{root}/ailleurs/tmp"):
                with opened(f"{root}/ailleurs/tmp", path):
                    os.rename(f"{root}/ailleurs/tmp", path)
            # enregistré pendant deux questions de suite : la troisième n'est pas posée (`fileops._seen`)
            touched = [path] if c is not None and path == c.dst and c.again != 2 else []
            if c is None:
                self.known.discard(doc)             # la question « Supprimer ? » porte sur le document, quoi qu'il dise
        else:
            touched = [f"{root}/ailleurs/{self.n}-{len(os.listdir(f'{root}/ailleurs'))}"]
            self.move(path, touched[0])
            stock = sorted(n for n in os.listdir(f"{root}/réserve")
                           if c is None or path not in later or os.path.isfile(f"{root}/réserve/{n}"))
            if what == "remplace" and stock and os.path.isdir(os.path.dirname(path)):
                self.move(f"{root}/réserve/{self.rnd.choice(stock)}", path)
                touched.append(path)
        held = self.docs(*self.roots, *self.trashes)
        for doc, places in self.docs(*touched).items():
            # posé dans un dossier choisi, il part avec lui ; double d'un élément choisi, celui-ci est encore à copier
            if not places[0].startswith(tuple(above)) and \
                    not any(p.startswith(tuple(self.chosen)) for p in held[doc] if p not in places):
                # enregistré, un élément choisi reste celui qu'on a choisi : c'est cette version-là qui est copiée
                self.fixed[doc] = places[0], len(held[doc]) + (what == "enregistre" and places[0] in self.chosen)
        self.log.append(f"      (pendant ce temps : {what} {self.short(path)})")
        DONE[what] += 1

    def move(self, src: str, dst: str):
        with opened(src, dst):
            if self.rnd.random() < 0.5:
                os.rename(src, dst)
                return
            folder = os.path.dirname(dst)               # par une autre fenêtre d'Odysseus
            self.other.run_transfer([src], folder, move=True)
            if os.path.basename(src) != os.path.basename(dst):
                os.rename(os.path.join(folder, os.path.basename(src)), dst)

    def ask(self, c) -> tuple:
        for doc in {**self.docs(c.src), **self.docs(c.dst)}:
            self.fixed.pop(doc, None)                   # montré : la réponse vaut pour lui
        both = c.src_is_dir and c.dst_is_dir
        choice = self.rnd.choices(["merge" if both else "replace", "rename", "skip", "cancel"], [8, 1, 1, 0.3])[0]
        DONE["reposées" if c.again else "questions"] += 1
        for_all = not (self.busy and self.said) and self.rnd.random() < 0.25
        self.said += [os.path.dirname(c.dst)] * for_all
        self.log.append(f"      {self.short(c.src)} sur {self.short(c.dst)} ? {choice}" + " (reposée)" * bool(c.again) +
                        " pour tous" * for_all)
        shown = self.docs(c.dst)                        # ours : l'opération vient de l'y poser
        ours = any(d in self.sources and self.before.get(p) != d for d, places in shown.items() for p in places)
        kind = c.src_is_dir, c.dst_is_dir, ours
        there = self.alike(*kind, self.everything()) if for_all and choice == "replace" else set()
        for doc in there:
            self.fixed.pop(doc, None)                   # déjà là quand « pour tous » est dit
        if self.busy and self.rnd.random() < 0.7:
            self.someone(c)
            if c.again == 2:
                shown = self.docs(c.dst)                # il change sans arrêt, c'est dit : la réponse vaut quand même
        if choice == "replace" and not self.trash:
            self.gone |= {d for d in shown if d not in self.fixed} | there
            self.all += [kind] * for_all
        if self.like:                                   # dossier choisi, échangé pendant la question d'un autre
            self.given += self.contents(self.chosen)
        for kind in self.all:
            self.gone |= self.alike(*kind)
        return choice, for_all

    def alike(self, src_is_dir: bool, dst_is_dir: bool, ours: bool = False, tree=None) -> set:
        """Ce que remplacent les conflits de ce genre : des éléments qui étaient là avant l'opération (ou : dans tree) ou
        (ours) un élément choisi qu'elle vient de poser, quand un autre porte le même nom."""
        out, tree = set(), self.before if tree is None else tree
        for rel, is_dir, path in self.given:
            twins = [p for r, d, p in self.given if r == rel and d == dst_is_dir and p != path]
            for place in twins if ours else [f"{self.dest}/{rel}"]:
                if is_dir == src_is_dir and dst_is_dir != (place in tree):
                    out |= {d for p, d in tree.items() if p == place or p.startswith(place + "/")}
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
        kind = rnd.choices(["move", "copy", "trash", "undo", "redo", "delete", "extract", "compress", "replace", "chmod", "let_go"],
                           [10, 3, 1, 5, 2, 1, 3, 3, 3, 2, 5 * bool(self.later)])[0]
        self.busy, self.said, self.all, self.fixed = rnd.random() < 0.6, [], [], {}
        dest = rnd.choice(self.paths(folders=True))
        kinds: dict = {}
        self.chosen = [p for p in rnd.sample(paths, min(len(paths), rnd.choice([1, 1, 2, 3])))
                       if not self.tangled(p, dest)
                       and kinds.setdefault(os.path.basename(p), os.path.isdir(p)) == os.path.isdir(p)]
        before, state, stack = self.everything(), self.state(), len(self.w.undo_stack)
        self.before, self.dest, self.gone, self.given = before, dest, set(), self.contents(self.chosen)
        self.sources = set(self.docs(*self.chosen))
        held: dict = {}                                 # celui de l'arbre d'abord, pas son double à la corbeille
        for path, doc in self.everything(trash=True).items():
            held.setdefault(doc, os.stat(path).st_ino)
        self.log = [kind if kind in ("undo", "redo") else
                    f"{kind} {[self.short(p) for p in self.chosen]} -> {self.short(dest)}"]
        SAID.clear()
        DONE[kind] += 1
        with mock.patch.object(fileops, "_retire", fileops._retire if self.trash else lambda _place: False), \
                mock.patch.object(fileops, "throw", fileops.throw if self.trash else lambda _j, paths: list(paths)), \
                mock.patch.object(fileops, "set_aside", fileops.set_aside if self.trash else lambda *_args: False), \
                self.maybe_stopped(kind):
            getattr(self, "do_" + kind)(dest)
        problem = self.check()
        self.renumber(held)
        # sans corbeille, Ctrl+Z ne rend pas ce qu'on a remplacé
        if not problem and kind in ("move", "copy", "extract", "compress", "replace", "chmod") and \
                not (self.busy or self.gone) and len(self.w.undo_stack) > stack:
            after, plain = self.state(), not any(self.w.undo_stack[-1][2:])     # un remplacement ne se rejoue pas
            self.press(self.w.undo, self.w.undo_stack, len(self.w.undo_stack) - 1)
            problem = self.check() or self.differs(state, "Ctrl+Z")
            if not problem and plain and self.w.redo_stack and rnd.random() < 0.7:
                self.press(self.w.redo, self.w.redo_stack, 0)
                problem = self.check() or self.differs(after, "Ctrl+Maj+Z")
        return problem and problem + "\n   " + "\n   ".join(self.log) + f"\n   dit : {SAID}"

    @contextlib.contextmanager
    def maybe_stopped(self, what: str):
        """« Annuler », une fois sur cinq, n'importe où."""
        stop = 0 if self.busy or what == "let_go" or self.rnd.random() < 0.8 else self.rnd.randint(1, 12)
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
        """Une copie est un document de plus : avec le même contenu, sa perte ne se verrait pas. Sauf celle dont l'original
        attend à la corbeille : il faut toujours l'un ou l'autre."""
        pairs = {p for _aside, copies in self.later for some in copies for p in some if os.path.isfile(p)}
        for doc, places in self.docs(*self.roots, *self.trashes).items():
            places.sort(key=lambda p: os.stat(p).st_ino != held.get(doc))                           # l'original d'abord
            thrown = {p for p in places if p.startswith(tuple(self.trashes))}
            for path in [p for p in places if p not in pairs | thrown] if thrown and pairs.intersection(places) else places[1:]:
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
        self.given, self.sources = self.contents([f"{source}/{n}" for n in os.listdir(source)]), set(inside)
        subprocess.run(["7z", "a", "-bso0", "-bsp0", "x.zip", *os.listdir(source)], cwd=source, check=True)
        mode = "ask" if self.busy else rnd.choice(["ask", "ask", "overwrite", "rename", "skip", "rename_existing"])
        o = archive.ExtractOptions(dest=dest, overwrite=mode, subfolder=rnd.choice(["never", "never", "always", "smart"]),
                                   files=rnd.choice([[], [], [], ["P"]]), delete_after=self.trash and rnd.random() < 0.3)
        if o.subfolder != "never":                      # rangé, ou peut-être, dans un dossier du nom de l'archive
            direct = self.given if o.subfolder == "smart" else []
            self.given = [(f"x/{rel}", is_dir, path) for rel, is_dir, path in self.given] + direct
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

    def put_off(self, aside: list):
        self.later.append((aside, [copies for *_who, copies in aside]))
        folder_prefs.followed.append(self.later[-1][1])

    def interfere(self, path: str, program=None):
        """Un programme enregistre dans ce fichier (program : il le tenait ouvert), ou en range un nouveau à côté. Ce qu'il y
        avait avant n'est plus qu'ailleurs, s'il y est : c'est lui qui l'a effacé."""
        if program is None and not os.path.isfile(path):
            return
        if program is None and self.rnd.random() < 0.3 and os.path.dirname(path) not in self.trashes:
            path = f"{os.path.dirname(path)}/neuf{self.n}"
        elif program is None or os.fstat(program.fileno()).st_nlink:
            was = {doc for doc, places in self.docs(*self.roots, *self.trashes).items() if places == [path]}
            self.known -= was
        if program is None:
            self.new(path)
        else:
            self.n += 1
            self.known.add(doc := f"{self.seed}.{self.n:05}")
            program.seek(0), program.truncate(), program.write(doc), program.close()
        DONE["entre-temps"] += 1
        self.log.append(f"      (pendant ce temps : enregistré dans {self.short(path)}{', resté ouvert' * bool(program)})")

    @contextlib.contextmanager
    def interfering(self, originals: list):
        """Pendant qu'Odysseus relit les copies, puis retire ces originaux : `interfere`, n'importe quand, et encore après
        pour les programmes qui les tenaient ouverts."""
        rnd, todo, real = self.rnd, [], {name: getattr(fileops, name) for name in ("really_there", "take_out")}
        files = [f for f in originals if os.path.isfile(f)]
        for path in rnd.sample(files, min(len(files), rnd.choice([0, 1, 1, 2]))):
            program = None
            if rnd.random() < 0.6:
                fsinfo._writers = (0.0, 0.0, {}, {})         # sur un NAS, /proc n'est relu qu'une fois par rafale
                with opened(path), contextlib.suppress(OSError):
                    program = open(path, "r+", encoding="utf-8")            # avant le déplacement, ou depuis
            todo.append((rnd.randint(1, 2 * len(files) + 2), path, program))
        turn = [0]

        def act(at=None):
            turn[0] += 1
            for item in [t for t in todo if at is None and t[0] <= turn[0] or at == "fin" and t[2]]:
                todo.remove(item)
                self.interfere(*item[1:])

        def watched(name):
            def call(*args):
                act()
                return real[name](*args)
            return mock.patch.object(fileops, name, call)
        remove = os.remove

        def removing(path, *args, **more):
            remove(path, *args, **more)
            act()
        try:
            with watched("really_there"), watched("take_out"), mock.patch.object(os, "remove", removing):
                yield
        finally:
            act("fin")

    def do_let_go(self, _dest):
        """Les deux minutes sont passées pour l'un de ces déplacements."""
        aside, copies = self.later.pop(self.rnd.randrange(len(self.later)))
        folder_prefs.followed[:] = [c for c in folder_prefs.followed if c is not copies]
        originals = [f for uri, info in sorted(fileops.look_in_trash(uri for _place, uri, *_rest in aside).items())
                     for f in sorted(fileops._files([fileops._in_trash(info, uri)[0]]))]
        with self.interfering(originals) if self.busy else contextlib.nullcontext():
            left = fileops.let_go(Job("", None), aside)
        DONE["sortis"] += len(aside) - len(left)
        DONE["gardés"] += len(left)
        self.log[0] += f" {[self.short(place) for place, *_rest in aside]}, gardés {[self.short(p) for p in left]}"

    def do_replace(self, _dest):
        old, new = self.rnd.sample(".:", 2)
        self.log[0] += f" {old} {new}"
        replace_in(self.w, sorted(p for places in self.docs(*self.chosen).values() for p in places), old, new,
                   meanwhile=self.someone if self.busy else lambda: None)

    def do_chmod(self, _dest):
        files, folders = self.rnd.choice([0o444, 0o600, 0o664]), self.rnd.choice([0o555, 0o700, 0o775])
        self.log[0] += f" {oct(files)} {oct(folders)}"
        for path in self.chosen[:1]:
            change_rights(self.w, path if os.path.isdir(path) else os.path.dirname(path), files, folders)

    def question(self, act):
        if self.busy:
            self.someone()
        act()

    # -- ce qui doit toujours être vrai
    def check(self) -> str:
        held = self.docs(*self.roots, *self.trashes)
        lost, gone = self.known - held.keys(), self.gone - self.fixed.keys()
        if self.like == "vfat" and self.said and self.dest.startswith(self.roots[-1]):
            gone |= {doc for doc, (place, _count) in self.fixed.items()
                     if place.startswith(self.dest + "/") and os.path.dirname(place) not in self.said}
        self.known -= lost & gone
        if lost - gone:
            return f"perdu : {sorted(lost - gone)}"
        for doc, (place, count) in self.fixed.items():
            if self.like and place.startswith(self.roots[-1] + "/"):
                continue
            if doc in self.known and (place not in held[doc] or len(held[doc]) > count):
                return f"touché sans avoir été montré : {doc}, posé en {self.short(place)} ({count} en tout), est en " \
                       f"{[self.short(p) for p in held[doc]]}"
        # le dossier où l'on extrait, emporté ailleurs pendant la question, part avec notre dossier de travail
        for _ in range(20):          # « Annuler » n'attend pas la mise sur disque : elle finit derrière, et retire son nom
            hidden = [p for p in self.everything() if "/.odysseus-" in p and "/ailleurs/" not in p]
            if not any("-noms-" in p for p in hidden):
                break
            time.sleep(0.1)
        return f"resté caché : {hidden}" if hidden else ""

    def differs(self, wanted: dict, what: str) -> str:
        if self.plain and (SAID or any(e[:2] == ("job", "failed") for e in cases.LOG)):
            DONE["refusées"] += 1
            return ""
        now = self.state()
        bad = {self.short(p): (wanted.get(p), now.get(p)) for p in sorted({*wanted, *now}) if wanted.get(p) != now.get(p)}
        return f"{what} ne rend pas le même arbre (voulu, obtenu) : {bad}" if bad else ""


class MarathonTest(_Quiet):
    SEED, STEPS = 2917, 150

    def test_marathon(self):
        for at, (second, trash, plain, like, link) in enumerate((
                (False, True, False, "", False), (True, True, False, "", False), (False, False, False, "", False),
                (False, True, True, "", False), (True, False, True, "", False), (True, True, False, "cifs", True),
                (True, False, False, "cifs", False), (False, True, False, "vfat", True), (True, True, False, "barre", False),
                (True, False, False, "barre", False))):
            disk, top = f"{self.d}/disque{at}", tempfile.mkdtemp(dir=self.d)
            disk = disk if second and real_disk(self, disk) else ""
            with no_privilege() if plain else taken_for(like, disk or top) if like else contextlib.nullcontext():
                if link:
                    top, disk = (top, shortcut(disk)) if disk else (shortcut(top), "")
                world = Marathon(self.SEED + at, top, disk, trash, plain, like)
                for i in range(self.STEPS):
                    problem = world.step()
                    self.assertFalse(problem, f"graine {self.SEED + at}, pas {i} : {problem}")
                folder_prefs.followed.clear()


if __name__ == "__main__":
    seed, seconds = int(sys.argv[1]), float(sys.argv[2])
    setUpModule()
    test = MarathonTest()
    test.setUp()
    end, steps, bad = time.monotonic() + seconds, 0, 0
    plain = "--simple" in sys.argv or bool(os.getuid())
    like = next((a[8:] for a in sys.argv if a.startswith("--comme=")), "")
    with contextlib.suppress(KeyboardInterrupt):
        while time.monotonic() < end and bad < 4:
            spot = f"{test.d}/disque{seed}" if "--disque" in sys.argv else ""
            spot = spot if spot and real_disk(test, spot) else ""
            top = tempfile.mkdtemp(dir=test.d)
            with no_privilege() if plain else taken_for(like, spot or top) if like else contextlib.nullcontext():
                if "--lien" in sys.argv:             # le dernier disque, atteint par un raccourci
                    top, spot = (top, shortcut(spot)) if spot else (shortcut(top), "")
                world = Marathon(seed, top, spot, "--sans-corbeille" not in sys.argv, plain, like)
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
