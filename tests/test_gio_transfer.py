"""Déplacer / copier par GIO (Google Drive, OneDrive, admin://, montages GVfs) : rien ne doit disparaître."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import Gio, GLib  # noqa: E402

from odysseus.backend import fileops, gioops  # noqa: E402
from odysseus.backend.engine import Cancelled, Job  # noqa: E402


def uri(path):
    return Gio.File.new_for_path(path).get_uri()


def no_move(*_a):
    """Service sans déplacement direct, ou dossier vers un autre disque : g_file_move le refuse."""
    raise GLib.Error.new_literal(Gio.io_error_quark(), "would recurse", Gio.IOErrorEnum.WOULD_RECURSE)


def tree(folder):
    return sorted(os.path.relpath(os.path.join(root, n), folder)
                  for root, dirs, files in os.walk(folder) for n in dirs + files)


class GioTransferTest(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)

    def file(self, rel, data="contenu"):
        path = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(data)
        return path

    def go(self, sources, dest, move):
        job = Job("t", lambda j: gioops.transfer(j, sources, dest, move=move)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        return job.result

    def test_link_and_what_it_leads_to(self):
        """Un lien et un fichier choisi à travers lui : les deux arrivent, quel que soit l'ordre."""
        for order in (1, -1):
            src = self.file("A/Privé/document")
            os.symlink("Privé", f"{self.d}/A/Alias")
            os.mkdir(f"{self.d}/B")
            self.go([f"{self.d}/A/Alias", f"{self.d}/A/Alias/document"][::order], f"{self.d}/B", True)
            self.assertEqual((os.path.lexists(src), sorted(os.listdir(f"{self.d}/B"))), (False, ["Alias", "document"]))
            shutil.rmtree(f"{self.d}/A"), shutil.rmtree(f"{self.d}/B")
            self.file("A/Privé/document"), self.file("A/Dossier/x")
            os.symlink("../Privé", f"{self.d}/A/Dossier/Alias")
            os.mkdir(f"{self.d}/B")
            self.go([f"{self.d}/A/Dossier", f"{self.d}/A/Dossier/Alias/document"][::order], f"{self.d}/B", True)
            self.assertEqual((os.path.lexists(src), sorted(os.listdir(f"{self.d}/B"))), (False, ["Dossier", "document"]))
            shutil.rmtree(f"{self.d}/A"), shutil.rmtree(f"{self.d}/B")

    def test_undo_stopped_midway(self):
        """« Annuler » n'importe où dans un Ctrl+Z ou un Ctrl+Maj+Z : ce qui reste est noté, et suffit pour finir."""
        def run(pairs, back, stop=0):
            seen = 0

            def check(job, _real=Job.check_cancel):
                nonlocal seen
                seen += 1
                if seen == stop:
                    job.cancel()
                _real(job)
            job, res = Job("", None), fileops.Result("move")
            with mock.patch.object(Job, "check_cancel", check):
                try:
                    gioops.replay(job, res, pairs, back)
                except Cancelled:
                    pass
            fileops.mark_places(res)                    # comme l'application
            self.assertEqual(res.errors, [])
            return res, job.cancelled
        for name in ("un", "deux", "P/trois"):
            self.file(f"A/{name}")
        os.mkdir(f"{self.d}/B")
        here = tree(f"{self.d}/A")
        res = self.go([f"{self.d}/A/{n}" for n in ("un", "deux", "P")], f"{self.d}/B", True)
        fileops.mark_places(res)
        moves = res.new_moves
        self.assertEqual((tree(f"{self.d}/A"), tree(f"{self.d}/B")), ([], here))
        stops = 0
        for back, full, empty in ((True, "A", "B"), (False, "B", "A")):
            stopped, stop = True, 0
            while stopped:
                stop += 1
                part, stopped = run(moves, back, stop)
                self.assertEqual(sorted(map(str, part.new_moves + part.left)), sorted(map(str, moves)), stop)
                rest, _ = run(part.left, back)
                self.assertEqual((tree(f"{self.d}/{full}"), tree(f"{self.d}/{empty}"), rest.left), (here, [], []), stop)
                run(moves, not back)
                stops += stopped
            run(moves, back)
        self.assertGreater(stops, 6)

    def test_folder_into_itself_refused(self):
        """Avant : copié dans son sous-dossier, puis « l'original » supprimé — donc tout, copie comprise."""
        self.file("A/B/dedans.txt")
        self.file("A/précieux.txt")
        os.symlink(os.path.join(self.d, "A", "B"), os.path.join(self.d, "lien"))
        before = tree(self.d)
        a = os.path.join(self.d, "A")
        for move in (True, False):
            for src, dest in ((uri(a), uri(a + "/B")), (uri(a), uri(a)), (a, uri(self.d + "/lien")),
                              ("admin://" + a, "admin://" + a + "/B")):
                with mock.patch.object(Gio.File, "move", no_move):
                    res = self.go([src], dest, move)
                self.assertEqual(len(res.errors), 1, (move, src, dest))
                self.assertEqual(res.moved + res.created, [])
                self.assertEqual(tree(self.d), before)

    def test_cut_paste_same_folder_does_nothing(self):
        path = self.file("a.txt")
        res = self.go([uri(path)], uri(self.d), True)
        self.assertEqual((os.listdir(self.d), res.moved, res.errors), (["a.txt"], [], []))
        self.go([uri(path)], uri(self.d), False)            # copier-coller au même endroit : « (copie) »
        self.assertEqual(len(os.listdir(self.d)), 2)

    def test_move_other_disk_keeps_late_files(self):
        """Fichier arrivé dans le dossier pendant sa copie : jamais copié, il ne doit pas être supprimé."""
        self.file("src/A/x.txt")
        self.file("src/A/sous/y.txt")
        os.makedirs(os.path.join(self.d, "dst"))
        real, order = gioops._copy_entries, []

        def copy(*a):
            placed = real(*a)
            self.file("src/A/sous/tard.txt", "arrivé après")
            order.append("copie")
            return placed
        with mock.patch.object(Gio.File, "move", no_move), mock.patch.object(gioops, "_copy_entries", copy), \
                mock.patch.object(gioops, "flush_to_disk", lambda p: order.append("disque")):
            res = self.go([uri(self.d + "/src/A")], uri(self.d + "/dst"), True)
        self.assertEqual(tree(self.d + "/dst"), ["A", "A/sous", "A/sous/y.txt", "A/x.txt"])
        self.assertEqual(tree(self.d + "/src"), ["A", "A/sous", "A/sous/tard.txt"])
        self.assertTrue(res.errors)
        self.assertEqual(order, ["copie", "disque"])        # copie sur le disque avant de retirer l'original

    def test_move_other_disk(self):
        self.file("src/A/sous/y.txt")
        os.symlink("/etc", os.path.join(self.d, "src/A/lien"))
        os.makedirs(os.path.join(self.d, "dst"))
        with mock.patch.object(Gio.File, "move", no_move):
            res = self.go([uri(self.d + "/src/A")], uri(self.d + "/dst"), True)
        self.assertEqual((res.errors, tree(self.d + "/src")), ([], []))
        self.assertEqual(tree(self.d + "/dst"), ["A", "A/lien", "A/sous", "A/sous/y.txt"])
        self.assertEqual(len(res.moved), 1)

    def test_flush_failure_keeps_original(self):
        self.file("src/A/x.txt")
        os.makedirs(os.path.join(self.d, "dst"))

        def broken(_path):
            raise OSError(5, "Erreur d'entrée/sortie")
        with mock.patch.object(Gio.File, "move", no_move), mock.patch.object(gioops, "flush_to_disk", broken):
            res = self.go([uri(self.d + "/src/A")], uri(self.d + "/dst"), True)
        self.assertEqual(tree(self.d + "/src"), ["A", "A/x.txt"])
        self.assertEqual((len(res.errors), res.moved), (1, []))

    def interrupted(self, code, sent):
        """Copie par flux (montage GVfs) coupée après `sent` octets."""
        self.file("src/film.mkv", "x" * 1000)
        os.makedirs(os.path.join(self.d, "dst"), exist_ok=True)

        class Stream:
            left = sent

            def read_bytes(stream, _count, _cancel):
                if stream.left:
                    stream.left = 0
                    return GLib.Bytes.new(b"x" * sent)
                if code == Gio.IOErrorEnum.CANCELLED:
                    self.job.cancel()
                raise GLib.Error.new_literal(Gio.io_error_quark(), "coupé", code)

            def close(_stream):
                pass
        self.job = Job("t", lambda j: gioops.transfer(j, [uri(self.d + "/src/film.mkv")], uri(self.d + "/dst")))
        with mock.patch.object(Gio.File, "read", lambda _f, _cancel: Stream()):
            self.job.run_sync()

    def test_interrupted_copy_leaves_no_truncated_file(self):
        self.interrupted(Gio.IOErrorEnum.CANCELLED, 300)
        self.assertEqual((self.job.state, os.listdir(self.d + "/dst")), ("cancelled", []))
        self.interrupted(Gio.IOErrorEnum.TIMED_OUT, 300)
        self.assertEqual((len(self.job.result.errors), os.listdir(self.d + "/dst")), (1, []))

    def test_interrupted_copy_keeps_concurrent_file(self):
        """Nom pris entre-temps par quelqu'un d'autre : le sien n'est pas effacé."""
        real = gioops.unique_child

        def taken(*args):
            child = real(*args)
            self.file("dst/film.mkv", "à lui")
            return child
        with mock.patch.object(gioops, "unique_child", taken):
            self.interrupted(Gio.IOErrorEnum.EXISTS, 0)
        with open(self.d + "/dst/film.mkv", encoding="utf-8") as f:
            self.assertEqual(f.read(), "à lui")


if __name__ == "__main__":
    unittest.main()
