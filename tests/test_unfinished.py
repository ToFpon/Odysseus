"""Le carnet des noms cachés (`unfinished`) : ce que laisse une opération arrêtée net est rangé au démarrage suivant."""
import errno
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from odysseus.backend import batchrename, fileops, fsinfo, unfinished
from odysseus.backend.engine import Job
from odysseus.backend.unfinished import PIECE, SMALL, TREE, WHOLE
from odysseus.i18n import tr


@unittest.skipUnless(shutil.which("strace"), "strace absent")
class KilledTest(unittest.TestCase):
    """Odysseus tué juste avant CHAQUE appel système d'une opération : rien de perdu, rien de caché, rien de tronqué."""
    def test_killed_at_every_step(self):
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "killed_cases.py")],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout[-4000:] + r.stderr[-2000:])


class UnfinishedTest(unittest.TestCase):
    """Les carnets sont ceux d'un mort (`dead`) ; /dev/shm n'a pas de corbeille, un morceau y est supprimé."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="odysseus-essai-", dir="/dev/shm")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.books = f"{self.d}/carnets"
        for p in (mock.patch.object(unfinished, "FOLDER", self.books), mock.patch.object(unfinished, "_notes", {}),
                  mock.patch.object(unfinished, "_book", None), mock.patch.object(unfinished, "_syncing", False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(unfinished._close)

    def dead(self, *lines, name: str = ""):
        """Un carnet que plus personne ne tient ; une ligne : (nom caché, vrai nom, sorte, autre nom[, disque[, heure]])"""
        os.makedirs(self.books, exist_ok=True)
        with open(f"{self.books}/{name or os.uname().nodename + '-1-abcd'}", "ab") as f:
            for line in lines:
                if not isinstance(line, bytes):
                    line = [f"{self.d}/{line[0]}", *line[1:]]
                    line += [fsinfo.volume_key(self.d + "/")] if len(line) == 4 else []
                    line = json.dumps(line + ([int(time.time())] if len(line) == 5 else [])).encode() + b"\n"
                f.write(line)

    def put(self, *names):
        for name in names:
            os.makedirs(os.path.dirname(f"{self.d}/{name}"), exist_ok=True)
            with open(f"{self.d}/{name}", "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write(name)

    def tidied(self) -> tuple:
        """(ce que dit le rangement, {nom : contenu}) ; le contenu est le nom qu'avait le fichier au départ."""
        said, there = unfinished.tidy(), {}
        for root, _dirs, names in os.walk(self.d):
            for path in (os.path.join(root, n) for n in names if not root.startswith(self.books)):
                with open(path, encoding="utf-8", errors="surrogateescape") as f:
                    there[os.path.relpath(path, self.d)] = f.read()
        return said, there

    def test_piece(self):
        self.put(".odysseus-copie-aa-1", "autre.txt")
        self.dead((".odysseus-copie-aa-1", "film.mkv", PIECE, ""))
        self.assertEqual(self.tidied(), ([("supprimé", "film.mkv")], {"autre.txt": "autre.txt"}))
        self.assertEqual(os.listdir(self.books), [])

    def test_piece_goes_to_the_trash(self):
        from test_destructive import _purge_trash
        os.makedirs(GLib.get_user_cache_dir(), exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="odysseus-essai-", dir=GLib.get_user_cache_dir()) as d:
            self.addCleanup(_purge_trash, d)
            self.d, real = d, self.d
            self.put(".odysseus-archive-aa-1.7z.001", ".odysseus-archive-aa-1.7z.002")
            self.dead((".odysseus-archive-aa-1", "photos.7z", PIECE, ""))
            self.assertEqual(self.tidied(), ([("corbeille", "photos.7z")] * 2, {}))
            paths = [unquote(note.read_text()) for note in Path(GLib.get_user_data_dir(), "Trash/info").iterdir()]
            self.assertEqual(sorted(p.split("\n")[1][5:] for p in paths if f"Path={d}/" in p),
                             [f"{d}/{tr('{0} (inachevé)').format('photos')}.7z.00{i}" for i in (1, 2)])
            self.d = real

    def test_whole_is_never_thrown_away(self):
        """Sa place, sinon l'autre ; les deux prises : à côté, visible."""
        whole = [".odysseus-ancien-aa-1", ".odysseus-renommage-aa-2", ".odysseus-renommage-aa-3", "odysseus-casse-aa-4"]
        self.put(*whole, "B", "C", "D")
        self.dead((whole[0], "A.txt", WHOLE, ""), (whole[1], "B", WHOLE, "E"), (whole[2], "C", WHOLE, "D"),
                  (whole[3], "Photo.JPG", WHOLE, ""))
        said, there = self.tidied()
        self.assertEqual(said, [("là", "A.txt"), ("là", "E"), ("là", "C (2)"), ("là", "Photo.JPG")])
        self.assertEqual(there, {"A.txt": whole[0], "B": "B", "E": whole[1], "C": "C", "D": "D", "C (2)": whole[2],
                                 "Photo.JPG": whole[3]})

    def test_neighbours(self):
        """« …-1f » n'est pas la suite de « …-1 » ; sans carnet, un nom caché est peut-être à un autre PC."""
        self.put(".odysseus-copie-aa-1", ".odysseus-copie-aa-1f", ".odysseus-copie-bb-1")
        self.dead((".odysseus-copie-aa-1", "x", PIECE, ""))
        self.assertEqual(set(self.tidied()[1]), {".odysseus-copie-aa-1f", ".odysseus-copie-bb-1"})

    def test_small_files_of_a_folder(self):
        """Un dossier qu'on remplissait : seulement les petits morceaux, seulement ceux de cet Odysseus-là."""
        left = ["P/a.jpg", "P/.odysseus-ancien-aa-3", f"P/s/.odysseus-{SMALL}-bb-1", f"P/s/.odysseus-{SMALL}-aa-1.txt"]
        self.put(*left, f"P/s/.odysseus-{SMALL}-aa-1f")
        self.dead(("P", "P", TREE, "aa"))
        self.assertEqual(self.tidied(), ([("supprimé", "P")], {n: n for n in left}))

    def test_alive(self):
        """Le carnet d'un Odysseus qui tourne, ou d'un autre PC (dossier personnel partagé)."""
        self.put(".odysseus-copie-aa-1", ".odysseus-copie-bb-1")
        self.dead((".odysseus-copie-aa-1", "x", PIECE, ""))
        self.dead((".odysseus-copie-bb-1", "y", PIECE, ""), name="autrepc-1-abcd")
        with open(f"{self.books}/{os.uname().nodename}-1-abcd", "rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(unfinished.tidy(), [])
        self.assertEqual(self.tidied(), ([("supprimé", "x")], {".odysseus-copie-bb-1": ".odysseus-copie-bb-1"}))

    def test_disk_away_then_back(self):
        self.put(".odysseus-copie-aa-1")
        self.dead((".odysseus-copie-aa-1", "film.mkv", PIECE, "", "/media/tof/CLE"))
        self.assertEqual(self.tidied()[0], [])
        self.assertTrue(unfinished.waiting())
        with mock.patch.object(fsinfo, "volume_key", lambda path: "/media/tof/CLE"), \
                mock.patch.object(fsinfo, "bounded", lambda *a, **k: True):
            self.assertEqual(self.tidied(), ([("supprimé", "film.mkv")], {}))
        self.assertFalse(unfinished.waiting() or os.listdir(self.books))

    def test_damaged(self):
        """Tué pendant l'écriture, courant coupé, retouché à la main : ces lignes ne comptent pas, les autres si."""
        self.put("Documents", ".odysseus-copie-aa-1", ".odysseus-copie-aa-2", "P/a")
        root = fsinfo.volume_key(self.d + "/")
        self.dead(b"\0\0\0\0", b'["/tmp/.odysseus-copie-a', b"\n", b"{}\n", b"[1, 2, 3, 4, 5, 6]\n",
                  ("Documents", "x", PIECE, ""), ("P", "P", TREE, ".*"), (".odysseus-copie-aa-1", "../x", WHOLE, ""),
                  (".odysseus-copie-aa-1", "x", "autre", ""), (".odysseus-copie-aa-1", "x", PIECE, "", root, 1000),
                  (".odysseus-copie-aa-2", "y", PIECE, ""))
        self.assertEqual(self.tidied(), ([("supprimé", "y")], {n: n for n in ("Documents", ".odysseus-copie-aa-1", "P/a")}))

    def test_strange_names(self):
        """Un nom qui n'est pas de l'UTF-8, ou trop long pour y ajouter « (inachevé) »."""
        name, long = "caf\udce9\n.txt", "n" * 250 + ".mkv"
        unfinished.note(f"{self.d}/.odysseus-ancien-aa-1", name, WHOLE)
        self.dead(Path(unfinished._book_path).read_bytes(), (".odysseus-copie-aa-2", long, PIECE, ""))
        unfinished._notes.clear()
        self.put(".odysseus-ancien-aa-1", ".odysseus-copie-aa-2")
        self.assertEqual(self.tidied(), ([("là", name), ("supprimé", long)], {name: ".odysseus-ancien-aa-1"}))

    def test_refused(self):
        """Dossier devenu illisible, serveur qui refuse : une autre fois."""
        self.put(".odysseus-copie-aa-1")
        self.dead((".odysseus-copie-aa-1", "x", PIECE, ""))
        with mock.patch.object(unfinished.os, "listdir", side_effect=PermissionError):
            unfinished._adopt()
        unfinished._adopt()
        with mock.patch.object(unfinished, "_put_away", side_effect=PermissionError):
            self.assertEqual(unfinished.tidy(), [])
        self.assertTrue(unfinished.waiting())
        self.assertEqual(unfinished.tidy(), [("supprimé", "x")])

    def test_silent_nas_is_not_empty(self):
        self.put(f"P/.odysseus-{SMALL}-aa-1")
        self.dead(("P", "P", TREE, "aa"))
        with mock.patch.object(fsinfo.os, "scandir", side_effect=OSError(errno.EHOSTDOWN, "Host is down")):
            self.assertEqual(unfinished.tidy(), [])
        self.assertEqual(self.tidied(), ([("supprimé", "P")], {}))

    # -- pendant qu'Odysseus tourne ------------------------------------------------------------------------------------

    def transfer(self, *names, move: bool = False) -> Job:
        os.makedirs(f"{self.d}/arrivée", exist_ok=True)
        return Job("essai", lambda j: fileops.transfer(j, [f"{self.d}/{n}" for n in names], f"{self.d}/arrivée",
                                                       lambda c: ("skip", True), move=move)).run_sync()

    def test_nothing_left(self):
        """Opération finie, refusée ou annulée : plus de note, plus de carnet."""
        self.put("a", "P/b", "P/s/c")
        self.assertEqual(self.transfer("a", "P", "absent").state, "done")
        with mock.patch.object(fsinfo, "create", side_effect=OSError(28, "plein")):
            self.assertEqual(len(self.transfer("P").result.errors), 0)       # déjà là : rien à copier
            shutil.rmtree(f"{self.d}/arrivée")
            self.assertEqual(len(self.transfer("a", "P").result.errors), 3)
        with mock.patch.object(Job, "check_cancel", side_effect=fileops.Cancelled):
            shutil.rmtree(f"{self.d}/arrivée")
            self.assertEqual(self.transfer("a", "P").state, "cancelled")
        self.assertEqual((unfinished._notes, os.listdir(self.books)), ({}, []))

    def test_key_pulled_out(self):
        """Morceau impossible à retirer : noté avec son dossier, il l'est maintenant à part, sur le disque de ce dossier."""
        self.put("P/s/c")
        real = os.remove
        with mock.patch.object(fsinfo, "create", side_effect=lambda p, m: self.pulled(p)), \
                mock.patch.object(fileops.os, "remove",
                                  side_effect=lambda p: real(p) if "odysseus-" + SMALL not in p else self.refuse()):
            self.assertEqual(len(self.transfer("P").result.errors), 1)
        self.assertTrue(unfinished.waiting())
        [n] = unfinished._notes.values()
        self.assertEqual((n.name, n.kind, n.volume), ("c", PIECE, fsinfo.volume_key(self.d + "/")))
        self.assertEqual(unfinished.tidy(), [("supprimé", "c")])
        self.assertEqual(os.listdir(f"{self.d}/arrivée/P/s"), [])

    def pulled(self, path: str):
        """Un fichier créé, puis plus rien ne répond : même son disque n'est plus celui qu'on croyait."""
        fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL, 0o600)
        unfinished._volume = ("", "")
        return fd

    def refuse(self):
        raise OSError(5, "Input/output error")

    def test_rename_outside_a_task(self):
        """F2 qui ne change que la casse, dans le fil principal."""
        self.put("Photo.JPG")
        with mock.patch.object(unfinished, "note", side_effect=unfinished.note) as note:
            fileops.rename(f"{self.d}/Photo.JPG", "photo.jpg")
        self.assertEqual((note.call_count, os.listdir(self.books)), (1, []))
        self.assertEqual(sorted(os.listdir(self.d)), ["carnets", "photo.jpg"])

    def test_folder_renamed_meanwhile(self):
        for name, kind in ((".odysseus-copie-aa-1", PIECE), ("s", TREE)):
            unfinished.note(f"{self.d}/P/{name}", "x", kind, "aa")
        unfinished.follow(f"{self.d}/P", f"{self.d}/Q")
        unfinished.follow(f"{self.d}/Q/s", f"{self.d}/Q/t")
        self.assertEqual(sorted(unfinished._notes), [f"{self.d}/Q/.odysseus-copie-aa-1", f"{self.d}/Q/t"])
        lines = Path(unfinished._book_path).read_bytes().splitlines()
        self.assertEqual({unfinished._read(line).tmp for line in lines[:2]}, set(unfinished._notes))

    def test_on_disk_before_it_hides_something(self):
        """Avant de cacher un élément de l'utilisateur, la note est sur le disque ; les autres, quelques secondes après."""
        with mock.patch.object(unfinished.os, "fdatasync") as sync, mock.patch.object(unfinished, "SYNC_S", 0.05):
            unfinished.note(f"{self.d}/.odysseus-ancien-aa-1", "x", WHOLE, sure=True)
            self.assertEqual(sync.call_count, 1)
            for i in range(20):
                unfinished.note(f"{self.d}/.odysseus-copie-aa-{i}", "x")
            time.sleep(0.3)
            self.assertEqual(sync.call_count, 2)

    def test_batch_in_a_circle(self):
        """Renommage multiple arrêté au milieu d'un échange : couleur et emblèmes suivent l'élément rendu."""
        self.put("A/a", "B/b")
        real, told = fileops._rename_new, []

        def stopped(src, dst):
            if dst.endswith("/A"):
                raise KeyboardInterrupt
            real(src, dst)
        with mock.patch.object(fileops, "_rename_new", stopped), self.assertRaises(KeyboardInterrupt):
            batchrename.apply([(f"{self.d}/A", "B"), (f"{self.d}/B", "A")])
        [n] = unfinished._notes.values()
        n.waiting = True
        with mock.patch("odysseus.backend.folder_prefs.moved", lambda a, b: told.append(os.path.basename(b))):
            self.assertEqual(self.tidied(), ([("là", "A")], {"A/a": "A/a", "B/b": "B/b"}))
        self.assertEqual(told, ["A"])


if __name__ == "__main__":
    unittest.main()
