"""Déplacer par copie (fusion, autre disque) : l'original n'est retiré que si lui ET sa copie sont restés ce qu'ils
étaient ; signets et réglages suivent chaque élément à sa vraie place (rapport de Codex, décembre 2026)."""

import contextlib
import errno
import fcntl
import glob
import gzip
import io
import itertools
import mmap
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unicodedata
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import Gio, GLib  # noqa: E402

from odysseus.backend import (archive, bookmarks, engine, fileops, folder_prefs, fsinfo, gioops,  # noqa: E402
                              images, keep as versions, playlist, search, tools, unfinished)
from odysseus.backend.engine import Job  # noqa: E402
from odysseus.i18n import tr  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.src, self.dst = os.path.join(self.d, "src"), os.path.join(self.d, "dst")
        os.makedirs(self.src)
        os.makedirs(self.dst)

    def write(self, *parts, data="V1"):
        p = os.path.join(self.d, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(data)
        return p

    def read(self, *parts):
        with open(os.path.join(self.d, *parts)) as fh:
            return fh.read()

    def transfer(self, names, ask, move=True):
        job = Job("test", lambda j: fileops.transfer(
            j, [os.path.join(self.src, n) for n in names], self.dst, ask, move=move)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        return job.result


class Supports(Base):
    """Déplacements vers un autre disque, une clé, un NAS, un téléphone."""

    NAMES = ("Photos/a", "Photos/Été/b", "Photos/Été/c", "Photos/Hiver/d", "Photos/Hiver/loin/e")

    def setUp(self):
        super().setUp()
        self.disk = tempfile.mkdtemp(dir="/dev/shm") if os.path.isdir("/dev/shm") else self.dst
        self.addCleanup(shutil.rmtree, self.disk, True)

    def fill(self):
        for n in self.NAMES:
            self.write("src", n, data=n)
        os.makedirs(os.path.join(self.src, "Photos", "vide"), exist_ok=True)
        os.symlink("a", os.path.join(self.src, "Photos", "lien"))

    def content(self, top):
        out = {}
        for root, dirs, files in os.walk(top):
            for n in dirs + files:
                p = os.path.join(root, n)
                out[p[len(top):]] = "-> " + os.readlink(p) if os.path.islink(p) else \
                    None if os.path.isdir(p) else open(p).read()
        return out

    def stop(self, dest, names, at, just_before=lambda: None, answers=("merge", "skip"), by_question=False):
        """Déplace names vers dest et annule au fichier n° at (ou à la question n° at)."""
        real, seen = fileops._Copier.copy_file, []

        def count(copier):
            seen.append(1)
            if len(seen) == at:
                just_before()
                if by_question:
                    return "cancel", False
                copier.job.cancel()

        def copy_file(copier, *a):
            if not by_question:
                count(copier)
            return real(copier, *a)

        def ask(c):
            if c.src_is_dir and c.dst_is_dir:
                return answers[0], False
            return by_question and count(None) or (answers[1], False)
        job = Job("test", lambda j: fileops.transfer(j, [os.path.join(self.src, n) for n in names], dest, ask, move=True))
        with mock.patch.object(fileops._Copier, "copy_file", copy_file):
            return job.run_sync()

    def support(self, kind, top=None):
        """La destination (ou top) est un disque ordinaire, une clé FAT / NTFS, un NAS ou un téléphone."""
        trust, real, top = {"clé": "loose", "NAS": "network"}.get(kind), fileops._trust, top or self.disk
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(fileops.fsinfo, "copies_by_gio", lambda _p: kind == "téléphone"))
        stack.enter_context(mock.patch.object(
            fileops, "_trust", lambda p: trust if trust and p.startswith(top) else real(p)))
        return stack

    def alter(self, path, what):
        """Retouche path comme le ferait un autre programme."""
        s = os.stat(path)
        with open(path) as fh:
            data = fh.read()
        if not what:
            return
        if what == "retiré":
            os.remove(path)
        elif what == "dossier":
            os.remove(path)
            os.mkdir(path)
        elif what == "droits":
            os.chmod(path, 0o600)
        elif what == "lien":                    # vers l'original : même contenu, mais ce n'est pas notre copie
            os.remove(path)
            os.symlink(path.replace(self.disk, self.src), path)
        else:
            with open(path, "w") as fh:
                fh.write("Z" * s.st_size if "taille" in what else "" if what == "vidée" else data + " et la suite")
            if "seconde" in what:               # outil qui « garde la date », sans les fractions
                os.utime(path, (int(s.st_atime), int(s.st_mtime)))
            elif "date" in what:
                os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))

    @staticmethod
    def too_late():
        """Plus le temps de relire quoi que ce soit."""
        def read(_a, _b, cancel, _size):
            cancel.cancel()
            raise GLib.Error.new_literal(Gio.io_error_quark(), "délai", Gio.IOErrorEnum.CANCELLED)
        return mock.patch.object(fileops, "same_bytes", read)


class PruneTest(Base):
    """A et B fusionnés ; `during` est joué pendant la question sur B, A déjà copié."""

    def play(self, during):
        self.write("src", "A", "sous", "lettre.txt")
        self.write("src", "A", "autre.txt")
        self.write("src", "B", "x")
        self.write("dst", "A", "ancien")
        self.write("dst", "B", "x", data="à moi")

        def ask(c):
            if c.src_is_dir and c.dst_is_dir:
                return "merge", False
            during()
            return "skip", False
        return self.transfer(["A", "B"], ask)

    def test_source_saved_after_its_copy(self):
        res = self.play(lambda: self.write("src", "A", "sous", "lettre.txt", data="V2 plus longue"))
        self.assertEqual(self.read("src", "A", "sous", "lettre.txt"), "V2 plus longue")
        self.assertFalse(os.path.exists(os.path.join(self.src, "A", "autre.txt")))
        self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", "sous", "lettre.txt")])

    def test_source_rewritten_same_size_and_date(self):
        def during():
            p = os.path.join(self.src, "A", "autre.txt")
            s = os.stat(p)
            self.write("src", "A", "autre.txt", data="V9")
            os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns))
        self.play(during)
        self.assertEqual(self.read("src", "A", "autre.txt"), "V9")

    def test_copy_removed_before_the_original(self):
        res = self.play(lambda: os.remove(os.path.join(self.dst, "A", "sous", "lettre.txt")))
        self.assertEqual(self.read("src", "A", "sous", "lettre.txt"), "V1")
        self.assertEqual(len(res.errors), 1)

    def test_copy_truncated_before_the_original(self):
        self.play(lambda: self.write("dst", "A", "autre.txt", data=""))
        self.assertEqual(self.read("src", "A", "autre.txt"), "V1")

    def test_hard_links_and_links_still_move(self):
        a = self.write("src", "A", "un")
        os.link(a, os.path.join(self.src, "A", "deux"))
        os.symlink("un", os.path.join(self.src, "A", "lien"))
        os.makedirs(os.path.join(self.src, "A", "vide"))
        res = self.play(lambda: None)
        self.assertEqual(res.errors, [])
        self.assertFalse(os.path.lexists(os.path.join(self.src, "A")))
        self.assertEqual(os.readlink(os.path.join(self.dst, "A", "lien")), "un")
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "A", "vide")))

    def test_replaced_items_are_checked_at_their_final_place(self):
        self.write("src", "A", "rep", "n", data="neuf")
        self.write("src", "A", "f", data="neuf")
        self.write("dst", "A", "rep", "vieux")
        self.write("dst", "A", "f", data="vieux")
        with mock.patch.object(fileops, "_retire", lambda p: False):
            res = self.transfer(["A"], lambda c: ("merge" if c.src == os.path.join(self.src, "A") else "replace",
                                                  False))
        self.assertEqual((res.errors, os.path.exists(os.path.join(self.src, "A"))), ([], False))
        self.assertEqual((self.read("dst", "A", "rep", "n"), self.read("dst", "A", "f")), ("neuf", "neuf"))

    def test_undo_to_another_disk(self):
        """Annuler un déplacement vers un autre disque : même règle."""
        self.write("src", "A", "f")
        other = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(other.cleanup)
        if os.stat(other.name).st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        real, done = fileops.flush_to_disk, []

        def flush(path):
            real(path)
            if not done:
                done.append(self.write("src", "A", "f", data="V2 plus longue"))
        with mock.patch.object(fileops, "flush_to_disk", flush), self.assertRaises(OSError):
            fileops.move_new(os.path.join(self.src, "A"), os.path.join(other.name, "A"))
        self.assertEqual(self.read("src", "A", "f"), "V2 plus longue")
        self.assertEqual(os.listdir(other.name), [])


    def test_undo_to_another_disk_cancelled(self):
        """« Annuler » pendant un long Ctrl+Z : il attendait la fin de la copie, sans avancement. Rien ne reste là-bas."""
        other = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(other.cleanup)
        if os.stat(other.name).st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        film, seen = self.write("src", "Lot", "film"), []
        os.truncate(film, 3 * fileops.CHUNK)
        job = Job("test", lambda j: fileops.move_new(self.src + "/Lot", other.name + "/Lot", j.part(0.5, 0.5)))
        job.subscribe(lambda j: j.fraction > 0.5 and (seen.append(j.fraction), j.cancel()))
        self.assertEqual(job.run_sync().state, "cancelled", job.error)
        self.assertLess(seen[0], 1)
        self.assertEqual((os.listdir(other.name), os.path.getsize(film)), ([], 3 * fileops.CHUNK))

    def test_undo_to_another_disk_copy_vanished(self):
        """La copie a déjà son vrai nom, puis disparaît pendant la dernière mise sur disque : l'original reste."""
        other = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(other.cleanup)
        if os.stat(other.name).st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        real = fileops.flush_to_disk
        for hurt in (os.remove, lambda p: open(p, "w").close()):
            src, dst = self.write("src", "A", "f"), os.path.join(other.name, "A")

            def flush(path):
                real(path)
                if path == dst:
                    hurt(os.path.join(dst, "f"))
            with mock.patch.object(fileops, "flush_to_disk", flush), self.assertRaises(OSError):
                fileops.move_new(os.path.dirname(src), dst)
            self.assertEqual(self.read("src", "A", "f"), "V1")
            shutil.rmtree(dst)

    def gio(self, after, remote=False):
        """Déplacement par GIO (copie puis suppression) ; `after` est joué une fois la copie finie. remote : vu
        comme un emplacement sans chemin local (Drive, admin://), vérifié par énumération ; « source » : elle seule."""
        self.write("src", "A", "sous", "f")
        self.write("src", "A", "g")
        real = gioops._copy_tree

        def copy(*a):
            out = real(*a)
            after()
            return out

        def move(*_a):
            raise gioops.GLib.Error.new_literal(gioops.Gio.io_error_quark(), "récursif",
                                                gioops.Gio.IOErrorEnum.WOULD_RECURSE)
        kind = type(gioops.gfile(self.d))
        native = kind.is_native if not remote else \
            lambda f: remote == "source" and not f.get_path().startswith(self.src)
        with mock.patch.object(gioops, "_copy_tree", copy), mock.patch.object(kind, "move", move, create=True), \
                mock.patch.object(kind, "is_native", native, create=True):
            job = Job("test", lambda j: gioops.transfer(j, [os.path.join(self.src, "A")], self.dst, True)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        return job.result

    def test_gio_whole(self):
        for remote in (False, True):
            res = self.gio(lambda: None, remote)
            pair = (os.path.join(self.src, "A"), os.path.join(self.dst, "A"))
            self.assertEqual((res.moved, res.errors, os.listdir(self.src)), ([pair], [], []))
            shutil.rmtree(pair[1])

    def test_gio_copy_cut_short(self):
        """Un serveur annonce une autre taille que celle envoyée : ce n'est pas (ou plus) l'original."""
        for remote, data in itertools.product((False, True), ("", "V2 plus longue")):
            res = self.gio(lambda: self.write("dst", "A", "sous", "f", data=data), remote)
            self.assertEqual(self.read("src", "A", "sous", "f"), "V1")
            self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", "sous", "f")])
            shutil.rmtree(self.dst + "/A")

    def test_gio_empty_folder_vanished(self):
        for remote in (False, True):
            os.makedirs(os.path.join(self.src, "A", "vide"), exist_ok=True)
            res = self.gio(lambda: os.rmdir(os.path.join(self.dst, "A", "vide")), remote)
            self.assertEqual(os.listdir(self.src + "/A"), ["vide"])
            self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", "vide")])
            shutil.rmtree(self.dst + "/A")

    def test_gio_copy_vanished(self):
        for remote in (False, True):
            res = self.gio(lambda: os.remove(os.path.join(self.dst, "A", "sous", "f")), remote)
            self.assertEqual(self.read("src", "A", "sous", "f"), "V1")
            self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", "sous", "f")])
            self.assertEqual(res.moved, [(os.path.join(self.src, "A", "g"), os.path.join(self.dst, "A", "g"))])
            shutil.rmtree(self.dst + "/A")

    def test_gio_source_saved_meanwhile(self):
        for remote in (False, True):
            res = self.gio(lambda: self.write("src", "A", "g", data="V2 plus longue"), remote)
            self.assertEqual(self.read("src", "A", "g"), "V2 plus longue")
            self.assertEqual(len(res.errors), 1)
            # rapport de Codex : A était annoncé déplacé en entier (signets, étoiles, onglets partis à tort)
            self.assertEqual(res.moved, [(os.path.join(self.src, "A", "sous"), os.path.join(self.dst, "A", "sous"))])
            shutil.rmtree(self.dst + "/A")

    def test_gio_empty_folder_became_a_file(self):
        """Dossier vide remplacé par un fichier après la copie : jamais copié, il reste."""
        def swap():
            os.rmdir(os.path.join(self.src, "A", "vide"))
            self.write("src", "A", "vide", data="nouveau")
        for remote in (False, True):
            shutil.rmtree(self.src + "/A", ignore_errors=True)
            os.makedirs(os.path.join(self.src, "A", "vide"))
            res = self.gio(swap, remote)
            self.assertEqual(self.read("src", "A", "vide"), "nouveau")
            self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", "vide")])
            shutil.rmtree(self.dst + "/A")

    def test_gio_copy_saved_while_the_originals_leave(self):
        """Retirer d'un serveur les originaux un par un prend du temps : la copie de chacun est regardée juste avant."""
        kind, late = type(gioops.gfile(self.d)), []
        real = kind.delete

        def delete(f, *a):
            if not late:
                late.extend(("g",) if f.get_basename() == "f" else ("sous", "f"))
                self.write("dst", "A", *late, data="V2 plus longue")
            return real(f, *a)
        with mock.patch.object(kind, "delete", delete, create=True):
            res = self.gio(lambda: None, "source")
        self.assertEqual((self.read("src", "A", *late), self.read("dst", "A", *late)), ("V1", "V2 plus longue"))
        self.assertEqual([p for p, _m in res.errors], [os.path.join(self.src, "A", *late)])

    def test_gio_silent_while_the_originals_leave(self):
        """Le serveur ne répond plus au deuxième retrait : on n'attend pas sans fin, et c'est dit une fois."""
        kind, asked = type(gioops.gfile(self.d)), []
        real = kind.delete

        def delete(f, cancel):
            asked.append(f.get_path())
            while len(asked) > 1 and not cancel.is_cancelled():
                time.sleep(0.01)
            return real(f, cancel)
        with mock.patch.object(kind, "delete", delete, create=True), mock.patch.object(gioops, "ANSWER_S", 0.2):
            res = self.gio(lambda: None, "source")
        self.assertEqual((len(asked), [old for old, _new in res.moved]), (2, asked[:1]))
        self.assertEqual([(p, tr("Le support ne répond plus") in m) for p, m in res.errors], [(self.src + "/A", True)])

    def test_gio_unreadable_check_keeps_everything(self):
        with mock.patch.object(gioops, "_look", side_effect=OSError(5, "E/S")):
            res = self.gio(lambda: None, remote=True)
        self.assertEqual((self.read("src", "A", "g"), self.read("src", "A", "sous", "f")), ("V1", "V1"))
        self.assertEqual(res.moved, [])

    def test_gio_copy_then_delete(self):
        """Vers un emplacement sans chemin local (admin://, Drive) : copie puis suppression par GIO, même règle."""
        self.write("src", "A", "f")
        self.write("src", "A", "g")
        real = gioops._copy_tree

        def copy(*a):
            out = real(*a)
            self.write("src", "A", "f", data="V2 plus longue")
            return out

        def move(*_a):
            raise gioops.GLib.Error.new_literal(gioops.Gio.io_error_quark(), "récursif",
                                                gioops.Gio.IOErrorEnum.WOULD_RECURSE)
        with mock.patch.object(gioops, "_copy_tree", copy), \
                mock.patch.object(type(gioops.gfile(self.d)), "move", move, create=True):
            job = Job("test", lambda j: gioops.transfer(j, [os.path.join(self.src, "A")], self.dst, True)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(self.read("src", "A", "f"), "V2 plus longue")
        self.assertFalse(os.path.exists(os.path.join(self.src, "A", "g")))

    def test_undo_brings_back_only_what_left(self):
        """Fusion interrompue par une source modifiée : new_moves = les seuls éléments partis."""
        res = self.play(lambda: self.write("src", "A", "autre.txt", data="V2 plus longue"))
        self.assertEqual(res.new_moves, [(os.path.join(self.src, "A", "sous"), os.path.join(self.dst, "A", "sous"))])


class InterruptedMoveTest(Supports):
    """Déplacement d'un dossier arrêté en route (autre disque, fusion) : l'original est encore entier, sa copie entamée
    ne doit pas traîner à destination. Avant, elle y restait, et Ctrl+Z défaisait l'opération d'AVANT."""

    def test_nothing_left_behind(self):
        for at in range(1, len(self.NAMES) + 1):
            for where in ("autre disque", "téléphone", "fusion, autre disque", "fusion, même disque"):
                with self.subTest(at=at, where=where):
                    shutil.rmtree(self.src), shutil.rmtree(self.dst), shutil.rmtree(self.disk)
                    self.fill(), os.mkdir(self.dst), os.mkdir(self.disk)
                    dest = self.dst if "même" in where else self.disk
                    if "fusion" in where:
                        os.makedirs(f"{dest}/Photos/Hiver")
                        self.write(f"{dest}/Photos/Hiver/à moi")
                        self.write(f"{dest}/Photos/a", data="à moi aussi")
                    before = self.content(self.src), self.content(dest)
                    with mock.patch.object(fileops.fsinfo, "copies_by_gio", lambda _p: where == "téléphone"):
                        job = self.stop(dest, ["Photos"], at if "fusion" not in where else min(at, 4))
                    self.assertEqual(job.state, "cancelled")
                    self.assertEqual((self.content(self.src), self.content(dest)), before)
                    self.assertEqual((job.partial.new_moves, job.partial.moved, job.partial.replaced), ([], [], []))

    def test_what_was_whole_stays_moved(self):
        """Le premier dossier était arrivé en entier : il est déplacé (et Ctrl+Z le ramène) ; seul le second, entamé, est
        rendu à sa place."""
        self.fill()
        self.write("src", "Avant", "x", data="x")
        photos = self.content(os.path.join(self.src, "Photos"))
        job = self.stop(self.disk, ["Avant", "Photos"], 4)
        self.assertEqual((self.content(self.src + "/Photos"), os.listdir(self.src)), (photos, ["Photos"]))
        self.assertEqual(self.content(self.disk), {"/Avant": None, "/Avant/x": "x"})
        self.assertEqual(job.partial.new_moves, [(self.src + "/Avant", self.disk + "/Avant")])

    def test_what_changed_since_stays(self):
        """Une copie n'est retirée que si elle est encore identique à l'original, à l'octet près : sinon, c'est peut-être
        le seul exemplaire. Elle est alors signalée. Une même taille et une même date ne prouvent rien."""
        changes = [("copie", w) for w in ("plus longue", "même taille", "même taille, même date", "lien", "droits")] + \
            [("original", w) for w in ("plus long", "même taille", "retiré", "droits")] + [("ajout", "")]
        for kind, (side, what) in itertools.product(("disque", "clé", "NAS", "téléphone"), changes):
            with self.subTest(kind=kind, side=side, what=what):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                self.fill(), os.mkdir(self.disk)
                got = {}

                def change():
                    got["first"] = first = next(p for p, c in self.content(self.disk).items() if c and "->" not in c)
                    time.sleep(0.005)          # ctime d'un vieux noyau : une avance toutes les 4 ms
                    if side == "ajout":
                        self.write(self.disk + "/Photos/nouveau", data="ajouté")
                    else:
                        self.alter((self.disk if side == "copie" else self.src) + first, what)
                    got["there"] = self.content(self.disk)[first]
                with self.support(kind):
                    job = self.stop(self.disk, ["Photos"], 4, change)
                self.assertEqual(job.state, "cancelled")
                left = {p: c for p, c in self.content(self.disk).items() if c is not None}
                first, told = got["first"], [p for p, _m in job.partial.errors]
                if side == "ajout":            # à quelqu'un d'autre : rien à en dire
                    self.assertEqual((left, told), ({"/Photos/nouveau": "ajouté"}, []))
                elif what == "droits":         # même contenu : rien à perdre
                    self.assertEqual((left, told), ({}, []))
                else:
                    self.assertEqual((left, told), ({first: got["there"]}, [self.disk + first]))

    def test_original_changes_while_compared(self):
        """La copie est relue et comparée : pendant ce temps, l'original est enregistré, ou disparaît. Jugé sur son état
        d'avant, la copie partait — peut-être le dernier exemplaire (rapport de Codex)."""
        for kind, what, slow in itertools.product(("disque", "clé", "NAS", "téléphone"),
                                                  ("rien", "droits", "même taille", "même taille, même date", "retiré"),
                                                  (False, True)):
            with self.subTest(kind=kind, what=what, délai=slow):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                self.fill(), os.mkdir(self.disk)
                real, seen = fileops.same_bytes, []

                def compared(origin, copy, cancel, size):
                    same = real(origin, copy, cancel)
                    if not seen:
                        seen.append(copy.get_path())
                        time.sleep(0.005)
                        if what != "rien":
                            self.alter(origin.get_path(), what)
                        if slow:                         # et plus le temps de finir
                            cancel.cancel()
                            raise GLib.Error.new_literal(Gio.io_error_quark(), "", Gio.IOErrorEnum.CANCELLED)
                    return same
                with self.support(kind), mock.patch.object(fileops, "same_bytes", compared):
                    job = self.stop(self.disk, ["Photos"], 4)
                left = {self.disk + p for p, c in self.content(self.disk).items() if c is not None}
                self.assertEqual((len(seen), left), (1, {p for p, _m in job.partial.errors}))
                if what not in ("rien", "droits"):
                    self.assertIn(seen[0], left)
                elif not slow and what == "rien":
                    self.assertEqual(left, set())

    def test_copy_replaced_during_the_last_look(self):
        """La copie est reconnue, puis on redemande l'état de l'original : pendant ce temps, quelqu'un range un nouveau document
        à la place de la copie. C'est lui qui partait (rapport de Codex) ; plus le temps de relire, ou illisible : pareil."""
        real, compare = fileops.untouched, fileops.same_bytes
        for kind, how, what in itertools.product(("disque", "clé", "NAS", "téléphone"), ("relue", "sans relire", "délai", "illisible"),
                                                 ("", "remplacée", "retirée")):
            with self.subTest(kind=kind, how=how, what=what):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                self.fill(), os.mkdir(self.disk)
                seen, told, last = [], [], 1 if how == "sans relire" else 2

                def compared(origin, copy, cancel, size):
                    code = {"délai": Gio.IOErrorEnum.CANCELLED, "illisible": Gio.IOErrorEnum.FAILED}.get(how)
                    if code is None:
                        return compare(origin, copy, cancel, size)
                    if how == "délai":
                        cancel.cancel()
                    raise GLib.Error.new_literal(Gio.io_error_quark(), "", code)

                def checked(origin, copy, look, seal, trust, intact, source, far, cancel):
                    def asked(fresh):
                        """L'original vient de répondre pour la dernière fois."""
                        now = source(fresh)
                        told.append(copy)
                        if seal[0] == "fichier" and told.count(copy) == last and (not seen or copy in seen):
                            self.put_instead(copy, what, seen)
                        return now

                    def same():
                        now = intact()
                        if how == "sans relire" and seal[0] == "fichier" and not seen:
                            self.put_instead(copy, what, seen)
                        return now
                    return real(origin, copy, look, seal, trust, same, source if how == "sans relire" else asked, far, cancel)
                with self.support(kind), mock.patch.object(fileops, "same_bytes", compared), \
                        mock.patch.object(fileops, "untouched", checked), \
                        mock.patch.object(fileops, "SMALL", 0 if how == "sans relire" else fileops.SMALL):
                    job = self.stop(self.disk, ["Photos"], 4)
                left = self.content(self.disk)
                if seen and what == "remplacée":
                    self.assertEqual(left.get(seen[0][len(self.disk):]), "nouveau document")
                    self.assertIn(seen[0], [p for p, _m in job.partial.errors])
                elif seen and what == "retirée":
                    self.assertNotIn(seen[0], [p for p, _m in job.partial.errors])
                self.assertEqual(len([c for c in self.content(self.src).values() if c]), 6)

    @staticmethod
    def put_instead(copy, what, seen):
        seen.append(copy)
        if what == "remplacée":
            with open(copy + ".neuf", "w") as fh:
                fh.write("nouveau document")
            os.replace(copy + ".neuf", copy)
        elif what == "retirée" and os.path.exists(copy):
            os.remove(copy)

    def test_someone_at_the_last_byte(self):
        """Copie par GIO (Drive vers ici) : au dernier octet, quelqu'un range un document au nom de la copie, ou écrit dedans, de la
        même taille. Il recevait notre sceau : l'original partait ; et à l'annulation, c'est lui qui partait (rapport de Codex)."""
        size, ends = 2_400_000, ("fini", "annulé", "coupé")
        for what, end, top in itertools.product(("", "même taille", "autre taille", "sur place"), ends, ("", "Lot/")):
            with self.subTest(what=what, end=end, top=top):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                os.makedirs(f"{self.src}/{top}"), os.mkdir(self.disk)
                with open(f"{self.src}/{top}film", "wb") as fh:
                    fh.write(ours := os.urandom(size))
                target, step, done, theirs = f"{self.disk}/{top}film", gioops._Progress.step, [], b""
                if what:
                    theirs = b"Z" * (size if what != "autre taille" else 100)

                def at_the_end(prog, label, current=0):
                    step(prog, label, current)
                    if not done and (current == size if end != "coupé" else 0 < current < size):
                        done.append(current)
                        if what == "sur place" and os.path.exists(target):
                            with open(target, "r+b") as fh:
                                fh.write(theirs)
                        elif what:
                            with open(target + ".neuf", "wb") as fh:
                                fh.write(theirs)
                            os.replace(target + ".neuf", target)
                        if end != "fini":
                            prog.job.cancel()
                with mock.patch.object(gioops._Progress, "step", at_the_end):
                    job = Job("test", lambda j: gioops.transfer(j, [f"{self.src}/{(top or 'film').rstrip('/')}"], self.disk,
                                                                True)).run_sync()
                self.assertEqual((job.state, len(done)), ("done" if end == "fini" else "cancelled", 1), job.error)
                held = {p: open(p, "rb").read() for d in (self.src, self.disk) for r, _d, names in os.walk(d)
                        for p in (os.path.join(r, n) for n in names)}
                home = f"{self.src}/{top}film"
                if what:
                    self.assertEqual({p: c == ours for p, c in held.items()}, {home: True, target: False})
                    self.assertEqual(held[target], theirs)
                    if end == "fini":
                        self.assertEqual(len(job.result.errors), 1)
                else:
                    self.assertEqual(held, {target if end == "fini" else home: ours})

    def test_gio_keeps_what_the_file_had(self):
        """Copie par GIO vers un disque d'ici : droits, date, étiquettes et liens de l'original, par le descripteur."""
        self.write("src", "Lot/privé"), self.write("src", "Lot/programme"), self.write("src", "Lot/vide", data="")
        for name, mode in (("privé", 0o600), ("programme", 0o755), ("vide", 0o444)):
            path = f"{self.src}/Lot/{name}"
            with contextlib.suppress(OSError):
                os.setxattr(path, "user.note", name.encode())
            os.chmod(path, mode), os.utime(path, ns=(10**18, 10**18 + 123456789))
        os.symlink("privé", f"{self.src}/Lot/lien")

        def look(top):
            return {n: (oct((s := os.lstat(p := f"{top}/Lot/{n}")).st_mode), s.st_size, s.st_mtime_ns if n != "lien" else os.readlink(p),
                        {x: os.getxattr(p, x) for x in os.listxattr(p, follow_symlinks=False)}) for n in os.listdir(f"{top}/Lot")}
        before = look(self.src)
        there = tempfile.mkdtemp(dir=self.d)             # étiquettes : le même disque les garde, /dev/shm non
        job = Job("", lambda j: gioops.transfer(j, [f"{self.src}/Lot"], there)).run_sync()
        self.assertEqual((job.state, job.result.errors, look(there)), ("done", [], before))

    def test_someone_writes_in_our_copy(self):
        """Un autre programme ouvre notre copie cachée pendant qu'elle se remplit, et y change six octets : c'est bien notre
        fichier, plus son contenu, et l'original partait (rapport de Codex). S'il ne fait que la lire, elle est bonne."""
        code = """if True:
            import os, sys
            path, mode = sys.argv[1:]
            print(1, flush=True)
            with open(path, mode) as f:
                f.read(1) if mode == "rb" else f.seek(1000) and f.write(b"INTRUS")
        """
        film, there, ours = f"{self.src}/film", f"{self.disk}/film", os.urandom(9 << 20)
        for way, mode in itertools.product(("gio", "copie"), ("r+b", "rb")):
            with self.subTest(way, mode=mode):
                for path in film, there:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
                with open(film, "wb") as fh:
                    fh.write(ours)
                programs, step, tick = [], gioops._Progress.step, fileops._Copier.tick

                def meddle(programs=programs, mode=mode):
                    hid = [n for n in os.listdir(self.disk) if n.startswith(".odysseus-")]
                    if hid and not programs:
                        programs.append(subprocess.Popen([sys.executable, "-c", code, f"{self.disk}/{hid[0]}", mode],
                                                         stdout=subprocess.PIPE))
                        programs[0].stdout.read(1)
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            programs[0].wait(1)              # il attend que nous ayons fini, ou il a déjà écrit

                def steps(prog, label, current=0, step=step, meddle=meddle):
                    step(prog, label, current)
                    current and meddle()

                def ticks(copier, *force, tick=tick, meddle=meddle, **more):
                    tick(copier, *force, **more)
                    meddle()
                with mock.patch.object(gioops._Progress, "step", steps), mock.patch.object(fileops._Copier, "tick", ticks):
                    job = Job("", lambda j, way=way: gioops.transfer(j, [film], self.disk, True) if way == "gio" else
                              fileops.transfer(j, [film], self.disk, lambda _c: ("skip", True), True)).run_sync()
                programs[0].communicate()
                self.assertEqual(len(programs), 1)
                kept = there if mode == "rb" else film
                with open(kept, "rb") as fh:
                    self.assertTrue(fh.read() == ours)
                self.assertEqual(os.listdir(self.disk), ["film"] if mode == "rb" else [])
                self.assertEqual(job.state == "done" and not job.result.errors, mode == "rb")

    def test_reading_stops_early(self):
        """Un support en panne rend 300 octets sur 1000, puis « c'est fini », sans erreur : l'original reste, et c'est dit, même
        si le relire s'arrête au même endroit (rapport de Codex). Un fichier de /sys, plus court qu'annoncé, se copie."""
        film, there = f"{self.src}/film", f"{self.disk}/film"
        reading, cfr, read = fsinfo.reading, os.copy_file_range, Gio.File.read

        class Short(io.FileIO):
            def read(self, size=-1):
                return super().read(max(300 - self.tell(), 0))

        def short(path):
            return Short(path) if path == film else reading(path)

        def by_gio(f, cancel=None):
            if f.get_path() != film:
                return read(f, cancel)
            with open(film, "rb") as fh:
                return Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(fh.read(300)))

        def refused(*_a, **_more):
            raise OSError(errno.EXDEV, "")

        def late():
            with mock.patch.object(fsinfo, "answers_late", lambda _p: True), \
                    mock.patch.object(fileops._Copier, "send", lambda _c, src, dst: shutil.copyfile(src, dst) and os.truncate(dst, 300)):
                return Job("", lambda j: fileops.transfer(j, [film], self.disk, lambda _c: ("skip", True), True)).run_sync()
        ways = {"gio": lambda: Job("", lambda j: gioops.transfer(j, [film], self.disk, True)).run_sync(),
                "copie": lambda: Job("", lambda j: fileops.transfer(j, [film], self.disk, lambda _c: ("skip", True), True)).run_sync(),
                "envoi": late}
        for way, act in ways.items():
            with self.subTest(way):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(there)
                self.write(film, data="x" * 1000)
                with mock.patch.object(fsinfo, "reading", short), mock.patch.object(os, "copy_file_range", refused), \
                        mock.patch.object(Gio.File, "read", by_gio):
                    job = act()
                self.assertEqual(self.read(film), "x" * 1000)
                self.assertTrue(job.state == "error" or job.result.errors, job.state)
        self.assertIs(os.copy_file_range, cfr)
        with mock.patch.object(fsinfo, "reading", short), self.assertRaises(OSError):
            fileops.copy2(film, f"{self.disk}/outil")
        if os.path.exists(small := "/sys/kernel/mm/transparent_hugepage/enabled"):
            self.assertEqual(Job("", lambda j: fileops.transfer(j, [small], self.disk, lambda _c: ("skip", True))).run_sync().state, "done")
            self.assertEqual(self.read(f"{self.disk}/enabled"), self.read(small))

    def test_someone_before_the_lease(self):
        """Un programme a ouvert notre copie entre sa création et le bail, que le noyau refuse alors : l'original reste, et c'est
        dit (rapport de Codex). Un antivirus qui n'a fait que passer, lui, ne gêne pas."""
        code = """if True:
            import sys
            with open(sys.argv[1], sys.argv[2]) as f:
                print(1, flush=True)
                sys.stdin.readline()
                if sys.argv[2] != "rb":
                    f.seek(1000), f.write(b"INTRUS"), f.flush()
                    print(1, flush=True), sys.stdin.readline()
        """
        film, there, ours, create = f"{self.src}/film", f"{self.disk}/film", os.urandom(9 << 20), fsinfo.create
        for way, mode in itertools.product(("gio", "copie"), ("r+b", "rb")):
            with self.subTest(way, mode=mode):
                for path in film, there:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
                with open(film, "wb") as fh:
                    fh.write(ours)
                programs, step, tick = [], gioops._Progress.step, fileops._Copier.tick

                def created(path, *a, programs=programs, mode=mode):
                    fd = create(path, *a)
                    if not programs:
                        programs.append(subprocess.Popen([sys.executable, "-c", code, path, mode], stdin=subprocess.PIPE,
                                                         stdout=subprocess.PIPE))
                        programs[0].stdout.read(2)
                        if mode == "rb":
                            threading.Timer(0.05, lambda: programs[0].communicate(b"\n")).start()
                    return fd

                def meddle(programs=programs, mode=mode, done=[]):  # noqa: B006
                    if mode != "rb" and programs and programs[0] not in done:
                        done.append(programs[0])
                        programs[0].stdin.write(b"\n"), programs[0].stdin.flush(), programs[0].stdout.read(2)

                def steps(prog, label, current=0, step=step, meddle=meddle):
                    step(prog, label, current)
                    current and meddle()

                def ticks(copier, *force, tick=tick, meddle=meddle, **more):
                    tick(copier, *force, **more)
                    meddle()
                with mock.patch.object(gioops._Progress, "step", steps), mock.patch.object(fileops._Copier, "tick", ticks), \
                        mock.patch.object(fsinfo, "create", created):
                    job = Job("", lambda j, way=way: gioops.transfer(j, [film], self.disk, True) if way == "gio" else
                              fileops.transfer(j, [film], self.disk, lambda _c: ("skip", True), True)).run_sync()
                if mode != "rb":
                    programs[0].communicate(b"\n\n")
                with open(there if mode == "rb" else film, "rb") as fh:
                    self.assertTrue(fh.read() == ours)
                self.assertEqual(os.listdir(self.disk), ["film"] if mode == "rb" else [])
                self.assertEqual(job.state == "done" and not job.result.errors, mode == "rb")

    def test_size_known_for_a_moment(self):
        """Google Drive ne sait pas toujours la taille d'un fichier : inconnue au recensement, 1000 octets pendant l'envoi, qui
        s'arrête à 300, puis de nouveau inconnue. Le relire s'arrête au même endroit : l'original reste (rapport de Codex)."""
        film, read, state = f"{self.src}/film", Gio.File.read, fileops.gio_state

        def by_gio(f, cancel=None, size=300):
            if f.get_path() != film:
                return read(f, cancel)
            with open(film, "rb") as fh:
                return Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(fh.read(size)))
        for size, first in itertools.product((300, 1000), (0, 1000)):
            with self.subTest(size=size, first=first):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(f"{self.disk}/film")
                self.write(film, data="x" * 1000)
                with mock.patch.object(Gio.File, "read", lambda f, c=None, size=size: by_gio(f, c, size)), \
                        mock.patch.object(gioops, "_size", lambda _i, first=first: first), \
                        mock.patch.object(fsinfo, "is_gio_only_uri", lambda uri: uri.endswith("/src/film")), \
                        mock.patch.object(fileops, "gio_state", lambda info: (s := state(info)) and (s[0], 0, *s[2:])):
                    job = Job("", lambda j: gioops.transfer(j, [film], self.disk, True)).run_sync()
                self.assertEqual((os.path.exists(film), bool(job.result.errors)), (size == 300,) * 2)

    def test_bytes_sent_are_remembered(self):
        """D'un service à un autre, 1000 octets transmis, 300 gardés là-bas : l'original reste, même si aucune taille n'est jamais
        annoncée, ou si le serveur annonce ce qu'il n'a pas reçu (rapport de Codex). Et les compteurs d'un téléphone, qui ajoutent
        24 octets d'en-têtes à un fichier d'ici, ne font pas garder un original bien arrivé."""
        film, there, copy, state = f"{self.src}/film", f"{self.disk}/film", Gio.File.copy, fileops.gio_state
        refused = GLib.Error.new_literal(Gio.io_error_quark(), "", Gio.IOErrorEnum.NOT_SUPPORTED)
        # (d'un service ?, avancement annoncé, octets gardés là-bas, taille qu'en dit le serveur, l'original peut partir ?)
        cases = {"rien d'annoncé": (True, (1000, 0), 300, None, False), "arrivé, rien d'annoncé": (True, (1000, 0), 1000, None, True),
                 "écourté, taille promise": (True, (300, 1000), 300, 1000, False),
                 "écourté à zéro": (True, (0, 1000), 0, 1000, False),
                 "en-têtes du téléphone": (False, (1024, 1024), 1000, None, True)}
        for way, (what, (far, told, kept, said, leaves)) in itertools.product((gioops, fileops), cases.items()):
            for move in (True, False):
                with self.subTest(what, way=way.__name__, move=move):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(there)
                    self.write(film, data="x" * 1000)

                    def send(f, target, flags, cancel, progress, *data, told=told, kept=kept):
                        if target.get_path() != there:
                            return copy(f, target, flags, cancel, progress, *data)
                        self.write(there, data="x" * kept)
                        progress(*told)
                        return True

                    def seen(info, far=far, said=said):
                        kind, size, *dates = state(info)
                        if info.get_name() != "film" or kind != "fichier":
                            return kind, size, *dates
                        return kind, said or (0 if far and size == 1000 else size), *dates
                    args = (lambda _c: ("skip", True), move) if way is fileops else (move,)
                    with mock.patch.object(Gio.File, "copy", send), mock.patch.object(gioops, "gio_state", seen), \
                            mock.patch.object(fileops, "gio_state", seen), \
                            mock.patch.object(gioops, "_size", lambda _i, far=far: 0 if far else 1000), \
                            mock.patch.object(gioops, "_onedrive", lambda _f: False), \
                            mock.patch.object(Gio.File, "move", mock.Mock(side_effect=refused)), \
                            mock.patch.object(Gio.File, "is_native", lambda f, far=far: not (
                                f.get_path().startswith(self.disk) or far and f.get_path().startswith(self.src))), \
                            mock.patch.object(fsinfo, "volume_key", lambda p: p[:len(self.src)]), \
                            self.support("téléphone") if way is fileops else contextlib.nullcontext():
                        job = Job("", lambda j: way.transfer(j, [film], self.disk, *args)).run_sync()
                    res = job.result or job.partial
                    if move:
                        self.assertEqual((os.path.exists(film), bool(res.errors)), (not leaves,) * 2, (job.error, res.errors))
                    else:                        # le serveur n'est pas relu : seule une lecture écourtée se sait
                        self.assertEqual((os.path.exists(film), bool(res.errors)), (True, what.startswith("écourté")), res.errors)

    def test_short_copy_is_said(self):
        """Copie simple depuis Google Drive, qui s'arrête au milieu : l'original reste, mais on l'effacerait, confiant. C'est dit
        (rapport de Codex)."""
        for name in "film", "suite":
            self.write(f"{self.src}/Lot/{name}", data="x" * 1000)
        read = Gio.File.read

        def by_gio(f, cancel=None):
            if f.get_basename() != "film":
                return read(f, cancel)
            return Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(b"x" * 300))
        with mock.patch.object(Gio.File, "read", by_gio), mock.patch.object(fsinfo, "is_gio_only_uri", lambda _u: True):
            job = Job("", lambda j: gioops.transfer(j, [f"{self.src}/Lot"], self.disk)).run_sync()
        self.assertEqual([os.path.basename(p) for p, _why in job.result.errors], ["film"])
        self.assertEqual([os.path.getsize(f"{self.disk}/Lot/{n}") for n in ("film", "suite")], [300, 1000])

    def test_tool_reads_half_a_file(self):
        """Copie de travail d'un fichier de partage, lue à moitié : un outil la remettait ensuite à la place de l'original."""
        film = f"{self.disk}/film"
        self.write(film, data="x" * 1000)

        def send(_copier, src, dst):
            with open(dst, "w") as fh:
                fh.write("x" * 300)
        with mock.patch.object(fileops.fsinfo, "is_gvfs", lambda p: p.startswith(self.disk)), \
                mock.patch.object(fileops._Copier, "send", send), self.assertRaises(OSError):
            fileops.work_copy(film, "essai")

    def test_server_keeps_half_a_file(self):
        """Un outil a retouché un fichier de partage, ici ; à l'envoi, le serveur n'en garde que 300 octets, sans une erreur.
        L'original cédait sa place, et notre copie partait (rapport de Codex). Sur un téléphone, l'ancien est déjà parti : notre
        copie est gardée, et c'est dit. Un serveur qui se trompe seulement de taille : relu, il a tout."""
        film, home, send = f"{self.disk}/film", tempfile.mkdtemp(), fileops._Copier.send
        self.addCleanup(shutil.rmtree, home)

        def cut(copier, src, dst, overwrite=False):
            sent = send(copier, src, dst, overwrite)
            if dst.startswith(self.disk):
                os.truncate(dst, 300)
            return sent
        for way in "partage", "téléphone", "fausse taille", "nouveau":
            with self.subTest(way), mock.patch.object(fsinfo, "is_gvfs", lambda p: p.startswith(self.disk)), \
                    mock.patch.object(fsinfo, "is_gvfs_device", lambda p, way=way: way == "téléphone" and p.startswith(self.disk)), \
                    mock.patch.object(GLib, "get_home_dir", lambda: home):
                self.write(film, data="a" * 900)
                tmp, original = fileops.work_copy(film, "essai"), engine.Original.read(film)
                self.write(tmp, data="b" * 1000)
                if way == "fausse taille":
                    with mock.patch.object(fileops, "last_look", lambda *_a: ("fichier", 7)):
                        fileops.swap_in(tmp, original, film)
                    self.assertEqual(self.read(film), "b" * 1000)
                    continue
                # sans bail : c'est l'essai qui coupe le fichier, du même fil, il attendrait 45 s
                with mock.patch.object(fileops._Copier, "send", cut), self.assertRaises(OSError) as e, \
                        mock.patch.object(fsinfo, "alone", lambda _p: contextlib.nullcontext(True)):
                    fileops.pose(tmp, film + " neuf") if way == "nouveau" else fileops.swap_in(tmp, original, film)
                if way == "téléphone":
                    self.assertIn(f"{home}/film", e.exception.strerror)
                    self.assertEqual(self.read(f"{home}/film"), "b" * 1000)
                else:
                    self.assertEqual((self.read(film), self.read(tmp)), ("a" * 900, "b" * 1000))

    def volumes(self, fmt, kind, act, delete=True, gvfs=False):
        """Compression de src/film en volumes vers disk ; act(premier volume, tâche) est joué pendant que le deuxième arrive."""
        shutil.rmtree(self.disk), os.mkdir(self.disk)
        film, out, real, seen = f"{self.src}/film", f"{self.disk}/film.{fmt}", fileops.pose, []
        with open(film, "wb") as fh:
            fh.write(os.urandom(1000))

        def pose(tmp, dst, job=None):
            if dst.endswith(".002") and not seen:
                seen.append(dst)
                act(dst[:-1] + "1", main)
            real(tmp, dst, job)
        o = archive.CreateOptions(fmt=fmt, volume_size="400", delete_after=delete)
        main = Job("", lambda j: (archive.create(j, [film], out, o), fileops.leave(j)))
        with mock.patch.object(fileops, "pose", pose), mock.patch.object(fsinfo, "trust", lambda p: kind), \
                mock.patch.object(fsinfo, "is_gvfs", lambda p: gvfs and p.startswith(self.disk)), \
                mock.patch.object(fsinfo, "answers_late", lambda p: gvfs and p.startswith(self.disk)), \
                mock.patch.object(fileops, "throw", lambda _j, items: list(items)), \
                mock.patch.object(fileops, "outwait", lambda *_a: None):
            main.run_sync()
        self.assertTrue(seen, main.error)
        return main, film, out

    def swapped(self, volume, _job=None, size=7):
        other = os.path.join(os.path.dirname(volume), "autre")
        self.write(other, data="A" * size)
        os.replace(other, volume)

    def test_volume_replaced_while_the_next_arrives(self):
        """Archive en trois volumes : pendant que le deuxième arrive, un autre fichier prend la place du premier. Son état, relevé
        à la fin, passait pour le nôtre : archive inutilisable, et originaux supprimés (rapport de Codex)."""
        for fmt, kind, gvfs, size in itertools.product(("gz", "7z"), ("firm", "loose", "network"), (False, True), (7, 400)):
            with self.subTest(fmt=fmt, kind=kind, gvfs=gvfs, size=size):
                job, film, out = self.volumes(fmt, kind, lambda v, j: self.swapped(v, size=size), gvfs=gvfs)
                self.assertTrue(os.path.exists(film))
                self.assertEqual((job.state, self.read(out + ".001")), ("failed", "A" * size))
                self.assertFalse(os.path.exists(out + ".003"))

    def test_volumes_that_nobody_touches(self):
        for fmt, kind, gvfs in itertools.product(("gz", "7z"), ("firm", "loose", "network"), (False, True)):
            with self.subTest(fmt=fmt, kind=kind, gvfs=gvfs):
                job, film, out = self.volumes(fmt, kind, lambda v, j: None, gvfs=gvfs)
                self.assertEqual((job.state, os.path.exists(film)), ("done", False), job.error)
                self.assertGreaterEqual(len(os.listdir(self.disk)), 3)
                self.assertEqual([n for n in os.listdir(self.disk) if n.startswith(".")], [])

    def test_cancel_spares_what_took_our_place(self):
        """Pareil, puis « Annuler » : le dossier de quelqu'un, mis à la place du premier volume, partait avec son contenu, même
        sans « supprimer après » (rapport de Codex)."""
        def folder(volume, job):
            os.remove(volume)
            self.write(volume, "témoin", data="précieux")
            job.cancel()

        def document(volume, job):
            self.swapped(volume)
            job.cancel()
        for act, fmt, kind, gvfs, delete in itertools.product((folder, document), ("gz", "7z"), ("firm", "loose", "network"),
                                                              (False, True), (False, True)):
            with self.subTest(act=act.__name__, fmt=fmt, kind=kind, gvfs=gvfs, delete=delete):
                job, film, out = self.volumes(fmt, kind, act, delete, gvfs)
                self.assertEqual((job.state, os.path.exists(film)), ("cancelled", True))
                self.assertEqual(os.listdir(self.disk), [os.path.basename(out) + ".001"])
                self.assertEqual(self.read(out + ".001/témoin" if act is folder else out + ".001"),
                                 "précieux" if act is folder else "A" * 7)

    def test_last_volume_gone_or_changed(self):
        """Le dernier volume manque, est coupé, ou devient autre chose, avant que le premier soit posé, ou pendant : rien ne disait
        qu'il en fallait trois. « Réussi », original supprimé, archive inutilisable (rapport de Codex)."""
        find, pose = tools.find_volumes, fileops.pose
        ways = {"retiré": os.remove, "coupé": lambda p: os.truncate(p, 7),
                "autre": lambda p: self.swapped(p, size=os.path.getsize(p))}
        for fmt, (way, act), when, delete in itertools.product(("7z", "zip", "tar", "gz"), ways.items(), ("avant", "pendant"), (True, False)):
            if way == "autre" and when == "avant" and fmt in ("zip", "tar") and not delete:
                continue                         # sans rien supprimer, seul le sommaire est relu
            with self.subTest(fmt=fmt, way=way, when=when, delete=delete):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                film, on = f"{self.src}/film", []
                with open(film, "wb") as fh:
                    fh.write(os.urandom(2000))

                def last(first):
                    return sorted(p for p in glob.glob(glob.escape(first[:-1]) + "?"))[-1]

                def volumes(first):
                    if when == "avant":
                        act(last(first))
                    on.append(1)
                    return find(first)

                def posing(work, name, *a):
                    done = pose(work, name, *a)
                    if on and when == "pendant" and name.endswith(".001"):
                        act(last(work[:-1] + "1"))
                    return done
                o = archive.CreateOptions(fmt=fmt, volume_size="1200" if fmt == "tar" else "800", delete_after=delete)
                with mock.patch.object(tools, "find_volumes", volumes), mock.patch.object(fileops, "pose", posing), \
                        mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.create(j, [film], f"{self.disk}/film.{fmt}", o)).run_sync()
                self.assertEqual((job.state, os.path.exists(film)), ("failed", True))
                self.assertEqual([n for n in os.listdir(self.disk) if n.endswith(".001")], [])

    def test_volumes_still_made(self):
        """Témoins : avec mot de passe, noms chiffrés, auto-extractible, l'archive entière est acceptée, et l'original part."""
        for fmt, more in (("7z", {}), ("7z", dict(password="a b")), ("7z", dict(password="é", encrypt_names=True)), ("7z", dict(sfx=True)),
                          ("zip", {}), ("zip", dict(password="x")), ("tar", {}), ("gz", {})):
            for delete in True, False:
                with self.subTest(fmt=fmt, delete=delete, **more):
                    shutil.rmtree(self.disk), os.mkdir(self.disk)
                    film = f"{self.src}/film"
                    with open(film, "wb") as fh:
                        fh.write(os.urandom(2000))
                    o = archive.CreateOptions(fmt=fmt, volume_size="1200" if fmt == "tar" else "800", delete_after=delete, **more)
                    with mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                        job = Job("", lambda j: archive.create(j, [film], f"{self.disk}/film.{fmt}", o)).run_sync()
                    self.assertEqual((job.state, os.path.exists(film)), ("done", not delete), job.error)

    def test_a_volume_that_cannot_be_read(self):
        """Une seule erreur de lecture sur le .002 passait pour son absence : un volume posé sur trois, « réussi », et l'original
        supprimé ; de même s'il en manque un au milieu (rapport de Codex)."""
        for fmt, way in itertools.product(("7z", "zip", "gz"), ("erreur", "trou")):
            with self.subTest(fmt=fmt, way=way):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                film, real, find, on = f"{self.src}/film", os.stat, tools.find_volumes, []
                with open(film, "wb") as fh:
                    fh.write(os.urandom(1000))

                def stat_(path, *a, **kw):
                    if on and isinstance(path, str) and path.endswith(".002"):
                        on.clear()
                        raise OSError(errno.EIO, "illisible")
                    return real(path, *a, **kw)

                def volumes(first, way=way):
                    if way == "trou":
                        os.remove(first[:-1] + "2")
                    else:
                        on.append(1)
                    return find(first)
                o = archive.CreateOptions(fmt=fmt, volume_size="400", delete_after=True)
                with mock.patch.object(os, "stat", stat_), mock.patch.object(tools, "find_volumes", volumes), \
                        mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.create(j, [film], f"{self.disk}/film.{fmt}", o)).run_sync()
                self.assertEqual((job.state, os.path.exists(film)), ("failed", True))
                self.assertEqual([n for n in os.listdir(self.disk) if n.endswith(".001")], [])

    def test_numbered_file_of_someone_else(self):
        """Un vieux « sac.7z.004 », un « sac.z01 » à côté d'un ZIP ordinaire : jamais adoptés, jamais supprimés avec l'archive
        (rapport de Codex)."""
        for fmt in "7z", "zip", "gz":
            with self.subTest("créer", fmt=fmt):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                with open(f"{self.src}/film", "wb") as fh:
                    fh.write(os.urandom(1000))
                self.write(f"{self.disk}/sac.{fmt}.004", data="précieux")
                Job("", lambda j: archive.create(j, [f"{self.src}/film"], f"{self.disk}/sac.{fmt}",
                                                 archive.CreateOptions(fmt=fmt, volume_size="400"))).run_sync()
                self.assertIn(f"sac (2).{fmt}.001", os.listdir(self.disk))
                self.assertNotIn(f"sac.{fmt}.001", os.listdir(self.disk))
        film = f"{self.src}/film"

        def pack(*argv):
            subprocess.run([*argv, "film"], cwd=self.src, check=True, stdout=subprocess.DEVNULL)

        def cut(name):
            pack("gzip", "-k"), os.rename(film + ".gz", f"{self.src}/{name}")
            tools.split_file(Job("", None), f"{self.src}/{name}", 400, self.disk)
        # {nom ouvert : (de quoi le faire, l'intrus, tous les volumes partent-ils ?)}
        cases = {"sac.7z.001": (lambda: pack("7z", "a", "-v400", f"{self.disk}/sac.7z"), "sac.7z.004", True),
                 "sac.zip.001": (lambda: pack("7z", "a", "-v400", f"{self.disk}/sac.zip"), "sac.zip.004", True),
                 "sac.zip": (lambda: pack("7z", "a", f"{self.disk}/sac.zip"), "sac.z01", True),
                 "coupé.zip": (lambda: pack("zip", "-q", "-s", "64k", f"{self.disk}/coupé.zip"), "coupé.z03", True),
                 "sac.gz.001": (lambda: cut("sac.gz"), "sac.gz.004", False)}
        for name, (make, intruder, gone) in cases.items():
            for alone in False, True:
                with self.subTest(name, alone=alone):
                    shutil.rmtree(self.disk), os.mkdir(self.disk)
                    with open(film, "wb") as fh:
                        fh.write(os.urandom(150000 if name == "coupé.zip" else 1000))
                    make()
                    ours = set(os.listdir(self.disk))
                    if not alone:
                        self.assertNotIn(intruder, ours)
                        self.write(f"{self.disk}/{intruder}", data="précieux")
                    job = Job("", lambda j: archive.extract(j, f"{self.disk}/{name}", archive.ExtractOptions(
                        dest=f"{self.d}/sorti", delete_after=True))).run_sync()
                    self.assertIn(job.state, ("done", "failed") if not gone and not alone else ("done",), job.error)
                    left = set(os.listdir(self.disk))
                    self.assertEqual(left, (set() if gone or alone else ours) | (set() if alone else {intruder}))

    def test_volume_that_may_be_another(self):
        """Volumes de même taille : rien ne dit où la série finit. Vide, plein de zéros après un tar, ou autre flux gzip : jamais
        supprimé avec l'archive (rapport de Codex)."""
        film = f"{self.src}/film"
        for fmt, extra in (("7z", b""), ("zip", b""), ("tar", b""), ("gz", b""), ("tar", bytes(512)), ("gz", None)):
            with self.subTest(fmt=fmt, extra=extra and len(extra)):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                with open(film, "wb") as fh:
                    fh.write(os.urandom(1000))
                whole = f"{self.src}/sac.{fmt}"
                if fmt == "gz":
                    subprocess.run(["gzip", "-k", film], check=True), os.rename(film + ".gz", whole)
                else:
                    subprocess.run([*(["tar", "-cf", whole] if fmt == "tar" else ["7z", "a", whole]), "film"], cwd=self.src, check=True,
                                   stdout=subprocess.DEVNULL)
                size = os.path.getsize(whole)
                chunk = size // 2 if size % 2 == 0 else size
                tools.split_file(Job("", None), whole, chunk, self.disk)
                os.remove(whole)
                intruder = f"{self.disk}/sac.{fmt}.{len(os.listdir(self.disk)) + 1:03d}"
                with open(intruder, "wb") as fh:
                    fh.write(gzip.compress(b"autre") if extra is None else extra)
                Job("", lambda j: archive.extract(j, f"{self.disk}/sac.{fmt}.001", archive.ExtractOptions(
                    dest=f"{self.d}/sorti", delete_after=True))).run_sync()
                self.assertTrue(os.path.exists(intruder))

    def test_extracted_while_7zip_looks(self):
        """Pendant qu'on demande à 7-Zip quels volumes sont à elle, le document sorti disparaît, ou est coupé : l'archive partait quand
        même (rapport de Codex)."""
        for fmt, act in itertools.product(("7z", "zip"), (os.remove, lambda p: os.truncate(p, 7))):
            with self.subTest(fmt=fmt, act=act):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                with open(f"{self.src}/film", "wb") as fh:
                    fh.write(os.urandom(1000))
                subprocess.run(["7z", "a", "-v400", f"{self.disk}/sac.{fmt}", "film"], cwd=self.src, check=True, stdout=subprocess.DEVNULL)
                own, before = archive._own_volumes, sorted(os.listdir(self.disk))

                def looked(*a):
                    found = own(*a)
                    act(f"{self.d}/sorti/film")
                    return found
                shutil.rmtree(f"{self.d}/sorti", ignore_errors=True)
                with mock.patch.object(archive, "_own_volumes", looked):
                    job = Job("", lambda j: archive.extract(j, f"{self.disk}/sac.{fmt}.001", archive.ExtractOptions(
                        dest=f"{self.d}/sorti", subfolder="never", delete_after=True))).run_sync()
                self.assertEqual((job.state, sorted(os.listdir(self.disk))), ("failed", before))

    def test_last_byte_of_a_file_at_the_top(self):
        """Seul le dernier octet change, même taille, même date : vu dans un dossier, pas pour un fichier posé directement (rapport
        de Codex). Avant d'être rangé, ou après."""
        flush, note = fileops.flush_to_disk, archive._note_contents

        def touch(path, where=-1):
            s = os.stat(path)
            with open(path, "r+b") as fh:
                fh.seek(where, 2)
                fh.write(b"!")
            os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))
        for kind, gvfs, inside, when in itertools.product(("firm", "loose", "network"), (False, True), ("", "Lot/"), ("avant", "après", "jamais")):
            for where in (-1, -65536) if kind == "firm" and not gvfs else (-1,):     # ailleurs, seuls le début et la fin sont lus
                with self.subTest(kind=kind, gvfs=gvfs, inside=inside, when=when, where=where):
                    shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                    self.write(self.src, inside + "a", data="x" * (128 << 10))
                    subprocess.run(["tar", "-cf", f"{self.disk}/sac.tar", inside[:-1] or "a"], cwd=self.src, check=True)

                    def noted(job, o, tmp, *a):
                        note(job, o, tmp, *a)
                        if when == "avant":
                            touch(f"{tmp}/{inside}a", where)

                    def later(path):
                        flush(path)
                        if when == "après":
                            touch(f"{self.disk}/sorti/{inside}a", where)
                    with mock.patch.object(fsinfo, "trust", lambda _p, kind=kind: kind), \
                            mock.patch.object(fileops, "_trust", lambda _p, kind=kind: kind), mock.patch.object(fileops, "outwait", lambda *_a: None), \
                            mock.patch.object(fileops, "flush_to_disk", later), mock.patch.object(archive, "_note_contents", noted), \
                            mock.patch.object(fsinfo, "is_gvfs", lambda p: gvfs and p.startswith(self.disk)):
                        job = Job("", lambda j: (archive.extract(j, f"{self.disk}/sac.tar", archive.ExtractOptions(
                            dest=f"{self.disk}/sorti", subfolder="never", delete_after=True)), fileops.leave(j))).run_sync()
                    self.assertEqual((job.state, os.path.exists(f"{self.disk}/sac.tar")), ("done", False) if when == "jamais" else ("failed", True),
                                     job.error)

    def test_extracted_content_changed(self):
        """Le dossier extrait est bien le nôtre, mais un fichier dedans a été retiré, vidé ou remplacé pendant la mise sur le
        disque : l'archive en gardait le seul exemplaire (rapport de Codex). Un ajout ne la retient pas."""
        flush = fileops.flush_to_disk

        def rewritten(path):                     # SMB, Linux 7.0 : la date ne suit qu'une ou deux secondes plus tard
            s = os.stat(path)
            with open(path, "w") as fh:
                fh.write("X" * 1000)
            os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))
        ways = {"retiré": os.remove, "vidé": lambda p: os.truncate(p, 7), "remplacé": lambda p: self.swapped(p, size=1000),
                "réécrit, même date": lambda p: rewritten(p),
                "ajout": lambda p: self.write(p + " (neuf)", data="de plus"), "rien": lambda p: None}
        for (way, act), kind, (where, inside), gvfs in itertools.product(ways.items(), ("firm", "loose", "network"), (
                ("Lot", dict(subfolder="smart")), ("sac/Lot", dict(subfolder="always")),
                ("sorti/Lot", dict(subfolder="never", dest=f"{self.disk}/sorti"))), (False, True)):
            with self.subTest(way, kind=kind, where=where, gvfs=gvfs), mock.patch.object(fsinfo, "trust", lambda _p, kind=kind: kind), \
                    mock.patch.object(fileops, "_trust", lambda _p, kind=kind: kind), mock.patch.object(fileops, "outwait", lambda *_a: None):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                self.write(self.src, "Lot/sous/a", data="x" * 1000), self.write(self.src, "Lot/b", data="y")
                os.symlink("b", f"{self.src}/Lot/lien")
                subprocess.run(["tar", "-cf", f"{self.disk}/sac.tar", "Lot"], cwd=self.src, check=True)

                def later(path, act=act):
                    flush(path)
                    act(f"{self.disk}/{where}/sous/a")
                with mock.patch.object(fileops, "flush_to_disk", later), \
                        mock.patch.object(fsinfo, "is_gvfs", lambda p: gvfs and p.startswith(self.disk)):
                    job = Job("", lambda j: (archive.extract(j, f"{self.disk}/sac.tar", archive.ExtractOptions(
                        delete_after=True, **inside)), fileops.leave(j))).run_sync()
                gone = way in ("ajout", "rien")
                self.assertEqual((job.state, os.path.exists(f"{self.disk}/sac.tar")), ("done", False) if gone else ("failed", True),
                                 job.error)

    def extracted(self, kind="firm", gvfs=False, sent=False, patches=()):
        """Extrait Lot (sous/a, 1000 octets ; b ; vide/) d'un tar, puis le supprime. gvfs : disk est un partage de la barre latérale ;
        sent : fait ici, puis envoyé."""
        shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
        self.write(self.src, "Lot/sous/a", data="A" * 1000), self.write(self.src, "Lot/b", data="y"), os.mkdir(f"{self.src}/Lot/vide")
        subprocess.run(["tar", "-cf", f"{self.disk}/sac.tar", "Lot"], cwd=self.src, check=True)
        with contextlib.ExitStack() as mocks:
            for p in (mock.patch.object(fsinfo, "trust", lambda _p: kind), mock.patch.object(fileops, "_trust", lambda _p: kind),
                      mock.patch.object(fileops, "outwait", lambda *_a: None),
                      mock.patch.object(fileops, "throw", lambda _j, items: list(items)),        # support sans corbeille, où que l'on soit
                      mock.patch.object(fsinfo, "is_gvfs", lambda p: gvfs and p.startswith(self.disk)),
                      mock.patch.object(fsinfo, "answers_late", lambda p: sent and p.startswith(self.disk)), *patches):
                mocks.enter_context(p)
            job = Job("", lambda j: (archive.extract(j, f"{self.disk}/sac.tar", archive.ExtractOptions(delete_after=True)),
                                     fileops.leave(j))).run_sync()
        return job, os.path.exists(f"{self.disk}/sac.tar")

    def test_changed_while_dates_settle(self):
        """NAS : le contenu extrait est relevé, ses dates fixées, puis relevé encore ; réduit, disparu ou réécrit entre les deux, il
        passait pour bon, et l'archive partait (rapport de Codex)."""
        def rewritten(path):
            with open(path, "w") as fh:
                fh.write("X" * 1000)
        for way, act in {"réduit": lambda p: os.truncate(p, 7), "disparu": os.remove, "réécrit": rewritten, "rien": lambda _p: None,
                         "dossier": lambda p: shutil.rmtree(os.path.dirname(p)),
                         "dossier vide": lambda p: os.rmdir(os.path.dirname(os.path.dirname(p)) + "/vide")}.items():
            with self.subTest(way):
                settle, done = archive.settle_date, []

                def settling(path, act=act):
                    settle(path)
                    if path.endswith("/sous/a"):
                        done.append(act(path))
                job, kept = self.extracted("network", patches=[mock.patch.object(archive, "settle_date", settling)])
                self.assertEqual((job.state, kept, len(done)), ("done", False, 1) if way == "rien" else ("failed", True, 1), job.error)

    def test_server_keeps_other_bytes(self):
        """Extraction envoyée à un partage : mille A partis, mille X gardés là-bas, ou un dossier vide de moins ; seule la taille était
        regardée (rapport de Codex). Changé juste après l'envoi : pareil."""
        send, lost = fileops._Copier.send, fileops._Copier.lost_there

        def spoil(path, way):
            if way == "dossier vide":
                os.rmdir(os.path.dirname(os.path.dirname(path)) + "/vide")
            elif way != "rien":
                with open(path, "w") as fh:
                    fh.write("X" * way)
        for way, when in itertools.product((1000, 7, "dossier vide", "rien"), ("envoi", "après")):
            with self.subTest(way=way, when=when):
                dst = []

                def sending(copier, src, there, overwrite=False):
                    sent = send(copier, src, there, overwrite)
                    if there.endswith("/sous/a"):
                        dst.append(there)
                        if when == "envoi" and way != "dossier vide":
                            spoil(there, way)
                    return sent

                def looked(copier):
                    if when == "envoi" and way == "dossier vide":
                        spoil(dst[0], way)
                    missing = lost(copier)
                    if when == "après":
                        spoil(dst[0], way)
                    return missing
                job, kept = self.extracted("network", True, True, [mock.patch.object(fileops._Copier, "send", sending),
                                                                   mock.patch.object(fileops._Copier, "lost_there", looked)])
                self.assertTrue(dst)
                self.assertEqual((job.state, kept), ("done", False) if way == "rien" else ("failed", True), job.error)

    def test_folder_not_read_in_the_inventory(self):
        """Erreur de lecture d'un sous-dossier pendant l'inventaire : il était oublié, son contenu pouvait changer, et l'archive
        partait. Et un dossier vide disparu ne se voyait pas (rapport de Codex)."""
        scandir, note, flush = os.scandir, archive._note_contents, fileops.flush_to_disk
        for way, gvfs, kind in itertools.product(("illisible", "vide disparu", "rien"), (False, True), ("firm", "network")):
            with self.subTest(way, gvfs=gvfs, kind=kind):
                noting = []

                def scanning(path):
                    if noting and way == "illisible" and str(path).endswith("/sous"):
                        noting.clear()
                        raise OSError(errno.EIO, os.strerror(errno.EIO), path)
                    return scandir(path)

                def noted(*a):
                    noting.append(1)
                    note(*a)
                    noting.clear()

                def later(path):
                    flush(path)
                    if way == "vide disparu":
                        os.rmdir(f"{self.disk}/Lot/vide")
                    elif way == "illisible" and os.path.exists(f"{self.disk}/Lot/sous/a"):
                        os.truncate(f"{self.disk}/Lot/sous/a", 7)
                job, kept = self.extracted(kind, gvfs, patches=[mock.patch.object(os, "scandir", scanning), mock.patch.object(
                    archive, "_note_contents", noted), mock.patch.object(fileops, "flush_to_disk", later)])
                self.assertEqual((job.state, kept), ("done", False) if way == "rien" else ("failed", True), job.error)

    def test_archive_reread_against_the_originals(self):
        """Un octet abîmé dans l'archive avant que personne ne l'ait relevée. 7-Zip le voit dans un 7z ou un ZIP, jamais dans un TAR,
        qui n'a pas de somme de contrôle : les originaux partaient (rapport de Codex). Tous les formats, volumes ou pas."""
        mark, find = fileops.mark, tools.find_volumes
        for fmt, volume, damage in itertools.product(("7z", "zip", "tar", "wim", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "gz"), ("", "2048"),
                                                     (True, False)):
            if fmt == "wim" and volume or fmt == "tar.zst" and not shutil.which("zstd"):
                continue
            with self.subTest(fmt=fmt, volume=volume, damage=damage):
                source, done = self.archived(fmt), []

                def spoil(path, at):
                    if damage and not done:
                        with open(path, "r+b") as fh:
                            fh.seek(at)
                            byte = fh.read(1)
                            fh.seek(at)
                            fh.write(bytes([byte[0] ^ 1]))
                    done.append(path)

                def marked(path):                # juste avant son premier relevé ; d'une série, le deuxième
                    if not volume or fmt not in ("7z", "zip", "tar") and ".002" in path:
                        spoil(path, 0 if volume else 5000)
                    return mark(path)

                def volumes(first):
                    if fmt in ("7z", "zip", "tar"):
                        spoil(first[:-1] + "2", 0)
                    return find(first)
                name = fileops.work_name
                with mock.patch.object(fileops, "mark", marked), mock.patch.object(tools, "mark", marked), \
                        mock.patch.object(tools, "work_name", lambda p, *a, **k: name(p, *a, **k) + p[-4:]), \
                        mock.patch.object(tools, "find_volumes", volumes), mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.create(j, [source], f"{self.disk}/sac.{fmt}", archive.CreateOptions(
                        fmt=fmt, volume_size=volume, delete_after=True))).run_sync()
                self.assertTrue(done)
                self.assertEqual((job.state, os.path.exists(source), bool(os.listdir(self.disk))),
                                 ("failed", True, False) if damage else ("done", False, True), job.error)

    def archived(self, fmt):
        """De quoi faire une archive de ce format : src/Lot, ou src/Lot/gros."""
        shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
        self.write(self.src, "Lot/petit", data="a")
        with open(f"{self.src}/Lot/gros", "wb") as fh:
            fh.write(os.urandom(10000))
        os.symlink("petit", f"{self.src}/Lot/lien"), os.mkdir(f"{self.src}/Lot/vide")
        return f"{self.src}/Lot/gros" if fmt == "gz" else f"{self.src}/Lot"

    def test_another_valid_archive(self):
        """Une autre archive, valide, à la place de la nôtre avant son premier relevé : le document n'y est pas, il y est différent, ou
        le lien mène ailleurs. « 7z t » la trouvait bonne, et l'original partait (rapport de Codex)."""
        mark = fileops.mark
        ways = {"absent": lambda lot: os.remove(lot + "/petit"), "différent": lambda lot: self.write(lot + "/petit", data="X"),
                "dossier absent": lambda lot: os.rmdir(lot + "/vide"), "rien": lambda lot: None,
                "lien ailleurs": lambda lot: (os.remove(lot + "/lien"), os.symlink("gros!", lot + "/lien"))}
        for fmt, more, (way, act) in itertools.chain(itertools.product(("7z", "zip", "tar", "wim", "tar.gz"), ({},), ways.items()), itertools.product(
                ("7z", "zip"), ({"password": "a b"},), ways.items())):
            with self.subTest(fmt=fmt, way=way, **more):
                source, done = self.archived(fmt), []
                other = tempfile.mkdtemp(dir=self.d)
                shutil.copytree(source, other + "/Lot", symlinks=True)
                act(other + "/Lot")
                o = archive.CreateOptions(fmt=fmt, **more)
                made = Job("", lambda j: archive.create(j, [other + "/Lot"], f"{other}/x.{fmt}", o)).run_sync().result

                def marked(path):
                    if not done:
                        done.append(shutil.copyfile(made, path))
                    return mark(path)
                with mock.patch.object(fileops, "mark", marked), mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.create(j, [source], f"{self.disk}/sac.{fmt}", archive.CreateOptions(
                        fmt=fmt, delete_after=True, **more))).run_sync()
                self.assertTrue(done)
                self.assertEqual(os.path.exists(source + "/gros"), way != "rien", (job.state, job.error))

    def test_second_archive_changes_while_the_first_original_leaves(self):
        """« Chaque élément dans sa propre archive », sur un NAS : les deux archives étaient contrôlées ensemble, et la deuxième changeait
        pendant que le premier original partait (rapport de Codex). Une seule archive, deux originaux : pareil."""
        for each, unsure, change in itertools.product((True, False), (True, False), (True, False)):
            with self.subTest(each=each, unsure=unsure, change=change):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                names = [self.src + "/a.txt", self.src + "/b.txt"]
                for p in names:
                    self.write(p, data="x" * 1000)
                left, remove, o = [], os.remove, archive.CreateOptions(fmt="zip", delete_after=True)

                def removing(path, **kw):
                    remove(path, **kw)
                    if path in names:
                        left.append(path)
                        for other in os.listdir(self.disk) if change else ():
                            if not each or other[0] != os.path.basename(path)[0]:
                                os.truncate(f"{self.disk}/{other}", 7)

                def work(j):
                    archive.create_each(j, names, self.disk, o) if each else archive.create(j, names, self.disk + "/s.zip", o)
                    fileops.leave(j)
                with mock.patch.object(fileops, "throw", lambda _j, items: list(items)), mock.patch.object(os, "remove", removing), \
                        mock.patch.object(fileops, "outwait", lambda *_a: None), mock.patch.object(fsinfo, "unsure", lambda _p: unsure):
                    job = Job("", work).run_sync()
                if each and not unsure:              # l'une après l'autre : la deuxième n'est pas encore faite
                    continue
                self.assertEqual(len([p for p in names if os.path.exists(p)]), change, (job.state, job.error))
                self.assertEqual(job.state, "failed" if change else "done")
                self.assertEqual([p for p, _uri in fileops.trail(job).thrown], left)

    def test_both_readings_cut_short(self):
        """L'archive n'a que les 300 premiers octets, et la relecture de l'original s'arrête aussi à 300 : ils se donnaient raison (rapport de
        Codex)."""
        mark, reading = fileops.mark, fsinfo.reading
        for fmt in "zip", "7z", "wim", "tar", "tar.gz", "gz":
            with self.subTest(fmt=fmt):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                doc, short = self.src + "/doc", tempfile.mkdtemp(dir=self.d) + "/doc"
                self.write(doc, data="A" * 1000), self.write(short, data="A" * 300)
                made = Job("", lambda j: archive.create(j, [short], f"{short}.{fmt}", archive.CreateOptions(fmt=fmt))).run_sync().result
                done = []

                def marked(path):
                    if not done:
                        done.append(shutil.copyfile(made, path))
                    return mark(path)
                with mock.patch.object(fileops, "mark", marked), mock.patch.object(fileops, "throw", lambda _j, items: list(items)), \
                        mock.patch.object(fsinfo, "reading", lambda p: reading(short if p == doc and done else p)):
                    job = Job("", lambda j: archive.create(j, [doc], f"{self.disk}/s.{fmt}", archive.CreateOptions(
                        fmt=fmt, delete_after=True))).run_sync()
                self.assertTrue(done)
                self.assertTrue(os.path.exists(doc), job.state)

    def test_hard_links_that_lead_nowhere(self):
        """Un TAR où deux liens physiques se renvoient l'un à l'autre, sans aucune donnée (rapport de Codex)."""
        mark = fileops.mark
        for way in "en rond", "vers lui-même", "avant son fichier", "bon":
            with self.subTest(way):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                self.write(self.src, "Lot/a", data="A" * 1000), os.link(self.src + "/Lot/a", self.src + "/Lot/b")
                other, done = self.d + "/autre.tar", []
                with tarfile.open(other, "w") as tar:
                    tar.add(self.src + "/Lot", "Lot", recursive=False)
                    for name, to in {"en rond": ("ab", "ba"), "vers lui-même": ("aa", "bb"), "avant son fichier": ("ba", ("a", "")),
                                     "bon": (("a", ""), "ba")}[way]:
                        info = tarfile.TarInfo("Lot/" + name)
                        if to:
                            info.type, info.linkname = tarfile.LNKTYPE, "Lot/" + to
                        else:
                            info.size = 1000
                        tar.addfile(info, None if to else io.BytesIO(b"A" * 1000))

                def marked(path):
                    if not done:
                        done.append(shutil.copyfile(other, path))
                    return mark(path)
                with mock.patch.object(fileops, "mark", marked), mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.create(j, [self.src + "/Lot"], self.disk + "/s.tar", archive.CreateOptions(
                        fmt="tar", delete_after=True))).run_sync()
                self.assertEqual(os.path.exists(self.src + "/Lot/a"), way != "bon", (job.state, job.error))

    def test_extracted_file_damaged_before_it_is_noted(self):
        """Changé entre la fin de 7-Zip et notre premier relevé : comparé aux empreintes de l'archive (piste de Codex)."""
        def rewritten(lot, name="gros"):
            with open(f"{lot}/{name}", "r+b") as fh:
                fh.seek(5000), fh.write(b"abc")
        ways = {"réécrit": rewritten, "coupé": lambda lot: os.truncate(lot + "/gros", 7), "absent": lambda lot: os.remove(lot + "/gros"),
                "dossier absent": lambda lot: os.rmdir(lot + "/vide"), "lien absent": lambda lot: os.remove(lot + "/lien"),
                "lien ailleurs": lambda lot: (os.remove(lot + "/lien"), os.symlink("autre", lot + "/lien")), "rien": lambda _lot: None}
        raw = archive._extract_raw
        for (fmt, more), (way, act), sent in itertools.product((("7z", {}), ("zip", {}), ("zip", {"password": "a b"}), ("wim", {}), ("tar", {}),
                                                                ("tar.gz", {}), ("tar", {"volume_size": "4000"}), ("iso", {})), ways.items(), (False, True)):
            if fmt == "iso" and not shutil.which("genisoimage"):
                continue
            with self.subTest(fmt=fmt, way=way, sent=sent, **more):
                source, sac = self.archived(fmt), f"{self.disk}/sac.{fmt}"
                if fmt == "iso":
                    subprocess.run(["genisoimage", "-quiet", "-R", "-graft-points", "-o", sac, "Lot=" + source], check=True)
                else:
                    sac = Job("", lambda j: archive.create(j, [source], sac, archive.CreateOptions(fmt=fmt, **more))).run_sync().result
                sac += ".001" * ("volume_size" in more)

                def extracting(job, arch, det, o, dest):
                    raw(job, arch, det, o, dest)
                    act(dest + "/Lot")
                with mock.patch.object(archive, "_extract_raw", extracting), mock.patch.object(fileops, "throw", lambda _j, i: list(i)), \
                        mock.patch.object(fileops, "outwait", lambda *_a: None), mock.patch.object(
                            fsinfo, "is_gvfs", lambda p: sent and p.startswith(self.disk)), mock.patch.object(
                            fsinfo, "answers_late", lambda p: sent and p.startswith(self.disk)):
                    job = Job("", lambda j: (archive.extract(j, sac, archive.ExtractOptions(
                        delete_after=True, password=more.get("password", ""))), fileops.leave(j))).run_sync()
                self.assertEqual((job.state, os.path.exists(sac), bool(getattr(job, "archive_doubt", ""))),
                                 ("done", way != "rien", way != "rien"), job.error)

    def test_unreadable_file_covers_a_damaged_one(self):
        """Deux fichiers de même taille : l'un devenu illisible, l'autre retouché. Le premier faisait passer le second (rapport de Codex)."""
        raw, reading = archive._extract_raw, fsinfo.reading
        for fmt in "7z", "zip", "wim", "tar", "tar.gz":
            with self.subTest(fmt):
                source, sac = self.archived(fmt), f"{self.disk}/sac.{fmt}"
                self.write(source, "un", data="A" * 500), self.write(source, "deux", data="B" * 500)
                Job("", lambda j: archive.create(j, [source], sac, archive.CreateOptions(fmt=fmt))).run_sync()

                def extracting(job, arch, det, o, dest):
                    raw(job, arch, det, o, dest)
                    self.write(dest, "Lot/deux", data="X" * 500)

                def refused(path):
                    if path.endswith("/Lot/un"):
                        raise PermissionError(errno.EACCES, "refusé", path)
                    return reading(path)
                with mock.patch.object(archive, "_extract_raw", extracting), mock.patch.object(fsinfo, "reading", refused), \
                        mock.patch.object(fileops, "throw", lambda _j, i: list(i)):
                    job = Job("", lambda j: archive.extract(j, sac, archive.ExtractOptions(delete_after=True))).run_sync()
                self.assertEqual((job.state, os.path.exists(sac)), ("done", True), job.error)

    def test_split_part_damaged_before_it_is_noted(self):
        """Découper, et retirer l'original, ou noter son SHA-256 : un octet abîmé dans un volume avant son premier relevé (rapport de
        Codex). Les volumes, relus, doivent rendre l'original."""
        mark = tools.mark
        for remove, sha, damage in itertools.product((True, False), (True, False), (True, False)):
            with self.subTest(remove=remove, sha=sha, damage=damage):
                film, seen = self.archived("gz"), []

                def marked(path):
                    seen.append(path)
                    if damage and len(seen) == 2:
                        with open(path, "r+b") as fh:
                            fh.write(b"abc")
                    return mark(path)
                with mock.patch.object(tools, "mark", marked):
                    job = Job("", lambda j: tools.split_file(j, film, 4000, self.disk, remove_original=remove, write_hash=sha)).run_sync()
                bad = damage and (remove or sha)
                self.assertEqual((job.state, os.path.exists(film), len(os.listdir(self.disk))),
                                 ("failed", True, 0) if bad else ("done", not remove, 3 + sha), job.error)

    def test_unreadable_between_the_two_looks(self):
        """NAS : réécrit, puis rendu illisible entre les deux relevés ; plus d'empreintes à comparer, et l'archive partait (rapport de
        Codex). Illisible dès sa sortie de l'archive : ce n'est la faute de personne."""
        mark, settle = fileops.mark, archive.settle_date
        for way in "entre-temps", "dès le début":
            with self.subTest(way):
                closed = [1] if way == "dès le début" else []

                def settling(path):
                    settle(path)
                    if path.endswith("/sous/a") and not closed:
                        with open(path, "w") as fh:
                            fh.write("X" * 1000)
                        closed.append(1)

                def marked(path):
                    if closed and path.endswith("/sous/a"):
                        raise PermissionError(errno.EACCES, "refusé", path)
                    return mark(path)
                job, kept = self.extracted("network", patches=[mock.patch.object(archive, "settle_date", settling),
                                                               mock.patch.object(fileops, "mark", marked)])
                self.assertEqual((job.state, kept), ("done", False) if closed and way == "dès le début" else ("failed", True), job.error)

    def test_empty_folder_gone_while_the_server_writes(self):
        """Les deux minutes laissées au serveur : un dossier vide y disparaît, seuls les fichiers étaient relus (rapport de Codex)."""
        for way, sent in itertools.product(("vide", "fichier", "rien"), (False, True)):
            with self.subTest(way, sent=sent):
                def waiting(_job, way=way):
                    if way == "vide":
                        os.rmdir(f"{self.disk}/Lot/vide")
                    elif way == "fichier":
                        os.truncate(f"{self.disk}/Lot/sous/a", 7)
                job, kept = self.extracted("network", True, sent, [mock.patch.object(fileops, "outwait", waiting),
                                                                   mock.patch.object(fsinfo, "unsure", lambda _p: True)])
                self.assertEqual((job.state, kept), ("done", False) if way == "rien" else ("failed", True), job.error)

    def test_extracted_folder_replaced(self):
        """Extraire, puis supprimer l'archive : ce qu'on en a sorti a disparu, ou un autre en a pris le nom, avant qu'elle parte."""
        flush = fileops.flush_to_disk
        for way in "autre", "parti", "rien":
            with self.subTest(way):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                self.write(self.src, "Lot/a", data="x" * 1000), self.write(self.src, "Lot/b", data="y")
                sac, lot = f"{self.disk}/sac.tar", f"{self.disk}/Lot"
                subprocess.run(["tar", "-cf", sac, "Lot"], cwd=self.src, check=True)

                def later(path, way=way):
                    flush(path)
                    if way != "rien":
                        os.rename(lot, f"{self.src}/ailleurs")
                    if way == "autre":
                        self.write(lot, "c", data="un autre")
                with mock.patch.object(fileops, "flush_to_disk", later):
                    job = Job("", lambda j: archive.extract(j, sac, archive.ExtractOptions(delete_after=True))).run_sync()
                self.assertEqual((job.state, os.path.exists(sac)), ("done", False) if way == "rien" else ("failed", True))

    def test_split_volume_replaced(self):
        """Découper, puis retirer l'original : un volume remplacé, pendant ou juste après son écriture, sur chaque sorte de
        support. Et « Annuler » n'emporte que les nôtres."""
        for kind, cancel, size, last in itertools.product(("firm", "loose", "network"), (False, True), (7, 400), (True, False)):
            with self.subTest(kind=kind, cancel=cancel, size=size, remove=last), mock.patch.object(fsinfo, "trust", lambda p, kind=kind: kind):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                film, seen = self.write(self.src, "film", data="x" * 1000), []

                def progress(*_a):
                    first = [n for n in os.listdir(self.disk) if n == "film.001"]
                    if first and not seen:
                        seen.append(1)
                        self.swapped(f"{self.disk}/film.001", size=size)
                        if cancel:
                            job.cancel()
                job = Job("", lambda j: tools.split_file(j, film, 400, self.disk, remove_original=last))
                job.progress = progress
                job.run_sync()
                self.assertTrue(seen)
                self.assertEqual((job.state, os.path.exists(film)), ("cancelled" if cancel else "failed", True))
                self.assertEqual(self.read(f"{self.disk}/film.001"), "A" * size)
                if cancel:
                    self.assertEqual(os.listdir(self.disk), ["film.001"])

    def test_link_in_place_of_our_copy(self):
        """Pendant l'envoi, un lien prend la place de notre copie cachée : relu à travers lui, son contenu était le bon. Il prenait
        alors celle du document ; vers l'original lui-même, « film → film » (rapport de Codex, qui y tenait)."""
        film, send = f"{self.disk}/film", fileops._Copier.send
        for size, loop, device in itertools.product((0, 1000), (False, True), (False, True)):
            def link(copier, src, dst, overwrite=False):
                sent = send(copier, src, dst, overwrite)
                if dst.startswith(self.disk):
                    os.remove(dst)
                    os.symlink(film if loop else f"{self.src}/ailleurs", dst)
                return sent
            with self.subTest(size=size, loop=loop, device=device), mock.patch.object(fsinfo, "is_gvfs", lambda p: p.startswith(self.disk)), \
                    mock.patch.object(fsinfo, "alone", lambda _p: contextlib.nullcontext(True)):
                name = film + " neuf" * device                    # là, sous le vrai nom, comme sur un téléphone
                self.write(film, data="b" * size), self.write(self.src, "ailleurs", data="b" * size)
                tmp, original = fileops.work_copy(film, "essai"), engine.Original.read(film)
                with mock.patch.object(fileops._Copier, "send", link), self.assertRaises(OSError), \
                        mock.patch.object(fsinfo, "copies_by_gio", lambda _p, device=device: device):
                    fileops.pose(tmp, name) if device else fileops.swap_in(tmp, original, film)
                self.assertFalse(os.path.islink(film))
                self.assertEqual((self.read(film), self.read(tmp)), ("b" * size, "b" * size))
                if device:
                    os.remove(name)

    def test_refused_sending_spares_what_took_our_place(self):
        """Le document d'un autre prend la place de notre copie cachée, ou de l'envoi en cours : l'original était sauvé, mais lui
        était supprimé (rapport de Codex). Un morceau à nous, lui, part."""
        film, send = f"{self.disk}/film", fileops._Copier.send
        for what in "autre", "autre, aussi long", "aussi long, terminé", "morceau", "vide":
            def cut(copier, src, dst, overwrite=False):
                sent = send(copier, src, dst, overwrite)
                if dst.startswith(self.disk):
                    text = {"autre": "A" * 7, "autre, aussi long": "A" * 1000, "aussi long, terminé": "X" * 1000, "morceau": "b" * 300, "vide": ""}[what]
                    self.write(dst, data=text)
                    if what == "autre, aussi long":                         # seule une annulation, ensuite, s'en prenait à lui
                        raise fileops.Cancelled
                return sent
            with self.subTest(what), mock.patch.object(fsinfo, "is_gvfs", lambda p: p.startswith(self.disk)), \
                    mock.patch.object(fsinfo, "alone", lambda _p: contextlib.nullcontext(True)):
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                self.write(film, data="a" * 900)
                tmp, original = fileops.work_copy(film, "essai"), engine.Original.read(film)
                self.write(tmp, data="b" * 1000)
                with mock.patch.object(fileops._Copier, "send", cut), self.assertRaises((OSError, fileops.Cancelled)):
                    fileops.swap_in(tmp, original, film)
                others = [self.read(self.disk, n) for n in os.listdir(self.disk) if n != "film"]
                self.assertEqual((self.read(film), len(others)), ("a" * 900, int("a" in what[:2])))

    def test_piece_of_unknown_size(self):
        """Certains services ne disent pas la taille : elle valait zéro, et le document qui avait pris la place de notre envoi
        interrompu était supprimé sans avoir été lu ; ou juste après l'avoir été (rapport de Codex)."""
        src, there, ends = self.write(self.src, "film", data="b" * 1000), f"{self.disk}/film", fileops.ends

        def unsaid(info):
            return state(info)[:1] + (0,) + state(info)[2:]
        state = fileops.gio_state
        for text, unknown, gone in (("A" * 155, True, False), ("b" * 155, True, True), ("", True, True), ("", False, True),
                                    ("b" * 300, False, True), ("b" * 299 + "A", False, False)):
            with self.subTest(text[-5:], unknown=unknown), mock.patch.object(fileops, "gio_state", unsaid if unknown else state):
                self.write(there, data=text)
                self.assertEqual(fileops.retract(fileops._gio(src), fileops._gio(there)), gone)
                self.assertEqual(os.path.exists(there), not gone)
        self.write(there, data="b" * 300)

        def then(f, size, cancel):
            seen = ends(f, size, cancel)
            if f.get_path() == there:
                self.swapped(there)
            return seen
        with mock.patch.object(fileops, "ends", then):
            self.assertFalse(fileops.retract(fileops._gio(src), fileops._gio(there)))
        self.assertEqual(self.read(there), "A" * 7)

    def test_extracted_then_cut_there(self):
        """Extraction envoyée vers un partage qui n'en garde qu'une partie : l'archive serait supprimée après."""
        self.write(f"{self.src}/Lot/a", data="x" * 1000), self.write(f"{self.src}/Lot/b", data="x" * 1000)
        send = fileops._Copier.send

        def cut(copier, src, dst, overwrite=False):
            sent = send(copier, src, dst, overwrite)
            if dst.endswith("/a"):
                os.truncate(dst, 300)
            return sent
        with mock.patch.object(fsinfo, "is_gvfs", lambda p: p.startswith(self.disk)), \
                mock.patch.object(fileops._Copier, "send", cut):
            job = Job("", lambda j: fileops.transfer(j, [f"{self.src}/Lot"], self.disk, lambda _c: ("skip", True), ours=True)).run_sync()
        self.assertEqual([p for p, _why in job.result.errors], [f"{self.src}/Lot/a"])

    def test_every_reader_reads_to_the_end(self):
        """Un support en panne s'arrête à 300 octets sur 1000, puis « c'est fini », sans erreur. Tout ce qu'on lit pour remplacer
        un fichier, en supprimer un, ou dire que deux sont pareils : F8, la version gardée pour Ctrl+Z, une liste de lecture, les
        signets, un découpage dont l'original part, son recollage, les doublons… (rapport de Codex, et ses cousins)."""
        doc, twin, real = f"{self.src}/doc.txt", f"{self.src}/double.txt", open
        text = "chat\n" + "x" * 995

        class Half(io.FileIO):
            def readinto(self, into):
                n = min(len(into), max(300 - self.tell(), 0))
                return super().readinto(memoryview(into)[:n]) if n else 0

            def readall(self):
                return b"".join(iter(lambda: self.read(4096), b""))

            def read(self, size=-1):
                return super().read(max(300 - self.tell(), 0) if size < 0 else min(size, max(300 - self.tell(), 0)))

        def half(path, mode="r", *a, **kw):
            return io.BufferedReader(Half(path)) if path in (doc, twin, doc + ".002") and mode == "rb" else real(path, mode, *a, **kw)
        q = search.Query("chat", self.src)

        def f8():
            _n, files, errors = search.apply_replace(q, {doc: {1: "chat"}}, "lion", False)
            self.assertEqual((files, len(errors)), (0, 1))
            raise errors[0] if isinstance(errors[0], OSError) else OSError()

        def kept():
            with mock.patch.object(os, "link", mock.Mock(side_effect=OSError(errno.EXDEV, ""))):
                self.assertIsNone(versions.Backups("essai").keep(doc))
            raise OSError
        ways = {"F8": f8, "Ctrl+Z": kept, "liste": lambda: playlist.append(Job("", None), doc, [f"{self.src}/a.mp3"]),
                "signets": lambda: bookmarks.load(doc, for_update=True),
                "découpage": lambda: tools.split_file(Job("", None), doc, 400, self.disk, remove_original=True),
                "recollage": lambda: tools.join_files(Job("", None), doc + ".001"),
                "doublons": lambda: tools.find_duplicates(Job("", None), [self.src]),
                "comparer": lambda: tools.compare_files(Job("", None), doc, twin),
                "dossiers": lambda: tools.compare_folders(Job("", None), self.src, self.src),
                "empreinte": lambda: tools.hash_files(Job("", None), [doc], ["SHA-256"]),
                "compression": lambda: engine.relay(Job("", None), half(doc, mode="rb"), io.BytesIO(), 1000),
                "modèle": lambda: fileops.make_file(self.disk, "neuf", doc)}
        for way, act in ways.items():
            with self.subTest(way):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
                self.write(doc, data=text), self.write(twin, data=text[:-1] + "y")
                if way == "recollage":
                    os.rename(doc, doc + ".001"), os.rename(twin, doc + ".002")
                    half_of = doc + ".001"
                else:
                    half_of = doc
                with mock.patch("builtins.open", half), self.assertRaises(OSError), \
                        mock.patch.object(fsinfo, "reading", lambda p: half(p, mode="rb")):
                    act()
                self.assertEqual(self.read(half_of), text)
                self.assertFalse(os.path.exists(doc) and way == "recollage")

    def test_folder_for_a_moment(self):
        """Un dossier prend la place de notre copie cachée pendant qu'on la regarde : il reste, l'original aussi, et le reste du lot
        arrive. Un dossier n'a pas de taille : la demander arrêtait tout (rapport de Codex)."""
        for name in "ab":
            self.write(f"{self.src}/Lot/{name}")
        state, spots = gioops._state, []

        def look(path, trust, *more):
            if "odysseus-" in path and not spots:
                spots.append(path)
                os.remove(path), os.mkdir(path)
            return state(path, trust, *more)
        with mock.patch.object(gioops, "_state", look):
            job = Job("", lambda j: gioops.transfer(j, [f"{self.src}/Lot"], self.disk)).run_sync()
        self.assertEqual((job.state, len(job.result.errors), os.path.isdir(spots[0])), ("done", 1, True), job.error)
        self.assertEqual(len(os.listdir(f"{self.disk}/Lot")), 2, "l'autre fichier, et le dossier de l'intrus")

    def test_hidden_name_taken(self):
        """Notre nom caché est déjà pris, ou un autre y met son fichier pendant l'envoi : le sien n'est ni retiré, ni pris pour
        notre copie, et garde ses droits et sa date (rapports de Codex : 0600 devenait 0644, lisible par tous). Même si la source
        disparaît, ou si l'on annule, avant le premier octet. Par toutes les voies qui créent sous un nom caché."""
        size, note, theirs, spots = 300_000, unfinished.note, "à un autre", []
        film, there = f"{self.src}/film", f"{self.disk}/film"

        def move(module, *more, name="film"):
            return Job("", lambda j: module.transfer(j, [f"{self.src}/{name}"], self.disk, *more, True)).run_sync()

        def late():
            with mock.patch.object(fsinfo, "answers_late", lambda _p: True):
                move(fileops, lambda _c: ("skip", True))

        def replace(name="film"):
            self.write(there, data="ancien"), self.write(f"{self.src}/Lot/a"), self.write(f"{self.disk}/Lot/a")
            move(fileops, lambda _c: ("replace", True), name=name)
        ways = {**dict.fromkeys(("gio", "gio, pendant", "gio, source partie", "gio, annulé"), lambda: move(gioops)),
                "copie, pendant": lambda: move(fileops, lambda _c: ("skip", True)), "tardif": late, "remplacer": replace,
                "remplacer un dossier": lambda: replace("Lot"), "Ctrl+Z": lambda: fileops.move_new(film, there),
                "outil": lambda: fileops.work_copy(film, "essai")}
        for (way, act), folder in itertools.product(ways.items(), (False, True)):
            with self.subTest(way, folder=folder):
                shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.src), os.mkdir(self.disk)
                spots.clear()
                with open(film, "wb") as fh:
                    fh.write(ours := os.urandom(size))

                def put(folder=folder):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(spots[0])
                    self.write(f"{spots[0]}/doc" if folder else spots[0], data=theirs)
                    os.chmod(spots[0], 0o700 if folder else 0o600)
                    os.utime(spots[0], (10**9, 10**9))

                def noted(tmp, *args, way=way, **more):
                    if not spots and "odysseus-" in tmp:
                        spots.append(tmp)
                        way.endswith("pendant") or put()
                        if way == "gio, source partie":
                            os.rename(film, film + " ailleurs")
                    return note(tmp, *args, **more)
                step, tick, done = gioops._Progress.step, fileops._Copier.tick, []

                def at_the_end(prog, label, current=0, way=way, step=step, done=done):
                    step(prog, label, current)
                    if way == "gio, pendant" and current == size and not done:
                        done.append(put())

                def ticks(copier, way=way, tick=tick, done=done):
                    tick(copier)
                    if way == "copie, pendant" and spots and copier.done >= size and not done:
                        done.append(put())
                real = gioops.interruption

                def interruption(job, way=way, real=real):
                    if way == "gio, annulé":
                        job.on_cancel(lambda: None)
                        (cancel := Gio.Cancellable()).cancel()
                        return cancel
                    return real(job)
                with mock.patch.object(unfinished, "note", noted), mock.patch.object(gioops._Progress, "step", at_the_end), \
                        mock.patch.object(fileops._Copier, "tick", ticks), contextlib.suppress(OSError), \
                        mock.patch.object(gioops, "interruption", interruption):
                    act()
                kept = os.lstat(spots[0])
                self.assertEqual((oct(kept.st_mode & 0o7777), kept.st_mtime), ("0o700" if folder else "0o600", 10**9))
                self.assertEqual(self.read(f"{spots[0]}/doc" if folder else spots[0]), theirs)
                held = []
                for p in film, film + " ailleurs", there:
                    with contextlib.suppress(FileNotFoundError), open(p, "rb") as fh:
                        held.append(fh.read())
                self.assertIn(ours, held)

    def test_no_time_to_read_again(self):
        """Gros volumes : passé le délai, une clé ou un NAS se contentent de la taille et de la date exacte relevées en
        posant la copie ; un téléphone n'en donne pas de sûres, la copie y reste, et c'est dit."""
        cases = [*itertools.product(("disque", "clé", "NAS", "téléphone"),
                                    ("", "même taille", "même taille, date à la seconde")),
                 ("disque", "même taille, même date")]        # là, l'état prouve que quelqu'un y a touché
        for kind, changed in cases:
            with self.subTest(kind=kind, changed=changed):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                self.fill(), os.mkdir(self.disk)
                for root, _dirs, files in os.walk(self.src):
                    for n in files:
                        if not os.path.islink(os.path.join(root, n)):
                            os.utime(os.path.join(root, n), (1e9, 1e9 + 0.25))

                def change():
                    copies = [p for p, c in self.content(self.disk).items() if c and "->" not in c]
                    for p in copies:           # droits d'une clé FAT, date qu'un téléphone met lui-même
                        if kind != "disque":
                            os.chmod(self.disk + p, 0o777)
                        if kind == "téléphone":
                            os.utime(self.disk + p)
                    if changed:
                        time.sleep(0.005)
                        self.alter(self.disk + copies[0], changed)
                with self.support(kind), self.too_late():
                    job = self.stop(self.disk, ["Photos"], 4, change)
                left = [p for p, c in self.content(self.disk).items() if c is not None and "->" not in c]
                self.assertEqual((job.state, len(left)), ("cancelled", 3 if kind == "téléphone" else len(changed[:1])))
                self.assertEqual(sorted(self.disk + p for p in left), sorted(
                    p for p, _m in job.partial.errors if not os.path.islink(p)))

    def test_support_gone(self):
        """Clé passée en lecture seule pendant le retrait : une erreur, pas une par fichier."""
        self.fill()

        def remove(path):
            raise OSError(errno.EROFS, os.strerror(errno.EROFS))
        with mock.patch.object(fileops.os, "remove", remove):
            job = self.stop(self.disk, ["Photos"], 5)
        self.assertEqual((job.state, len(self.content(self.disk)) > 4), ("cancelled", True))
        self.assertEqual([p for p, _m in job.partial.errors], [self.disk + "/Photos"])

    @contextlib.contextmanager
    def ordinary_user(self):
        """Des dossiers à un utilisateur ordinaire : root passe outre la lecture seule."""
        uid = os.geteuid()
        if uid == 0:
            try:
                os.seteuid(65534)
            except OSError:
                self.skipTest("impossible de quitter root")
        try:
            self.src, self.disk = tempfile.mkdtemp(), tempfile.mkdtemp(dir=os.path.dirname(self.disk))
            yield
        finally:
            os.seteuid(uid)
            for top in (self.src, self.disk):
                for root, _dirs, _files in os.walk(top):
                    os.chmod(root, 0o700)
                self.addCleanup(shutil.rmtree, top, True)

    def test_read_only_folders(self):
        """Dossiers en lecture seule (copiés d'un CD) : la copie a déjà reçu leurs droits, elle est retirée quand même —
        cachée ou non. Ce qui y reste garde ces droits."""
        for where in ("autre disque", "fusion", "remplacer", "modifiée"):
            with self.subTest(where=where), self.ordinary_user():
                for n in "ABCD":
                    self.write(self.src, "Photos", n, "document", data=n)
                    os.chmod(f"{self.src}/Photos/{n}", 0o500)
                if where in ("fusion", "remplacer"):
                    self.write(self.disk, "Photos", "à moi")
                before = self.content(self.src), self.content(self.disk)

                def change():
                    if where == "modifiée":
                        got.append(next(p for p, c in self.content(self.disk).items() if c))
                        self.write(self.disk + got[0], data="V2")
                got: list = []
                with mock.patch.object(fileops, "_retire", lambda place: False):
                    job = self.stop(self.disk, ["Photos"], 3, change,
                                    answers=("replace" if where == "remplacer" else "merge", "skip"))
                self.assertEqual((job.state, job.error, self.content(self.src)), ("cancelled", "", before[0]))
                if where == "modifiée":
                    self.assertEqual({p: c for p, c in self.content(self.disk).items() if c}, {got[0]: "V2"})
                    self.assertEqual([p for p, _m in job.partial.errors], [self.disk + got[0]])
                    mode = os.stat(os.path.dirname(self.disk + got[0])).st_mode
                    self.assertEqual(stat.S_IMODE(mode), 0o500)
                else:
                    self.assertEqual((self.content(self.disk), job.partial.errors), (before[1], []))

    def test_read_only_folder_moved(self):
        """Déplacement mené à terme : ce qui est dans un dossier en lecture seule reste à la source, signalé un par un ;
        le reste est parti. Avant : tout restait, pour une seule erreur."""
        with self.ordinary_user():
            for n in ("ouvert/a", "fermé/b", "fermé/c", "z"):
                self.write(self.src, "Photos", n, data=n)
            os.chmod(self.src + "/Photos/fermé", 0o500)
            job = Job("t", lambda j: fileops.transfer(j, [self.src + "/Photos"], self.disk, None, move=True)).run_sync()
            self.assertEqual(job.state, "done", job.error)
            self.assertEqual(sorted(self.content(self.src)), ["/Photos", "/Photos/fermé", "/Photos/fermé/b",
                                                              "/Photos/fermé/c"])
            self.assertEqual(sorted(p for p, _m in job.result.errors),
                             [self.src + "/Photos/fermé/b", self.src + "/Photos/fermé/c"])
            self.assertEqual(len(self.content(self.disk)), 7)

    def test_replaced_for_good_keeps_the_new_one(self):
        """Support sans corbeille : l'ancien est perdu, la copie qui l'a remplacé ne laisse pas une place vide."""
        for by_question in (False, True):
            with self.subTest(by_question=by_question):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                self.fill(), os.mkdir(self.disk)
                before = self.content(self.src)
                for n in self.NAMES:           # tous : on ne sait pas dans quel ordre un dossier est lu
                    self.write(self.disk, n, data="ancien")
                with mock.patch.object(fileops, "_retire", lambda place: False):
                    job = self.stop(self.disk, ["Photos"], 3, answers=("merge", "replace"), by_question=by_question)
                self.assertEqual((job.state, self.content(self.src)), ("cancelled", before))
                there = self.content(self.disk)
                self.assertEqual({there["/" + n] for n in self.NAMES} - {"ancien"} - set(self.NAMES), set())
                new = [self.disk + "/" + n for n in self.NAMES if there["/" + n] != "ancien"]
                self.assertEqual((len(new), sorted(p for p, _m in job.partial.errors)), (2, sorted(new)))

    def test_twins_without_trash(self):
        """Deux dossiers homonymes versés ensemble, « Remplacer », le second arrêté en route : ce qu'il avait remplacé
        n'était qu'un double (l'original du premier est toujours là), rien n'en reste."""
        names = ("A/P/a", "A/P/x", "A/P/y", "B/P/b", "B/P/x", "B/P/y", "B/P/z/c", "B/P/z/d")
        for at in range(4, len(names) + 1):      # x et y : au dernier fichier, l'un des deux au moins a été remplacé
            shutil.rmtree(self.src), shutil.rmtree(self.disk), os.mkdir(self.disk)
            for n in names:
                self.write("src", n, data=n)
            second = self.content(self.src + "/B")
            with self.subTest(at=at), mock.patch.object(fileops, "_retire", lambda place: False):
                job = self.stop(self.disk, ["A/P", "B/P"], at, answers=("merge", "replace"))
                self.assertEqual((job.state, self.content(self.src + "/B")), ("cancelled", second))
                every = [c for top in (self.disk, self.src + "/A") for c in self.content(top).values() if c]
                self.assertEqual(sorted(every), list(names[:3]))          # chacun à un seul endroit

    def stop_gio(self, remote, at, just_before=lambda: None):
        """Déplace Photos vers dst par GIO (Drive, WebDAV, admin://) et annule au fichier n° at. remote : rien n'est
        local (None : à l'appelant de le dire)."""
        shutil.rmtree(self.src), shutil.rmtree(self.dst)
        self.fill(), os.mkdir(self.dst)
        kind, seen = type(gioops.gfile(self.d)), []

        def stopped(real):               # vers un serveur, GIO copie ; vers un disque d'ici, `_arrive`
            def copy(f, target, *a):
                seen.append(1)
                if len(seen) == at:
                    just_before()
                    job.cancel()
                return real(f, target, *a)
            return copy

        def move(*_a):
            raise gioops.GLib.Error.new_literal(gioops.Gio.io_error_quark(), "récursif",
                                                gioops.Gio.IOErrorEnum.WOULD_RECURSE)
        job = Job("test", lambda j: gioops.transfer(j, [self.src + "/Photos"], self.dst, True))
        with mock.patch.object(kind, "copy", stopped(kind.copy), create=True), \
                mock.patch.object(gioops, "_arrive", stopped(gioops._arrive)), mock.patch.object(kind, "move", move, create=True), \
                mock.patch.object(kind, "is_native", (lambda f: False) if remote else kind.is_native, create=True):
            return job.run_sync()

    def test_gio(self):
        """Pareil par GIO (Drive, WebDAV, admin://)."""
        self.fill()
        before = self.content(self.src)
        for remote, at, late in itertools.product((False, True), range(1, len(self.NAMES) + 2), (False, True)):
            with self.subTest(remote=remote, at=at, late=late):
                late = late and at > 1
                job = self.stop_gio(remote, at, lambda: late and self.write("dst", "Photos", "nouveau", data="ajouté"))
                self.assertEqual((job.state, self.content(self.src), job.partial.errors), ("cancelled", before, []))
                self.assertEqual(self.content(self.dst), {"/Photos": None, "/Photos/nouveau": "ajouté"} if late else {})

    def test_gio_what_changed_since_stays(self):
        """Ailleurs que sur un disque, l'état d'une copie n'apprend rien : elle est relue. Avant, un document modifié sur
        le serveur pendant l'envoi du reste disparaissait à l'annulation, même s'il avait grossi."""
        self.disk = self.dst                   # pour alter()
        for remote, what in itertools.product((False, True), ("plus longue", "même taille", "même taille, même date",
                                                              "droits")):
            with self.subTest(remote=remote, what=what):
                got = {}

                def change():
                    got["first"] = first = next(p for p, c in self.content(self.dst).items() if c and "->" not in c)
                    time.sleep(0.005)
                    self.alter(self.dst + first, what)
                    got["there"] = self.content(self.dst)[first]
                job = self.stop_gio(remote, 4, change)
                left = {p: c for p, c in self.content(self.dst).items() if c is not None}
                told = [p for p, _m in job.partial.errors]
                self.assertEqual((job.state, left, told), ("cancelled", {}, []) if what == "droits" else
                                 ("cancelled", {got["first"]: got["there"]}, [self.dst + got["first"]]))

    def test_gio_saved_while_downloading(self):
        """À peine la copie a-t-elle son vrai nom, un éditeur y enregistre sa version. Ce n'est plus la nôtre, quel que soit
        l'état relevé juste après."""
        self.disk, kind = self.dst, type(gioops.gfile(self.d))
        for remote in (False, True):
            with self.subTest(remote=remote):
                real, got = gioops.seal, []

                def seal(path, trust, seen):
                    if not got and not os.path.islink(path):
                        got.append(path)
                        self.write(path, data="version de l'éditeur")
                    return real(path, trust, seen)
                with mock.patch.object(gioops, "seal", seal), mock.patch.object(fileops, "SMALL", 1), \
                        mock.patch.object(kind, "is_native", lambda f: not remote or f.get_path().startswith(self.dst),
                                          create=True):
                    job = self.stop_gio(None, 4)
                self.assertEqual((job.state, self.read(got[0]), [p for p, _m in job.partial.errors]),
                                 ("cancelled", "version de l'éditeur", got))

    def test_gio_no_time_to_read_again(self):
        """Serveur lent : ce qui n'a pas pu être relu reste, et c'est dit. Sur un disque, l'état suffit."""
        for remote in (False, True):
            with self.subTest(remote=remote), self.too_late():
                job = self.stop_gio(remote, 4)
                left = [self.dst + p for p, c in self.content(self.dst).items() if c is not None]
                self.assertEqual((job.state, len(left) >= 3), ("cancelled", remote))
                self.assertEqual(sorted(left), sorted(p for p, _m in job.partial.errors))

    def test_gio_silent_server(self):
        """Serveur muet : la main est rendue au bout du délai (GIO attendrait sans fin), sans essayer un par un."""
        real = self.fill

        def fill():
            real()
            os.mkdir(self.src + "/Photos/Vide")          # rien à relire là : c'est sa suppression qui attendrait
        with mock.patch.object(fileops, "VERIFY_S", 0), mock.patch.object(self, "fill", fill):
            job = self.stop_gio(True, len(self.NAMES) + 1)
        told = dict(job.partial.errors)
        self.assertEqual((job.state, [p for p, m in told.items() if tr("Le support ne répond plus") in m]),
                         ("cancelled", [self.dst + "/Photos"]))


    def test_gio_listing_refused(self):
        """Serveur qui ne laisse pas lister son dossier : rien n'est vérifiable, donc tout reste, et tout est dit."""
        def children(*_a):
            raise GLib.Error.new_literal(Gio.io_error_quark(), "interdit", Gio.IOErrorEnum.PERMISSION_DENIED)
        with mock.patch.object(gioops, "children", children):
            job = self.stop_gio(True, 4)
        left = [self.dst + p for p, c in self.content(self.dst).items() if c is not None]
        self.assertEqual((job.state, len(left) >= 3), ("cancelled", True))
        self.assertEqual(sorted(left), sorted(p for p, _m in job.partial.errors))


class OriginalTest(Supports):
    """Une fois la copie arrivée en entier, l'original n'est retiré que si elle est là et encore identique, quel que soit le
    support (rapport de Codex, 22 décembre 2026) : une copie modifiée, vidée ou retirée pendant une question faisait
    disparaître la version d'origine, sans un mot."""

    CHANGES = ("même taille", "même taille, même date", "plus longue", "vidée", "retiré", "lien", "dossier")

    def fill(self):
        super().fill()
        for n in self.NAMES:                   # d'il y a longtemps : une date remise au présent se voit
            os.utime(os.path.join(self.src, n), (1e9, 1e9 + 0.25))
        self.write("src", "Suite", "x")
        self.write(self.disk, "Suite", "x", data="à moi")

    def question(self, during, answer="skip"):
        """Photos est copié en entier ; during() est joué pendant la question posée sur Suite/x."""
        def ask(c):
            if c.src_is_dir and c.dst_is_dir:
                return "merge", False
            time.sleep(0.005)
            during()
            return answer, False
        return Job("test", lambda j: fileops.transfer(j, [self.src + "/Photos", self.src + "/Suite"], self.disk, ask,
                                                      move=True)).run_sync()

    def without_question(self, during):
        """during() est joué quand vient le tour de Suite/y, Photos déjà copié ; aucune question."""
        shutil.rmtree(self.disk + "/Suite")
        real = fileops._Copier.copy_file

        def copy_file(copier, src, *a):
            if src.startswith(self.src + "/Suite"):
                time.sleep(0.005)
                during()
            return real(copier, src, *a)
        with mock.patch.object(fileops._Copier, "copy_file", copy_file):
            return self.question(None)

    def check(self, job, there, *hurt, state="done", message=""):
        """Les seuls originaux gardés sont ceux de hurt, tels quels et signalés ; leurs copies sont restées comme there."""
        self.assertEqual(job.state, state, job.error)
        res = job.result or job.partial
        left = {p: c for p, c in self.content(self.src).items() if c is not None and not p.startswith("/Suite")}
        self.assertEqual(left, {"/" + n: n for n in hurt})
        self.assertEqual(sorted(p for p, m in res.errors if message in m), sorted(f"{self.src}/{n}" for n in hurt))
        now = self.content(self.disk)
        self.assertEqual({n: now.get("/" + n) for n in there}, there)

    def everywhere(self, play, changes=CHANGES, wanted=lambda kind, what: True):
        """play(kind, what, change, there) pour chaque support et chaque changement d'une copie ; there : ce qu'elle est
        devenue."""
        for kind, what in itertools.product(("disque", "clé", "NAS", "téléphone"), changes):
            with self.subTest(kind=kind, what=what):
                if not wanted(kind, what):
                    continue
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                os.mkdir(self.disk), self.fill()
                there = {}

                def change():
                    self.alter(f"{self.disk}/{self.NAMES[1]}", what)
                    there[self.NAMES[1]] = self.content(self.disk).get("/" + self.NAMES[1])
                with self.support(kind):
                    play(kind, what, change, there)

    @staticmethod
    def shows(kind, what):
        """Ce changement se voit-il à l'état de la copie ? Limite connue : une question, elle, fait tout relire."""
        return kind == "disque" or "même date" not in what and (kind != "téléphone" or "taille" not in what)

    def test_copy_changed_during_a_question(self):
        """Le tableau de Codex : rien de tout cela ne doit coûter l'original, « Annuler » compris."""
        for answer, state in (("skip", "done"), ("cancel", "cancelled")):
            self.everywhere(lambda _kind, _what, change, there: self.check(
                self.question(change, answer), there, self.NAMES[1], state=state))

    def test_same_content_still_leaves(self):
        """Rien de changé, ou seulement ce qui ne compte pas : droits, date arrondie ou perdue par le support."""
        for ask, hurry in itertools.product((self.question, self.without_question),
                                            (contextlib.nullcontext, self.too_late)):
            def play(kind, what, change, _there):
                def touch():
                    if what == "droits":
                        change()
                    elif what:
                        for n in self.NAMES:
                            os.utime(f"{self.disk}/{n}", (1e9, 1e9) if "arrondie" in what else None)
                with hurry():
                    self.check(ask(touch), {})
            # date perdue, et plus le temps de relire : l'original resterait (test_no_time_to_read_again)
            self.everywhere(play, ("", "droits", "date arrondie", "date perdue"), lambda kind, what: "date" not in what or
                            kind != "disque" and (hurry is not self.too_late or kind == "téléphone" or "perdue" not in what))

    def test_copy_changed_during_a_long_copy(self):
        """Sans question, rien n'est relu d'office : l'état de la copie suffit à voir tout ce qui a changé de taille ou de
        date (sur un téléphone : de taille)."""
        self.everywhere(lambda _kind, _what, change, there: self.check(self.without_question(change), there, self.NAMES[1]),
                        wanted=self.shows)

    def test_no_time_to_read_again(self):
        """Plus le temps de relire une copie qui n'est plus comme on l'a posée : dans le doute, l'original reste."""
        def play(_kind, _what, change, there):
            with self.too_late():
                self.check(self.question(change), there, self.NAMES[1])
        # disque, date remise : une question de droits, peut-être. Sans relire, on ne peut plus le dire
        self.everywhere(play, wanted=lambda kind, what: self.shows(kind, what) and "même date" not in what)

    def test_original_changed_on_a_usb_key(self):
        """L'original est sur la clé ou le NAS, enregistré pendant la question, à la même taille et à la même date."""
        for kind in ("clé", "NAS"):
            with self.subTest(kind=kind):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                os.mkdir(self.disk), self.fill()
                path = f"{self.src}/{self.NAMES[1]}"
                with self.support(kind, self.src):
                    job = self.question(lambda: self.alter(path, "même taille, même date"))
                self.assertEqual((self.read(path), [p for p, _m in job.result.errors]),
                                 ("Z" * len(self.NAMES[1].encode()), [path]))

    def test_hard_links_are_read_again(self):
        """Lien dur : son ctime ne prouve rien (retirer un nom change celui des autres)."""
        self.fill()
        os.link(f"{self.src}/{self.NAMES[0]}", f"{self.src}/{self.NAMES[0]}2")
        job = self.question(lambda: None)
        self.assertEqual((job.result.errors, os.path.exists(self.src + "/Photos")), ([], False))

    def test_empty_folder_vanished(self):
        """Dossier vide : aucun fichier n'atteste que sa copie est là."""
        for kind in ("disque", "téléphone"):
            for by_file in (False, True):
                with self.subTest(kind=kind, by_file=by_file):
                    shutil.rmtree(self.src), shutil.rmtree(self.disk)
                    os.mkdir(self.disk), self.fill()

                    def change():
                        os.rmdir(self.disk + "/Photos/vide")
                        if by_file:
                            self.write(self.disk, "Photos", "vide", data="autre chose")
                    with self.support(kind):
                        job = self.question(change)
                    self.assertEqual([p for p, _m in job.result.errors], [self.src + "/Photos/vide"])
                    self.assertTrue(os.path.isdir(self.src + "/Photos/vide"))

    def test_phone_asked_once_per_folder(self):
        """Téléphone, WebDAV : une énumération par dossier, jamais une question par fichier."""
        self.fill()
        real, asked = fileops.children, []

        def children(folder, *a):
            asked.append(os.path.relpath(folder.get_path(), self.disk))
            return real(folder, *a)
        with self.support("téléphone"), mock.patch.object(fileops, "children", children), \
                mock.patch.object(fileops, "ask_state", None):
            job = self.without_question(lambda: None)
        self.check(job, {})
        self.assertEqual(sorted(asked), sorted(["Photos", "Photos/Hiver", "Photos/Hiver/loin", "Photos/Été", "Suite"]))

    def test_names_written_otherwise(self):
        """iPhone, Mac : « é » revient décomposé, c'est bien notre copie. Deux noms qui ne diffèrent que par là : chacun
        la sienne."""
        real, nfd = fileops.children, unicodedata.normalize("NFD", "été")

        def mac(folder, *a):
            for info in real(folder, *a):
                info.set_name(unicodedata.normalize("NFD", info.get_name()))
                yield info
        for names, children in ((("été",), mac), (("été", nfd), real)):
            for n in names:
                self.write("src", "Photos", n, data=n)
            with self.support("téléphone"), mock.patch.object(fileops, "children", children), \
                    mock.patch.object(fileops, "ask_state", None):
                job = Job("test", lambda j: fileops.transfer(j, [self.src + "/Photos"], self.disk, None,
                                                             move=True)).run_sync()
            self.assertEqual((job.state, job.result.errors, os.listdir(self.src)), ("done", [], []))
            shutil.rmtree(self.disk + "/Photos")

    def test_phone_unplugged_or_silent(self):
        """Il ne répond plus au moment de vérifier : tout reste, et c'est dit une fois par élément choisi, sans le
        redemander pour chaque fichier."""
        for code, told in ((Gio.IOErrorEnum.NOT_MOUNTED, "débranché"), (Gio.IOErrorEnum.CANCELLED,
                                                                         tr("Le support ne répond plus"))):
            with self.subTest(told=told):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                os.mkdir(self.disk), self.fill()
                asked = []

                def children(_folder, _seconds):
                    asked.append(1)
                    raise GLib.Error.new_literal(Gio.io_error_quark(), "débranché", code)
                before = self.content(self.src)
                with self.support("téléphone"), mock.patch.object(fileops, "children", children):
                    job = self.without_question(lambda: None)
                self.assertEqual((job.state, self.content(self.src), len(asked)), ("done", before, 1))
                errors = [(p, m) for p, m in job.result.errors if told in m]
                self.assertEqual([p for p, _m in errors], [self.src + "/Photos", self.src + "/Suite"])

    def test_cancelled_as_the_phone_ends(self):
        """« Annuler » à l'instant où GIO termine : le fichier est arrivé en entier. Un déplacement le retire, sauf s'il a
        été retouché depuis ; une copie le garde, et Ctrl+Z le connaît."""
        kind = type(Gio.File.new_for_path(self.d))
        real = kind.copy
        for move, what in itertools.product((True, False), ("", "même taille", "plus longue", "retiré")):
            with self.subTest(move=move, what=what):
                shutil.rmtree(self.src), shutil.rmtree(self.disk)
                os.mkdir(self.disk)
                src, dst = self.write("src", "photo", data="V1"), self.disk + "/photo"

                def copy(f, *a):
                    out = real(f, *a)
                    self.alter(dst, what)
                    job.cancel()
                    return out
                job = Job("test", lambda j: fileops.transfer(j, [src], self.disk, None, move=move))
                with self.support("téléphone"), mock.patch.object(kind, "copy", copy, create=True):
                    job.run_sync()
                there = {"": "V1", "même taille": "ZZ", "plus longue": "V1 et la suite", "retiré": None}[what]
                kept = there if what in ("même taille", "plus longue") or not move else None
                self.assertEqual((job.state, self.read(src), self.content(self.disk).get("/photo")),
                                 ("cancelled", "V1", kept))
                self.assertEqual([p for p, _m in job.partial.errors], [dst] if move and kept else [])
                self.assertEqual(job.partial.new_items, [] if move else [dst])

    def test_undo_to_another_disk(self):
        """Annuler vers une clé ou un NAS : même règle."""
        real, dst = fileops.flush_to_disk, self.disk + "/Photos"

        def play(_kind, _what, change, _there):
            def flush(path):
                real(path)
                if path == dst:
                    time.sleep(0.005)
                    change()
            with mock.patch.object(fileops, "flush_to_disk", flush), self.assertRaises(OSError):
                fileops.move_new(self.src + "/Photos", dst)
            self.assertEqual(self.read("src", self.NAMES[1]), self.NAMES[1])
        self.everywhere(play, wanted=lambda kind, what: kind != "téléphone" and self.shows(kind, what))

    def test_undo_to_a_key_that_rounds_dates(self):
        self.fill()
        real, dst = fileops.flush_to_disk, self.disk + "/Photos"

        def flush(path):
            real(path)
            for n in self.NAMES if path == dst else ():
                os.utime(f"{self.disk}/{n}", (1e9, 1e9))
        with self.support("clé"), mock.patch.object(fileops, "flush_to_disk", flush):
            fileops.move_new(self.src + "/Photos", dst)
        self.assertEqual((os.listdir(self.src), self.read(dst, "a")), (["Suite"], "Photos/a"))


class StillOpenTest(Supports):
    """Un programme a encore l'original ouvert pour y écrire : téléchargement, enregistrement, machine virtuelle, document.
    Ce qu'il y mettait après le déplacement partait avec un fichier déjà supprimé (3.0.2 et avant ; mv et Nautilus aussi).
    Contrôler, puis retirer : deux gestes, entre lesquels il écrivait aussi (rapport de Codex)."""

    def setUp(self):
        super().setUp()
        if os.stat(self.disk).st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        self.fill()

    def ways(self):
        """Tout ce qui retire un original d'ici après l'avoir copié ailleurs."""
        photos = self.src + "/Photos"

        def transfer(module, *more):
            def way(there):
                os.makedirs(there, exist_ok=True)
                job = Job("test", lambda j: module.transfer(j, [photos], there, *more)).run_sync()
                self.assertEqual(job.state, "done", job.error)
                return job.result.errors
            return way

        def undo(there):
            os.makedirs(there, exist_ok=True)
            try:
                fileops.move_new(photos, there + "/Photos")
            except OSError as e:
                return [(photos, e.strerror)]
            return []
        yield "déplacer", transfer(fileops, lambda _c: ("merge", True), True)
        yield "par GIO", transfer(gioops, True)
        yield "Ctrl+Z", undo

    def test_writing_program(self):
        whole = self.content(self.src)
        for way, move in self.ways():
            for name in ("Photos/a", "Photos/Hiver/loin/e"):
                with self.subTest(way, fichier=name):
                    there = f"{self.disk}/{way} {name.count('/')}"
                    with open(f"{self.src}/{name}", "r+") as program:
                        errors = move(there)
                        program.seek(0, 2)
                        program.write(", et la suite")
                    self.assertEqual(self.read("src", name), name + ", et la suite")
                    self.assertEqual(self.content(there), whole)            # la copie, elle, est complète
                    self.assertIn(tr("Encore ouvert dans un programme : original gardé"), [why for _path, why in errors])
                    if way == "Ctrl+Z":              # tout, ou rien
                        self.assertEqual(self.content(self.src).keys(), whole.keys())
                    shutil.rmtree(self.src), os.mkdir(self.src)
                    self.fill()

    def test_writing_program_on_a_nas(self):
        """L'original est sur un NAS, où le noyau n'accorde aucun bail : /proc dit qu'un autre programme d'ici y écrit encore
        (idée de Codex). Il lit seulement, ou écrit dans le voisin : rien à redire."""
        real = fsinfo.mounts
        for way, move in self.ways():
            for mode, name, stays in (("r+", "a", True), ("a", "Hiver/loin/e", True), ("r", "a", False), ("r+", "autre", False)):
                with self.subTest(way, mode=mode, fichier=name):
                    self.write("src", "autre")
                    path = f"{self.src}/{'' if name == 'autre' else 'Photos/'}{name}"
                    program = subprocess.Popen([sys.executable, "-c", "import sys; f = open(*sys.argv[1:]); print(1, flush=True); input()",
                                                path, mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                    program.stdout.read(1)
                    fsinfo._writers = (0.0, 0.0, {}, {})
                    with mock.patch.object(fsinfo, "mounts", lambda: [(os.path.realpath(self.src), "cifs"), *real()]):
                        errors = move(f"{self.disk}/{way} {mode} {len(name)}")
                    program.communicate(b"\n")
                    self.assertEqual(os.path.exists(path), stays or name == "autre")
                    self.assertEqual([why for _path, why in errors],
                                     [tr("Encore ouvert dans un programme : original gardé")] * stays)
                    shutil.rmtree(self.src), os.mkdir(self.src)
                    self.fill()

    def test_shared_in_memory(self):
        """Fichier refermé, mais encore partagé en mémoire (mmap) : le programme y écrit toujours. /proc/PID/fdinfo n'en dit
        rien, /proc/PID/maps si (rapport de Codex). En lecture, ou en privé : rien n'arrivera dans le fichier."""
        code = """if True:
            import ctypes, os, sys
            path, prot, flags, keep = sys.argv[1], *map(int, sys.argv[2:])
            libc = ctypes.CDLL(None)
            libc.mmap.restype = ctypes.c_void_p
            libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, *[ctypes.c_int] * 3, ctypes.c_long]
            fd = os.open(path, os.O_RDWR if prot & 2 and flags == 1 else os.O_RDONLY)
            where = libc.mmap(None, 4096, prot, flags, fd, 0)
            keep or os.close(fd)
            print(1, flush=True), input()
            if prot & 2:
                ctypes.memmove(where, b"SUITE", 5)
        """
        path, real = f"{self.src}/Photos/a", fsinfo.mounts
        for kind, (prot, flags, keep, writes) in itertools.product(("disque", "NAS"), (
                (3, 1, 0, True), (3, 1, 1, True), (1, 1, 0, False), (3, 2, 0, False))):
            with self.subTest(kind, prot=prot, flags=flags, keep=keep):
                self.write(path, data="avant la suite")
                program = subprocess.Popen([sys.executable, "-c", code, path, *map(str, (prot, flags, keep))],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                program.stdout.read(1)
                fsinfo._writers = (0.0, 0.0, {}, {})
                nas = [(os.path.realpath(self.src), "cifs")] * (kind == "NAS")
                with mock.patch.object(fsinfo, "mounts", lambda nas=nas: nas + real()), fsinfo.alone(path) as free:
                    self.assertEqual(free, not writes)
                program.communicate(b"\n")
                self.assertEqual(self.read(path), "SUITE la suite" if writes else "avant la suite")

    def test_number_given_to_another(self):
        """Fermé depuis la dernière lecture de /proc, un fichier a laissé son numéro à celui-ci : personne ne l'a ouvert."""
        path, seen = f"{self.src}/Photos/a", []
        with mock.patch.object(fsinfo, "trust", lambda _p: "network"):
            with open(path, "r+"):
                fsinfo._writers = (0.0, 0.0, {}, {})
                with fsinfo.alone(path) as free:
                    seen.append(free)
            fsinfo._writers = (time.monotonic(), 60.0, *fsinfo._writers[2:])         # et cette lecture vaudrait encore
            with fsinfo.alone(path) as free:
                seen.append(free)
        self.assertEqual(seen, [False, True])

    def test_copy_open_there(self):
        """« Annuler » en route retire la copie entamée : pas celle qu'un programme a déjà ouverte là-bas pour y écrire."""
        for kind in ("disque", "clé", "téléphone"):
            with self.subTest(kind), self.support(kind):
                programs = []

                def opens(programs=programs):
                    first = next(p for p, c in self.content(self.disk).items() if c and "->" not in c)
                    programs.append(open(self.disk + first, "r+", encoding="utf-8"))
                job = self.stop(self.disk, ["Photos"], 4, opens)
                with programs[0] as program:
                    path, was = program.name, program.read()
                    program.write(", et la suite")
                left = {self.disk + p: c for p, c in self.content(self.disk).items() if c is not None}
                self.assertEqual((job.state, left), ("cancelled", {path: was + ", et la suite"}))
                self.assertEqual([p for p, _why in job.partial.errors], [path])
                shutil.rmtree(self.disk + "/Photos")

    def test_rewritten_while_open(self):
        """F8, étiquettes, photo, archive : l'outil met son fichier à la place de l'original. Un programme qui y écrivait
        encore (journal, téléchargement) continuait dans l'ancien, déjà supprimé."""
        path, there = f"{self.src}/Photos/a", os.listdir(self.src + "/Photos")

        def replace():
            return search.apply_replace(search.Query(pattern="Photos", folder=self.src), {path: {1}}, "Images", backup=False)
        with open(path, "a", encoding="utf-8") as program:
            self.assertEqual(replace(), (0, 0, [(path, tr("Encore ouvert dans un programme : original gardé"))]))
            program.write(", et la suite")
        self.assertEqual((self.read("src", "Photos/a"), os.listdir(self.src + "/Photos")), ("Photos/a, et la suite", there))
        self.assertEqual((replace()[1:], self.read("src", "Photos/a")), ((1, []), "Images/a, et la suite"))

    def test_reading_program(self):
        """Une vidéo qu'on regarde, un fichier qu'on indexe : rien à perdre, ils partent."""
        for way, move in self.ways():
            with self.subTest(way), open(f"{self.src}/Photos/a", encoding="utf-8") as player:
                self.assertEqual((move(f"{self.disk}/{way}"), os.listdir(self.src)), ([], []))
                self.assertEqual(player.read(), "Photos/a")
            self.fill()

    def test_kernel_does_not_know(self):
        """Un système de fichiers sans « bail », le fichier d'un autre utilisateur : comme avant."""
        for code in (errno.EINVAL, errno.EACCES):
            with self.subTest(errno.errorcode[code]), \
                    mock.patch.object(fsinfo.fcntl, "fcntl", side_effect=OSError(code, os.strerror(code))):
                self.assertEqual((next(self.ways())[1](f"{self.disk}/{code}"), os.listdir(self.src)), ([], []))
            self.fill()

    def test_nobody_writes_meanwhile(self):
        """Le temps du retrait, celui qui ouvre le fichier pour y écrire attend ; et il n'y a pas de signal pour nous arrêter."""
        path, opened = f"{self.src}/Photos/a", []

        def program():
            with open(path, "a", encoding="utf-8"):
                opened.append(time.monotonic())
        with fsinfo.alone(path) as free:
            thread = threading.Thread(target=program)
            thread.start()
            thread.join(0.3)
            self.assertEqual((free, opened), (True, []))
        thread.join(5)
        self.assertEqual(len(opened), 1)

    def test_take_out(self):
        """Ce qu'on a vu, et rien d'autre ; les dossiers en lecture seule se laissent vider, et le restent s'ils restent."""
        top, aside = self.src + "/Photos", self.d + "/ailleurs"

        def elsewhere():             # un raccourci à la place du dossier : rien n'est touché là où il mène
            shutil.move(top + "/Été", aside)
            os.symlink(aside, top + "/Été")
        for what, act, stays in (("rien", lambda: None, None), ("nouveau", lambda: self.write("src/Photos/Été/neuf"), "/Été/neuf"),
                                 ("enregistré", lambda: self.write("src/Photos/a", data="Photos/A"), "/a"),
                                 ("raccourci", elsewhere, "/Été")):
            with self.subTest(what):
                fileops.discard(self.src), os.mkdir(self.src)
                self.fill()
                os.link(top + "/a", top + "/Hiver/a")
                for name in ("/Hiver/loin", "/Hiver"):
                    os.chmod(top + name, 0o555)
                seen = fileops.snapshot(top)
                act()
                before = self.content(top)
                with contextlib.nullcontext() if stays is None else self.assertRaises(OSError):
                    fileops.take_out(top, seen)
                if stays is None:
                    self.assertEqual(os.listdir(self.src), [])
                    continue
                left = self.content(top)
                self.assertIn(stays, left)
                self.assertLessEqual(left.items(), before.items())
                if os.path.isdir(top + "/Hiver"):
                    self.assertEqual(stat.S_IMODE(os.stat(top + "/Hiver").st_mode), 0o555)
        self.assertEqual(self.content(aside), {"/b": "Photos/Été/b", "/c": "Photos/Été/c"})


class SingleByGioTest(Supports):
    """Un fichier seul déplacé vers un emplacement sans chemin local (Drive, WebDAV par son URI, admin://) : g_file_move
    copiait puis supprimait l'original sans rien vérifier, sans avancement et sans pouvoir être annulé."""

    def play(self, during=lambda: None, after=lambda: None, watch=None):
        """during() est joué pendant la copie du premier ; after() juste après ; watch(job) à chaque avancement."""
        self.write("src", "un")
        self.write("src", "deux", data="2")
        real = gioops._arrive

        def copy(f, *a):
            out = real(f, *a)
            if f.get_basename() == "un":
                during()
            return out

        def flush(path):
            if path.endswith("/un"):
                after()
        job = Job("test", lambda j: gioops.transfer(j, [self.src + "/un", self.src + "/deux"], self.disk, True))
        if watch:
            job.subscribe(watch)
        with mock.patch.object(gioops, "_arrive", copy), mock.patch.object(gioops, "flush_to_disk", flush):
            return job.run_sync()

    def test_moved(self):
        told = []
        job = self.play(watch=lambda j: told.append((j.fraction, j.status)))
        self.assertEqual((job.state, job.result.errors, os.listdir(self.src)), ("done", [], []))
        self.assertEqual(self.content(self.disk), {"/un": "V1", "/deux": "2"})
        self.assertEqual(sorted(job.result.moved), sorted((f"{self.src}/{n}", f"{self.disk}/{n}") for n in ("un", "deux")))
        self.assertIn("deux (2 / 2)", [status for _f, status in told])
        self.assertEqual([f for f, _s in told], sorted(f for f, _s in told))

    def test_saved_while_it_was_sent(self):
        job = self.play(lambda: self.write("src", "un", data="V2 plus longue"))
        self.assertEqual(os.listdir(self.src), ["un"])
        self.assertEqual((self.read("src", "un"), [p for p, _m in job.result.errors]),
                         ("V2 plus longue", [self.src + "/un"]))

    def test_copy_changed(self):
        for what in ("même taille, même date", "vidée", "retiré"):
            with self.subTest(what=what):
                def change():
                    time.sleep(0.005)
                    self.alter(self.disk + "/un", what)
                shutil.rmtree(self.disk), os.mkdir(self.disk)
                job = self.play(after=change)
                self.assertEqual(os.listdir(self.src), ["un"])
                self.assertEqual((self.read("src", "un"), [p for p, _m in job.result.errors]), ("V1", [self.src + "/un"]))

    def test_cancelled(self):
        def watch(job):
            if job.status.startswith("un"):
                job.cancel()
        job = self.play(watch=watch)
        self.assertEqual((job.state, sorted(os.listdir(self.src)), os.listdir(self.disk)),
                         ("cancelled", ["deux", "un"], []))


class MergeModeTest(Base):
    def test_merge_keeps_mode_and_date_of_existing_folder(self):
        for move in (False, True):
            self.write("src", "A", "neuf", "f")
            self.write("src", "A", "f")
            self.write("dst", "A", "f", data="à moi")
            os.chmod(os.path.join(self.src, "A"), 0o755)
            os.chmod(os.path.join(self.src, "A", "neuf"), 0o711)
            os.chmod(os.path.join(self.dst, "A"), 0o700)
            self.transfer(["A"], lambda c: ("merge" if c.src_is_dir else "skip", False), move)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dst, "A")).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dst, "A", "neuf")).st_mode), 0o711)
            shutil.rmtree(os.path.join(self.dst, "A"))


class FollowTest(Base):
    def follow(self, res, *folders):
        """Signets sur src/<dossier> après avoir suivi l'opération."""
        path = os.path.join(self.d, "bookmarks")
        with open(path, "w") as fh:
            fh.writelines(bookmarks.to_uri(os.path.join(self.src, f)) + "\n" for f in folders)
        bookmarks.moved(res.moved, path)
        with open(path) as fh:
            uris = fh.read().split()
        return [os.path.relpath(u.removeprefix("file://"), self.d) for u in uris]

    def test_partial_merge(self):
        self.write("src", "A", "Photos", "f")
        self.write("src", "A", "Libre", "g")
        self.write("src", "A", "Pareil", "h")
        self.write("dst", "A", "Photos", "à moi")
        os.makedirs(os.path.join(self.dst, "A", "Pareil"))
        res = self.transfer(["A"], lambda c: ("skip" if c.src.endswith("Photos") else "merge", False))
        self.assertEqual(self.follow(res, "A", "A/Photos", "A/Libre", "A/Pareil"),
                         ["src/A", "src/A/Photos", "dst/A/Libre", "dst/A/Pareil"])

    def test_renamed_in_merge(self):
        self.write("src", "A", "Photos", "Vacances", "f")
        self.write("src", "A", "Libre", "g")
        self.write("dst", "A", "Photos", "à moi")
        told = []
        with mock.patch.object(folder_prefs, "moved", lambda s, d: told.append((s, d))), \
                mock.patch.object(folder_prefs, "removed", lambda p: told.append((p, None))):
            res = self.transfer(["A"], lambda c: ("rename" if c.src.endswith("Photos") else "merge", False))
        self.assertEqual(self.follow(res, "A/Photos", "A/Photos/Vacances", "A/Libre"),
                         [f"dst/A/{n}" for n in ("Photos%20(2)", "Photos%20(2)/Vacances", "Libre")])
        # métadonnées GVfs (couleur, emblèmes) : chaque dossier vers sa vraie place, puis l'ancien parent oublié
        a = os.path.join(self.src, "A")
        self.assertIn((os.path.join(a, "Photos"), os.path.join(self.dst, "A", "Photos (2)")), told)
        self.assertEqual(told[-1], (a, None))

    def test_names_changed_for_a_usb_key(self):
        self.write("src", "A", "a:b", "f")
        with mock.patch.object(fileops.fsinfo, "fs_type", lambda p: "vfat"), \
                mock.patch.object(fileops, "_move_same_disk",
                                  lambda s, d, _dir, _n, _c, _r, _direct, to_copy: to_copy.append((s, d, False))):
            res = self.transfer(["A"], lambda c: ("skip", False))
        self.assertEqual(self.follow(res, "A", "A/a:b"), ["dst/A", "dst/A/a_b"])

    def test_plain_move_unchanged(self):
        self.write("src", "A", "f")
        res = self.transfer(["A"], lambda c: ("skip", False))
        self.assertEqual(res.moved, [(os.path.join(self.src, "A"), os.path.join(self.dst, "A"))])


class Tools(Supports):
    """Ce qu'un outil laisse quand son support ne garde pas tout."""

    def each_tool(self, ready=lambda: None):
        """Chacun sur des fichiers neufs : (son nom, l'original est-il resté tel quel, la tâche finie). ready : juste avant."""
        from test_destructive import _purge_trash
        self.addCleanup(_purge_trash, self.d)
        text, photo, scan = (f"{self.disk}/{n}" for n in ("note.txt", "photo.jpg", "scan.png"))
        packed, new = f"{self.src}/sac.7z", f"{self.disk}/neuf.7z"
        q = search.Query(pattern="chat", folder=self.disk)
        turn, convert = images.Options(rotate=90, replace=True), images.Options(fmt="webp", replace=True)
        tools = {
            "remplacer du texte": (text, lambda j: search.apply_replace(q, {text: [1]}, "chien", False, job=j)[2]),
            "pivoter": (photo, lambda j: images.process(j, [photo], turn).errors),
            "convertir": (scan, lambda j: images.process(j, [scan], convert).errors),
            "compresser": (f"{self.src}/Photos/a", lambda j: archive.create(
                j, [f"{self.src}/Photos"], new, archive.CreateOptions(fmt="7z", delete_after=True)) and []),
            "extraire": (packed, lambda j: archive.extract(
                j, packed, archive.ExtractOptions(dest=self.disk, delete_after=True)) and []),
            "Drive": (f"{self.src}/Photos/a", lambda j: gioops.transfer(j, [f"{self.src}/Photos"], self.disk, True).errors)}

        def content(path):
            with contextlib.suppress(FileNotFoundError), open(path, "rb") as f:
                return f.read()
        for name, (original, tool) in tools.items():
            for top in (self.src, self.disk):
                shutil.rmtree(top)
                os.mkdir(top)
            self.fill()
            self.write(self.disk, "note.txt", data="un chat\n")
            subprocess.run([images.tool(), "-size", "64x48", "plasma:", photo], check=True)
            subprocess.run([images.tool(), "-size", "64x48", "plasma:", scan], check=True)
            subprocess.run(["7z", "a", packed, f"{self.src}/Photos"], check=True, stdout=subprocess.DEVNULL)
            before = content(original)
            ready()
            job = Job(name, tool).run_sync()
            self.assertEqual([n for n in os.listdir(self.disk) if n.startswith(".")], [])
            yield name, content(original) == before, job

    def tools(self, failing, words):
        for bad in (True, False):
            for name, stays, job in self.each_tool(lambda: failing(bad)):
                with self.subTest(name, bad=bad):
                    said = " ".join([job.error or ""] + [m for _p, m in job.result or []])
                    self.assertEqual(stays, bad or name == "convertir")      # pas de corbeille ici : il reste à côté
                    self.assertEqual(tr(words).split("{0}")[-1] in said, bad, said)


class LiarTest(Tools):
    """Clé, carte, disque USB qui ment : faux (64 Go annoncés, 8 en vrai) ou usé, il répond « écrit » et ne garde rien. Relu
    avant de retirer un seul original (3.0.0 et avant, `mv`, Nautilus : fichiers perdus). Pour de vrai : `kernel_vm.sh
    epreuve cle`."""

    def setUp(self):
        super().setUp()
        self.lies, self.reads = lambda path: False, []
        for name, fake in (("may_lie", lambda path: path.startswith(self.disk)), ("straight", self.straight)):
            p = mock.patch.object(fsinfo, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def straight(self, path):
        """Ce que rend le support : des zéros à la place de ce qu'il n'a pas gardé."""
        self.reads.append(os.path.relpath(path, self.disk))
        if not self.lies(path):
            return os.open(path, os.O_RDONLY)
        with tempfile.TemporaryFile() as f:
            f.truncate(os.path.getsize(path))
            return os.dup(f.fileno())

    def go(self, move=True, names=("Photos", "film"), job=None, before=lambda: None):
        if not os.path.exists(f"{self.src}/Photos"):
            self.fill()
        self.write("src", "film", data="un film " * 50000)

        def work(j):
            self.job, self.bar = j, []
            j.subscribe(lambda j: self.bar.append(j.fraction))
            before()
            return fileops.transfer(j, [f"{self.src}/{n}" for n in names], self.disk, lambda c: ("skip", True), move=move)
        self.job = Job("essai", work).run_sync()
        return self.job.result or self.job.partial

    def test_sound(self):
        self.fill()
        whole = self.content(self.src)
        r = self.go()
        self.assertEqual((r.errors, r.liar, os.listdir(self.src)), ([], "", []))
        self.assertEqual((self.bar, self.bar[-1]), (sorted(self.bar), 1), "l'avancement ne recule pas")
        self.assertEqual(self.content(self.disk), {**whole, "/film": "un film " * 50000})
        self.assertEqual(sorted(self.reads), sorted([*self.NAMES, "film"]))

    def test_one_lie_and_no_original_leaves(self):
        """Même ceux que le support a bien rendus : une fausse clé écrase aussi son propre sommaire."""
        self.lies = lambda path: path.endswith("/b")
        r = self.go()
        self.assertEqual([p for p, _m in r.errors], [f"{self.src}/Photos/Été/b"])
        self.assertEqual((r.liar, len(r.new_items), r.new_moves), (os.path.basename(fsinfo.mount_point(self.disk)), 2, []))
        self.assertEqual(self.content(self.src), self.content(self.disk))
        self.assertEqual(fileops.describe_result(r), fileops.describe_result(fileops.Result("copy", created=r.created)))

    def test_unreadable(self):
        with mock.patch.object(fsinfo, "straight", side_effect=OSError(errno.EIO, "Input/output error")):
            r = self.go()
        self.assertEqual((len(r.errors), len(self.content(self.src))), (6, 12))

    def test_all_read_at_the_very_end(self):
        """Une fausse clé réécrit par-dessus ce qu'elle avait bien gardé au début : par lots, le premier serait déjà parti."""
        names = [f"{i:03}" for i in range(70)]
        for n in names:
            self.write("src", n, data=n)
        self.lies = lambda path: path.endswith("/000") and os.path.exists(f"{self.disk}/069")
        self.assertEqual([os.path.basename(p) for p, _m in self.go(names=names).errors], ["000"])
        self.assertTrue(all(os.path.exists(f"{self.src}/{n}") for n in names))

    def test_saved_meanwhile_is_no_lie(self):
        """Original enregistré après sa copie, ou copie retouchée sur la clé : chacun reste, le support n'y est pour rien."""
        def meanwhile(path):
            if path.endswith("/a"):
                self.write("src", "Photos/a", data="V2, plus longue")
                self.write(f"{self.disk}/Photos/Hiver/d", data="retouchée ici")
            return self.straight(path)
        with mock.patch.object(fsinfo, "straight", meanwhile):
            r = self.go()
        self.assertEqual((r.liar, sorted(os.path.basename(p) for p, _m in r.errors)), ("", ["a", "d"]))
        self.assertEqual(sorted(n for n, v in self.content(self.src).items() if v), ["/Photos/Hiver/d", "/Photos/a"])
        self.assertEqual(self.read(self.disk, "Photos/Hiver/d"), "retouchée ici")

    def test_cancelled(self):
        """« Annuler », pendant la copie ou la relecture : aucun original n'est parti, et c'est dit une fois."""
        for during in ("copie", "relecture"):
            with self.subTest(during):
                self.content(self.disk) and [shutil.rmtree(f"{self.disk}/Photos"), os.remove(f"{self.disk}/film")
                                             if os.path.exists(f"{self.disk}/film") else None]

                def stop(path, real=fsinfo.create if during == "copie" else self.straight):
                    if path.endswith("/film") or "film" in os.listdir(self.src) and "/.odysseus-copie-" in path:
                        self.job.cancel()
                    return real(path)
                with mock.patch.object(fsinfo, "create" if during == "copie" else "straight",
                                       (lambda path, mode, stop=stop: stop(path, lambda p: os.open(
                                           p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode))) if during == "copie" else stop):
                    r = self.go()
                self.assertEqual((self.job.state, len(r.errors), r.new_moves), ("cancelled", 1, []))
                self.assertEqual(len(self.content(self.src)), 12)
                self.assertIn("/Photos/a", self.content(self.disk))

    def test_redo(self):
        """Rétablir un déplacement vers la clé : rien n'y reste non plus."""
        self.fill()
        self.lies = lambda path: path.endswith("/d")
        with self.assertRaises(OSError) as caught:
            fileops.move_new(f"{self.src}/Photos", f"{self.disk}/Photos")
        self.assertIn(tr("Relue sur le support, sa copie n'est pas la même"), str(caught.exception))
        self.assertEqual((len(self.content(self.src)), os.listdir(self.disk)), (11, []))
        self.lies = lambda path: False
        fileops.move_new(f"{self.src}/Photos", f"{self.disk}/Photos")
        self.assertEqual((os.listdir(self.src), len(self.content(self.disk))), ([], 11))

    @unittest.skipUnless(images.tool() and shutil.which("7z"), "ImageMagick et 7-Zip")
    def test_tools(self):
        """Archives, photos, F8, Drive : l'original ne part, ou n'est remplacé, que si la clé a gardé ce qu'on vient d'y écrire.
        Rien à comparer, ici : c'est ce que le PC en a encore en mémoire qui la confond."""
        def lying(yes):
            self.lies = lambda path: yes
        self.tools(lying, "« {0} » ne garde pas ce qu'on lui confie")

    def test_copies_by_gio(self):
        """Depuis Drive, un appareil : la clé est démasquée aussi, rien ne part."""
        self.fill()
        for lies in (False, True):
            self.lies = lambda path, lies=lies: lies and path.endswith("/c")
            r = Job("Drive", lambda j: gioops.transfer(j, [f"{self.src}/Photos"], self.disk)).run_sync().result
            self.assertEqual((bool(r.liar), r.errors, len(self.content(self.src))), (lies, [], 11))

    def test_finished_means_written(self):
        """La clé écrit encore : « Annuler » n'attend pas ; elle refuse, et c'est dit."""
        never = threading.Event()
        self.addCleanup(never.set)
        for flush, state, said in ((lambda _p: (self.job.cancel(), never.wait(30)), "cancelled", []),
                                   (mock.Mock(side_effect=OSError(5, "panne")), "done", [(self.disk, "panne")])):
            with self.subTest(state), mock.patch.object(fileops, "flush_to_disk", flush):
                start = time.monotonic()
                r = self.go(move=False)
                self.assertEqual((self.job.state, r.errors, len(r.created)), (state, said, 2))
                self.assertLess(time.monotonic() - start, 10)
                for path in r.created:
                    fileops.discard(path)

    def test_probe_after_a_copy(self):
        """Simple copie : rien n'est retiré, mais on effacera peut-être les originaux ensuite, confiant."""
        self.assertEqual((self.go(move=False).liar, len(self.content(self.disk))), ("", 12))
        shutil.rmtree(f"{self.disk}/Photos")
        os.remove(f"{self.disk}/film")
        self.lies = lambda path: path.endswith("/film")
        r = self.go(move=False)
        self.assertEqual(([os.path.basename(p) for p, _m in r.errors], bool(r.liar)), (["film"], True))

    def test_probe_accuses_nobody_wrongly(self):
        """Journal, base de données : un original qui change pendant qu'on le copie ne prouve rien."""
        self.lies = lambda path: path.endswith("/film")
        real = fileops._Copier.sound

        def later(copier):
            os.utime(f"{self.src}/film")
            return real(copier)
        with mock.patch.object(fileops._Copier, "sound", later):
            self.assertEqual(self.go(move=False).errors, [])

    def test_probe_is_short(self):
        """Une centaine de morceaux, pris partout, et toujours la fin : c'est elle qui dépasse d'une fausse clé."""
        size = 300 * fileops.SPOT
        for i in range(3):
            with open(f"{self.src}/{i}", "wb") as f:
                f.write(os.urandom(size + 100 * i))
        seen, real = [], fileops._same_spots

        def same(path, model, spots, block):
            seen.extend((os.path.basename(path), at) for at in spots)
            return real(path, model, spots, block)
        with mock.patch.object(fileops, "_same_spots", same):
            self.assertEqual(self.go(move=False, names="012").errors, [])
        self.assertLessEqual(len(seen), fileops.SPOTS + 3)
        self.assertIn(("2", size), seen)
        self.assertEqual({name for name, _at in seen}, set("012"))


class RestartedServerTest(Tools):
    """NAS Windows (SMB) monté par fstab : il perd le courant au milieu d'une copie, et redémarre. Ce qui n'était que dans sa
    mémoire est perdu ; le noyau refait la connexion, écrit la suite, et ne dit rien. Pour de vrai, `mv` et la 3.0.0 :
    « terminé », le film troué, l'original retiré. Et juste après la fin : le dernier fichier sous son nom caché, l'archive
    vide (`kernel_vm.sh epreuve pendant`, `apres`)."""

    def setUp(self):
        super().setUp()
        self.calls, self.reread, self.events, self.away, self.file = 0, [], [], (), ""
        self.hole = True                         # ce que le serveur avait en mémoire est perdu
        real = {name: getattr(where, name) for where, name in (
            (fsinfo, "straight"), (fileops._Copier, "copy_file"), (fileops, "_rename_new"), (fileops, "_prune_moved"))}

        def straight(path):
            self.reread.append(self.file)
            return real["straight"](path)

        def copy_file(copier, src, dst, s):
            self.file = os.path.basename(src)
            return real["copy_file"](copier, src, dst, s)

        def flush(fd, at, _n, _flow):
            if self.file in self.away:
                self.calls += 1
                if self.hole:
                    os.pwrite(fd, b"\0" * (at + 1), 0)

        def rename(a, b, *more):
            self.events.append("nom")
            return real["_rename_new"](a, b, *more)

        def fsync(fd, real=os.fsync):
            path = os.readlink(f"/proc/self/fd/{fd}")
            self.events.append("mémoire vidée" if os.path.isfile(path) and path.startswith(self.disk) else "")
            return real(fd)

        def prune(*args):
            self.events.append("retrait")
            return real["_prune_moved"](*args)
        for where, name, fake in ((fsinfo, "mounts", lambda real=fsinfo.mounts: [(self.disk, "cifs")] + real()),
                                  (fsinfo, "connections", lambda: f"{self.calls} session {self.calls} share reconnects"),
                                  (fsinfo, "straight", straight), (fileops, "_flush_range", flush), (os, "fsync", fsync),
                                  (fileops._Copier, "copy_file", copy_file), (fileops, "_rename_new", rename),
                                  (fileops, "_prune_moved", prune)):
            p = mock.patch.object(where, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def go(self, move=True):
        shutil.rmtree(self.src)
        self.fill()
        self.film = self.write("src", "film", data="un film " * 50000)
        os.utime(f"{self.src}/Photos", (1e9, 1e9))
        return Job("essai", lambda j: fileops.transfer(j, [f"{self.src}/film", f"{self.src}/Photos"], self.disk,
                                                       lambda c: ("skip", True), move=move)).run_sync()

    def test_away_during_a_copy(self):
        for move in (True, False):
            with self.subTest(move=move):
                self.away = ("film", "b")
                r = self.go(move).result
                self.assertEqual(sorted(os.path.basename(p) for p, _m in r.errors), ["b", "film"])
                self.assertIn(tr("Le serveur s'est absenté pendant la copie, et n'a pas tout gardé"), [m for _p, m in r.errors])
                self.assertEqual(self.read(self.film), "un film " * 50000)
                self.assertTrue(os.path.exists(f"{self.src}/Photos/Été/b"))
                self.assertEqual(os.path.exists(f"{self.src}/Photos/a"), not move)
                self.assertEqual(sorted(n for n, v in self.content(self.disk).items() if v),
                                 ["/Photos/Hiver/d", "/Photos/Hiver/loin/e", "/Photos/a", "/Photos/lien", "/Photos/Été/c"])
                shutil.rmtree(f"{self.disk}/Photos")

    def test_away_but_kept_everything(self):
        """Réseau coupé un instant, service relancé : relu là-bas, tout y est, et l'on continue."""
        self.away, self.hole = ("film",), False
        self.assertEqual((self.go().result.errors, os.listdir(self.src), self.reread), ([], [], ["film"]))
        self.assertEqual(self.read(f"{self.disk}/film"), "un film " * 50000)

    def test_names_kept_before_removing(self):
        """Le nom du dernier fichier n'est que dans la mémoire du serveur : elle est vidée avant de retirer un original."""
        self.assertEqual((self.go().result.errors, self.reread), ([], []))
        after = self.events[len(self.events) - self.events[::-1].index("nom"):]
        self.assertEqual([e for e in after if e][:2], ["mémoire vidée", "retrait"], self.events)
        self.assertEqual(sorted(os.listdir(self.disk)), ["Photos", "film"])
        self.assertEqual(os.stat(f"{self.disk}/Photos").st_mtime, 1e9, "le dossier déplacé garde sa date")

    def test_refused_to_keep_names(self):
        """Il ne peut pas les mettre sur son disque : aucun original ne part. Une simple copie est faite, et c'est dit."""
        with mock.patch.object(fileops, "keep_names", side_effect=OSError(errno.EIO, "Input/output error")):
            self.assertEqual((self.go().state, len(self.content(self.src))), ("failed", 12))
            shutil.rmtree(f"{self.disk}/Photos")
            os.remove(f"{self.disk}/film")
            self.assertEqual(self.go(move=False).result.errors, [(self.disk, "Input/output error")])

    def test_where_names_are_kept(self):
        """Là où l'on vient de poser quelque chose : pas dans le dossier posé, et jamais hors du NAS, que l'on en ait choisi la
        racine ou que l'on y arrive par un raccourci."""
        os.mkdir(f"{self.disk}/Photos")
        link, seen = f"{self.src}/nas", []
        os.symlink(self.disk, link)
        with mock.patch.object(fileops, "keep_names", seen.append):
            for path in (f"{self.disk}/Photos", f"{link}/Photos", self.disk, link):
                fileops.flush_to_disk(path)
        self.assertEqual(seen, [self.disk, link, self.disk, link])

    @unittest.skipUnless(images.tool() and shutil.which("7z"), "ImageMagick et 7-Zip")
    def test_power_cut_after_a_tool(self):
        """Ce qu'un outil a écrit est sur le disque du serveur avant qu'un original ne parte. Le noyau ne le demande que pour un
        fichier ouvert en ÉCRITURE : 7-Zip a fermé le sien, l'archive était vide après la coupure, les photos supprimées."""
        kept, old = set(), set()

        def fsync(fd, real=os.fsync):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE:
                kept.add(os.fstat(fd).st_ino)
            return real(fd)

        def there():
            return {os.lstat(p).st_ino: os.path.basename(p) for p in fileops._files([self.disk])}

        def ready():
            old.clear(), old.update(there())
        with mock.patch.object(os, "fsync", fsync):
            for name, stays, job in self.each_tool(ready):
                with self.subTest(name):
                    self.assertEqual((job.state, stays), ("done", name == "convertir"), job.error)
                    self.assertEqual([n for ino, n in there().items() if ino not in kept | old and n != "lien"], [])

    def test_protected_file_on_its_disk(self):
        """Un fichier en lecture seule est ouvert en écriture le temps de le demander, puis refermé, et garde sa date. Le noyau
        ne transmet rien quand il croit la lecture seule déjà posée, ou déjà retirée ; il croit ce que le serveur disait la
        dernière fois."""
        path = self.write(self.disk, "protégé")
        os.chmod(path, 0o444)
        os.utime(path, (10**9, 10**9))
        opened, believed, chmod = [], [0o644], os.chmod

        def asked(p):
            believed[0] = os.stat(p).st_mode & 0o200
        self.enterContext(mock.patch.object(fsinfo, "ask_server", asked))
        self.enterContext(mock.patch.object(os, "chmod", lambda p, mode: mode & 0o200 == believed[0] or chmod(p, mode)))
        with mock.patch.object(os, "open", side_effect=lambda p, flags, *a, real=os.open: opened.append(
                (flags & os.O_ACCMODE, os.stat(p).st_mode & 0o777)) or real(p, flags, *a)):
            fsinfo.fsync(path)
        s = os.stat(path)
        self.assertEqual((opened, s.st_mode & 0o777, s.st_mtime), ([(os.O_WRONLY, 0o644)], 0o444, 10**9))

    @unittest.skipUnless(images.tool() and shutil.which("7z"), "ImageMagick et 7-Zip")
    def test_tools(self):
        """Un outil a écrit pendant que le serveur s'absentait : l'original reste."""
        def cut(bad):
            fsinfo.connections = lambda: self.count() if bad else "0"
        self.tools(cut, "Le serveur s'est absenté pendant l'écriture, et n'a peut-être pas tout gardé")

    def count(self):
        self.calls += 1
        return str(self.calls)

    def test_next_ones_still_work(self):
        """Un lot de photos, le serveur s'absente pendant la deuxième : elle seule est refusée."""
        job, out = Job("lot", None), [f"{self.disk}/{i}" for i in range(3)]
        job.shared["connections"] = fsinfo.connections()
        said = []
        for path in out:
            self.write(path)
            self.calls += path.endswith("1")
            said.append(bool(fileops.away([path], job)))
        self.assertEqual(said, [False, True, False])


class PluggedInTest(unittest.TestCase):
    """Sur quoi est branché un disque, d'après /sys."""
    def test_sysfs(self):
        with tempfile.TemporaryDirectory() as d:
            usb, pci = f"{d}/devices/pci0/usb2/2-1/host2/block/sdb/sdb1", f"{d}/devices/pci0/ata1/host0/block/sda/sda2"
            card, emmc = (f"{d}/devices/mmc_host/mmc{i}/mmc{i}:0001/block/mmcblk{i}/mmcblk{i}p1" for i in (0, 1))
            key, disk = f"{d}/devices/virtual/block/dm-0", f"{d}/devices/virtual/block/dm-1"
            for path in (usb, pci, card, emmc, key + "/slaves", disk + "/slaves"):
                os.makedirs(path)
            for path, kind in ((card, "SD"), (emmc, "MMC")):
                with open(path.split("/block/")[0] + "/type", "w") as f:
                    f.write(kind + "\n")
            os.symlink(usb, key + "/slaves/sdb1")            # clé chiffrée
            os.symlink(pci, disk + "/slaves/sda2")
            for i, (path, expected) in enumerate(((usb, True), (pci, False), (card, True), (emmc, False), (key, True),
                                                  (disk, False), (f"{d}/absent", False))):
                os.symlink(path, f"{d}/{i}")
                self.assertEqual(fsinfo._plugged_in(f"{d}/{i}"), expected, path)

    def test_here(self):
        for path in ("/", "/dev/shm", "/proc", "/rien/du/tout"):
            self.assertFalse(fsinfo.may_lie(path) and "/usb" not in os.path.realpath("/sys/dev/block/8:0"), path)


@unittest.skipUnless(os.geteuid() == 0 and shutil.which("mkfs.ext4"), "root et ext4")
class StraightTest(unittest.TestCase):
    """Relire pour de vrai : c'est le disque qui répond, pas la mémoire du PC."""
    def test_the_disk_answers(self):
        with tempfile.TemporaryDirectory() as d:
            image, mount = f"{d}/image", f"{d}/m"
            os.mkdir(mount)
            with open(image, "wb") as f:
                f.truncate(64 << 20)
            subprocess.run(["mkfs.ext4", "-q", image], check=True)
            if subprocess.run(["mount", "-o", "loop", image, mount], capture_output=True).returncode:
                self.skipTest("pas de montage ici")
            try:
                with open(f"{mount}/film", "wb") as f:
                    f.write(os.urandom(20 << 20))
                fileops.flush_to_disk(f"{mount}/film")
                number = os.stat(f"{mount}/film").st_dev
                stat_file = f"/sys/dev/block/{os.major(number)}:{os.minor(number)}/stat"

                def sectors():
                    with open(stat_file) as f:
                        return int(f.read().split()[2])
                before = sectors()
                with open(f"{mount}/film", "rb") as f:
                    f.read()
                self.assertLess(sectors() - before, 2048, "relecture ordinaire : la mémoire du PC")
                block = mmap.mmap(-1, fileops.CHUNK)
                self.assertTrue(fileops.reads_back(f"{mount}/film", f"{mount}/film", block, lambda n: None))
                self.assertGreaterEqual((sectors() - before) * 512, 20 << 20)
            finally:
                subprocess.run(["umount", mount], check=True)


if __name__ == "__main__":
    unittest.main()
