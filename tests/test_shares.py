"""Partages réseau, téléphones et clés. ShareProcessTest : les cas de share_cases.py, dans un processus à part (il change
de dossier personnel et de bus). Le reste imite, dans un dossier ordinaire, ce que font le noyau, GVfs et Android."""

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fake_share  # noqa: E402

from odysseus.backend import archive, batchrename, fileops, fsinfo, images, search, tools  # noqa: E402
from odysseus.backend.engine import Job, Original  # noqa: E402


class ShareProcessTest(unittest.TestCase):
    def test_cases(self):
        if why := fake_share.missing():
            self.skipTest(why)
        # dossier personnel jetable : le trousseau de clés que ce bus lance n'écrit pas dans le vrai
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        r = subprocess.run(["dbus-run-session", "--", sys.executable, "-W", "ignore", "-m", "unittest", "share_cases"],
                           cwd=HERE, env=dict(env, LANGUAGE="fr", HOME=home.name, XDG_RUNTIME_DIR=home.name),
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-6000:])


class ElsewhereTest(unittest.TestCase):
    def setUp(self):
        from test_destructive import _purge_trash
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.here = os.path.realpath(folder.name)
        self.addCleanup(_purge_trash, self.here)
        self.there = os.path.join(self.here, "là-bas")
        os.mkdir(self.there)

    def patch(self, target, **changes):
        for name, new in changes.items():
            change = mock.patch.object(target, name, new)
            change.start()
            self.addCleanup(change.stop)

    def far(self, path) -> bool:
        return os.path.realpath(os.fspath(path)).startswith(self.there)

    def write(self, path: str, data: bytes = b"contenu") -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def read(self, path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()

    def run_job(self, func, state="done"):
        job = Job("essai", func).run_sync()
        self.assertEqual(job.state, state, job.error)
        return job


class OpenElsewhereTest(ElsewhereTest):
    """Fichier d'un NAS ouvert sur un autre PC (relevé sur un vrai Samba) : le supprimer le condamne, il part quand
    l'autre le referme et son nom ne sert à rien d'ici là ; le renommer est permis. La bibliothèque de Samba supprime
    l'ancien AVANT de renommer le nouveau : modifier ce fichier perdait les deux versions."""

    def setUp(self):
        super().setUp()
        self.patch(fsinfo, is_gvfs=self.far, removes_first=self.far)
        self.patch(fileops, WORK_DIR=os.path.join(self.here, "travail"))
        self.held, self.doomed = "", False
        rename2, real, real_remove = fileops._rename2, os.rename, os.remove

        def remove(path, **kw):
            if path != self.held:
                return real_remove(path, **kw)
            self.doomed = True

        def rename(src, dst):
            if self.far(src) != self.far(dst):
                raise OSError(errno.EXDEV, "", src)
            if self.far(dst) and os.path.lexists(dst):
                remove(dst)
                if os.path.lexists(dst):
                    raise FileExistsError(errno.EEXIST, "", dst)
            real(src, dst)
            self.held = dst if src == self.held else self.held
        self.patch(os, rename=rename, replace=rename, remove=remove)
        self.patch(fileops, _rename2=lambda src, dst, flags: not self.far(dst) and rename2(src, dst, flags))

        def close():
            if self.doomed:
                real_remove(self.held)
        self.close = close

    def test_change_and_replace(self):
        note, new = self.there + "/note.txt", self.write(self.here + "/note.txt", b"un chien\n")
        lot = self.there + "/lot.zip"
        for what, change in {
            "remplacer du texte": lambda j: search.apply_replace(
                search.Query(pattern="chat", folder=self.there), {note: {1: "un chat"}}, "chien", backup=False),
            "copier": lambda j: fileops.transfer(j, [new], self.there, lambda c: ("replace", True)),
            "ajouter à une archive": lambda j: archive.add_to_archive(j, lot, [new]),
        }.items():
            with self.subTest(what):
                self.write(note, b"un chat\n")
                subprocess.run(["7z", "a", "-bso0", lot, __file__], check=True)
                self.held, self.doomed = lot if "archive" in what else note, False
                self.run_job(change)
                self.close()
                self.assertEqual(sorted(os.listdir(self.there)), ["lot.zip", "note.txt"])
                if "archive" in what:
                    self.assertIn("note.txt", [e.path for e in archive.list_archive(lot).entries])
                else:
                    self.assertEqual(self.read(note), b"un chien\n")
                os.remove(note)
                os.remove(lot)


class PhoneTest(ElsewhereTest):
    """Renommer par le chemin FUSE d'un téléphone : GVfs retire la destination, puis demande un déplacement, qu'Android
    refuse dans un même dossier (gvfsbackendmtp.c, MtpStorageManager.beginMoveObject) : un fichier modifié sur place
    y passait."""

    def setUp(self):
        super().setUp()
        self.patch(fsinfo, is_gvfs=self.far, is_gvfs_device=self.far, answers_late=self.far, copies_by_gio=self.far,
                   volume_key=self.far)
        self.patch(fileops, WORK_DIR=os.path.join(self.here, "travail"))
        rename2, real = fileops._rename2, os.rename

        def move(src, dst):
            if self.far(src) != self.far(dst):
                raise OSError(errno.EXDEV, "", src)
            if self.far(dst):
                if os.path.lexists(dst):
                    os.remove(dst)
                if os.path.dirname(src) == os.path.dirname(dst):
                    raise OSError(errno.EIO, "libmtp error", src)
            return real(src, dst)

        def move2(src, dst, flags):
            if self.far(src) != self.far(dst):
                raise OSError(errno.EXDEV, "", src)
            if not self.far(dst):
                return rename2(src, dst, flags)
            if flags != fileops._RENAME_NOREPLACE:
                return False
            if os.path.lexists(dst):
                raise FileExistsError(errno.EEXIST, "", dst)
            move(src, dst)
            return True
        self.patch(os, rename=move, replace=move)
        self.patch(fileops, _rename2=move2)

    def test_change_in_place(self):
        note = self.write(self.there + "/note.txt", b"un chat\n")
        self.run_job(lambda j: search.apply_replace(search.Query(pattern="chat", folder=self.there),
                                                    {note: {1: "un chat"}}, "chien", backup=False))
        self.assertEqual((os.listdir(self.there), self.read(note)), (["note.txt"], b"un chien\n"))
        if images.tool():
            photo = self.there + "/photo.jpg"
            subprocess.run([images.tool(), "-size", "60x40", "gradient:", photo], check=True)
            self.run_job(lambda j: images.process(j, [photo], images.Options(rotate=90, replace=True)))
            self.assertEqual(sorted(os.listdir(self.there)), ["note.txt", "photo.jpg"])

    def test_unplugged_while_replacing(self):
        """Débranché entre les deux : l'ancien n'est plus là, le nouveau n'est pas arrivé. Il est gardé ici, c'est dit."""
        note = self.write(self.there + "/note.txt", b"un chat\n")

        def unplugged(_copier, _src, dst, overwrite=False):
            os.remove(dst)
            raise OSError(errno.EIO, "débranché")
        self.patch(fileops._Copier, send=unplugged)
        self.patch(fileops.GLib, get_home_dir=lambda: self.here)
        work = self.write(fileops.work_name(note, "essai"), b"un chien\n")
        self.patch(fsinfo, copies_by_gio=lambda p: False)
        with mock.patch.object(fileops._Copier, "by_hidden_name", lambda _c, src, dst, put=None: shutil.copy(src, dst)), \
                self.assertRaises(OSError) as caught:
            fileops.swap_in(work, Original.read(note), note)
        self.assertEqual(self.read(self.here + "/note.txt"), b"un chien\n")
        self.assertIn(self.here + "/note.txt", caught.exception.strerror)

    def test_rename(self):
        """F2, renommage multiple, dossier remplacé : le nom se change par GIO, comme Nautilus."""
        a, b = self.write(self.there + "/a.txt", b"a"), self.write(self.there + "/b.txt", b"b")
        with self.assertRaises(fileops.ToolError):
            fileops.rename(a, "b.txt")
        fileops.rename(a, "c.txt")
        batchrename.apply([(b, "d.txt")])
        self.write(self.there + "/Album/ancien")
        self.write(self.there + "/copie/nouveau")
        fileops._swap_into(self.there + "/copie", self.there + "/Album")
        self.assertEqual(sorted(os.listdir(self.there)), ["Album", "c.txt", "d.txt"])
        self.assertEqual(os.listdir(self.there + "/Album"), ["nouveau"])


    def test_move_under_another_name(self):
        """« Conserver les deux », et son Ctrl+Z : le nom et le dossier changent ensemble."""
        a = self.write(self.there + "/A/a.txt", b"a")
        os.mkdir(self.there + "/B")
        fileops.move_new(a, self.there + "/B/a (2).txt")
        self.assertEqual((os.listdir(self.there + "/A"), os.listdir(self.there + "/B")), ([], ["a (2).txt"]))
        fileops.move_new(self.there + "/B/a (2).txt", self.here + "/a.txt")      # vers ici
        self.write(self.here + "/a (2).txt", b"un autre")
        fileops.move_new(self.here + "/a.txt", self.there + "/A/a (2).txt")       # et retour
        self.assertEqual((self.read(self.there + "/A/a (2).txt"), self.read(self.here + "/a (2).txt")),
                         (b"a", b"un autre"))
        self.assertEqual(sorted(os.listdir(self.here)), ["a (2).txt", "là-bas"])
        with mock.patch.object(os, "rename", side_effect=OSError(errno.EIO, "refusé")), self.assertRaises(OSError):
            fileops.move_new(self.there + "/A/a (2).txt", self.there + "/B/b.txt")
        self.assertEqual((os.listdir(self.there + "/A"), os.listdir(self.there + "/B")), (["a (2).txt"], []))


class CaseTest(ElsewhereTest):
    """Un NAS Samba ignore la casse : « a » et « A » y sont le même fichier."""

    def test_extract_names_that_differ_by_case(self):
        """Les sources du noyau Linux, par exemple : l'extraction s'arrêtait net, « annulée » par personne."""
        real, send = os.path.lexists, fileops._Copier._gio_copy

        def lexists(path):
            folder, name = os.path.split(os.fspath(path))
            return real(path) or self.far(path) and name.lower() in [n.lower() for n in os.listdir(folder)]

        def gio_copy(copier, src, dst, overwrite=False):
            if lexists(dst):
                raise fileops._Taken(dst)
            send(copier, src, dst, overwrite)
        for name in ("a.txt", "A.txt"):
            self.write(f"{self.here}/Lot/{name}", name.encode())
        subprocess.run(["tar", "-cf", "lot.tar", "Lot"], cwd=self.here, check=True)
        self.patch(fsinfo, is_gvfs=self.far)
        self.patch(fileops._Copier, _gio_copy=gio_copy)
        self.patch(fileops, WORK_DIR=self.here + "/travail")
        self.patch(os.path, lexists=lexists)
        self.run_job(lambda j: archive.extract(j, self.here + "/lot.tar",
                                               archive.ExtractOptions(dest=self.there, delete_after=True)))
        got = {n: self.read(f"{self.there}/Lot/{n}").decode() for n in os.listdir(self.there + "/Lot")}
        self.assertEqual(sorted(got.values()), ["A.txt", "a.txt"])
        self.assertEqual(sorted(n.lower() for n in got), ["a (2).txt", "a.txt"])


class ForgottenInodeTest(ElsewhereTest):
    """Partage de GVfs, sshfs, clé FAT : dès que le noyau a oublié un fichier (2 ou 3 secondes), il lui donne un autre
    inode. Toute opération un peu longue répondait « Modifié depuis », ou gardait des originaux déjà copiés."""

    def setUp(self):
        super().setUp()
        self.patch(fsinfo, trust=lambda p: "network" if self.far(p) else "firm")
        flush = fileops.flush_to_disk

        def later(path):
            """Les 3 secondes d'une vraie mise sur disque : chaque fichier de là-bas change d'inode."""
            flush(path)
            self.forget()
        self.patch(fileops, flush_to_disk=later)

    def forget(self):
        for root, _dirs, names in os.walk(self.there):
            st = os.stat(root)
            for name in names:
                path = os.path.join(root, name)
                shutil.copy2(path, path + "~")
                os.replace(path + "~", path)
            os.utime(root, ns=(st.st_atime_ns, st.st_mtime_ns))

    def test_original(self):
        note = self.write(self.there + "/note.txt")
        seen = Original.read(note)
        self.forget()
        seen.check(note)
        self.write(note, b"autre chose")
        with self.assertRaises(OSError):
            seen.check(note)
        near = self.write(self.here + "/note.txt")
        seen = Original.read(near)
        shutil.copy2(near, near + "~")
        os.replace(near + "~", near)                    # disque ordinaire : un autre fichier, même date et même taille
        with self.assertRaises(OSError):
            seen.check(near)

    def test_split(self):
        film = self.write(self.here + "/film.bin", b"x" * 1000)
        self.run_job(lambda j: tools.split_file(j, film, 400, self.there, remove_original=True))
        self.assertEqual((os.path.exists(film), len(os.listdir(self.there))), (False, 3))

    def test_interrupted_split_removes_its_volumes(self):
        film = self.write(self.here + "/film.bin", b"x" * 1000)
        job = Job("essai", lambda j: tools.split_file(j, film, 400, self.there, remove_original=True))
        self.patch(fileops, flush_to_disk=lambda path: (self.forget(), job.cancel()))
        self.assertEqual(job.run_sync().state, "cancelled")
        self.assertEqual((os.listdir(self.there), os.path.exists(film)), ([], True))

    def test_compress_then_delete(self):
        for name in ("Lot/a", "Lot/sous/b"):
            self.write(f"{self.there}/{name}")
        job = self.run_job(lambda j: archive.create(j, [self.there + "/Lot"], self.there + "/Lot.zip",
                                                    archive.CreateOptions(fmt="zip", delete_after=True)))
        self.assertEqual((os.listdir(self.there), getattr(job, "sources_kept", False)), (["Lot.zip"], False))

    def test_archive_holding_its_own_name(self):
        """« data.zip » dans « data.zip », sur un partage : l'archive n'est pas remplacée par ce qu'elle contient."""
        self.write(self.here + "/dedans/data.zip", b"dedans")
        arc = self.there + "/data.zip"
        subprocess.run(["7z", "a", "-bso0", arc, "data.zip"], cwd=self.here + "/dedans", check=True)
        whole, raw = self.read(arc), archive._extract_raw

        def slow(*args):
            raw(*args)
            self.forget()
        self.patch(archive, _extract_raw=slow)
        self.run_job(lambda j: archive.extract(j, arc, archive.ExtractOptions(dest=self.there, overwrite="overwrite")))
        self.assertEqual({n: self.read(f"{self.there}/{n}") for n in os.listdir(self.there)},
                         {"data.zip": whole, "data (2).zip": b"dedans"})


if __name__ == "__main__":
    unittest.main()
