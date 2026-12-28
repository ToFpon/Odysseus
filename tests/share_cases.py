"""Partages réseau de GVfs (WebDAV, FTP, SFTP) : de vrais démons devant un serveur d'essai (`fake_share`). Ce que le
serveur refuse ne doit jamais coûter un original. Lancé par test_shares.py dans un processus à part, avec son bus."""

import contextlib
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

BASE = tempfile.mkdtemp(prefix="odysseus-partage-")
os.environ["HOME"] = os.path.join(BASE, "home")
os.mkdir(os.environ["HOME"])
for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ.pop(var, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fake_share  # noqa: E402

GVFSD = fake_share.prepare(BASE)

from gi.repository import Gio  # noqa: E402

from odysseus.backend import archive, fileops, fsinfo, gioops, images, keep, pdf, playlist, search, tags, tools  # noqa: E402
from odysseus.backend.engine import Job, Original  # noqa: E402
from odysseus.i18n import tr  # noqa: E402

BIG = 1500000               # plus que ce que le serveur accepte quand il a peu de place


def tearDownModule():
    GVFSD.terminate()
    GVFSD.wait()
    subprocess.run(["fusermount", "-uz", os.path.join(BASE, "run", "gvfs")], stderr=subprocess.DEVNULL)
    shutil.rmtree(BASE, ignore_errors=True)


def write(path: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def windows_zip(path: str, files: dict) -> str:
    """Sans droits Unix : 7-Zip n'a rien à changer par le chemin FUSE, qui le refuse."""
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2026, 1, 2, 3, 4, 6))
            info.create_system, info.external_attr = 0, 0x20
            z.writestr(info, data)
    return path


class OnShare:
    kind = ""
    linked = bool(os.environ.get("LIEN"))        # le dossier du partage est atteint par un raccourci du dossier personnel

    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp(dir=BASE)
        cls.share = fake_share.Sftp(root) if cls.kind == "sftp" else fake_share.Share(cls.kind, root)
        for name in unittest.defaultTestLoader.getTestCaseNames(cls):
            os.mkdir(os.path.join(cls.share.root, name))
        cls.share.mount()

    @classmethod
    def tearDownClass(cls):
        cls.share.shutdown()

    def setUp(self):
        self.here = tempfile.mkdtemp(dir=BASE)
        self.there = os.path.join(self.share.root, self._testMethodName)       # ce qui est vraiment sur le serveur
        self.far = os.path.join(self.share.path, self._testMethodName)         # le même dossier, vu par GVfs
        if self.linked:
            link = f"{tempfile.mkdtemp(dir=BASE)}/raccourci"
            os.symlink(self.far, link)
            self.far = link
        self.addCleanup(self.share.sane)

    def tearDown(self):
        left = [n for _r, _d, names in os.walk(self.there) for n in names if n.startswith(".")]
        self.assertEqual(left, [], "restes sur le serveur")
        self.assertEqual(os.listdir(fileops.WORK_DIR) if os.path.isdir(fileops.WORK_DIR) else [], [], "restes ici")

    def run_job(self, func, state="done"):
        job = Job("essai", func).run_sync()
        self.assertEqual(job.state, state, job.error)
        return job

    def tree(self) -> dict:
        """Ce qui est sur le serveur : {chemin: taille}."""
        return {os.path.relpath(os.path.join(root, n), self.there): os.path.getsize(os.path.join(root, n))
                for root, _dirs, names in os.walk(self.there) for n in names}


    def test_saved_by_someone_else(self):
        """« Remplacer » pour tous, puis un collègue enregistre un des suivants : sans corbeille là-bas, sa version était
        perdue. La question est reposée pour lui, et pour lui seul."""
        if self.kind == "ftp":
            self.skipTest("dates à la minute près")
        names, asked = [f"{n}.txt" for n in range(6)], []
        for name in names:
            write(f"{self.here}/{name}", b"nouveau")
            write(f"{self.there}/{name}", b"ancien")
            os.utime(f"{self.there}/{name}", (10**9, 10**9))

        def ask(c):
            asked.append((os.path.basename(c.dst), bool(c.again)))
            if len(asked) > 1:
                return "skip", False
            write(f"{self.there}/3.txt", b"celui du collegue")
            return "replace", True
        self.run_job(lambda j: fileops.transfer(j, [f"{self.here}/{n}" for n in names], self.far, ask))
        self.assertEqual(asked, [("0.txt", False), ("3.txt", True)])
        self.assertEqual(self.tree(), {n: 17 if n == "3.txt" else 7 for n in names})

    def test_undo_a_rewrite(self):
        """F8 (avec sa sauvegarde .bak) et Annoter là-bas : Ctrl+Z, Ctrl+Maj+Z, Ctrl+Z, même un peu plus tard. Dates et
        inodes y bougent tout seuls : un contrôle trop strict aurait répondu « Modifié depuis »."""
        def content():
            out = {}
            for name in self.tree():
                with open(os.path.join(self.there, name), "rb") as f:
                    out[name] = f.read()
            return out

        def replace(job):
            return search.apply_replace(search.Query(pattern="chat", folder=self.far),
                                        {self.far + "/note.txt": {1: "un chat"}}, "chien", job=job)

        def annotate(_job):
            path = self.far + "/photo.png"
            return images.write_safely(path, lambda tmp: write(tmp, b"image et dessin"), Original.read(path))
        write(self.there + "/note.txt", b"un chat\n")
        write(self.there + "/photo.png", b"image")
        before = content()
        steps = [fileops.trail(self.run_job(replace)).kept[0], self.run_job(annotate).result[1][0]]
        after = content()
        self.assertEqual(after, {"note.txt": b"un chien\n", "note.txt.bak": b"un chat\n",
                                 "photo.png": b"image et dessin"})
        for redo, wanted in ((False, before), (True, after), (False, before)):
            time.sleep(3)
            steps = [keep.replay(step, redo, keep.Backups("essai")) for step in steps]
            self.assertEqual(content(), wanted)


    def test_originals_wait_in_the_trash(self, lost=()):
        """Ce serveur garde une demi-minute en mémoire ce qu'on lui envoie, et rien ne peut lui demander de l'écrire : courant
        coupé là-bas, tout ce qu'on venait d'y déplacer était perdu. Les originaux attendent à la corbeille, d'un bloc."""
        old = os.fsdecode(b"caf\xe9.txt")                    # un nom d'avant l'UTF-8
        for name in ("Photos/a.jpg", "Photos/Été/b.jpg", f"Photos/{old}", "film.mkv", old):
            write(f"{self.here}/{name}", os.fsencode(name) * 10_000)
        res = self.run_job(lambda j: fileops.transfer(j, [f"{self.here}/{n}" for n in ("Photos", "film.mkv", old)], self.far,
                                                      lambda c: ("skip", True), True)).result
        self.assertEqual((res.errors, os.listdir(self.here), len(self.tree())), ([], [], 5))
        uris = [uri for _place, uri, *_rest in res.aside]
        self.assertEqual(sorted(os.path.basename(i.get_attribute_as_string("trash::orig-path"))
                                for i in fileops.look_in_trash(uris).values()), ["Photos", r"caf\xe9.txt", "film.mkv"])
        for name, spoil in lost:
            spoil(f"{self.there}/{name}")
        kept = [os.path.basename(p) for p in fileops.let_go(Job("", None), res.aside)]
        self.assertEqual((kept, len(fileops.look_in_trash(uris))), ([name for name, _how in lost], len(lost)))

    def test_originals_stay_in_the_trash(self):
        """Il a perdu le courant avant : ce qu'il n'a plus reste à la corbeille."""
        self.test_originals_wait_in_the_trash([("Photos", shutil.rmtree)])

    def test_originals_cut_short_there(self):
        """La fin du film n'était pas encore sur son disque. D'un FTP, GVfs annonce toujours l'ancienne taille."""
        self.test_originals_wait_in_the_trash([("film.mkv", lambda p: os.truncate(p, 70_000))])


    def test_to_another_nas(self):
        """D'un NAS à un autre, d'un téléphone à un NAS : un seul « disque » pour le noyau. Un fichier choisi seul passait pour
        un simple renommage : GVfs le copiait, et supprimait aussitôt l'original. Pareil pour Ctrl+Z."""
        other = fake_share.Share("ftp", tempfile.mkdtemp(dir=BASE))
        other.mount()
        self.addCleanup(other.shutdown)
        for name in ("Lot/a", "film", "note"):
            write(f"{self.there}/{name}", name.encode() * 1000)
        write(f"{other.root}/note", b"ancienne")
        waited, real = [], fileops._copy_whole
        with mock.patch.object(fileops, "outwait", lambda _job: waited.append(sorted(self.tree()))):
            res = self.run_job(lambda j: fileops.transfer(j, [f"{self.far}/{n}" for n in ("Lot", "film", "note")], other.path,
                                                          lambda c: ("replace", False), True)).result
        self.assertEqual((res.errors, waited, self.tree(), sorted(os.listdir(other.root)), os.path.getsize(f"{other.root}/note")),
                         ([], [["Lot/a", "film", "note"]], {}, ["Lot", "film", "note"], 4000))
        with mock.patch.object(fileops, "_copy_whole", side_effect=real) as ours:
            self.run_job(lambda j: fileops.move_new(f"{other.path}/film", f"{self.far}/film", j))
        self.assertEqual((ours.call_count, self.tree(), sorted(os.listdir(other.root))), (1, {"film": 4000}, ["Lot", "note"]))

    def test_delete_after(self):
        """Compresser ou extraire sur le serveur en supprimant l'original, qui y est aussi, sans corbeille : il attend que ce
        qu'on en a tiré soit vraiment écrit, et reste s'il en manque."""
        if self.kind == "ftp":
            self.skipTest("rangés sur un FTP, 7-Zip ne sait pas les lire")
        cases = [(tool, *how) for tool in ("compresser", "extraire")
                 for how in (("gardé", None), ("coupé", lambda p: os.truncate(p, 100)), ("perdu", os.remove))]
        for tool, what, _spoil in cases:         # avant que GVfs ne lise le dossier : il en garde la liste
            folder = tempfile.mkdtemp(dir=self.here) if tool == "extraire" else f"{self.there}/{tool} {what}"
            for name in ("note", "P/doc"):
                write(f"{folder}/{name}", os.urandom(90_000))
            if tool == "extraire":
                os.mkdir(f"{self.there}/{tool} {what}")
                shutil.make_archive(f"{self.there}/{tool} {what}/x", "zip", folder)
        for tool, what, spoil in cases:
            there, far, waited = f"{self.there}/{tool} {what}", f"{self.far}/{tool} {what}", []
            originals, made = ({"P", "note"}, "x.zip") if tool == "compresser" else ({"x.zip"}, "note")

            def outwait(_job):
                waited.append(sorted(os.listdir(there)))
                with contextlib.suppress(OSError), open("/proc/sys/vm/drop_caches", "w", encoding="ascii") as f:
                    f.write("2")                 # deux minutes après, le chemin FUSE a oublié ses inodes
                if spoil:
                    spoil(f"{there}/{made}")

            def work(job):
                if tool == "compresser":
                    archive.create(job, [f"{far}/note", f"{far}/P"], f"{far}/x.zip",
                                   archive.CreateOptions(fmt="zip", delete_after=True))
                else:
                    archive.extract(job, f"{far}/x.zip",
                                    archive.ExtractOptions(dest=far, subfolder="never", delete_after=True))
                fileops.leave(job)
            with self.subTest(tool, what=what), mock.patch.object(fileops, "outwait", outwait):
                said = self.run_job(work, "failed" if spoil else "done").error
                self.assertEqual((waited, originals & set(os.listdir(there)), "Rien n'a été supprimé" in said),
                                 ([["P", "note", "x.zip"]], originals if spoil else set(), bool(spoil)))

    def test_by_its_address(self):
        """Par GIO (NAS ouvert sans chemin FUSE, éléments venus de Drive) : un vieux nom, pas en UTF-8, arrêtait tout, et ce
        qu'on avait copié avant était retiré d'ici sans laisser au serveur le temps d'écrire ; une panne imprévue, pareil."""
        names, waited, real = ["a.txt", os.fsdecode(b"caf\xe9.txt"), "c.txt"], [], gioops._copy_tree
        for breaks in (False, True):
            here = tempfile.mkdtemp(dir=self.here)
            for name in names:
                write(f"{here}/{name}", os.fsencode(name) * 100)

            def copy(job, src, *rest):
                if breaks and src.get_basename() == "c.txt":
                    raise RuntimeError("panne")
                return real(job, src, *rest)
            with self.subTest(breaks), mock.patch.object(gioops, "_copy_tree", copy), \
                    mock.patch.object(gioops, "outwait", lambda _job: waited.append(sorted(os.listdir(here)))):
                job = Job("essai", lambda j: gioops.transfer(j, [f"{here}/{n}" for n in names], self.share.uri.rstrip("/")
                                                             + "/" + self._testMethodName, True)).run_sync()
                self.assertEqual((job.state, sorted(os.listdir(here)), waited),
                                 ("failed" if breaks else "done", sorted(names) if breaks else [], [sorted(names)]))
                self.assertEqual(len(self.tree()), 5 if breaks else 3)

    def test_saved_there_meanwhile(self):
        """Déplacer de là-bas à ici, par son adresse : y retirer les originaux un par un prend des minutes sur un serveur lent.
        Celui qu'un collègue enregistrait pendant ce temps, déjà contrôlé, partait avec les autres."""
        lot, saved, real = f"{self.there}/Lot", [], Gio.File.delete
        for name in "abc":
            write(f"{lot}/{name}", b"avant")

        def delete(f, *args):
            real(f, *args)
            if not saved:                                # le premier vient de partir
                saved.append(sorted(os.listdir(lot))[0])
                write(f"{lot}/{saved[0]}", b"du collegue")
        with mock.patch.object(Gio.File, "delete", delete), mock.patch.object(fileops.Listing, "stale", True, create=True):
            res = self.run_job(lambda j: gioops.transfer(j, [f"{self.share.uri.rstrip('/')}/{self._testMethodName}/Lot"],
                                                         self.here, True)).result
        self.assertEqual((self.tree(), [why for _p, why in res.errors]),
                         ({f"Lot/{saved[0]}": 11}, [tr("Modifié depuis : laissé tel quel")]))
        self.assertEqual([os.path.getsize(f"{self.here}/Lot/{name}") for name in "abc"], [5, 5, 5])

    def test_saved_during_the_last_look(self):
        """Le dernier regard sur les originaux est lui-même long (tous les dossiers d'un serveur lent). Celui qu'un collègue
        enregistre à ce moment-là, déjà lu, partait ; pareil pour une copie qu'il retouche là-bas pendant qu'on retire les
        premiers originaux (rapport de Codex sur la 3.0.3 à venir)."""
        base = f"{self.share.uri.rstrip('/')}/{self._testMethodName}"
        for what in ("original", "copie"):
            top, far = (self.there, self.here) if what == "original" else (self.here, self.there)
            for name in ("a", "b", "S/c"):
                write(f"{top}/{what}/{name}", b"avant")
            look, out, touched = gioops._look, gioops.take_out, []

            def last_look(root, *args):
                seen = look(root, *args)
                if root.get_uri().endswith("/original") and root.get_uri().startswith(base):
                    touched.append(1)
                    if len(touched) == 2:                # avant de copier ; puis juste avant de retirer
                        write(f"{self.there}/original/a", b"du collegue")
                return seen

            def take_out(path, seen):
                out(path, seen)
                if not touched:                          # le premier original vient de partir
                    left = [n for n in "ab" if os.path.exists(f"{top}/{what}/{n}")]
                    touched.append(left[0])
                    write(f"{far}/{what}/{left[0]}", b"du collegue")
            with self.subTest(what), mock.patch.object(gioops, "_look", last_look), \
                    mock.patch.object(gioops, "take_out", take_out), mock.patch.object(fileops.Listing, "stale", True, create=True), \
                    mock.patch.object(gioops, "outwait", lambda _job: None):
                ends = (f"{base}/original", self.here) if what == "original" else (f"{self.here}/copie", base)
                res = self.run_job(lambda j: gioops.transfer(j, [ends[0]], ends[1], True)).result
                self.assertEqual(len(res.errors), 1)
                self.assertTrue(os.path.exists(f"{top}/{what}/{'a' if what == 'original' else touched[0]}"))

    def test_original_changes_while_compared(self):
        """Déplacement depuis ici arrêté : avant de retirer la copie entamée, on la compare à l'original. Un collègue l'enregistre
        ou le supprime là-bas pendant ce temps : la copie partait, peut-être le dernier exemplaire (rapport de Codex)."""
        uri = f"{self.share.uri.rstrip('/')}/{self._testMethodName}"
        for n, what in enumerate(("rien", "enregistré", "supprimé")):
            with self.subTest(what):
                for name in "abc":
                    write(f"{self.there}/{n}/{name}", b"avant")
                compare, copy, seen, copied = fileops.same_bytes, gioops._Progress.finished, [], []

                def compared(origin, target, cancel, size):
                    same = compare(origin, target, cancel, size)
                    if not seen:
                        seen.append(origin.get_basename())
                        path = f"{self.there}/{n}/{seen[0]}"
                        if what == "enregistré":
                            write(path, b"du collegue")
                        elif what == "supprimé":
                            os.remove(path)
                    return same

                def finished(prog, size):
                    copy(prog, size)
                    copied.append(size)
                    if len(copied) == 2:
                        prog.job.cancel()
                with mock.patch.object(fileops, "same_bytes", compared), mock.patch.object(gioops._Progress, "finished", finished), \
                        mock.patch.object(gioops, "_trust", lambda _p: "loose"):
                    job = self.run_job(lambda j: gioops.transfer(j, [f"{uri}/{n}"], self.here, True), "cancelled")
                folder = f"{self.here}/{n}"
                left = os.listdir(folder) if os.path.isdir(folder) else []
                self.assertEqual((len(seen), left), (1, [] if what == "rien" else seen))
                self.assertEqual([os.path.basename(p) for p, _m in job.partial.errors], left)

    def test_copy_replaced_during_the_last_look(self):
        """Le même déplacement arrêté, vu de l'autre côté : c'est la copie qu'on remplace, pendant qu'on redemande l'original au
        serveur, ou juste après l'avoir comparée quand c'est elle qui est là-bas. Le nouveau document partait."""
        uri = f"{self.share.uri.rstrip('/')}/{self._testMethodName}"
        for n, (way, replaced) in enumerate((w, r) for w in ("de là-bas", "vers là-bas") for r in (False, True)):
            with self.subTest(way, replaced=replaced):
                home, real_dst = (self.there, self.here) if way == "de là-bas" else (self.here, self.there)
                for name in "abc":
                    write(f"{home}/{n}/{name}", b"avant")
                os.makedirs(self.there, exist_ok=True)
                compare, copy, ask, seen, copied = fileops.same_bytes, gioops._Progress.finished, gioops.last_look, [], []

                def swap():
                    if replaced:
                        path = f"{real_dst}/{n}/{seen[0]}"
                        write(path + ".neuf", b"neuf!")              # même taille : c'est la date, ou l'inode, qui le dit
                        os.utime(path + ".neuf", (1e9, 1e9))
                        os.replace(path + ".neuf", path)

                def compared(origin, target, cancel, size):
                    same = compare(origin, target, cancel, size)
                    if not seen:
                        seen.append(origin.get_basename())
                        if way != "de là-bas":
                            swap()
                    return same

                def asked(f, *a):
                    now = ask(f, *a)
                    if way == "de là-bas" and seen and len(seen) == 1 and f.get_basename() == seen[0]:
                        seen.append("")
                        swap()
                    return now

                def finished(prog, size):
                    copy(prog, size)
                    copied.append(size)
                    if len(copied) == 2:
                        prog.job.cancel()
                src, dst = (f"{uri}/{n}", self.here) if way == "de là-bas" else (f"{self.here}/{n}", uri)
                with mock.patch.object(fileops, "same_bytes", compared), mock.patch.object(gioops, "last_look", asked), \
                        mock.patch.object(gioops._Progress, "finished", finished), \
                        mock.patch.object(gioops, "_trust", lambda _p: "loose"):
                    job = self.run_job(lambda j: gioops.transfer(j, [src], dst, True), "cancelled")
                folder = f"{real_dst}/{n}"
                left = {f: open(f"{folder}/{f}", "rb").read() for f in os.listdir(folder)} if os.path.isdir(folder) else {}
                self.assertEqual(left, {seen[0]: b"neuf!"} if replaced else {})
                self.assertEqual([os.path.basename(p) for p, _m in job.partial.errors], list(left))
                self.assertEqual(sorted(os.listdir(f"{home}/{n}")), ["a", "b", "c"])

    def test_writing_program_there(self):
        """Un programme d'ici a encore le fichier du serveur ouvert pour y écrire, par le chemin de GVfs : il ne part pas."""
        uri = f"{self.share.uri.rstrip('/')}/{self._testMethodName}"
        for n, (module, top) in enumerate(((fileops, self.far), (gioops, uri))):
            for name in "abc":
                write(f"{self.there}/{n}/{name}", b"avant")
            with self.subTest(module.__name__):
                try:
                    program = open(f"{self.far}/{n}/b", "ab")
                except OSError as e:
                    self.skipTest(f"ce serveur n'ajoute rien à un fichier : {e}")
                fsinfo._writers = (0.0, 0.0, {}, {})
                more = ((lambda _c: ("merge", True)),) if module is fileops else ()
                with program:
                    res = self.run_job(lambda j: module.transfer(j, [f"{top}/{n}"], self.here, *more, True)).result
                    self.assertEqual(os.listdir(f"{self.there}/{n}"), ["b"])
                self.assertEqual([(os.path.basename(p), why) for p, why in res.errors],
                                 [("b", tr("Encore ouvert dans un programme : original gardé"))])


class AnswersLate(OnShare):
    """WebDAV, FTP : le serveur n'accepte ou ne refuse un fichier qu'à la fin de l'envoi."""

    def test_refused_copy_and_move(self):
        """Une copie tronquée ou absente était « réussie » (FTP), et le déplacement retirait l'original."""
        big = write(self.here + "/Film/film.mkv", os.urandom(BIG))
        write(self.here + "/Film/affiche.jpg", b"petite")
        self.share.room = 1000000
        for move in (False, True):
            with self.subTest(move=move):
                res = self.run_job(lambda j: fileops.transfer(j, [self.here + "/Film"], self.far,
                                                              lambda c: ("merge", True), move)).result
                self.assertEqual([os.path.basename(p) for p, _why in res.errors], ["film.mkv"])
                self.assertEqual(self.tree(), {"Film/affiche.jpg": 6})
                self.assertEqual(os.path.getsize(big), BIG)

    def test_refused_split_keeps_original(self):
        film = write(self.here + "/film.mkv", os.urandom(BIG))
        self.share.room = 400000
        self.run_job(lambda j: tools.split_file(j, film, 600000, self.far, remove_original=True), "failed")
        self.assertEqual((os.path.getsize(film), self.tree()), (BIG, {}))

    def test_refused_archive_keeps_sources(self):
        film = write(self.here + "/film.mkv", os.urandom(BIG))
        self.share.room = 1000000
        for o in (dict(fmt="zip"), dict(fmt="tar.gz"), dict(fmt="7z", volume_size="1200k")):
            with self.subTest(o):
                self.run_job(lambda j: archive.create(j, [film], f"{self.far}/film.{o['fmt']}",
                                                      archive.CreateOptions(delete_after=True, **o)), "failed")
                self.assertEqual((os.path.getsize(film), self.tree()), (BIG, {}))

    def test_refused_extraction_keeps_archive(self):
        path = windows_zip(self.here + "/lot.zip", {"Lot/film.mkv": os.urandom(BIG), "Lot/note.txt": b"petite"})
        self.share.room = 1000000
        self.run_job(lambda j: archive.extract(j, path, archive.ExtractOptions(dest=self.far, delete_after=True)),
                     "failed")
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.tree(), {})

    def test_undo_and_redo_a_move(self):
        """Ctrl+Z vers le partage : le chemin FUSE refusait de poser les droits, rien n'y revenait. Refusé par le serveur
        (plus de place) : l'élément reste ici, entier."""
        write(self.there + "/Lot/note.txt", b"note")
        write(self.there + "/Lot/Été/film.mkv", os.urandom(BIG))
        before = self.tree()
        job = self.run_job(lambda j: fileops.transfer(j, [self.far + "/Lot"], self.here, None, move=True))
        moves = job.result.new_moves
        self.assertEqual((len(moves), self.tree()), (1, {}))

        def replay(back):
            def work(j):
                for old, new in moves:
                    fileops.move_new(*((str(new), str(old)) if back else (str(old), str(new))), j)
            return work
        self.share.room = 1000000
        job = self.run_job(replay(back=True), "failed")
        self.assertIn("film.mkv", job.error)
        self.assertEqual((self.tree(), os.path.getsize(self.here + "/Lot/Été/film.mkv")), ({}, BIG))
        self.share.room = None
        for _n in range(2):
            self.run_job(replay(back=True))
            self.assertEqual((self.tree(), os.listdir(self.here)), (before, []))
            self.run_job(replay(back=False))
            self.assertEqual((self.tree(), os.listdir(self.here)), ({}, ["Lot"]))

    def test_cancel_leaves_nothing(self):
        """« Annuler » pendant que le serveur se fait attendre : rien là-bas, l'original ici."""
        film = write(self.here + "/film.mkv", os.urandom(BIG))
        self.share.slow = 1.5
        for name, func in (("découper", lambda j: tools.split_file(j, film, 600000, self.far, remove_original=True)),
                           ("compresser", lambda j: archive.create(j, [film], self.far + "/film.7z",
                                                                   archive.CreateOptions(fmt="7z", delete_after=True)))):
            with self.subTest(name):
                job = Job("essai", func)
                threading.Timer(1, job.cancel).start()
                job.run_sync()
                self.assertEqual((job.state, os.path.getsize(film)), ("cancelled", BIG), job.error)
                time.sleep(1.5)                     # rien n'arrive après coup
                self.assertEqual(self.tree(), {})


class FtpTest(AnswersLate, unittest.TestCase):
    kind, linked = "ftp", True


@unittest.skipUnless(os.path.exists(fake_share.SFTP_SERVER) and os.path.exists(fake_share.GVFSD + "-sftp"),
                     "openssh-sftp-server ou gvfsd-sftp absent")
class SftpTest(OnShare, unittest.TestCase):
    """Remplacer un fichier d'un partage SFTP (ou SMB, AFP) : GVfs, la bibliothèque de Samba et 7-Zip SUPPRIMENT l'ancien,
    puis renomment le nouveau. Renommage refusé, connexion coupée entre les deux : les deux versions étaient perdues."""

    kind = "sftp"

    def content(self, folder: str) -> dict:
        out = {}
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), "rb") as f:
                out[name] = f.read()
            if out[name].startswith(b"PK"):
                with zipfile.ZipFile(os.path.join(folder, name)) as z:
                    out[name] = b"zip " + b" ".join(sorted(n.encode() for n in z.namelist()))
        return out

    def test_refused_rename(self):
        """Le renommage n° 1, 2, 3… est refusé, ou tous à partir de là : reste l'ancien ou le nouveau, entier ;
        s'il n'est plus sous son nom, l'erreur dit où il est."""
        chat, chien, replace = b"un chat\n", b"un chien\n", ("replace", True)
        new = write(self.here + "/note.txt", chien)
        lot = windows_zip(self.here + "/lot.zip", {"note.txt": chien})

        def text(j, there, backup=False):
            return search.apply_replace(search.Query(pattern="chat", folder=there),
                                        {there + "/note.txt": {1: "un chat"}}, "chien", backup, job=j)[2]
        text_bak = functools.partial(text, backup=True)

        def extract(j, there):
            archive.extract(j, lot, archive.ExtractOptions(dest=there, overwrite="overwrite", subfolder="never"))
        changes = [
            (text, "note.txt", chat, chien), (text_bak, "note.txt", chat, chien), (extract, "note.txt", chat, chien),
            (lambda j, there: fileops.transfer(j, [new], there, lambda c: replace), "note.txt", chat, chien),
            (lambda j, there: fileops.transfer(j, [write(self.here + "/d/note.txt", chien)], there, lambda c: replace,
                                               True), "note.txt", chat, chien),
            (lambda j, there: archive.add_to_archive(j, there + "/lot.zip", [new]),
             "lot.zip", b"zip a.txt", b"zip a.txt note.txt"),
            (lambda j, there: archive.rename_in_archive(j, there + "/lot.zip", "a.txt", "b.txt"),
             "lot.zip", b"zip a.txt", b"zip b.txt")]
        for i, (n, ranks) in enumerate((n, ranks) for n in range(len(changes)) for ranks in (
                (1,), (2,), (3,), (4,), (1, 2, 3, 4, 5, 6), (2, 3, 4, 5, 6), (3, 4, 5, 6), ())):
            with self.subTest(change=n, ranks=ranks):
                change, name, before, after = changes[n]
                there = f"{self.there}/{i}"
                write(f"{there}/{name}", chat)
                if name == "lot.zip":
                    windows_zip(f"{there}/{name}", {"a.txt": b"a"})
                self.share.refuse(*ranks)
                job = Job("essai", lambda j: change(j, f"{self.far}/{i}")).run_sync()
                self.share.sane()
                files, said = self.content(there), job.error or str(getattr(job.result, "errors", job.result) or "")
                if files.get(name) in (before, after):
                    self.assertEqual(sorted(files), [name] + ["note.txt.bak"] * (change is text_bak and not said), said)
                    self.assertEqual(files[name] == after, not said, said)
                else:                                       # l'ancien est à côté…
                    self.assertGreater(len(ranks), 1)
                    self.assertTrue([n for n, data in files.items() if data == before and n in said], said)
                    if change in (text, text_bak):          # … et le nouveau ici : il n'existe nulle part ailleurs
                        mine = os.path.join(os.environ["HOME"], name)
                        self.assertIn(mine, said)
                        with open(mine, "rb") as f:
                            self.assertEqual(f.read(), after)
                        os.remove(mine)
                shutil.rmtree(there)

    def test_move_within_the_share(self):
        """Déplacer d'un dossier à l'autre du partage, « Remplacer » ; et le film sorti du dossier « Film.mkv » dont il
        prend la place. Renommages refusés : le nouveau et l'ancien sont toujours là, et c'est dit."""
        refused = [(), *((n,) for n in range(1, 6)), *(tuple(range(n, 9)) for n in range(1, 6))]
        for i, (film, ranks) in enumerate((film, ranks) for film in (False, True) for ranks in refused):
            with self.subTest(film=film, ranks=ranks):
                there, far = f"{self.there}/{i}", f"{self.far}/{i}"
                src = "Film.mkv/Film.mkv" if film else "A/Film.mkv"
                write(f"{there}/{src}", b"nouveau")
                write(f"{there}/" + ("Film.mkv/ancien" if film else "Film.mkv"), b"ancien")
                self.share.refuse(*ranks)
                job = Job("essai", lambda j: fileops.transfer(j, [f"{far}/{src}"], far, lambda c: ("replace", False),
                                                              True)).run_sync()
                self.share.sane()
                said = job.error or "".join(f"{p} : {m}" for p, m in job.result.errors)
                files = {}
                for folder, _dirs, names in os.walk(there):
                    for name in names:
                        with open(os.path.join(folder, name), "rb") as f:
                            files[os.path.relpath(f.name, there)] = f.read()
                if files.get("Film.mkv") == b"nouveau":
                    self.assertEqual((list(files), said), (["Film.mkv"], ""))
                else:
                    self.assertEqual(sorted(files.values()), [b"ancien", b"nouveau"])
                    self.assertIn("Film.mkv", said)
                    for hidden in [p.split("/")[0] for p in files if p.startswith(".")]:
                        self.assertIn(hidden, said)
                self.assertTrue(ranks or "Film.mkv" in files, files)
                shutil.rmtree(there)


class DavTest(AnswersLate, unittest.TestCase):
    kind = "dav"

    def test_refused_change_keeps_archive(self):
        """7-Zip supprime l'ancienne archive avant de renommer la nouvelle : refusée, il ne restait rien."""
        write(self.here + "/doc/a.txt", b"a" * 1000)
        extra = write(self.here + "/b.bin", os.urandom(5000))
        for fmt in ("zip", "7z", "tar"):
            subprocess.run(["7z", "a", "-bso0", f"{self.there}/lot.{fmt}", "doc"], cwd=self.here, check=True)
        for fmt in ("zip", "7z", "tar"):
            with self.subTest(fmt):
                before = self.tree()
                self.share.room = 0
                self.run_job(lambda j: archive.add_to_archive(j, f"{self.far}/lot.{fmt}", [extra]), "failed")
                self.assertEqual(self.tree(), before)
                self.share.room = None
                self.run_job(lambda j: archive.add_to_archive(j, f"{self.far}/lot.{fmt}", [extra]))
                self.assertGreater(self.tree()[f"lot.{fmt}"], before[f"lot.{fmt}"])

    def test_extract_linux_archive(self):
        """Archive faite sous Linux (droits, liens, dossier fermé) : tout ce que le serveur sait garder arrive."""
        write(self.here + "/Lot/a.sh", b"#!/bin/sh\n")
        os.chmod(self.here + "/Lot/a.sh", 0o755)
        write(self.here + "/Lot/cd/lu.txt", b"lu")
        os.symlink("a.sh", self.here + "/Lot/lien")
        os.link(self.here + "/Lot/a.sh", self.here + "/Lot/double.sh")
        os.chmod(self.here + "/Lot/cd", 0o555)
        self.addCleanup(os.chmod, self.here + "/Lot/cd", 0o755)
        subprocess.run(["tar", "-cf", "lot.tar", "Lot"], cwd=self.here, check=True)
        job = self.run_job(lambda j: archive.extract(j, self.here + "/lot.tar",
                                                     archive.ExtractOptions(dest=self.far, delete_after=True)))
        self.assertEqual(self.tree(), {"Lot/a.sh": 10, "Lot/double.sh": 10, "Lot/cd/lu.txt": 2})
        self.assertEqual(job.skipped_links, [("Lot/lien", "")])
        self.assertTrue(os.path.exists(self.here + "/lot.tar"), "un lien manque : l'archive reste")

    def test_tools_write_there(self):
        """Étiquettes, images, PDF, listes, remplacer : refusés ou perdus par le chemin FUSE d'un serveur un peu lent."""
        self.share.slow = 0.2
        write(self.there + "/note.txt", b"un chat\n")
        write(self.there + "/liste.m3u", b"#EXTM3U\na.mp3\n")
        song = write(self.here + "/b.mp3", b"")
        self.run_job(lambda j: search.apply_replace(search.Query(pattern="chat", folder=self.far),
                                                    {self.far + "/note.txt": {1: "un chat"}}, "chien"))
        with open(self.there + "/note.txt") as f:
            self.assertEqual(f.read(), "un chien\n")
        self.run_job(lambda j: playlist.append(j, self.far + "/liste.m3u", [song]))
        with open(self.there + "/liste.m3u") as f:
            self.assertEqual(f.read().count(".mp3"), 2)
        if images.tool():
            subprocess.run([images.tool(), "-size", "60x40", "gradient:", self.there + "/photo.jpg"], check=True)
            self.run_job(lambda j: images.process(j, [self.far + "/photo.jpg"], images.Options(rotate=90, replace=True)))
            self.run_job(lambda j: images.process(j, [self.far + "/photo.jpg"], images.Options(fmt="png")))
            size = subprocess.run(["identify", "-format", "%wx%h ", self.there + "/photo.jpg", self.there + "/photo.png"],
                                  capture_output=True, text=True).stdout
            self.assertEqual(size, "40x60 40x60 ")
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", self.there + "/a.mp3"], check=True)
            before = keep.Backups("essai").keep(self.far + "/a.mp3")
            tags.write(self.far + "/a.mp3", {"title": ["Été"]})
            self.assertEqual(tags.read(self.there + "/a.mp3")["title"], ["Été"])
            keep.restore(before, self.far + "/a.mp3")                           # Ctrl+Z
            self.assertEqual(tags.read(self.there + "/a.mp3").get("title", []), [])
        if pdf.qpdf() and images.tool():
            subprocess.run([images.tool(), "-size", "60x40", *["gradient:"] * 3, self.there + "/doc.pdf"], check=True)
            self.run_job(lambda j: pdf.delete_pages(j, self.far + "/doc.pdf", "2", self.far + "/doc.pdf"))
            self.run_job(lambda j: pdf.split_pages(j, self.far + "/doc.pdf", self.far))
            pages = [pdf.page_count(f"{self.there}/{n}") for n in self.tree() if n.endswith(".pdf")]
            self.assertEqual(sorted(pages), [1, 1, 2])


if __name__ == "__main__":
    unittest.main()
