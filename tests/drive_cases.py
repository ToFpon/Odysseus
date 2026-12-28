"""Google Drive et OneDrive : le moteur (`gioops`) sur un vrai montage GVfs, devant un faux serveur (`fake_drive`, ou
`fake_onedrive` si ODYSSEUS_CLOUD vaut « onedrive »). Lancé par test_drive.py dans un processus à part, avec son propre
bus."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

BASE = tempfile.mkdtemp(prefix="odysseus-drive-")
os.environ["HOME"] = os.path.join(BASE, "home")
os.mkdir(os.environ["HOME"])
for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ.pop(var, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fake_drive  # noqa: E402
import fake_onedrive  # noqa: E402

ONEDRIVE = os.environ.get("ODYSSEUS_CLOUD") == "onedrive"
DRIVE = fake_drive.prepare(BASE, fake_onedrive.OneDrive if ONEDRIVE else fake_drive.Drive)
GVFSD = subprocess.Popen([fake_drive.GVFSD], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

from gi.repository import Gio, GLib  # noqa: E402
from odysseus.backend import fileops, gioops, scanner  # noqa: E402
from odysseus.backend.engine import Cancelled, Job  # noqa: E402

FOLDERS: dict = {}
google, onedrive = unittest.skipIf(ONEDRIVE, "Google Drive"), unittest.skipUnless(ONEDRIVE, "OneDrive")


def setUpModule():
    # un dossier par essai, tous créés avant la première lecture : GVfs garde une minute ce qu'il a lu de Mon Drive
    for name in unittest.defaultTestLoader.getTestCaseNames(DriveTest):
        FOLDERS[name] = DRIVE.add(name)
    DRIVE.mount()


def tearDownModule():
    DRIVE.close()
    GVFSD.terminate()
    GVFSD.wait()
    subprocess.run(["fusermount", "-uz", os.path.join(BASE, "run", "gvfs")], stderr=subprocess.DEVNULL)
    shutil.rmtree(BASE, ignore_errors=True)


class DriveTest(unittest.TestCase):
    def setUp(self):
        self.here = tempfile.mkdtemp(dir=BASE)
        self.folder = FOLDERS[self._testMethodName]
        self.uri = DRIVE.uri(self.folder)

    def put(self, files: dict) -> list:
        """Crée ces fichiers ici ; renvoie les éléments les plus hauts."""
        for name, data in files.items():
            path = os.path.join(self.here, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        return [os.path.join(self.here, n) for n in sorted({n.split("/")[0] for n in files})]

    def local(self) -> dict:
        out = {}
        for root, _dirs, files in os.walk(self.here):
            for n in files:
                with open(os.path.join(root, n), "rb") as f:
                    out[os.path.relpath(os.path.join(root, n), self.here)] = f.read()
        return out

    def there(self) -> dict:
        return {k: v for k, v in DRIVE.tree(self.folder).items() if v is not None}

    def go(self, sources, dest, move=True, start=lambda job: None):
        job = Job("essai", lambda j: gioops.transfer(j, sources, dest, move=move))
        start(job)
        job.run_sync()
        res = job.result or job.partial
        fileops.mark_places(res)                 # comme l'application, une fois l'opération finie
        return job, res

    def replay(self, moves, back=True):
        """Ctrl+Z (back) ou Ctrl+Maj+Z."""
        def work(job):
            job.partial = fileops.Result("move")
            gioops.replay(job, job.partial, moves, back)
            fileops.mark_places(job.partial)
        job = Job("essai", work).run_sync()
        self.assertEqual(job.state, "done", job.error)
        return job.partial

    # -- d'ici vers Drive
    def test_move(self):
        """GVfs crée l'élément sous son titre et le nomme par un identifiant : le titre n'y mène plus que par un
        raccourci, pris pour un lien — « Sa copie a changé ou disparu : original gardé », à chaque déplacement."""
        files = {"spotlight.timer": b"[Timer]", "Lot/a.txt": b"a" * 5000, "Lot/sous/b.txt": b"b"}
        sources = self.put(files)
        job, res = self.go(sources, self.uri)
        self.assertEqual((job.state, res.errors), ("done", []))
        self.assertEqual((self.local(), os.listdir(self.here), self.there()), ({}, [], files))
        real = [DRIVE.uri(self.folder, DRIVE.find(os.path.basename(s), self.folder)) for s in sources]
        self.assertEqual(res.moved, list(zip(sources, real)), "à sa vraie adresse, pas à son titre")

    def test_rights_and_date(self):
        """Google ne donne pas de droits : ceux d'un fichier ordinaire, pas les nôtres du temps de l'envoi (0600)."""
        top = DRIVE.add("Lot", self.folder)
        DRIVE.add("a.txt", top, b"a")
        umask = os.umask(0)
        os.umask(umask)
        self.go([DRIVE.uri(self.folder, top)], self.here)
        found = os.stat(self.here + "/Lot/a.txt")
        self.assertEqual(oct(found.st_mode & 0o777), oct(0o666 & ~umask))
        self.assertEqual(found.st_mtime_ns % 10**9, 0, "la date de Google, à la seconde")

    def test_copy_twice(self):
        sources = self.put({"note.txt": b"une"})
        self.assertEqual(self.go(sources, self.uri, move=False)[1].created,
                         [DRIVE.uri(self.folder, DRIVE.find("note.txt", self.folder))])
        _job, res = self.go(sources, self.uri, move=False)
        self.assertEqual([scanner.display_name(u) for u in res.created], ["note (copie).txt"])
        self.assertEqual(self.there(), {"note.txt": b"une", "note (copie).txt": b"une"})

    def test_old_name(self):
        """Un nom d'avant l'UTF-8 : refusé (« Message Corrupt »), et le reste du lot jamais envoyé. Leurs titres sont toujours en
        UTF-8 ; Ctrl+Z rend le vrai nom."""
        files = {os.fsdecode(b"caf\xe9.txt"): b"noir", os.fsdecode(b"Lot/th\xe9.txt"): b"vert", "z.txt": b"z"}
        _job, res = self.go(self.put(files), self.uri)
        self.assertEqual((res.errors, self.local()), ([], {}))
        self.assertEqual(self.there(), {"caf\ufffd.txt": b"noir", "Lot/th\ufffd.txt": b"vert", "z.txt": b"z"})
        self.assertEqual((self.replay(res.new_moves).errors, self.there()), ([], {}))
        self.assertEqual({k: v for k, v in self.local().items() if "/" not in k}, {k: v for k, v in files.items() if "/" not in k})

    def test_folder_known_by_its_title(self):
        """« Créer un dossier » dans la boîte de choix, puis « Sélectionner » : son adresse est encore son titre."""
        made = Gio.File.new_for_uri(self.uri).get_child_for_display_name("Tout neuf")
        made.make_directory(None)
        _job, res = self.go(self.put({"Lot/a.txt": b"a", "b.txt": b"b"}), made.get_uri())
        self.assertEqual((res.errors, self.local()), ([], {}))
        self.assertEqual(self.there(), {"Tout neuf/Lot/a.txt": b"a", "Tout neuf/b.txt": b"b"})

    def test_refused(self):
        """Espace plein : rien n'est perdu, et c'est dit."""
        files = {"Lot/a.txt": b"a", "Lot/b.txt": b"b", "seul.txt": b"seul"}
        sources = self.put(files)
        DRIVE.refuse = True
        try:
            _job, res = self.go(sources, self.uri)
        finally:
            DRIVE.refuse = False
        self.assertEqual((self.local(), self.there(), res.moved), (files, {}, []))
        self.assertEqual([scanner.display_name(u) for u in res.new_items], ["Lot"], "le dossier resté là-bas : Ctrl+Z")
        self.assertEqual(sorted(os.path.basename(p) for p, _m in res.errors), ["a.txt", "b.txt", "seul.txt"])

    def test_saved_meanwhile(self):
        """Une nouvelle version enregistrée pendant l'envoi : c'est l'ancienne qui est partie, l'original reste."""
        sources = self.put({"Lot/a.txt": b"avant", "Lot/b.txt": b"b"})
        real = gioops._remove_copied

        def remove(*args):
            self.put({"Lot/a.txt": b"la suite"})
            return real(*args)
        with mock.patch.object(gioops, "_remove_copied", remove):
            _job, res = self.go(sources, self.uri)
        self.assertEqual(self.local(), {"Lot/a.txt": b"la suite"})
        self.assertEqual([os.path.basename(p) for p, _m in res.errors], ["a.txt"])

    def test_cancel_while_sending(self):
        """Annulé alors que le fichier est déjà dans les tampons du réseau (GVfs ne dit plus rien de son avancement) :
        il arrive quand même, puis il est retiré. Avant, il restait sur Drive."""
        files = {"photo.raw": b"x" * 1000000}
        sources, DRIVE.speed = self.put(files), 700000
        try:
            job, res = self.go(sources, self.uri, start=lambda job: threading.Timer(0.5, job.cancel).start())
            time.sleep(1.5)
        finally:
            DRIVE.speed = 0
        self.assertEqual((job.state, res.errors, self.local() == files, self.there()), ("cancelled", [], True, {}))

    def test_cancel_when_frozen(self):
        """Drive ne répond plus : « Annuler » rend la main au bout de CUT_S (avant : quand il répondait, ou jamais)."""
        files = {"photo.raw": b"x" * 1000000}
        sources, DRIVE.frozen, start = self.put(files), True, time.monotonic()
        try:
            with mock.patch.object(fileops, "CUT_S", 1):
                job, _res = self.go(sources, self.uri, start=lambda job: threading.Timer(0.3, job.cancel).start())
            took = time.monotonic() - start
        finally:
            DRIVE.frozen = False
        self.assertEqual((job.state, self.local() == files), ("cancelled", True))
        self.assertLess(took, 5)

    def test_cancel_inside_a_folder(self):
        files = {f"Lot/{i}/f.txt": b"%d" % i * 1000 for i in range(6)}
        sources = self.put(files)
        real, sent = gioops._Progress.finished, []

        def finished(progress, size):
            real(progress, size)
            sent.append(size)
            if len(sent) == 3:
                progress.job.cancel()
        with mock.patch.object(gioops._Progress, "finished", finished):
            job, res = self.go(sources, self.uri)
        self.assertEqual((job.state, res.errors, res.moved), ("cancelled", [], []))
        self.assertEqual((self.local(), DRIVE.tree(self.folder)), (files, {}), "la copie entamée est retirée")

    # -- de Drive vers ici
    @google
    def test_same_titles(self):
        """Drive accepte plusieurs éléments du même titre côte à côte : aucun n'est oublié, ni pris pour l'autre."""
        top = DRIVE.add("Lot", self.folder)
        for data in (b"un", b"deux"):
            DRIVE.add("note.txt", top, data)
            DRIVE.add("a.jpg", DRIVE.add("Photos", top), data)
        want = {"Lot/note.txt", "Lot/note (copie).txt", "Lot/Photos/a.jpg", "Lot/Photos (copie)/a.jpg"}
        for move in (False, True):
            with self.subTest(move=move):
                self.here = tempfile.mkdtemp(dir=BASE)
                _job, res = self.go([DRIVE.uri(self.folder, top)], self.here, move=move)
                self.assertEqual((res.errors, set(self.local())), ([], want))
                self.assertEqual(sorted(self.local().values()), [b"deux", b"deux", b"un", b"un"])
        self.assertEqual(DRIVE.tree(self.folder), {})

    def test_arrived_meanwhile(self):
        """Un fichier ajouté depuis le téléphone pendant que le dossier part d'ici n'est pas supprimé avec lui."""
        top = DRIVE.add("Lot", self.folder)
        DRIVE.add("a.txt", top, b"a")
        real = gioops._remove_copied

        def remove(*args):
            DRIVE.add("du téléphone.txt", top, b"seul exemplaire")
            return real(*args)
        with mock.patch.object(gioops, "_remove_copied", remove):
            _job, res = self.go([DRIVE.uri(self.folder, top)], self.here)
        self.assertEqual(self.local(), {"Lot/a.txt": b"a"})
        self.assertEqual(self.there(), {"Lot/du téléphone.txt": b"seul exemplaire"})
        self.assertEqual([p for p, _m in res.errors], [DRIVE.uri(self.folder, top)])

    @google
    def test_google_document(self):
        """Un document Google n'a pas de fichier à télécharger : il reste sur Drive, et le reste arrive."""
        top = DRIVE.add("Lot", self.folder)
        doc = DRIVE.add("Compte rendu", top, b"", "application/vnd.google-apps.document")
        DRIVE.add("a.txt", top, b"a")
        _job, res = self.go([DRIVE.uri(self.folder, top)], self.here)
        self.assertEqual((self.local(), set(self.there())), ({"Lot/a.txt": b"a"}, {"Lot/Compte rendu", "Lot/a.txt"}))
        self.assertEqual([p for p, _m in res.errors], [DRIVE.uri(self.folder, top, doc)])
        self.assertEqual(scanner.display_name(res.errors[0][0]), "Compte rendu", "le vrai nom, pour le message")

    # -- dans Drive
    def test_move_inside_drive(self):
        one, two = DRIVE.add("Un", self.folder), DRIVE.add("Deux", self.folder)
        note = DRIVE.add("note.txt", one, b"note")
        _job, res = self.go([DRIVE.uri(self.folder, one, note)], DRIVE.uri(self.folder, two))
        self.assertEqual((res.errors, self.there()), ([], {"Deux/note.txt": b"note"}))
        _job, res = self.go([DRIVE.uri(self.folder, one)], DRIVE.uri(self.folder, two))
        self.assertEqual(res.errors, [])
        self.assertEqual(DRIVE.tree(self.folder), {"Deux": None, "Deux/note.txt": b"note", "Deux/Un": None})
        with self.subTest("dans lui-même"):
            _job, res = self.go([DRIVE.uri(self.folder, two)], res.moved[0][1])
            self.assertEqual((len(res.errors), self.there()), (1, {"Deux/note.txt": b"note"}))

    def test_to_a_sidebar_nas(self):
        """Vers un NAS de la barre latérale (`fsinfo.unsure`, ici imité) : supprimé chez Google, c'est pour de bon. Rien n'en
        part avant que le NAS ait eu le temps d'écrire, une fois pour tous, et ce qu'il a perdu y reste."""
        files, tops = {"Lot/a.txt": b"a" * 200_000, "Lot/vide": b"", "note.txt": b"note"}, {}
        for what in ("tout arrive", "zéros", "changée", "annulé"):
            top = tops[what] = DRIVE.add(what, self.folder)
            lot = DRIVE.add("Lot", top)
            for name, data in files.items():
                DRIVE.add(os.path.basename(name), lot if "/" in name else top, data)
        for what, top in tops.items():
            nas, waited = f"{self.here}/{what}", []
            os.mkdir(nas)

            def outwait(_job):
                waited.append({k for k, v in DRIVE.tree(top).items() if v is not None})
                if what == "zéros":                       # le courant coupé : la bonne taille, la bonne date, et rien dedans
                    s = os.stat(f"{nas}/Lot/a.txt")
                    with open(f"{nas}/Lot/a.txt", "wb") as f:
                        f.write(bytes(s.st_size))
                    os.utime(f"{nas}/Lot/a.txt", ns=(s.st_atime_ns, s.st_mtime_ns))
                elif what == "changée":                   # un collègue la retouche là-bas : même taille, même début, même fin
                    with open(f"{nas}/Lot/a.txt", "r+b") as f:
                        f.seek(100_000)
                        f.write(b"un collegue")
                elif what == "annulé":
                    raise Cancelled
            with self.subTest(what), mock.patch.object(gioops.fsinfo, "unsure", lambda _p: True), \
                    mock.patch.object(gioops, "outwait", outwait), \
                    mock.patch.object(gioops, "_trust", lambda _p: "" if what == "changée" else "loose"):
                job, res = self.go([DRIVE.uri(self.folder, top, DRIVE.find(n, top)) for n in ("Lot", "note.txt")], nas)
                left = {"tout arrive": set(), "zéros": {"Lot/a.txt"}, "changée": {"Lot/a.txt"}, "annulé": set(files)}[what]
                self.assertEqual((waited, {k for k, v in DRIVE.tree(top).items() if v is not None}), ([set(files)], left))
                self.assertEqual((job.state, len(res.errors)), ("cancelled" if what == "annulé" else "done", len(left - {"Lot/vide"})))
                self.assertEqual({k.partition("/")[2] for k in self.local() if k.startswith(what)}, set(files))

    # -- Ctrl+Z, Ctrl+Maj+Z (avant : c'est l'opération d'avant qui était défaite)
    def test_undo_and_redo(self):
        """Dans les deux sens et dans Drive : chaque élément retrouve son dossier et son nom."""
        files = {"Lot/a.txt": b"a", "Lot/sous/b.txt": b"b", "note.txt": b"d'ici"}
        sources, other = self.put(files), DRIVE.add("Autre", self.folder)
        DRIVE.add("note.txt", self.folder, b"de Drive")
        title = DRIVE.add("Budget.ods", other, b"budget")
        for name, sources, dest in (("d'ici vers Drive", sources, self.uri),
                                    ("de Drive vers ici", [DRIVE.uri(self.folder, other, title)], self.here),
                                    ("dans Drive", [DRIVE.uri(self.folder, other)], None)):
            with self.subTest(name):
                before = self.local(), self.there()
                if dest is None:
                    dest = gioops.make_folder(self.uri, "Tiroir")
                    before = self.local(), self.there()
                _job, res = self.go(sources, dest)
                after = self.local(), self.there()
                self.assertEqual((res.errors, len(res.new_moves), len(res.created)), ([], len(sources), len(sources)))
                self.assertNotEqual(before, after)
                for _n in range(2):
                    res = self.replay(res.new_moves)
                    self.assertEqual((res.errors, self.local(), self.there()), ([], *before))
                    res = self.replay(res.new_moves, back=False)
                    self.assertEqual((res.errors, self.local(), self.there()), ([], *after))
                self.assertEqual(self.replay(res.new_moves).errors, [])

    def test_undo_leaves_a_stranger(self):
        """Un autre fichier a pris le nom de celui qu'on avait fait venir : il ne part pas sur Drive à sa place."""
        note = DRIVE.add("note.txt", self.folder, b"note")
        _job, res = self.go([DRIVE.uri(self.folder, note)], self.here)
        os.rename(self.here + "/note.txt", self.here + "/ancienne.txt")
        self.put({"note.txt": b"tout neuf"})
        res = self.replay(res.new_moves)
        self.assertEqual(([os.path.basename(p) for p, _m in res.errors], res.new_moves), (["note.txt"], []))
        self.assertEqual((self.local(), self.there()), ({"ancienne.txt": b"note", "note.txt": b"tout neuf"}, {}))

    def test_undo_refused(self):
        """Espace plein au retour : l'élément reste ici, et peut encore repartir."""
        note = DRIVE.add("note.txt", self.folder, b"note")
        _job, res = self.go([DRIVE.uri(self.folder, note)], self.here)
        DRIVE.refuse = True
        try:
            back = self.replay(res.new_moves)
        finally:
            DRIVE.refuse = False
        self.assertEqual((len(back.errors), back.new_moves), (1, []))
        self.assertEqual((self.local(), self.there()), ({"note.txt": b"note"}, {}))
        self.assertEqual((self.replay(res.new_moves).errors, self.there()), ([], {"note.txt": b"note"}))

    def test_create_and_rename(self):
        """Document vide : Drive répondait « Error writing file » alors qu'il venait de le créer."""
        doc = gioops.make_file(self.uri, "vide.txt")
        folder = gioops.make_folder(self.uri, "Dossier")
        self.assertEqual([doc, folder],
                         [DRIVE.uri(self.folder, DRIVE.find(n, self.folder)) for n in ("vide.txt", "Dossier")])
        self.assertEqual(gioops.rename(doc, "plein.txt"), DRIVE.uri(self.folder, DRIVE.find("plein.txt", self.folder)))
        self.assertEqual(DRIVE.tree(self.folder), {"plein.txt": b"", "Dossier": None})
        with self.assertRaises(GLib.Error):
            gioops.make_folder(self.uri, "Dossier")


    # -- propre à OneDrive
    @onedrive
    def test_names_differing_by_case(self):
        """« photo.jpg » et « Photo.jpg » n'y font qu'un : envoyer l'un remplaçait l'autre, sans un mot. Avant la 3.0.0,
        copier, « Nouveau document »… et deux fichiers d'un même dossier."""
        DRIVE.add("Photo.jpg", self.folder, b"ancienne")
        files = {"photo.jpg": b"nouvelle", "Lot/a.txt": b"minuscule", "Lot/A.TXT": b"majuscule", "Lot/s/x": b"s",
                 "Lot/S/x": b"S"}
        sources = self.put(files)
        for move in (False, True):
            _job, res = self.go(sources, self.uri, move=move)
            self.assertEqual((res.errors, DRIVE.replaced, self.local()), ([], [], {} if move else files))
        self.assertEqual(sorted(self.there().values()), sorted([b"ancienne", *files.values(), *files.values()]))
        res = self.replay(res.new_moves)
        self.assertEqual((res.errors, sorted(self.local().values())), ([], sorted(files.values())))
        for make in (gioops.make_file, gioops.make_folder):
            with self.assertRaises(GLib.Error) as caught:
                make(self.uri, "PHOTO.jpg")
            self.assertTrue(caught.exception.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS))
        with self.assertRaises(GLib.Error):
            gioops.rename(DRIVE.uri(self.folder, DRIVE.find("photo (copie).jpg", self.folder)), "PHOTO.jpg")
        self.assertEqual((DRIVE.replaced, self.there()["Photo.jpg"]), ([], b"ancienne"))

    @onedrive
    def test_refused_deletion(self):
        """OneDrive refuse de supprimer (fichier ouvert dans Word en ligne) et GVfs répond « supprimé » : c'est dit."""
        top, note = DRIVE.add("Lot", self.folder), DRIVE.add("note.txt", self.folder, b"note")
        doc = DRIVE.add("a.docx", top, b"a")
        DRIVE.add("b.txt", top, b"b")
        DRIVE.locked.update((doc, note))
        lot, note, doc = DRIVE.uri(self.folder, top), DRIVE.uri(self.folder, note), DRIVE.uri(self.folder, top, doc)
        job = Job("essai", lambda j: gioops.delete(j, [note])).run_sync()
        self.assertEqual(([p for p, _m in job.result.errors], job.result.created), ([note], []))
        _job, res = self.go([note, lot], self.here)
        self.assertEqual(self.local(), {"Lot/a.docx": b"a", "Lot/b.txt": b"b", "note.txt": b"note"})
        self.assertEqual(self.there(), {"Lot/a.docx": b"a", "note.txt": b"note"})
        self.assertEqual({p for p, _m in res.errors}, {note, lot, doc})
        self.assertEqual([a for a, _b in res.new_moves], [lot + "/b.txt"])


if __name__ == "__main__":
    unittest.main()
