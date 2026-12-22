"""Déplacer par copie (fusion, autre disque) : l'original n'est retiré que si lui ET sa copie sont restés ce qu'ils
étaient ; signets et réglages suivent chaque élément à sa vraie place (rapport de Codex, décembre 2026)."""

import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import bookmarks, fileops, folder_prefs, gioops  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402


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
