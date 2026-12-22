"""Déplacer par copie (fusion, autre disque) : l'original n'est retiré que si lui ET sa copie sont restés ce qu'ils
étaient ; signets et réglages suivent chaque élément à sa vraie place (rapport de Codex, décembre 2026)."""

import contextlib
import errno
import itertools
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import bookmarks, fileops, folder_prefs, gioops  # noqa: E402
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
        comme un emplacement sans chemin local (Drive, admin://), vérifié par énumération."""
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
        with mock.patch.object(gioops, "_copy_tree", copy), mock.patch.object(kind, "move", move, create=True), \
                mock.patch.object(kind, "is_native", (lambda f: False) if remote else kind.is_native, create=True):
            job = Job("test", lambda j: gioops.transfer(j, [os.path.join(self.src, "A")], self.dst, True)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        return job.result

    def test_gio_whole(self):
        for remote in (False, True):
            res = self.gio(lambda: None, remote)
            pair = (os.path.join(self.src, "A"), os.path.join(self.dst, "A"))
            self.assertEqual((res.moved, res.errors, os.listdir(self.src)), ([pair], [], []))
            shutil.rmtree(pair[1])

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


class InterruptedMoveTest(Base):
    """Déplacement d'un dossier arrêté en route (autre disque, fusion) : l'original est encore entier, sa copie entamée
    ne doit pas traîner à destination. Avant, elle y restait, et Ctrl+Z défaisait l'opération d'AVANT."""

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

    def support(self, kind):
        """La destination est un disque ordinaire, une clé FAT / NTFS, un NAS ou un téléphone."""
        trust, real = {"clé": "loose", "NAS": "network"}.get(kind), fileops._trust
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(fileops.fsinfo, "copies_by_gio", lambda _p: kind == "téléphone"))
        stack.enter_context(mock.patch.object(
            fileops, "_trust", lambda p: trust if trust and p.startswith(self.disk) else real(p)))
        return stack

    def alter(self, path, what):
        """Retouche path comme le ferait un autre programme."""
        s = os.stat(path)
        with open(path) as fh:
            data = fh.read()
        if what == "retiré":
            os.remove(path)
        elif what == "droits":
            os.chmod(path, 0o600)
        elif what == "lien":                    # vers l'original : même contenu, mais ce n'est pas notre copie
            os.remove(path)
            os.symlink(path.replace(self.disk, self.src), path)
        else:
            with open(path, "w") as fh:
                fh.write("Z" * s.st_size if "taille" in what else data + " et la suite")
            if "seconde" in what:               # outil qui « garde la date », sans les fractions
                os.utime(path, (int(s.st_atime), int(s.st_mtime)))
            elif "date" in what:
                os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))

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

    @staticmethod
    def too_late(everywhere=False):
        """Délai de relecture déjà passé ; everywhere : plus rien ne répond, suppressions comprises."""
        real, seen = fileops._time_limit, []

        @contextlib.contextmanager
        def limit(seconds):
            with real(seconds) as cancel:
                if everywhere or not seen:
                    cancel.cancel()
                seen.append(1)
                yield cancel
        return mock.patch.object(fileops, "_time_limit", limit)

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
                for n in self.NAMES[:4]:
                    self.write(self.disk, n, data="ancien")
                with mock.patch.object(fileops, "_retire", lambda place: False):
                    job = self.stop(self.disk, ["Photos"], 3, answers=("merge", "replace"), by_question=by_question)
                self.assertEqual((job.state, self.content(self.src)), ("cancelled", before))
                there = self.content(self.disk)
                self.assertEqual({there["/" + n] for n in self.NAMES[:4]} - {"ancien"} - set(self.NAMES), set())
                new = [self.disk + "/" + n for n in self.NAMES[:4] if there["/" + n] != "ancien"]
                self.assertEqual((len(new), sorted(p for p, _m in job.partial.errors)), (2, sorted(new)))

    def test_twins_without_trash(self):
        """Deux dossiers homonymes versés ensemble, « Remplacer », le second arrêté en route : ce qu'il avait remplacé
        n'était qu'un double (l'original du premier est toujours là), rien n'en reste."""
        for n in ("A/P/a", "A/P/x", "B/P/b", "B/P/x", "B/P/z/c", "B/P/z/d"):
            self.write("src", n, data=n)
        second = self.content(self.src + "/B")
        for at in (6, 5, 4):
            with self.subTest(at=at), mock.patch.object(fileops, "_retire", lambda place: False):
                job = self.stop(self.disk, ["A/P", "B/P"], at, answers=("merge", "replace"))
                self.assertEqual((job.state, self.content(self.src + "/B")), ("cancelled", second))
                every = {**self.content(self.disk), **self.content(self.src + "/A")}
                self.assertEqual({c for c in every.values() if c}, {"A/P/a", "A/P/x"})
                for p in self.content(self.disk):
                    if p.count("/") == 2:
                        shutil.move(self.disk + p, self.src + "/A/P")

    def stop_gio(self, remote, at, just_before=lambda: None):
        """Déplace Photos vers dst par GIO (Drive, WebDAV, admin://) et annule au fichier n° at. remote : rien n'est
        local (None : à l'appelant de le dire)."""
        shutil.rmtree(self.src), shutil.rmtree(self.dst)
        self.fill(), os.mkdir(self.dst)
        kind, seen = type(gioops.gfile(self.d)), []
        real = kind.copy

        def copy(f, target, *a):
            seen.append(1)
            if len(seen) == at:
                just_before()
                job.cancel()
            return real(f, target, *a)

        def move(*_a):
            raise gioops.GLib.Error.new_literal(gioops.Gio.io_error_quark(), "récursif",
                                                gioops.Gio.IOErrorEnum.WOULD_RECURSE)
        job = Job("test", lambda j: gioops.transfer(j, [self.src + "/Photos"], self.dst, True))
        with mock.patch.object(kind, "copy", copy, create=True), mock.patch.object(kind, "move", move, create=True), \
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
        """GIO écrit sous le vrai nom : un éditeur a pu y enregistrer sa version avant la fin de la copie. Ce n'est plus
        la nôtre, quel que soit l'état relevé juste après."""
        self.disk, kind = self.dst, type(gioops.gfile(self.d))
        for remote in (False, True):
            with self.subTest(remote=remote):
                real, got = gioops._state, []

                def state(path, trust, copy=False):
                    if copy and not got and not os.path.islink(path):
                        got.append(path)
                        self.write(path, data="version de l'éditeur")
                    return real(path, trust, copy)
                with mock.patch.object(gioops, "_state", state), mock.patch.object(fileops, "SMALL", 0), \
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
        with self.too_late(everywhere=True), mock.patch.object(self, "fill", fill):
            job = self.stop_gio(True, len(self.NAMES) + 1)
        told = dict(job.partial.errors)
        self.assertEqual((job.state, [p for p, m in told.items() if tr("Le support ne répond plus") in m]),
                         ("cancelled", [self.dst + "/Photos"]))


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


if __name__ == "__main__":
    unittest.main()
