"""Tests du moteur d'Odysseus (sans interface)."""
import itertools
import shutil
import subprocess
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import Gio  # noqa: E402

from odysseus.backend import bookmarks, fileops, formats, fsinfo, media, scanner, search, tools, workers  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402
from odysseus.i18n import ntr, tr  # noqa: E402


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}\n{j.log}")
    return j.result


class ContentTypeTest(unittest.TestCase):
    """Types comme Nautilus (standard::content-type de GIO), pas seulement d'après le nom."""

    def test_sniffed_like_nautilus(self):
        with tempfile.TemporaryDirectory() as d:
            files = {".bash_aliases": b'alias ll="ls -l"\n', "spotlight.sh.bck1": b"#!/bin/bash\necho hi\n",
                     "vide.tmp": b"", "odysseus.log": b"", "notes.txt": b"x"}
            for n, data in files.items():
                with open(os.path.join(d, n), "wb") as f:
                    f.write(data)
            os.mkfifo(os.path.join(d, "tube"))
            recs = {r.name: r for r in scanner.scan_local(d, threading.Event())}
            for n in list(files) + ["tube"]:
                gio = Gio.File.new_for_path(os.path.join(d, n)).query_info(
                    "standard::content-type", Gio.FileQueryInfoFlags.NONE, None).get_content_type()
                self.assertEqual(recs[n].content_type, gio, n)
            # nom changé dans les bases de types récentes (Arch, décembre 2026)
            self.assertIn(recs["spotlight.sh.bck1"].content_type, ("application/x-shellscript", "text/x-shellscript"))
            self.assertEqual(recs["vide.tmp"].content_type, "application/x-zerosize")


class ScannerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        for n in ("b.txt", "a10.txt", "a2.txt", ".cache", "notes~", "Été.md"):
            with open(os.path.join(self.d, n), "w") as f:
                f.write("x" * len(n))
        os.makedirs(os.path.join(self.d, "zeta"))
        os.makedirs(os.path.join(self.d, "Alpha"))
        with open(os.path.join(self.d, ".hidden"), "w") as f:
            f.write("b.txt\n")
        os.symlink("a2.txt", os.path.join(self.d, "lien"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_and_sort(self):
        recs = scanner.scan_local(self.d, threading.Event(), with_stat=False)
        scanner.stat_all(recs, threading.Event())
        names = [r.name for r in scanner.sort_recs(recs)]
        self.assertEqual(names[:2], ["Alpha", "zeta"])                  # dossiers en premier
        self.assertLess(names.index("a2.txt"), names.index("a10.txt"))  # tri naturel
        hidden = {r.name for r in recs if r.hidden}
        self.assertTrue({".cache", "notes~", "b.txt"} <= hidden)        # .hidden, sauvegardes
        rev = [r.name for r in scanner.sort_recs(recs, "name", reverse=True)]
        self.assertEqual(rev[:2], ["zeta", "Alpha"])                    # l'ordre inverse garde les dossiers en tête
        link = next(r for r in recs if r.name == "lien")
        self.assertTrue(link.is_link and link.stat_ok and link.size == len("a2.txt"))

    def test_shortcut_to_a_silent_share(self):
        """Un seul raccourci vers un NAS éteint retenait la lecture de tout le dossier, « ~ » le plus souvent. Il y est
        montré quand même : un dossier, ou un film si son nom le dit, et pas un lien cassé."""
        nas, stat, back = os.path.join(self.d, "zeta"), os.stat, threading.Event()
        self.addCleanup(back.set)
        for name in "Vidéos", "film.mkv", "parti":
            os.symlink(os.path.join(nas, name), os.path.join(self.d, name))
        os.mkdir(os.path.join(nas, "Vidéos"))

        def silent(path, **more):
            if more.get("follow_symlinks", True) and fsinfo.is_network(path):
                back.wait(20)
            return stat(path, **more)
        with unittest.mock.patch.object(fsinfo, "mounts", return_value=[(nas, "cifs"), ("/", "ext4")]), \
                unittest.mock.patch.object(os, "stat", silent):
            begun = time.monotonic()
            recs = {r.name: r for r in scanner.scan_local(self.d, threading.Event())}
            self.assertLess(time.monotonic() - begun, 5)
            self.assertEqual({n: (recs[n].is_dir, recs[n].is_broken_link) for n in ("Vidéos", "film.mkv", "b.txt")},
                             {"Vidéos": (True, False), "film.mkv": (False, False), "b.txt": (False, False)})
            self.assertIn(recs["film.mkv"].content_type, ("video/x-matroska", "video/matroska"))
            back.set()                                                   # rallumé
            fsinfo._stalled[nas].join(5)
            recs = {n: scanner.rec_for_path(os.path.join(self.d, n)) for n in ("Vidéos", "parti")}
            self.assertEqual([(r.is_dir, r.is_broken_link) for r in recs.values()], [(True, False), (False, True)])

    def test_walk(self):
        """fsinfo.walk : ce que rend os.walk, mais un raccourci vers un dossier est un fichier."""
        os.makedirs(os.path.join(self.d, "zeta", "un", "deux"))
        open(os.path.join(self.d, "zeta", "un", "trois"), "w").close()
        os.symlink("zeta", os.path.join(self.d, "vers-zeta"))
        for topdown in (True, False):
            want, got = [], []
            for root, dirs, files in os.walk(self.d, topdown=topdown):
                links = [n for n in dirs if os.path.islink(os.path.join(root, n))]
                want.append((root, sorted(set(dirs) - set(links)), sorted(files + links)))
            for root, dirs, files in fsinfo.walk(self.d, topdown=topdown):
                got.append((root, sorted(dirs), sorted(files)))
            self.assertEqual(sorted(got), sorted(want))
            places = [root for root, _dirs, _files in got]
            self.assertEqual(places.index(self.d), 0 if topdown else len(got) - 1)
        seen = []
        for root, dirs, _files in fsinfo.walk(self.d):
            seen.append(root)
            dirs[:] = [n for n in dirs if n != "un"]                     # retiré : pas parcouru
        self.assertEqual(len(seen), 3)
        seen = []
        for root, _dirs, _files in fsinfo.walk(self.d):
            seen.append(root)
            if root == self.d:                          # échangé contre un raccourci juste avant d'y entrer
                os.rename(os.path.join(self.d, "zeta"), os.path.join(self.d, "ailleurs"))
                os.symlink("ailleurs", os.path.join(self.d, "zeta"))
        self.assertEqual(sorted(seen), [self.d, os.path.join(self.d, "Alpha")])
        errors = []
        self.assertEqual(list(fsinfo.walk(os.path.join(self.d, "absent"), onerror=errors.append)), [])
        self.assertIsInstance(errors[0], FileNotFoundError)

    def test_sort_keys(self):
        recs = scanner.scan_local(self.d, threading.Event())
        for key in scanner.SORT_KEYS:
            scanner.sort_recs(recs, key)
        by_size = [r.name for r in scanner.sort_recs(recs, "size") if not r.is_dir]
        self.assertEqual(by_size[0], "lien" if os.path.getsize(os.path.join(self.d, "lien")) <= 4 else by_size[0])

    def test_hidden_names_last(self):
        # (l'ordre des majuscules dépend de la locale : noms en minuscules seulement)
        names = [".zeta", "beta", "#sauve#", "alpha", ".android", "10", "2"]
        out = sorted(names, key=scanner.sort_name)
        self.assertEqual(out[:4], ["2", "10", "alpha", "beta"])
        self.assertEqual(set(out[4:]), {".android", ".zeta", "#sauve#"})
        self.assertLess(out.index(".android"), out.index(".zeta"))

    def test_date_label(self):
        import time
        from datetime import datetime
        from odysseus.ui.common import MONTHS, date_label
        from odysseus.i18n import tr
        now = time.time()
        self.assertEqual(date_label(now), tr("Aujourd'hui à {0}").format(time.strftime("%H:%M", time.localtime(now))))
        self.assertTrue(date_label(now - 86400).startswith(tr("Hier à {0}").split("{0}")[0]))
        old = datetime(2024, 9, 4, 12, 0).timestamp()
        self.assertEqual(date_label(old), tr("{day} {month} {year}").format(day=4, month=MONTHS[8], year=2024))

    def test_scan_gio(self):
        """Lecture par GIO (corbeille, réseau) : ici sur une URI file://."""
        from gi.repository import Gio
        recs = scanner.scan_gio(Gio.File.new_for_path(self.d), threading.Event())
        self.assertEqual(sorted(r.name for r in recs), sorted(os.listdir(self.d)))

    def test_sparse_gio_info(self):
        """Élément réseau (Freebox) sans taille ni attributs « cachés » : aucune erreur GIO."""
        from gi.repository import Gio
        info = Gio.FileInfo()
        info.set_name("Freebox")
        info.set_file_type(Gio.FileType.MOUNTABLE)
        r = scanner.rec_from_info(info, Gio.File.new_for_uri("network:///"))
        self.assertTrue(r.is_dir and r.get("mountable"))
        self.assertEqual((r.size, r.hidden), (0, False))

    def test_sizes_like_nautilus(self):
        from odysseus.backend.engine import decimal, human_size
        from odysseus.i18n import tr
        self.assertEqual(human_size(35100), decimal(35.1) + " " + tr("Ko"))
        self.assertEqual(human_size(999), "999 " + tr("o"))

    def test_rec_for_path_and_count(self):
        r = scanner.rec_for_path(os.path.join(self.d, "b.txt"))
        self.assertTrue(r.hidden)
        self.assertEqual(scanner.count_children(self.d, False), 6)
        self.assertEqual(scanner.count_children(self.d, True), 10)

    def test_count_visibility(self):
        from unittest.mock import patch
        # Noms absents, doublons et sauvegardes déjà cachées ne se déduisent pas deux fois.
        with open(os.path.join(self.d, ".hidden"), "wb") as f:
            f.write(b"b.txt\r\nb.txt\r\nabsent\r\nnotes~\r\n.cache\r\n")
        uri = Gio.File.new_for_path(self.d).get_uri()
        for network in (False, True):
            with self.subTest(network=network), patch.object(scanner.fsinfo, "is_network", return_value=network), \
                    patch.object(scanner, "gvfs_uri", return_value=uri):
                ev = threading.Event()
                rows = scanner.scan_gvfs(self.d, uri, ev) if network else scanner.scan_local(self.d, ev)
                self.assertEqual(scanner.count_children(self.d, False), sum(not r.hidden for r in rows))
                self.assertEqual(scanner.count_children(self.d, True), len(rows))

    def test_count_skips_unneeded_hidden_reads(self):
        from unittest.mock import patch
        uri = Gio.File.new_for_path(self.d).get_uri()

        def check(show_hidden, expected):
            self.assertEqual(scanner.count_children(self.d, show_hidden), expected)
            with patch.object(scanner.fsinfo, "is_network", return_value=True), \
                    patch.object(scanner, "gvfs_uri", return_value=uri):
                self.assertEqual(scanner.count_children(self.d, show_hidden), expected)

        path = os.path.join(self.d, ".hidden")
        with patch.object(scanner, "read_hidden_file") as local, patch.object(scanner, "_read_hidden_gio") as gio:
            check(True, 10)
            os.unlink(path)
            check(False, 7)
            os.symlink("b.txt", path)
            check(False, 7)
            os.unlink(path)
            os.mkfifo(path)
            check(False, 7)
            os.unlink(path)
            with open(path, "wb") as f:
                f.truncate(1024 * 1024 + 1)
            check(False, -1)
            check(True, 10)
            local.assert_not_called()
            gio.assert_not_called()


class CollateKeyTest(unittest.TestCase):
    """Clé de tri de GLib en allemand : octets non UTF-8 (0xed) pour certains caractères ; par
    PyGObject, tout le dossier devenait « Accès impossible » ('utf-8' codec can't decode byte 0xed)."""

    def setUp(self):
        import locale
        self.old = locale.setlocale(locale.LC_COLLATE)
        try:
            locale.setlocale(locale.LC_COLLATE, "de_DE.UTF-8")
        except locale.Error:
            self.skipTest("locale de_DE.UTF-8 absente (localedef -i de_DE -f UTF-8 de_DE.UTF-8)")
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        import locale
        locale.setlocale(locale.LC_COLLATE, self.old)
        self.tmp.cleanup()

    def test_folder_with_cjk_radical(self):
        d = self.tmp.name.encode()
        for n in ("\u2f68 Radikal.txt", "Datei 10.txt", "Datei 2.txt", "Ärger.txt", "Zebra.txt"):
            open(os.path.join(d, n.encode()), "w").close()
        open(os.path.join(d, b"Mart\xedn.txt"), "w").close()        # nom qui n'est pas de l'UTF-8
        recs = scanner.scan_local(self.tmp.name, threading.Event())
        names = [r.name for r in scanner.sort_recs(recs)]
        self.assertEqual(len(names), 6)
        self.assertLess(names.index("Datei 2.txt"), names.index("Datei 10.txt"))      # ordre naturel
        self.assertLess(names.index("Ärger.txt"), names.index("Datei 2.txt"))         # accents ignorés
        self.assertIsInstance(scanner.collate_key("\u2f68"), bytes)


class RarCodecTest(unittest.TestCase):
    """7-Zip d'Ubuntu sans 7zip-rar : la liste d'un RAR se lit, l'extraction dit « Unsupported Method »
    (archive d'un utilisateur). Message : le paquet à installer, pas l'erreur brute."""

    def test_message(self):
        from odysseus import features
        from odysseus.backend import engine
        out = "ERROR: Unsupported Method : game/call screens.rpy\n\nSub items Errors: 1\n"
        old = engine.rar_codec
        try:
            engine.rar_codec = lambda: False
            with self.assertRaises(engine.ToolError) as cm:
                engine.raise_for_7z(out, 2)
            self.assertIn(features.install_line("7zip-rar") or "7zip-rar", str(cm.exception))
            engine.rar_codec = lambda: True        # décodeur présent : autre cause, message de 7-Zip
            with self.assertRaises(engine.ToolError) as cm:
                engine.raise_for_7z(out, 2)
            self.assertIn("Unsupported Method", str(cm.exception))
        finally:
            engine.rar_codec = old

    def test_seven_zip_says_it_itself(self):
        """Greffon d'Ubuntu, 7-Zip officiel, celui d'Arch qui l'a déjà : « 7z i » les dit tous pareil."""
        from unittest import mock
        from odysseus import features
        from odysseus.backend import engine
        reads = "Codecs:\n 1   D     40303 Rar3\n 1   D     40305 Rar5\n"
        lists_only = "Formats:\n 0  ...F..................  Rar5     rar r00       R a r ! 1A 07 01 00\nCodecs:\n"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(features.glob, "glob", return_value=[]):
            for said, expected in ((reads, True), (lists_only, False)):
                exe = os.path.join(d, "7z")
                with open(exe, "w") as f:
                    f.write(f"#!/bin/sh\ncat <<'FIN'\n{said}FIN\n")
                os.chmod(exe, 0o755)
                with mock.patch.object(engine, "sevenzip_path", return_value=exe):
                    self.assertEqual(engine.rar_codec(), expected)
                    self.assertEqual(features.component_path(("lib:7zip-rar",)), exe if expected else "")


class VersionTest(unittest.TestCase):
    def test_same_everywhere(self):
        """Écrite à six endroits : en oublier un ne se voyait qu'une fois la version publiée."""
        import re
        from odysseus import VERSION
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for path, pattern in (("debian/changelog", r"\Aodysseus \(([\d.]+)~"),
                              ("debian/odysseus.1", r'"Odysseus ([\d.]+)"'),
                              ("data/io.github.odysseus.Odysseus.metainfo.xml", r'<release version="([\d.]+)"'),
                              ("site/index.html", r"Version ([\d.]+) is out\."),
                              ("packaging/arch/PKGBUILD", r"(?m)^pkgver=([\d.]+)$")):
            with self.subTest(path), open(os.path.join(root, path), encoding="utf-8") as f:
                self.assertEqual(re.search(pattern, f.read())[1], VERSION)

    def test_without_a_screen(self):
        """« odysseus --version » par ssh : GTK ne démarre pas sans écran, des erreurs s'affichaient avant la version."""
        from odysseus import APP_NAME, VERSION
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        r = subprocess.run([sys.executable, os.path.join(root, "bin", "odysseus"), "--version"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.stdout, r.stderr, r.returncode), (f"{APP_NAME} {VERSION}\n", "", 0))


class PackagesHereTest(unittest.TestCase):
    """La commande à copier porte les noms de paquets du système : sous Arch et Manjaro, « sudo apt install … » n'existe pas."""

    def line(self, *packages, present=()):
        from unittest import mock
        from odysseus import features
        with mock.patch.object(features.shutil, "which", side_effect=lambda n: "/usr/bin/" + n if n in present else None):
            return features.install_line(*packages)

    def test_arch(self):
        names = ("python3-cairo python3-gi-cairo", "7zip-rar", "7zip", "gir1.2-poppler-0.18", "qpdf")
        self.assertEqual(self.line(*names, present=("pacman",)),
                         "sudo pacman -S python-cairo python-gobject 7zip poppler-glib qpdf")
        self.assertEqual(self.line("ithaca", "dpkg", present=("pacman",)), "", "absents de leurs dépôts")

    def test_ubuntu(self):
        for present in (("apt-get",), ("apt-get", "pacman"), ()):          # pacman s'installe aussi sur Ubuntu
            self.assertEqual(self.line("7zip-rar", "qpdf", "qpdf", present=present), "sudo apt install 7zip-rar qpdf")
        self.assertEqual(self.line(present=("apt-get",)), "")

    def test_every_package_known(self):
        from odysseus import features
        needed = {p for group in features.PACKAGE_OF.values() for p in group.split()}
        self.assertFalse([p for p in features.ARCH_NAMES if p not in needed | {"gvfs-backends", "policykit-1", "mkvtoolnix"}])
        self.assertFalse([p for p in needed if p.startswith(("gir1.2-", "python3-", "lib")) and p not in features.ARCH_NAMES])


class StarredTest(unittest.TestCase):
    """Favoris dans la base de Nautilus 46 (TinySPARQL, son ontologie) : marquer, démarquer, suivre un
    déplacement, voir une étoile posée par un autre processus (Nautilus)."""

    def setUp(self):
        from odysseus.backend import starred
        if not starred.available():
            self.skipTest("TinySPARQL (gir1.2-tracker-3.0) absent")
        self.s = starred
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(os.path.join(self.home, "Docs", "sous"))
        for n in ("a b.txt", "sous/c.txt"):
            open(os.path.join(self.home, "Docs", n), "w").close()
        self.old_home = os.environ["HOME"]
        os.environ["HOME"] = self.home
        starred.use_store(os.path.join(self.home, ".local/share/nautilus/tags"))

    def tearDown(self):
        self.s.use_store(None)
        os.environ["HOME"] = self.old_home
        self.tmp.cleanup()

    def p(self, *parts):
        return os.path.join(self.home, *parts)

    def test_star_move_unstar(self):
        s = self.s
        self.assertTrue(s.star([self.p("Docs", "a b.txt"), self.p("Docs", "sous"), "/etc/passwd"]))
        self.assertEqual(sorted(s.starred_paths()), [self.p("Docs", "a b.txt"), self.p("Docs", "sous")])
        self.assertIn("a%20b.txt", " ".join(s.starred_uris()))          # URI de GIO, comme Nautilus
        self.assertFalse(s.can_star("/etc/passwd"))
        self.assertFalse(s.can_star(self.home))
        os.rename(self.p("Docs"), self.p("Papiers"))
        s.moved([(self.p("Docs"), self.p("Papiers"))])
        self.assertEqual(sorted(s.starred_paths()), [self.p("Papiers", "a b.txt"), self.p("Papiers", "sous")])
        s.unstar([self.p("Papiers", "a b.txt")])
        self.assertEqual(s.starred_paths(), [self.p("Papiers", "sous")])

    def test_other_process(self):
        """Une étoile posée par un autre processus (Nautilus) est vue sans redémarrer."""
        s = self.s
        s.star([self.p("Docs", "a b.txt")])
        script = (
            "import sys; sys.path.insert(0, %r)\n"
            "from odysseus.backend import starred as s\n"
            "s.use_store(%r)\n"
            "s.star([%r])\n") % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   s.store_dir(), self.p("Docs", "sous", "c.txt"))
        import subprocess
        subprocess.run([sys.executable, "-c", script], check=True, env=dict(os.environ, HOME=self.home))
        self.assertIn(self.p("Docs", "sous", "c.txt"), s.starred_paths())

    def test_star_nested_rename(self):
        """Le renommage du parent ne doit pas créer un second favori sous l’ancien nom du fils."""
        from odysseus.backend import batchrename
        s = self.s
        docs = self.p("Docs")
        child = self.p("Docs", "sous")
        photo = self.p("Docs", "sous", "c.txt")
        self.assertTrue(s.star([photo, self.p("Docs", "a b.txt")]))
        done, errors = batchrename.apply([(docs, "Album"), (child, "Photos")])
        self.assertEqual(errors, [])
        self.assertTrue(s.moved(done))
        # Une étoile fantôme est invisible tant que personne ne reprend l’ancien chemin.
        self.assertEqual(s.starred_uris(), {s.uri_of(self.p("Album", "Photos", "c.txt")),
                                            s.uri_of(self.p("Album", "a b.txt"))})
        back, errors = batchrename.apply([(new, os.path.basename(old)) for old, new in done])
        self.assertEqual(errors, [])
        self.assertTrue(s.moved(back[::-1]))  # parent en premier au retour
        self.assertEqual(s.starred_uris(), {s.uri_of(photo), s.uri_of(self.p("Docs", "a b.txt"))})

    def test_star_returns_after_merge(self):
        """Fusion puis annulation : chaque dossier recréé retrouve son étoile, la destination la sienne."""
        from unittest import mock
        from odysseus.backend import folder_prefs
        s = self.s
        a, b, c = [self.p("Docs", n, "P") for n in "ABC"]
        for had in (False, True):
            for d in (a, b, c):
                os.makedirs(d, exist_ok=True)
            s.star([a, b] + ([c] if had else []))
            before = set(s.starred_uris())
            folders = [(fileops.folder_place(a), c), (fileops.folder_place(b), c)]
            with mock.patch.object(bookmarks, "BOOKMARKS_FILE", self.p("bookmarks")):
                folder_prefs.merge(folders, [])
                self.assertEqual(s.starred_uris(), {s.uri_of(c)})
                folder_prefs.unmerge(folders)
            self.assertEqual(s.starred_uris(), before)

    def test_star_of_nested_homonyms(self):
        """A/P et B/P fusionnés dans C, D étoilé dans les deux : chacun retrouve son étoile à l'annulation."""
        from unittest import mock
        from odysseus.backend import folder_prefs
        s = self.s
        a, b, c = [self.p("Docs", n, "P") for n in "ABC"]
        for d in (f"{a}/D", f"{b}/D", f"{c}/D"):
            os.makedirs(d)
        s.star([f"{a}/D", f"{b}/D"])
        before = set(s.starred_uris())
        folders = [(fileops.folder_place(b), c), (fileops.folder_place(f"{b}/D"), f"{c}/D")]
        with mock.patch.object(bookmarks, "BOOKMARKS_FILE", self.p("bookmarks")):
            folder_prefs.merge(folders, [(a, c)])
            s.moved([(a, c)])
            self.assertEqual(s.starred_uris(), {s.uri_of(f"{c}/D")})
            folder_prefs.unmerge(folders)
            s.moved([(c, a)])
        self.assertEqual(s.starred_uris(), before)

    def test_nautilus_schema(self):
        """Même schéma que Nautilus : la copie embarquée est identique à son ontologie."""
        s = self.s
        if os.path.isdir(s.NAUTILUS_ONTOLOGY):
            for n in ("nautilus.ontology", "nautilus.description"):
                with open(os.path.join(s.NAUTILUS_ONTOLOGY, n)) as a, open(os.path.join(s.BUNDLED_ONTOLOGY, n)) as b:
                    self.assertEqual(a.read(), b.read())


class TrashSyncTest(unittest.TestCase):
    """GVfs annonce moins d'éléments que les corbeilles n'en contiennent (bug de gvfsd-trash, le dash
    montre une corbeille vide) : gvfsd-trash est relancé ; sinon, rien."""

    def test_restart_only_when_gvfs_is_behind(self):
        from odysseus.backend import trashwatch as t
        calls = []
        saved = (t.expected_count, t.gvfs_count, t.restart_gvfs_trash)
        try:
            t.restart_gvfs_trash = lambda: calls.append(1) or True
            t.expected_count, t.gvfs_count = (lambda: 3), (lambda: 1)
            self.assertEqual(t.count_and_sync(), 3)
            self.assertEqual(calls, [1])
            t.gvfs_count = lambda: 3
            t.count_and_sync()
            t.gvfs_count = lambda: None              # pas de GVfs : rien à relancer
            t.count_and_sync()
            t.expected_count = lambda: 0
            t.count_and_sync()
            self.assertEqual(calls, [1])
            for step in (-1, 1):         # on la vide, on y jette : les comptes bougent entre deux, rien n'est perdu
                n = itertools.count(100, step)
                t.expected_count = t.gvfs_count = lambda n=n: next(n)
                for _turn in range(5):
                    t.count_and_sync()
            n = itertools.count(100)     # un autre programme en jette des centaines : GVfs suit, un peu derrière
            t.expected_count, t.gvfs_count = (lambda: next(n)), (lambda: next(n) - 50)
            self.assertEqual((t.count_and_sync() > 100, calls), (True, [1]))
            t.expected_count, t.gvfs_count = (lambda: 3), (lambda shown=iter([1, 1, 1, 1, 3]): next(shown))
            self.assertTrue(t.wake())                  # relancé, puis attendu
            t.restart_gvfs_trash = lambda: False       # déjà relancé depuis moins d'une minute
            t.gvfs_count = lambda: 1
            self.assertFalse(t.wake())
        finally:
            t.expected_count, t.gvfs_count, t.restart_gvfs_trash = saved

    def test_disks_gvfs_ignores(self):
        """La corbeille d'un disque monté à une place du système (/srv, /mnt lui-même) n'est montrée par personne."""
        from odysseus.backend import trashwatch as t
        mounts = [("/", "ext4"), ("/mnt/data", "ext4"), ("/media/x/CLE", "vfat")]
        with unittest.mock.patch.object(t.fsinfo, "mounts", lambda: mounts):
            points = {os.path.dirname(os.path.dirname(d)) for d in t.trash_dirs(1000)[1:]}
        self.assertEqual(points, {"/mnt/data", "/mnt/data/.Trash", "/media/x/CLE", "/media/x/CLE/.Trash"})


class MountTrashTest(unittest.TestCase):
    """Corbeille d'un support avant éjection (comme Nautilus) : détectée, vidée sans suivre aucun lien,
    rien d'autre sur le support n'est touché."""

    def test_detect_and_empty(self):
        from odysseus.backend import trashwatch as t
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            keep = os.path.join(root, "photo.jpg")
            open(keep, "w").close()
            precious = os.path.join(outside, "precieux.txt")
            open(precious, "w").close()
            self.assertFalse(t.has_trash_files(root))
            tr_dir = os.path.join(root, f".Trash-{os.getuid()}")
            os.makedirs(os.path.join(tr_dir, "files", "dossier", "sous"))
            os.makedirs(os.path.join(tr_dir, "info"))
            open(os.path.join(tr_dir, "files", "a.txt"), "w").close()
            open(os.path.join(tr_dir, "files", "dossier", "sous", "b.txt"), "w").close()
            os.symlink(outside, os.path.join(tr_dir, "files", "lien-dehors"))
            open(os.path.join(tr_dir, "info", "a.txt.trashinfo"), "w").close()
            self.assertTrue(t.has_trash_files(root))
            self.assertEqual(t.empty_mount_trash(root), [])
            self.assertFalse(t.has_trash_files(root))
            self.assertEqual(os.listdir(os.path.join(tr_dir, "files")), [])
            self.assertTrue(os.path.exists(keep) and os.path.exists(precious))


class BrokenLinkTest(unittest.TestCase):
    """Lien dont la cible n'existe pas : « Lien (brisé) » comme Nautilus, pas le type de son nom."""

    def test_broken_link(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "vrai.py"), "w").close()
            os.symlink("vrai.py", os.path.join(d, "bon.py"))
            os.symlink("/nulle/part/absent.py", os.path.join(d, "casse.py"))
            recs = {r.name: r for r in scanner.scan_local(d, threading.Event(), with_stat=True)}
            self.assertTrue(recs["casse.py"].is_broken_link)
            self.assertEqual(recs["casse.py"].content_type, scanner.BROKEN_LINK)
            self.assertEqual(scanner.type_description(recs["casse.py"].content_type), tr("Lien (brisé)"))
            self.assertFalse(recs["bon.py"].is_broken_link)
            self.assertNotEqual(recs["bon.py"].content_type, scanner.BROKEN_LINK)
            r = scanner.rec_for_path(os.path.join(d, "casse.py"))      # surveillance du dossier
            self.assertTrue(r.is_broken_link and r.content_type == scanner.BROKEN_LINK)
            fresh = [x for x in scanner.scan_local(d, threading.Event(), with_stat=False) if x.name == "casse.py"]
            scanner.stat_all(fresh, threading.Event())                   # gros dossier : stat en second
            self.assertTrue(fresh[0].is_broken_link)


class FileOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        os.makedirs(os.path.join(self.d, "src", "sub"))
        with open(os.path.join(self.d, "src", "sub", "f.bin"), "wb") as f:
            f.write(os.urandom(3 * 1024 * 1024))
        with open(os.path.join(self.d, "src", "a.txt"), "w") as f:
            f.write("bonjour")
        os.symlink("a.txt", os.path.join(self.d, "src", "lien"))
        os.makedirs(os.path.join(self.d, "dst"))

    def tearDown(self):
        from test_destructive import _purge_trash
        _purge_trash(self.d)
        self.tmp.cleanup()

    def ask(self, answer, for_all=False):
        return lambda c: (answer, for_all)

    def test_copy_tree(self):
        res = run(lambda j: fileops.transfer(j, [os.path.join(self.d, "src")], os.path.join(self.d, "dst"),
                                             self.ask("cancel")))
        out = os.path.join(self.d, "dst", "src")
        self.assertEqual(res.created, [out])
        with open(os.path.join(out, "sub", "f.bin"), "rb") as a, open(os.path.join(self.d, "src", "sub", "f.bin"), "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertTrue(os.path.islink(os.path.join(out, "lien")))

    def test_conflicts(self):
        dst = os.path.join(self.d, "dst")
        with open(os.path.join(dst, "a.txt"), "w") as f:
            f.write("ancien")
        src = os.path.join(self.d, "src", "a.txt")
        run(lambda j: fileops.transfer(j, [src], dst, self.ask("skip")))
        self.assertEqual(open(os.path.join(dst, "a.txt")).read(), "ancien")
        run(lambda j: fileops.transfer(j, [src], dst, self.ask("rename")))
        self.assertTrue(os.path.exists(os.path.join(dst, "a (2).txt")))
        run(lambda j: fileops.transfer(j, [src], dst, self.ask("replace")))
        self.assertEqual(open(os.path.join(dst, "a.txt")).read(), "bonjour")
        j = Job("x", lambda j: fileops.transfer(j, [src], dst, self.ask("cancel"))).run_sync()
        self.assertEqual(j.state, "cancelled")

    def test_merge_dirs(self):
        dst = os.path.join(self.d, "dst")
        os.makedirs(os.path.join(dst, "src", "sub"))
        with open(os.path.join(dst, "src", "garde.txt"), "w") as f:
            f.write("x")
        run(lambda j: fileops.transfer(j, [os.path.join(self.d, "src")], dst, self.ask("merge")))
        self.assertTrue(os.path.exists(os.path.join(dst, "src", "garde.txt")))
        self.assertTrue(os.path.exists(os.path.join(dst, "src", "sub", "f.bin")))

    def test_same_place_and_into_itself(self):
        src = os.path.join(self.d, "src", "a.txt")
        run(lambda j: fileops.transfer(j, [src], os.path.join(self.d, "src"), self.ask("cancel")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "src", "a" + tr(" (copie)") + ".txt")))
        j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.d, "src")],
                                                 os.path.join(self.d, "src", "sub"), self.ask("cancel"))).run_sync()
        self.assertEqual(j.state, "failed")

    def test_move_and_delete(self):
        src = os.path.join(self.d, "src")
        res = run(lambda j: fileops.transfer(j, [src], os.path.join(self.d, "dst"), self.ask("cancel"), move=True))
        self.assertFalse(os.path.exists(src))
        self.assertEqual(res.moved[0][0], src)
        run(lambda j: fileops.delete(j, [os.path.join(self.d, "dst", "src")]))
        self.assertEqual(os.listdir(os.path.join(self.d, "dst")), [])

    def test_names(self):
        self.assertEqual(fileops.split_ext("photo.tar.gz"), ("photo", ".tar.gz"))
        self.assertEqual(fileops.split_ext(".bashrc"), (".bashrc", ""))
        self.assertTrue(fileops.valid_name("a/b"))
        self.assertTrue(fileops.valid_name(""))
        self.assertEqual(fileops.valid_name("ok.txt"), "")
        p = fileops.make_folder(self.d, "Nouveau")
        self.assertTrue(os.path.isdir(p))
        p2 = fileops.rename(p, "Renommé")
        self.assertTrue(os.path.isdir(p2))
        with self.assertRaises(Exception):
            fileops.make_folder(self.d, "Renommé")


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        os.makedirs(os.path.join(self.d, "sous"))
        with open(os.path.join(self.d, "a.py"), "w") as f:
            f.write("x = 1\nbonjour monde\nBonjour encore\n")
        with open(os.path.join(self.d, "sous", "b:c.txt"), "w") as f:
            f.write("rien\nbonjour ici\n")

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self, q):
        out = []
        search.run(q, out.extend, lambda: False)
        return out

    def test_search(self):
        res = self.collect(search.Query("bonjour", self.d))
        self.assertEqual(len(res), 3)
        self.assertTrue(any(m.path.endswith("b:c.txt") and m.line == 2 for m in res))
        self.assertEqual(len(self.collect(search.Query("bonjour", self.d, case=True))), 2)
        self.assertEqual(len(self.collect(search.Query("bonjour", self.d, exts="py"))), 2)
        self.assertEqual(len(self.collect(search.Query("bonjour", self.d, recursive=False))), 2)

    def test_replace(self):
        q = search.Query("bonjour", self.d)
        matches = self.collect(q)
        prev = search.preview_replace(q, matches, "salut")
        self.assertEqual(len(prev), 3)
        a = os.path.join(self.d, "a.py")
        total, files, errors = search.apply_replace(q, {a: {2}}, "salut")
        self.assertEqual((total, files, errors), (1, 1, []))
        self.assertEqual(open(a).read(), "x = 1\nsalut monde\nBonjour encore\n")
        self.assertTrue(os.path.exists(a + ".bak"))


class SearchAudit2026Test(unittest.TestCase):
    """Audit 2026 : noms avec retour à la ligne / non UTF-8, .gitignore, Remplacer à travers un lien — avec rg
    ET avec grep."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.fsencode(self.tmp.name)
        os.makedirs(os.path.join(self.d, b"d"))
        for name in (b"a\nb.txt", b"caf\xe9.txt"):
            with open(os.path.join(self.d, b"d", name), "wb") as f:
                f.write(b"needle\nkeep\n")
        self.cwd_victim = os.path.join(self.d, b"b.txt")       # le « b.txt » relatif d'avant
        with open(self.cwd_victim, "wb") as f:
            f.write(b"needle\nkeep\n")
        self.old_cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def each_tool(self):
        real = search.tool
        for name in ("rg", "grep"):
            if shutil.which(name):
                search.tool = lambda name=name: name
                try:
                    yield name
                finally:
                    search.tool = real

    def test_newline_and_latin1_names(self):
        folder = os.fsdecode(os.path.join(self.d, b"d"))
        for name in self.each_tool():
            q = search.Query("needle", folder)
            out = []
            search.run(q, out.extend, lambda: False)
            paths = sorted(os.fsencode(m.path) for m in out)
            self.assertEqual(paths, sorted([os.path.join(self.d, b"d", b"a\nb.txt"),
                                            os.path.join(self.d, b"d", b"caf\xe9.txt")]), name)
            total, files, errors = search.apply_replace(q, {m.path: {m.line} for m in out}, "X", backup=False)
            self.assertEqual((files, errors), (2, []), name)
            with open(self.cwd_victim, "rb") as f:
                self.assertEqual(f.read(), b"needle\nkeep\n", name)      # jamais touché
            for n in (b"a\nb.txt", b"caf\xe9.txt"):
                with open(os.path.join(self.d, b"d", n), "wb") as f:
                    f.write(b"needle\nkeep\n")

    def test_gitignored_files_found(self):
        folder = os.path.join(self.tmp.name, "depot")
        os.makedirs(os.path.join(folder, ".git"))
        os.makedirs(os.path.join(folder, "build"))
        with open(os.path.join(folder, ".gitignore"), "w") as f:
            f.write("build/\n")
        for rel in ("a.txt", "build/log.txt"):
            with open(os.path.join(folder, rel), "w") as f:
                f.write("aiguille\n")
        for name in self.each_tool():
            out = []
            search.run(search.Query("aiguille", folder), out.extend, lambda: False)
            self.assertEqual(len(out), 2, name)

    def test_replace_through_symlink_keeps_link(self):
        real_dir = os.path.join(self.tmp.name, "vrai")
        os.makedirs(real_dir)
        target = os.path.join(real_dir, "cible.txt")
        with open(target, "w") as f:
            f.write("needle\n")
        link = os.path.join(self.tmp.name, "lien.txt")
        os.symlink(target, link)
        q = search.Query("needle", self.tmp.name)
        search.apply_replace(q, {link: {1}}, "X", backup=False)
        self.assertTrue(os.path.islink(link))
        with open(target) as f:
            self.assertEqual(f.read(), "X\n")


class SearchFilterRgTest(unittest.TestCase):
    """Rapport de Codex (décembre 2026) : filtre d'extension, fichiers cachés, ligne longue changée après l'aperçu,
    BOM — avec rg, puis avec grep (classe suivante)."""
    TOOL = "rg"

    def setUp(self):
        from unittest import mock
        if not shutil.which(self.TOOL):
            self.skipTest(f"{self.TOOL} absent")
        p = mock.patch.object(search, "tool", lambda: self.TOOL)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def write(self, name, data="chat\n"):
        p = os.path.join(self.d, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return p

    def find(self, pattern="chat", folder=None, **kw):
        q, found = search.Query(pattern=pattern, folder=folder or self.d, **kw), []
        search.run(q, found.extend, lambda: False)
        return q, found

    def names(self, folder=None, **kw):
        return sorted(os.path.relpath(m.path, folder or self.d) for m in self.find(folder=folder, **kw)[1])

    def test_extension_and_hidden(self):
        for n in ("a.txt", "b.log", "file.md", ".secret.txt", ".cache/c.txt", "normal/.notes.txt", "normal/d.txt",
                  ".rep.txt/e.txt", "node_modules/f.txt", "sanspoint"):
            self.write(n)
        plain = ["a.txt", "b.log", "file.md", "normal/d.txt", "sanspoint"]
        dots = [".cache/c.txt", ".rep.txt/e.txt", ".secret.txt", "normal/.notes.txt"]
        self.assertEqual(self.names(), plain)
        self.assertEqual(self.names(exts="txt"), ["a.txt", "normal/d.txt"])
        self.assertEqual(self.names(exts="txt, md"), ["a.txt", "file.md", "normal/d.txt"])
        self.assertEqual(self.names(hidden=True), sorted(plain + dots))
        self.assertEqual(self.names(exts="txt", hidden=True), sorted(["a.txt", "normal/d.txt"] + dots))
        self.assertEqual(self.names(exts="txt", recursive=False), ["a.txt"])
        self.assertEqual(self.names(exts="txt", recursive=False, hidden=True), [".secret.txt", "a.txt"])

    def test_hidden_folder_chosen_on_purpose(self):
        self.write(".config/a.txt")
        self.write(".config/.b.txt")
        self.write(".config/sous/c.txt")
        self.assertEqual(self.names(folder=os.path.join(self.d, ".config"), exts="txt"), ["a.txt", "sous/c.txt"])

    def test_long_line_changed_after_preview(self):
        p = self.write("long.txt", "x" * 450 + " chat\n")
        q, found = self.find()
        shown = search.preview_replace(q, found, "chien")
        self.assertEqual(len(shown), 1)
        changed = "x" * 450 + " chat chat\n"
        self.write("long.txt", changed)
        res = search.apply_replace(q, {p: {m.line: m.text for m, _a in shown}}, "chien", backup=False)
        with open(p) as f:
            self.assertEqual(f.read(), changed)
        self.assertEqual((res[0], [e[0] for e in res[2]]), (0, [p]))

    def test_bom_kept_and_anchored(self):
        for pattern in ("^chat", "^.*chat", "chat$"):
            for end in (b"\n", b"\r\n"):
                p = self.write("bom.txt", b"\xef\xbb\xbfchat" + end + b"fin" + end)
                q, found = self.find(pattern, regex=True)
                if self.TOOL == "grep" and (pattern == "^chat" or pattern == "chat$" and end == b"\r\n"):
                    continue                 # grep ne voit pas le début derrière le BOM, ni la fin devant « \r »
                shown = search.preview_replace(q, found, "chien")
                self.assertEqual([a.rstrip("\r") for _m, a in shown], ["chien"], (pattern, end))
                res = search.apply_replace(q, {p: {m.line: m.text for m, _a in shown}}, "chien", backup=False)
                with open(p, "rb") as f:
                    self.assertEqual(f.read(), b"\xef\xbb\xbfchien" + end + b"fin" + end, (pattern, end))
                self.assertEqual(res, (1, 1, []))


class SearchFilterGrepTest(SearchFilterRgTest):
    TOOL = "grep"


class ReplaceTest(unittest.TestCase):
    """Rechercher / remplacer (retours de l'agent de test)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_line_numbers_like_ripgrep(self):
        # \f, \r seul, \x85, U+2028 ne sont pas des fins de ligne pour ripgrep
        for name, text in (("ff.c", "a\fb\nCIBLE\n"), ("cr.txt", "a\rb\nCIBLE\n"),
                           ("nel.txt", "a\x85b\nCIBLE\n"), ("u2028.txt", "a\u2028CIBLE\nCIBLE\n"),
                           ("crlf.txt", "x\r\nCIBLE\r\n")):
            p = os.path.join(self.d, name)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            q = search.Query(pattern="CIBLE", folder=self.d)
            total, files, errors = search.apply_replace(q, {p: {2}}, "OK", backup=False)
            with open(p, encoding="utf-8", newline="") as f:
                got = f.read()
            self.assertEqual(got, text.replace("\nCIBLE", "\nOK", 1) if name != "u2028.txt"
                             else "a\u2028CIBLE\nOK\n", name)
            self.assertEqual(total, 1, name)

    def test_replace_keeps_windows_line_ends(self):
        """« foo.* » emportait le « \\r » : fins de ligne mélangées dans un fichier Windows."""
        p = os.path.join(self.d, "w.ini")
        with open(p, "wb") as f:
            f.write(b"foo=1\r\nx\r\n")
        q = search.Query(pattern="foo.*", folder=self.d, regex=True)
        search.apply_replace(q, {p: {1}}, "bar", backup=False)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"bar\r\nx\r\n")

    def test_replace_refuses_shifted_lines(self):
        """Fichier modifié entre l'aperçu et le remplacement : une autre ligne, jamais montrée, était modifiée."""
        p, other = os.path.join(self.d, "a.txt"), os.path.join(self.d, "b.txt")
        long = "z" * 500 + "é" * 300 + " foo"
        for path, text in ((p, "foo a changer\nfin\n"), (other, "\ufefffoo\r\nfoo " + long + "\n")):
            with open(path, "w", newline="") as f:
                f.write(text)
        q = search.Query(pattern="foo", folder=self.d)
        found = []
        search.run(q, found.extend, lambda: False)
        targets = {}
        for m, _after in search.preview_replace(q, found, "BAR"):
            targets.setdefault(m.path, {})[m.line] = m.text
        with open(p, "w") as f:
            f.write("foo a garder\nfoo a changer\nfin\n")
        total, files, errors = search.apply_replace(q, targets, "BAR", backup=False)
        with open(p) as f:
            self.assertEqual(f.read(), "foo a garder\nfoo a changer\nfin\n")
        self.assertEqual((total, files, [e[0] for e in errors]), (3, 1, [p]))

    def test_invalid_replacement(self):
        q = search.Query(pattern="foo", folder=self.d, regex=True)
        for bad in (r"\2", r"\g<nom>"):
            with self.assertRaises(ValueError, msg=bad):
                search.check_replacement(q, bad)
        search.check_replacement(q, r"\g<0>!")
        search.check_replacement(search.Query(pattern="foo", folder=self.d), r"\2")      # texte simple

    def test_preview_matches_apply_on_long_lines(self):
        """ripgrep coupe les lignes > 400 colonnes : l'aperçu doit compter tout ce qui sera remplacé."""
        p = os.path.join(self.d, "min.js")
        with open(p, "w") as f:
            f.write("var foo=1;" + "x" * 800 + "foo();\n" + "y" * 900 + "foo\n")
        q = search.Query(pattern="foo", folder=self.d)
        found = []
        search.run(q, found.extend, lambda: False)
        preview = search.preview_replace(q, found, "BAR")
        self.assertEqual(sum(after.count("BAR") for _m, after in preview), 3)
        targets = {}
        for m, _after in preview:
            targets.setdefault(m.path, set()).add(m.line)
        total, _files, _err = search.apply_replace(q, targets, "BAR", backup=False)
        self.assertEqual(total, 3)

    def test_replace_concurrent_save(self):
        """Une sauvegarde pendant le remplacement doit survivre, le lot doit continuer."""
        from pathlib import Path
        from unittest.mock import patch

        for case in ("réécriture", "renommage", "lien", "suppression"):
            with self.subTest(case=case):
                folder = Path(self.d, case)
                folder.mkdir()
                src, other, following = (folder / n for n in ("a", "b", "suite"))
                src.write_text("bonjour")
                following.write_text("bonjour")
                other.write_text("nouvelle version")
                requested = src
                if case == "lien":
                    requested = folder / "alias"
                    requested.symlink_to(src)
                sync = os.fsync
                changed = False

                def save_during_sync(fd):
                    nonlocal changed
                    sync(fd)
                    if changed:
                        return
                    changed = True
                    if case == "lien":
                        requested.unlink()
                        requested.symlink_to(other)
                    elif case == "renommage":
                        os.replace(other, src)
                    elif case == "suppression":
                        src.unlink()
                    else:
                        src.write_text("nouvelle version")

                targets = {str(requested): {1}, str(following): {1}}
                with patch.object(os, "fsync", save_during_sync):
                    total, files, errors = search.apply_replace(
                        search.Query("bonjour", str(folder)), targets, "salut", backup=case == "réécriture")
                if case == "suppression":
                    self.assertFalse(src.exists())
                else:
                    self.assertEqual(requested.read_text(), "nouvelle version")
                if case == "lien":
                    self.assertEqual(src.read_text(), "bonjour")
                if case == "réécriture":
                    self.assertEqual((folder / "a.bak").read_text(), "bonjour")
                self.assertEqual((total, files), (1, 1))
                self.assertEqual([path for path, _ in errors], [str(requested)])
                self.assertEqual(following.read_text(), "salut")
                self.assertFalse(list(folder.glob(".odysseus*")))

    def test_backup_never_overwrites_existing_bak(self):
        p = os.path.join(self.d, "f.txt")
        with open(p, "w") as f:
            f.write("bonjour\n")
        with open(p + ".bak", "w") as f:
            f.write("MA SAUVEGARDE")
        made = []
        search.apply_replace(search.Query(pattern="bonjour", folder=self.d), {p: {1}}, "salut", True, made)
        self.assertEqual(open(p + ".bak").read(), "MA SAUVEGARDE")
        self.assertEqual(made, [p + ".bak2"])
        self.assertEqual(open(p + ".bak2").read(), "bonjour\n")


class TrashWatchTest(unittest.TestCase):
    """Comptage des corbeilles (contournement de gvfsd-trash qui « oublie » les autres disques)."""

    def test_counts_home_and_mounted_trash_with_info_only(self):
        from odysseus.backend import fsinfo, trashwatch
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "data")
            disk = os.path.join(d, "disque")
            uid = os.getuid()
            for root in (os.path.join(home, "Trash"), os.path.join(disk, f".Trash-{uid}")):
                os.makedirs(os.path.join(root, "files"))
                os.makedirs(os.path.join(root, "info"))
                for n in ("a.txt", "b"):
                    open(os.path.join(root, "files", n), "w").close()
                    open(os.path.join(root, "info", n + ".trashinfo"), "w").close()
            open(os.path.join(disk, f".Trash-{uid}", "files", "orphelin"), "w").close()   # sans fiche
            real_mounts, old_env = fsinfo.mounts, os.environ.get("XDG_DATA_HOME")
            fsinfo.mounts = lambda: [(disk, "ext4"), ("/proc", "proc")]
            os.environ["XDG_DATA_HOME"] = home
            try:
                self.assertEqual(trashwatch.expected_count(), 4)
            finally:
                fsinfo.mounts = real_mounts
                if old_env is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_env

    def test_restart_throttled(self):
        from odysseus.backend import trashwatch
        trashwatch._last_restart = float("-inf")
        real = trashwatch.subprocess.run
        calls = []
        trashwatch.subprocess.run = lambda *a, **k: calls.append(a)
        try:
            self.assertTrue(trashwatch.restart_gvfs_trash())
            self.assertFalse(trashwatch.restart_gvfs_trash())      # moins d'une minute après
        finally:
            trashwatch.subprocess.run = real
        self.assertEqual(len(calls), 1)

    def test_restart_allowed_just_after_boot(self):
        """monotonic() compte depuis le démarrage : à 10 s, la première relance doit passer (l'ancienne
        valeur de départ 0.0 la refusait pendant la première minute, et le test échouait au hasard)."""
        import importlib
        import types
        from odysseus.backend import trashwatch
        fresh = importlib.reload(trashwatch)          # valeur de départ du module, comme au lancement
        try:
            fresh.time = types.SimpleNamespace(monotonic=lambda: 10.0)
            fresh.subprocess = types.SimpleNamespace(run=lambda *a, **k: None,
                                                     SubprocessError=Exception)
            self.assertTrue(fresh.restart_gvfs_trash())
        finally:
            importlib.reload(trashwatch)

class PoolTest(unittest.TestCase):
    def test_stuck_workers_do_not_block_others(self):
        """Deux fils coincés (stat sur un montage réseau mort) : une nouvelle tâche passe quand même."""
        pool = workers.Pool(2)
        pool.STUCK = 0.3
        gate, done = threading.Event(), threading.Event()
        try:
            for i in range(2):
                pool.submit(("bloque", i), lambda: gate.wait(30), lambda r: None)
            time.sleep(0.6)
            pool.submit("normal", done.set, lambda r: None)
            self.assertTrue(done.wait(2), "tâche normale bloquée derrière les fils coincés")
            self.assertEqual(pool._threads, 3)
        finally:
            gate.set()


class MiscTest(unittest.TestCase):
    def test_system_language_preferences(self):
        from unittest.mock import patch
        from odysseus.i18n import system_language

        for languages, expected in (("es_ES:pt_PT:pt", "pt_PT"), ("es:fr_FR:en", "fr"),
                                    ("it:pt_BR.UTF-8:pt_PT", "pt"), ("de:pt_PT", "de"),
                                    ("es:it", "en"), ("", "de")):
            env = {"LANGUAGE": languages, "LC_MESSAGES": "de_DE.UTF-8", "LANG": "fr_FR.UTF-8"}
            with self.subTest(languages=languages), patch.dict(os.environ, env, clear=True):
                self.assertEqual(system_language(), expected)

    def test_no_idle_grab_focus(self):
        """idle_add(x.grab_focus) boucle sans fin (grab_focus renvoie True) : common.focus_later."""
        import re
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "odysseus")
        bad = []
        for d, _dirs, files in os.walk(root):
            for n in files:
                if n.endswith(".py"):
                    with open(os.path.join(d, n), encoding="utf-8") as f:
                        for i, line in enumerate(f, 1):
                            if re.search(r"(idle_add|timeout_add)\([^#]*\.grab_focus\)", line) and "Jamais" not in line:
                                bad.append(f"{n}:{i}")
        self.assertEqual(bad, [])

    def test_7z_error_on_next_line(self):
        """« System ERROR: » / « Error: » suivis de la raison à la ligne suivante : message non vide."""
        from odysseus.backend.engine import ToolError, raise_for_7z
        text = ("\nError:\nUpdating for multivolume archives is not implemented\n/tmp/x.7z.001\n\n\n"
                "System ERROR:\nE_NOTIMPL : Not implemented\n")
        with self.assertRaises(ToolError) as cm:
            raise_for_7z(text, 2)
        self.assertEqual(str(cm.exception), "Updating for multivolume archives is not implemented")
        with self.assertRaises(ToolError) as cm:
            raise_for_7z("System ERROR:\nE_FAIL\n", 2)
        self.assertEqual(str(cm.exception), "E_FAIL")

    def test_bookmarks_read_error_preserves_file(self):
        """Un fichier illisible ne vaut pas une liste vide, même en cours de lecture."""
        from io import FileIO
        from unittest.mock import patch

        class Interrupted(FileIO):
            def read(self, _size=-1):
                if self.tell():
                    raise OSError("lecture interrompue")
                return super().read(len("file:///tmp/a A\n"))

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bookmarks")
            original = b"file:///tmp/a A\nfile:///tmp/b B\n"

            def read_error(name, *args, **kwargs):
                if name == path:
                    return Interrupted(name)
                return open(name, *args, **kwargs)

            for operation, args in ((bookmarks.toggle, ("/tmp/c",)),
                                    (bookmarks.rename, ("/tmp/a", "Autre")),
                                    (bookmarks.move, ("/tmp/a", 1))):
                with self.subTest(operation=operation.__name__):
                    with open(path, "wb") as fh:
                        fh.write(original)
                    with patch.object(bookmarks, "open", create=True, side_effect=read_error):
                        self.assertEqual(len(bookmarks.load(path)), 1)
                        with self.assertRaises(OSError):
                            operation(*args, path=path)
                    with open(path, "rb") as fh:
                        self.assertEqual(fh.read(), original)

    def test_bookmarks_concurrent_save(self):
        """Une autre application enregistre ses signets juste après notre lecture."""
        from pathlib import Path
        from unittest.mock import patch

        load = bookmarks.load
        for operation, args, existing in ((bookmarks.toggle, ("/tmp/c",), False),
                                          (bookmarks.toggle, ("/tmp/a",), True),
                                          (bookmarks.rename, ("/tmp/a", "Autre"), True),
                                          (bookmarks.move, ("/tmp/a", 1), True)):
            with self.subTest(operation=operation.__name__, existing=existing), tempfile.TemporaryDirectory() as d:
                path = Path(d, "bookmarks")
                if existing:
                    path.write_bytes(b"file:///tmp/a A\nfile:///tmp/b B\n")
                saved = b"file:///tmp/a A\nfile:///tmp/b B\nfile:///tmp/nouveau\n"

                def concurrent(*a, **kw):
                    items = load(*a, **kw)
                    other = Path(d, "autre")
                    other.write_bytes(saved)
                    other.replace(path)
                    return items

                error = None
                with patch.object(bookmarks, "load", concurrent):
                    try:
                        operation(*args, path=str(path))
                    except OSError as exc:
                        error = exc
                self.assertEqual(path.read_bytes(), saved)
                self.assertIsNotNone(error)
                self.assertEqual(list(Path(d).iterdir()), [path])

    def test_bookmarks_double_slash_root(self):
        """Un signet en // ne doit pas bloquer le suivi des autres sur le fil principal."""
        import subprocess
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "bookmarks")
            first = bookmarks.to_uri("//home/tof/Photos") + " Photos"
            path.write_text(first + "\nfile:///m/A Docs\n", encoding="utf-8")
            # Isoler la boucle éventuelle pour ne pas suspendre la suite.
            code = ("import sys; from odysseus.backend import bookmarks; "
                    "bookmarks.moved([('/m/A', '/m/B')], sys.argv[1])")
            subprocess.run([sys.executable, "-c", code, str(path)], cwd=Path(__file__).resolve().parents[1],
                           check=True, timeout=5)
            self.assertEqual(path.read_text(encoding="utf-8").splitlines(), [first, "file:///m/B Docs"])

    def test_bookmarks_follow_moved_folder(self):
        """Dossier renommé ou déplacé : son signet (et ceux de l'intérieur) le suivent, comme dans Nautilus."""
        from unittest import mock
        from odysseus.backend import bookmarks as b, folder_prefs
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bookmarks")
            lines = ["file:///m/Photos%20%C3%A9t%C3%A9 Vacances", "smb://nas/x NAS", "file:///m/Photos%20%C3%A9t%C3%A9/Mer",
                     "file:///m/Photos", "file:///m/A", "file:///m/B Second"]
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            with mock.patch.object(b, "BOOKMARKS_FILE", path):
                folder_prefs.follow([("/m/Photos été", "/m/Été"), ("/m/A", "/m/B"), ("/m/B", "/m/A")])
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read().splitlines(),
                                 ["file:///m/%C3%89t%C3%A9 Vacances", "smb://nas/x NAS", "file:///m/%C3%89t%C3%A9/Mer",
                                  "file:///m/Photos", "file:///m/B", "file:///m/A Second"])
            before = os.stat(path)
            b.moved([("/m/Autre", "/m/Ailleurs")], path)            # rien à suivre : fichier pas réécrit
            self.assertEqual((before.st_ino, before.st_mtime_ns), (os.stat(path).st_ino, os.stat(path).st_mtime_ns))
            b.moved([("/m/Photos", "/m/A")], path)                  # fusion : pas deux fois le même signet
            self.assertEqual([x.path for x in b.load(path)].count("/m/A"), 1)

    def test_bookmarks_symlink(self):
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            folder = Path(d, "gtk-3.0")
            folder.mkdir()
            path = folder / "bookmarks"
            target = Path(d, "signets")
            path.symlink_to("../signets")
            with self.assertRaises(OSError):
                bookmarks.toggle("/tmp/b", str(path))
            self.assertTrue(path.is_symlink())
            self.assertFalse(target.exists())

            target.write_bytes(b"file:///tmp/a A\n")
            target.chmod(0o600)
            bookmarks.rename("/tmp/a", "Projet", str(path))
            self.assertTrue(path.is_symlink())
            self.assertEqual(os.readlink(path), "../signets")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(target.read_bytes(), b"file:///tmp/a Projet\n")

            # Le lien vise un autre fichier après la lecture. Ne remplacer aucun des deux.
            other = Path(d, "autre")
            other.write_bytes(b"file:///tmp/c C\n")
            load = bookmarks.load

            def redirect(*a, **kw):
                items = load(*a, **kw)
                path.unlink()
                path.symlink_to("../autre")
                return items

            with patch.object(bookmarks, "load", redirect), self.assertRaises(OSError):
                bookmarks.toggle("/tmp/b", str(path))
            self.assertEqual(os.readlink(path), "../autre")
            self.assertEqual(target.read_bytes(), b"file:///tmp/a Projet\n")
            self.assertEqual(other.read_bytes(), b"file:///tmp/c C\n")
            self.assertEqual(set(Path(d).iterdir()), {folder, target, other})
            self.assertEqual(list(folder.iterdir()), [path])

    def test_bookmarks_private_temp(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "bookmarks")
            other = Path(d, "bookmarks.tmp")
            other.write_bytes(b"en cours")
            self.assertTrue(bookmarks.toggle("/tmp/a", str(path)))
            self.assertTrue(other.exists())
            self.assertEqual(other.read_bytes(), b"en cours")
            with self.assertRaises(UnicodeEncodeError):
                bookmarks.rename("/tmp/a", "invalide\udcff", str(path))
            self.assertEqual(path.read_bytes(), b"file:///tmp/a\n")
            self.assertEqual(other.read_bytes(), b"en cours")
            self.assertEqual(set(Path(d).iterdir()), {path, other})

    def test_bookmarks(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "bookmarks")
            self.assertTrue(bookmarks.toggle("/tmp/a b", f))
            self.assertFalse(bookmarks.toggle("/tmp/a b", f, add_only=True))
            self.assertTrue(bookmarks.contains("/tmp/a b", f))
            bookmarks.rename("/tmp/a b", "Mon dossier", f)
            self.assertEqual(bookmarks.load(f)[0].title, "Mon dossier")
            self.assertEqual(bookmarks.load(f)[0].path, "/tmp/a b")
            self.assertFalse(bookmarks.toggle("/tmp/a b", f))
            self.assertEqual(bookmarks.load(f), [])

    def test_bookmarks_like_gtk(self):
        """Audit : URI écrites comme GTK / Nautilus (« Retirer » ajoutait un doublon pour « Docs (old)
        & co »), nom non UTF-8, fichier qui contient une ligne non UTF-8 (la fenêtre ne s'ouvrait plus)."""
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "bookmarks")
            weird = os.path.join(d, "Docs (old) & co, l'été")
            raw = os.fsdecode(os.path.join(d, "caf").encode() + b"\xe9")
            with open(f, "wb") as fh:
                fh.write(Gio.File.new_for_path(weird).get_uri().encode() + b"\n")
                fh.write(Gio.File.new_for_path(raw).get_uri().encode() + b" Libell\xe9\n")
            self.assertEqual(len(bookmarks.load(f)), 2)
            self.assertEqual(bookmarks.load(f)[1].path, raw)
            self.assertTrue(bookmarks.contains(weird, f))
            self.assertFalse(bookmarks.toggle(weird, f), "retiré, pas ajouté une seconde fois")
            self.assertFalse(bookmarks.toggle(raw, f))
            self.assertEqual(bookmarks.load(f), [])
            for p in (weird, raw):
                self.assertTrue(bookmarks.toggle(p, f))
                self.assertEqual(bookmarks.load(f)[-1].uri, Gio.File.new_for_path(p).get_uri())

    def test_settings_overlapping_writes(self):
        """Une seconde sauvegarde finit pendant que la première écrit encore son JSON."""
        import json
        from unittest.mock import patch
        from odysseus.settings import Settings
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            first, second = Settings(path), Settings(path)
            first.data["marque"] = "A" * 30
            second.data["marque"] = "B" * 100
            dump = json.dump

            def overlap(data, fh, **kwargs):
                if data is first.data:
                    second.save()
                dump(data, fh, **kwargs)

            with patch.object(json, "dump", overlap):
                first.save()
            with open(path, encoding="utf-8") as fh:
                self.assertIn(json.load(fh)["marque"], (first.data["marque"], second.data["marque"]))
            self.assertEqual(os.listdir(d), ["settings.json"])

    def test_settings_preserve_bad_files(self):
        """Une seconde erreur ne doit pas écraser les réglages récupérables de la première."""
        from pathlib import Path
        from odysseus.settings import Settings
        first = b'{"theme":"dark",'
        for second in (b'{"language":"fr",', b'[{"theme":"light"}]'):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as d:
                path = Path(d, "settings.json")
                for raw in (first, second):
                    path.write_bytes(raw)
                    prefs = Settings(str(path))
                    prefs["show_hidden"] = True
                    self.assertTrue(Settings(str(path))["show_hidden"])
                self.assertEqual(Path(d, "settings.json.bad").read_bytes(), first)
                self.assertCountEqual([p.read_bytes() for p in Path(d).iterdir() if p != path],
                                      [first, second])

    def test_settings_wrong_types(self):
        """Audit : un réglage du mauvais type (fichier retouché) est ignoré, il ne bloque plus l'ouverture."""
        import json
        from odysseus.settings import DEFAULTS, Settings
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "settings.json")
            with open(f, "w") as fh:
                json.dump({"features": None, "window_width": "1180", "sidebar_trash_count": False,
                           "inconnu": 3, "list_columns": [["size"]]}, fh)
            s = Settings(f)
            self.assertEqual(s["features"], DEFAULTS["features"])
            self.assertEqual(s["window_width"], DEFAULTS["window_width"])
            self.assertIs(s["sidebar_trash_count"], False)
            self.assertEqual(s["inconnu"], 3)
            self.assertEqual(s["list_columns"], DEFAULTS["list_columns"])

    def test_formats(self):
        self.assertTrue(formats.looks_like_archive("a.tar.gz"))
        self.assertTrue(formats.looks_like_archive("a.zip"))
        self.assertFalse(formats.looks_like_archive("a.docx"))
        self.assertTrue(formats.readable("a.docx"))
        self.assertFalse(formats.readable("a.txt"))

    def test_media(self):
        self.assertEqual(media.fmt_duration(3725), "01:02:05")
        self.assertEqual(media.fmt_duration(65), "01:05")
        self.assertTrue(media.is_video("x.MKV"))
        self.assertTrue(media.is_media("x.flac"))
        with tempfile.TemporaryDirectory() as d:
            v = os.path.join(d, "film.mp4")
            open(v, "w").close()
            open(os.path.join(d, "film.mp3"), "w").close()
            self.assertEqual(os.path.basename(media.audio_output(v, "mp3")), "film (2).mp3")


class FileManager1ServiceTest(unittest.TestCase):
    """« Afficher dans le dossier » Odysseus fermé : fichier de service D-Bus suivi de l'option."""

    def test_service_follows_option(self):
        from unittest import mock
        from odysseus import dbus
        with tempfile.TemporaryDirectory() as d:
            svc = os.path.join(d, dbus.NAME + ".service")
            with open(os.path.join(d, dbus.APP_ID + ".service"), "w") as f:
                f.write("[D-BUS Service]\nName=x\nExec=/opt/bin/odysseus --gapplication-service\n")
            with mock.patch.object(dbus, "SERVICE_DIR", d), mock.patch.object(dbus, "SERVICE_FILE", svc):
                dbus.sync_service(True)
                with open(svc) as f:
                    self.assertIn("Exec=/opt/bin/odysseus --gapplication-service", f.read())
                dbus.sync_service(False)
                self.assertFalse(os.path.exists(svc))
                with open(svc, "w") as f:           # fichier d'un autre programme : jamais touché
                    f.write("[D-BUS Service]\nName=org.freedesktop.FileManager1\nExec=autre\n")
                dbus.sync_service(True)
                dbus.sync_service(False)
                with open(svc) as f:
                    self.assertIn("Exec=autre", f.read())

    @unittest.skipUnless(shutil.which("dbus-run-session"), "dbus-run-session absent")
    def test_bus_sees_it_at_once(self):
        """Compte tout neuf : ~/.local/share/dbus-1/services n'existait pas à l'ouverture de la session, le bus ne le
        surveille pas. Avant (3.0.1), Nautilus continuait de répondre à « Afficher dans le dossier » jusqu'à la reconnexion."""
        code = """
import os, sys, time
root, ours = sys.argv[1:]
sys.path.insert(0, root)
from gi.repository import Gio, GLib
from odysseus import dbus
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
dbus.sync_service(True)
end = time.monotonic() + 3
while not os.path.exists(ours) and time.monotonic() < end:
    GLib.MainContext.default().iteration(False)
    try:
        bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "StartServiceByName",
                      GLib.Variant("(su)", (dbus.NAME, 0)), None, 0, 2000, None)
    except GLib.Error:                       # ce faux Odysseus ne prend pas le nom
        time.sleep(0.05)
print(os.path.exists(ours))
"""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as d:
            ours, fake = os.path.join(d, "odysseus lancé"), os.path.join(d, "odysseus")
            with open(fake, "w") as f:
                f.write(f"#!/bin/sh\n: > '{ours}'\n")
            os.chmod(fake, 0o755)
            services = os.path.join(d, "système", "dbus-1", "services")
            os.makedirs(services)
            with open(os.path.join(services, "io.github.odysseus.Odysseus.service"), "w") as f:
                f.write(f"[D-BUS Service]\nName=io.github.odysseus.Odysseus\nExec={fake} --gapplication-service\n")
            env = dict(os.environ, HOME=d, XDG_DATA_HOME=os.path.join(d, "neuf"), XDG_DATA_DIRS=os.path.join(d, "système"))
            r = subprocess.run(["dbus-run-session", "--", sys.executable, "-c", code, root, ours], env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "True", r.stderr)


class ChecksumTest(unittest.TestCase):
    """Comparer à l'empreinte publiée, vérifier un fichier .sha256 / SHA256SUMS."""

    def setUp(self):
        import hashlib
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.iso = os.path.join(self.d, "zorin.iso")
        with open(self.iso, "wb") as f:
            f.write(b"image disque" * 1000)
        data = open(self.iso, "rb").read()
        self.sha256 = hashlib.sha256(data).hexdigest()
        self.md5 = hashlib.md5(data).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, fn):
        j = Job("t", fn).run_sync()
        self.assertEqual(j.state, "done", j.error)
        return j.result

    def test_expected_digest_formats(self):
        h = self.sha256
        for text in (h, h.upper(), f"{h}  zorin.iso", f"SHA256 (zorin.iso) = {h}",
                     " ".join(h[i:i + 8] for i in range(0, 64, 8)), f"\n  {h}\n"):
            self.assertEqual(tools.expected_digest(text), h, text)
        self.assertIsNone(tools.expected_digest("bonjour"))
        self.assertIsNone(tools.expected_digest("abc123"))

    def test_compare_match_and_mismatch(self):
        match, _res = self._run(lambda j: tools.compare_digest(j, self.iso, self.sha256))
        self.assertEqual(match, "SHA-256")
        match, _res = self._run(lambda j: tools.compare_digest(j, self.iso, self.md5))
        self.assertEqual(match, "MD5")
        wrong = ("0" if self.sha256[0] != "0" else "1") + self.sha256[1:]
        match, res = self._run(lambda j: tools.compare_digest(j, self.iso, wrong))
        self.assertIsNone(match)
        self.assertEqual(res["SHA-256"], self.sha256)

    def test_verify_sums_file_statuses(self):
        for name in ("abime.bin", "secret.bin"):
            with open(os.path.join(self.d, name), "wb") as f:
                f.write(b"x")
        sums = os.path.join(self.d, "SHA256SUMS")
        with open(sums, "w") as f:
            f.write(f"{self.sha256}  zorin.iso\n{'0' * 64}  abime.bin\n{'1' * 64}  absent.bin\n"
                    f"{'2' * 64}  secret.bin\n")
        os.chmod(os.path.join(self.d, "secret.bin"), 0)
        try:
            res = {os.path.basename(r["path"]): r["status"] for r in self._run(lambda j: tools.verify_hash_file(j, sums))}
        finally:
            os.chmod(os.path.join(self.d, "secret.bin"), 0o644)
        expected = {"zorin.iso": "ok", "abime.bin": "mismatch", "absent.bin": "missing",
                    "secret.bin": "unreadable" if os.geteuid() != 0 else "mismatch"}   # root lit tout
        self.assertEqual(res, expected)

    def test_is_checksum_file(self):
        for n in ("x.sha256", "x.md5", "x.sfv", "SHA256SUMS", "MD5SUMS", "SHA512SUMS.txt"):
            self.assertTrue(tools.is_checksum_file(n), n)
        for n in ("x.iso", "SHA256SUMS.gpg", "notes.txt"):
            self.assertFalse(tools.is_checksum_file(n), n)


class SidebarPlacesTest(unittest.TestCase):
    """Dossiers de l'utilisateur comme Nautilus : leur vrai nom sur le disque, triés par ordre
    alphabétique (les noms de Tof : Music, Telechargements, Video…)."""

    def test_real_names_alphabetical(self):
        import subprocess
        with tempfile.TemporaryDirectory() as home:
            names = {"DESKTOP": "Bureau", "DOCUMENTS": "Documents", "DOWNLOAD": "Telechargements",
                     "MUSIC": "Music", "PICTURES": "Images", "VIDEOS": "Video"}
            os.makedirs(os.path.join(home, ".config"))
            with open(os.path.join(home, ".config", "user-dirs.dirs"), "w") as f:
                for key, name in names.items():
                    os.makedirs(os.path.join(home, name))
                    f.write(f'XDG_{key}_DIR="$HOME/{name}"\n')
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            code = ("import sys; sys.path.insert(0, %r)\n"
                    "from odysseus.ui.sidebar import places\n"
                    "print('|'.join(label for _i, label, _p in places(desktop=False)))") % root
            env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"), LANGUAGE="fr")
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
            labels = out.stdout.strip().split("|")
            self.assertEqual(labels[1:-1], ["Documents", "Images", "Music", "Telechargements", "Video"],
                             out.stderr[-500:])


if __name__ == "__main__":
    unittest.main()


class FolderSortTest(unittest.TestCase):
    """Tri par dossier : métadonnées de Nautilus (simulées : pas de démon GVfs ici), sort.json sinon."""

    def setUp(self):
        from odysseus.backend import folder_sort
        self.fs = folder_sort
        self.tmp = tempfile.mkdtemp()
        self.meta: dict = {}                     # chemin → (sort-by, reversed) : les métadonnées GVfs
        self.gvfs = True
        self._saved = (folder_sort.FALLBACK, folder_sort._fallback, folder_sort._read_gvfs,
                       folder_sort._write_gvfs, list(folder_sort.listeners), dict(folder_sort._session))
        folder_sort.FALLBACK = os.path.join(self.tmp, "sort.json")
        folder_sort._fallback = None
        folder_sort._read_gvfs = lambda p: self.meta.get(p, (None, None))

        def write(p, by, rev):
            if not self.gvfs:
                return False
            self.meta[p] = (by, "true" if rev else "false")
            return True
        folder_sort._write_gvfs = write
        folder_sort.listeners[:] = []

    def tearDown(self):
        fs = self.fs
        (fs.FALLBACK, fs._fallback, fs._read_gvfs, fs._write_gvfs, listeners, session) = self._saved
        fs.listeners[:] = listeners
        fs._session.clear()
        fs._session.update(session)

    def test_shared_with_nautilus(self):
        heard = []
        self.fs.listeners.append(lambda *a: heard.append(a))
        self.assertIsNone(self.fs.get("/a"))
        self.fs.save("/a", "date", True)
        self.assertEqual(self.meta["/a"], ("date_modified", "true"))      # « Dernière modification » de Nautilus
        self.assertEqual(self.fs.get("/a"), ("date", True))
        self.assertIsNone(self.fs.get("/b"))
        self.assertEqual(heard, [("/a", "date", True)])
        self.meta["/b"] = ("size", "true")                                   # trié dans Nautilus
        self.assertEqual(self.fs.get("/b"), ("size", True))
        self.meta["/c"] = ("starred", "false")                               # tri de Nautilus inconnu ici
        self.assertIsNone(self.fs.get("/c"))

    def test_own_sorts_and_nautilus_wins(self):
        self.fs.save("/a", "duration", False)
        self.assertNotIn("/a", self.meta)            # jamais un tri inconnu de Nautilus dans son attribut
        self.assertEqual(self.fs.get("/a"), ("duration", False))
        self.meta["/a"] = ("type", "false")          # puis trié par type dans Nautilus : il gagne
        self.assertEqual(self.fs.get("/a"), ("type", False))
        self.fs.save("/a", "name", True)             # retour à un tri connu : sort.json nettoyé
        self.assertNotIn("/a", self.fs._fb())

    def test_nautilus_reverses_same_column(self):
        for before, after in (("false", "true"), ("true", "false"), ("true", None)):
            with self.subTest(before=before, after=after):
                self.meta["/a"] = ("size", before)
                self.fs.save("/a", "duration", False)
                self.fs._fallback = None             # relire sort.json comme au prochain lancement
                self.assertEqual(self.fs.get("/a"), ("duration", False))
                self.meta["/a"] = ("size", after)   # seule la direction a changé dans Nautilus
                self.assertEqual(self.fs.get("/a"), ("size", after == "true"))

    def test_legacy_sort_without_base_direction(self):
        self.meta["/a"] = ("size", "true")
        self.fs._fb()["/a"] = {"key": "owner", "reverse": False, "base": "size"}
        self.assertEqual(self.fs.get("/a"), ("owner", False))

    def test_invalid_folder_sort(self):
        import json
        self.meta["/a"] = ("size", "true")
        valid = {"key": "owner", "reverse": False, "base": None}
        for entry in ({"key": "duration"}, {"key": [], "reverse": False},
                      {"key": "inconnu", "reverse": True}, {"key": "duration", "reverse": "false"}):
            with self.subTest(entry=entry):
                with open(self.fs.FALLBACK, "w", encoding="utf-8") as fh:
                    json.dump({"/a": dict(entry, base="size"), "/b": entry, "/c": valid}, fh)
                self.fs._fallback = None
                self.assertEqual(self.fs.get("/a"), ("size", True))  # tri de Nautilus
                self.assertIsNone(self.fs.get("/b"))                 # préférences
                self.assertEqual(self.fs.get("/c"), ("owner", False))

    def test_without_gvfs_and_remote(self):
        self.gvfs = False
        self.fs.save("/a", "size", False)
        self.fs._fallback = None                     # relu depuis le disque
        self.assertEqual(self.fs.get("/a"), ("size", False))
        self.fs.save("sftp://serveur/x", "date", True)
        self.assertEqual(self.fs.get("sftp://serveur/x"), ("date", True))
        self.assertNotIn("sftp://serveur/x", self.fs._fb())     # session seulement


class DragCacheSweepTest(unittest.TestCase):
    def test_old_caches_only(self):
        from odysseus.backend import archive
        old, new = archive.drag_cache_root(), archive.drag_cache_root()
        open(os.path.join(old, "x.txt"), "w").close()
        os.utime(old, (time.time() - 13 * 3600,) * 2)
        try:
            archive.sweep_drag_caches()
            self.assertFalse(os.path.exists(old))     # plus de 12 h : retiré
            self.assertTrue(os.path.isdir(new))       # récent : peut-être encore lu par une copie
        finally:
            import shutil
            shutil.rmtree(old, ignore_errors=True)
            shutil.rmtree(new, ignore_errors=True)


class UsershareTest(unittest.TestCase):
    """Partage réseau (Samba) comme nautilus-share : `net usershare`, droits du dossier, erreurs."""

    def setUp(self):
        from odysseus.backend import usershare
        self.us = usershare
        self.tmp = tempfile.mkdtemp()
        self._saved = (usershare.PERMS_FILE, dict(usershare._cache), usershare._stamp, os.environ.get("PATH"))
        usershare.PERMS_FILE = os.path.join(self.tmp, "perms.json")

    def tearDown(self):
        import shutil
        us = self.us
        us.PERMS_FILE, cache, us._stamp, path = self._saved
        us._cache.clear()
        us._cache.update(cache)
        os.environ["PATH"] = path
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_info(self):
        text = ("[photos]\npath=/home/tof/Photos\ncomment=Vacances\nusershare_acl=Everyone:R,Unix User\\tof:F,\n"
                "guest_ok=y\n\n[docs]\npath=/home/tof/Docs/\ncomment=\nusershare_acl=Everyone:F,\nguest_ok=n\n")
        got = self.us.parse_info(text)
        self.assertEqual(got["/home/tof/Photos"], self.us.Share("photos", "/home/tof/Photos", "Vacances", False, True))
        self.assertEqual(got["/home/tof/Docs"], self.us.Share("docs", "/home/tof/Docs", "", True, False))
        self.assertEqual(self.us.parse_info(""), {})

    def test_validate_name(self):
        self.us._cache.clear()
        self.us._cache["/a"] = self.us.Share("Photos", "/a")
        self.assertEqual(self.us.validate_name("  ", "/b")[0], tr("Le nom du partage ne peut pas être vide"))
        self.assertEqual(self.us.validate_name("photos", "/b")[0], tr("Un autre partage a déjà le même nom"))
        self.assertEqual(self.us.validate_name("Photos", "/a"), ("", ""))      # le sien
        self.assertTrue(self.us.validate_name("a:b", "/b")[0])
        self.assertEqual(self.us.validate_name("un-nom-tres-long", "/b"), ("", tr("Le nom du partage est trop long")))

    def test_folder_permissions(self):
        d = os.path.join(self.tmp, "partage")
        os.mkdir(d, 0o700)
        os.chmod(d, 0o700)
        bits = self.us.missing_bits(d, guest_ok=True, writable=True)
        self.assertEqual(bits, self.us.GUEST_BITS | self.us.WRITE_BITS)
        self.assertEqual(len(self.us.describe_bits(bits)), 3)
        self.us.add_bits(d, bits)
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o777)
        self.assertEqual(self.us.missing_bits(d, True, True), 0)
        self.us.restore_bits(d, keep=self.us.GUEST_BITS)            # écriture retirée du partage
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o755)
        self.us.restore_bits(d, keep=0)                             # partage arrêté : comme avant
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
        os.chmod(d, 0o755)                                          # droits de l'utilisateur : jamais retirés
        self.us.restore_bits(d, keep=0)
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o755)

    def _fake_net(self, message):
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir, exist_ok=True)
        with open(os.path.join(bindir, "net"), "w") as fh:
            fh.write(f"#!/bin/sh\necho '{message}' >&2\nexit 255\n")
        os.chmod(os.path.join(bindir, "net"), 0o755)
        os.environ["PATH"] = bindir + os.pathsep + self._saved[3]

    def test_error_kinds(self):
        self._fake_net("You do not have permission to create a usershare. Ask your administrator.")
        with self.assertRaises(self.us.ShareError) as c:
            self.us.add(self.us.Share("x", self.tmp), guests=False)
        self.assertEqual(c.exception.kind, "group")
        self._fake_net("net usershare add: cannot convert name. Maybe smbd is not running.")
        with self.assertRaises(self.us.ShareError) as c:
            self.us.refresh()
        self.assertEqual(c.exception.kind, "service")

    def test_real_samba(self):
        """Vrai `net usershare` (Samba installé, smbd lancé) : créer, renommer, retirer."""
        import shutil
        import subprocess
        if not shutil.which("net") or subprocess.run(["pgrep", "-x", "smbd"], capture_output=True).returncode:
            self.skipTest("Samba (smbd) absent")
        d = os.path.join(self.tmp, "Partage réel")
        os.mkdir(d)
        name, name2 = "odytest%d" % os.getpid(), "odytest%db" % os.getpid()
        try:
            self.us.apply(None, self.us.Share(name, d, "essai", False, True))
            got = self.us.refresh()[os.path.normpath(d)]
            self.assertEqual((got.name, got.comment, got.writable), (name, "essai", False))
            self.assertEqual(got.guest_ok, self.us.guests_allowed())
            self.us.apply(got, self.us.Share(name2, d, "", True, False))       # renommé, en écriture
            names = {s.name for s in self.us.refresh().values()}
            self.assertIn(name2, names)
            self.assertNotIn(name, names)
            self.assertTrue(self.us.refresh()[os.path.normpath(d)].writable)
            self.us.apply(self.us.share_for(d), None)
            self.assertNotIn(os.path.normpath(d), self.us.refresh())
        finally:
            for n in (name, name2):
                subprocess.run(["net", "usershare", "delete", n], capture_output=True)


class DebInstallTest(unittest.TestCase):
    """Installateur .deb : debconf non interactif (sinon messages « unable to initialize frontend:
    Dialog / Readline » sans terminal), lignes d'avancement de dpkg écartées."""

    def test_command_and_progress(self):
        from odysseus.backend import debpkg
        cmd = debpkg.install_command("x.deb")
        self.assertEqual(cmd[:4], ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"])
        self.assertTrue(os.path.isabs(cmd[-1]))
        self.assertTrue(debpkg.is_progress_line("(Lese Datenbank ... 45%"))
        self.assertTrue(debpkg.is_progress_line("(Reading database ... 100%\n"))
        self.assertFalse(debpkg.is_progress_line("(Lese Datenbank ... 335999 Dateien und Verzeichnisse sind derzeit installiert.)"))
        self.assertFalse(debpkg.is_progress_line("Entpacken von clamtk (6.18-1) über (6.07-1.1) ..."))


class GioOnlyTest(unittest.TestCase):
    """Google Drive / OneDrive : parcourus par GIO, sous leurs vrais noms (pas les identifiants du
    chemin FUSE). Pas de vrai compte ici : montage et URI simulés."""

    def setUp(self):
        from odysseus.backend import fsinfo
        self.fsinfo = fsinfo
        self._mounts = fsinfo.mounts
        fsinfo.mounts = lambda: [("/run/user/1000/gvfs", "fuse.gvfsd-fuse"), ("/", "ext4")]   # le plus long d'abord

    def tearDown(self):
        self.fsinfo.mounts = self._mounts

    def test_paths(self):
        fi = self.fsinfo
        drive = "/run/user/1000/gvfs/google-drive:host=gmail.com,user=tof/0ALd6LEox2-EBUk9PVA"
        self.assertTrue(fi.is_gio_only(drive))
        self.assertTrue(fi.is_gio_only("/run/user/1000/gvfs/onedrive:host=x,user=y"))
        self.assertFalse(fi.is_gio_only("/run/user/1000/gvfs/smb-share:server=nas,share=films"))
        self.assertFalse(fi.is_gio_only("/home/tof/gvfs/google-drive:x"))       # pas un montage GVfs
        self.assertFalse(fi.is_gio_only("google-drive://moi@example.com/"))
        self.assertTrue(fi.is_gio_only_uri("google-drive://moi@example.com/0ALd6LEox2-EBUk9PVA"))
        self.assertFalse(fi.is_gio_only_uri("smb://nas/films"))
        self.assertFalse(fi.is_gio_only_uri("/run/user/1000/gvfs/google-drive:host=x"))

    def test_rec_from_info(self):
        parent = Gio.File.new_for_uri("google-drive://moi@example.com/0ALd6LEox2-EBUk9PVA")
        info = Gio.FileInfo()
        info.set_name("1AbCdEf")
        info.set_display_name("Vacances 2026")
        info.set_file_type(Gio.FileType.DIRECTORY)
        r = scanner.rec_from_info(info, parent)
        self.assertEqual(r.name, "Vacances 2026")
        self.assertIsNone(r.path)                     # jamais le chemin FUSE (identifiants)
        self.assertTrue(r.uri.endswith("/1AbCdEf"))
        self.assertEqual(scanner.display_name(r.uri), "Vacances 2026")
        self.assertEqual(scanner.display_name(r.uri + "/"), "Vacances 2026")

    def test_gioops_names(self):
        from odysseus.backend import gioops
        with tempfile.TemporaryDirectory() as d:
            folder = Gio.File.new_for_path(d)
            self.assertEqual(gioops.child_named(folder, "a b.txt").get_path(), os.path.join(d, "a b.txt"))
            self.assertEqual(gioops.source_name(folder.get_child("x.txt")), "x.txt")
            open(os.path.join(d, "x.txt"), "w").close()
            self.assertEqual(os.path.basename(gioops.unique_child(folder, "x.txt").get_path()),
                             "x" + tr(" (copie)") + ".txt")

    def test_free_name_without_a_path(self):
        """Drive accepte deux éléments du même titre : le nom libre se choisit d'après ce que montre le panneau."""
        self.assertEqual(fileops.unique_name("", "Dossier", True, taken={"Dossier", "Dossier (2)"}), "Dossier (3)")
        self.assertEqual(fileops.unique_name("", "a.txt", taken=set()), "a.txt")

    def test_slow_service_does_not_mute_the_disk(self):
        """Google met plus de 0,3 s à donner un nom : un dossier d'ici n'est pas tenu pour muet en attendant."""
        answer, uri = threading.Event(), "google-drive://moi@example.com/0ALd6LEox2-EBUk9PVA/1AbCdEf"
        try:
            self.assertEqual(self.fsinfo.bounded(lambda _uri: answer.wait(5), uri, timeout=0.05, default=""), "")
            self.assertTrue(self.fsinfo.bounded(os.path.isdir, os.getcwd(), default=False))
        finally:
            answer.set()


class NetAuditTest(unittest.TestCase):
    """Audit réseau 2.0 : titres Google Drive hostiles, presse-papiers, copie GIO qui continue."""

    def test_hostile_titles(self):
        from odysseus.backend import gioops
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "dest")
            os.makedirs(os.path.join(dest, "Budget 2025"))
            folder = Gio.File.new_for_path(dest)
            for title, want in (("Budget 2025/2026.ods", "Budget 2025_2026.ods"), ("../evil.txt", ".._evil.txt"),
                                ("..", "_"), (".", "_"), ("", "_"), ("a\0b", "a_b")):
                self.assertEqual(gioops.child_named(folder, title).get_path(), os.path.join(dest, want), title)
            self.assertEqual(os.path.dirname(gioops.unique_child(folder, "..").get_path()), dest)

    def test_copy_continues(self):
        """Un élément impossible à copier (fichier spécial) n'arrête plus tout le dossier."""
        from odysseus.backend import gioops
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src")
            os.makedirs(src)
            for n in ("a.txt", "z.txt"):
                with open(os.path.join(src, n), "w") as f:
                    f.write(n)
            os.mkfifo(os.path.join(src, "m-fifo"))
            dest = os.path.join(d, "dest")
            os.makedirs(dest)
            res = run(lambda j: gioops.transfer(j, [src], dest))
            self.assertEqual(len(res.errors), 1, res.errors)
            self.assertTrue(res.errors[0][0].endswith("m-fifo"))
            self.assertEqual(sorted(os.listdir(os.path.join(dest, "src"))), ["a.txt", "z.txt"])

    def test_progress_single_folder(self):
        """Un seul dossier de 70 petits fichiers (retour de Tof, Google Drive) : la barre avance pendant la
        copie, sans jamais reculer, au lieu de rester à 0 % jusqu'à la fin."""
        from odysseus.backend import gioops
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "gtk-4.0")
            os.makedirs(os.path.join(src, "assets"))
            for i in range(70):
                with open(os.path.join(src, "assets" if i else "", f"f{i}.png"), "wb") as f:
                    f.write(os.urandom(4000))
            dest = os.path.join(d, "dest")
            os.makedirs(dest)
            seen = []
            j = Job("t", lambda j: gioops.transfer(j, [src], dest))
            statuses = []
            j.subscribe(lambda job: (seen.append(job.fraction), statuses.append(job.status)))
            j.run_sync()
            self.assertEqual(j.state, "done", j.error)
            self.assertEqual(len(os.listdir(os.path.join(dest, "gtk-4.0", "assets"))), 69)
            middle = [f for f in seen if 0.1 < f < 0.9]
            self.assertGreater(len(middle), 10, seen)
            self.assertEqual(seen, sorted(seen))
            self.assertTrue(any(st.endswith("(35 / 70)") for st in statuses), statuses[-5:])

    def test_size_missing(self):
        """Google Drive ne donne pas de taille aux dossiers : 0, sans CRITICAL de GIO."""
        from odysseus.backend import gioops
        info = Gio.FileInfo()
        info.set_file_type(Gio.FileType.DIRECTORY)
        self.assertEqual(gioops._size(info), 0)
        info.set_size(1234)
        self.assertEqual(gioops._size(info), 1234)

    def test_cancel_midway(self):
        from odysseus.backend import gioops
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src")
            os.makedirs(src)
            for i in range(40):
                with open(os.path.join(src, f"f{i}"), "wb") as f:
                    f.write(b"x" * 1000)
            dest = os.path.join(d, "dest")
            os.makedirs(dest)
            j = Job("t", lambda j: gioops.transfer(j, [src], dest))
            j.subscribe(lambda job: job.fraction > 0.3 and job.cancel())
            j.run_sync()
            self.assertEqual(j.state, "cancelled")
            self.assertLess(len(os.listdir(os.path.join(dest, "src"))), 40)

    def test_clipboard_drive(self):
        import gi
        gi.require_version("Gdk", "4.0")
        from odysseus.backend import fsinfo
        from odysseus.ui import clipboard
        saved = fsinfo.mounts
        fsinfo.mounts = lambda: [("/run/user/1000/gvfs", "fuse.gvfsd-fuse"), ("/", "ext4")]
        try:
            uri = "google-drive://moi@example.com/0ALd6LEox2-EBUk9PVA/1AbC"
            self.assertEqual(clipboard._parse_uris(uri + "\nfile:///tmp/x%20y\n"), [uri, "/tmp/x y"])
            fuse = "/run/user/1000/gvfs/google-drive:host=gmail.com,user=tof/0ALd6LEox2-EBUk9PVA/1AbC"
            loc = clipboard.location(Gio.File.new_for_path(fuse))
            self.assertIn("://", loc)
            self.assertNotEqual(Gio.File.new_for_uri(loc).get_path(), "/tmp")
        finally:
            fsinfo.mounts = saved

    def test_star_network(self):
        from odysseus.backend import fsinfo, starred
        saved, real = fsinfo.mounts, os.path.realpath
        fsinfo.mounts = lambda: [("/mnt/nas", "cifs"), ("/", "ext4")]
        os.path.realpath = lambda p, **k: self.fail("realpath sur un partage réseau") if p.startswith("/mnt") \
            else real(p, **k)
        try:
            self.assertFalse(starred.can_star("/mnt/nas/Films/S01"))
        finally:
            fsinfo.mounts, os.path.realpath = saved, real

    def test_flatpak_non_utf8(self):
        from odysseus.backend import mail
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "flatpak")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\nprintf '/run/user/0/doc/ab/\\351t\\351.txt\\n'\n")
            os.chmod(fake, 0o755)
            old = os.environ["PATH"]
            os.environ["PATH"] = d + os.pathsep + old
            try:
                out = mail.export_to_flatpak("org.mozilla.Thunderbird", "/home/tof/x.txt")
            finally:
                os.environ["PATH"] = old
            self.assertTrue(out.startswith("/run/user/0/doc/ab/"))
            self.assertEqual(os.fsencode(out)[-7:], b"\xe9t\xe9.txt")


class MailTest(unittest.TestCase):
    """« Courriel… » : Thunderbird lancé directement avec -compose, quelle que soit sa forme (xdg-email
    ne reconnaît ni le snap ni le Flatpak et ouvrait un message sans pièce jointe)."""

    def test_forms(self):
        from odysseus.backend import mail
        files = ["/home/tof/Facture, mars.pdf", "/home/tof/l'été.txt"]
        att = ("attachment='file:///home/tof/Facture%2C%20mars.pdf,"
               "file:///home/tof/l%27%C3%A9t%C3%A9.txt'")
        self.assertEqual(mail.thunderbird_argv("thunderbird %u", files), ["thunderbird", "-compose", att])
        snap = ("env BAMF_DESKTOP_FILE_HINT=/var/lib/snapd/desktop/applications/thunderbird_thunderbird.desktop "
                "/snap/bin/thunderbird %u")
        self.assertEqual(mail.thunderbird_argv(snap, files)[-3:], ["/snap/bin/thunderbird", "-compose", att])
        flat = ("/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=thunderbird --file-forwarding "
                "org.mozilla.Thunderbird @@u %u @@")
        argv = mail.thunderbird_argv(flat, files)
        self.assertEqual(argv[-3:], ["org.mozilla.Thunderbird", "-compose", att])
        self.assertNotIn("@@u", argv)
        self.assertIsNone(mail.thunderbird_argv("evolution %U", files))
        self.assertIsNone(mail.thunderbird_argv("", files))


class GvfsScanTest(unittest.TestCase):
    """Partages GVfs (smb…) lus par GIO avec les chemins FUSE gardés : mêmes éléments que scan_local
    (vérifié ici sur un dossier local par son URI file://, faute de partage dans le bac à sable ;
    banc d'essai SMB réel : 55 éléments en 1,5 s au lieu de 145 s derrière 30 ms de latence)."""

    def test_hidden_line_endings(self):
        """Un .hidden écrit sous Windows doit masquer les mêmes noms par GIO et en local."""
        with tempfile.TemporaryDirectory() as d:
            for name in ("Photos", "été 2026", "visible.txt", "dernier"):
                open(os.path.join(d, name), "w").close()
            with open(os.path.join(d, ".hidden"), "wb") as fh:
                fh.write("Photos\r\nété 2026\r\ndernier".encode())
            ev = threading.Event()
            local = {r.name for r in scanner.scan_local(d, ev) if r.hidden}
            uri = Gio.File.new_for_path(d).get_uri()
            gvfs = {r.name for r in scanner.scan_gvfs(d, uri, ev) if r.hidden}
            self.assertEqual(local, {".hidden", "Photos", "été 2026", "dernier"})
            self.assertEqual(gvfs, local)

    def test_same_as_local(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "sous dossier"))
            for n, data in (("a.txt", b"bonjour"), ("vide", b""), (".cache", b"x"), ("doc 1.docx", b"z" * 900)):
                with open(os.path.join(d, n), "wb") as f:
                    f.write(data)
            with open(os.path.join(d, ".hidden"), "w") as f:
                f.write("a.txt\n")
            ev = threading.Event()
            local = {r.name: r for r in scanner.scan_local(d, ev)}
            gvfs = {r.name: r for r in scanner.scan_gvfs(d, Gio.File.new_for_path(d).get_uri(), ev)}
            self.assertEqual(set(local), set(gvfs))
            for n, a in local.items():
                b = gvfs[n]
                self.assertEqual((b.path, b.is_dir, b.hidden, b.size, b.mode, b.uid), (a.path, a.is_dir, a.hidden, a.size,
                                                                                   a.mode, a.uid), n)
                self.assertEqual(int(b.mtime), int(a.mtime), n)
                self.assertTrue(b.stat_ok)
            self.assertEqual(gvfs["vide"].ctype, "application/x-zerosize")
            self.assertTrue(gvfs["a.txt"].hidden)          # .hidden respecté
            self.assertIsNone(scanner.gvfs_uri(d))          # dossier local : jamais par GIO


class MailFlatpakTest(unittest.TestCase):
    """Thunderbird / Betterbird en Flatpak : les pièces jointes passent par le portail de documents
    (faux « flatpak » qui répond comme document-export : /run/user/UID/doc/ID/nom)."""

    def test_document_export(self):
        from odysseus.backend import mail
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "flatpak")
            with open(fake, "w") as f:
                f.write('#!/bin/sh\necho "$@" >> "%s/calls"\nfor last; do :; done\n'
                        'echo "/run/user/1000/doc/ab12/$(basename "$last")"\n' % d)
            os.chmod(fake, 0o755)
            old = os.environ["PATH"]
            os.environ["PATH"] = d + os.pathsep + old
            try:
                cmd = ("/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=betterbird --file-forwarding "
                       "eu.betterbird.Betterbird @@u %u @@")
                self.assertEqual(mail.flatpak_app(cmd.split()), "eu.betterbird.Betterbird")
                argv = mail.thunderbird_argv(cmd, ["/home/tof/Facture mars.pdf"])
                self.assertEqual(argv[-1], "attachment='file:///run/user/1000/doc/ab12/Facture%20mars.pdf'")
                with open(os.path.join(d, "calls")) as f:
                    self.assertIn("document-export --app=eu.betterbird.Betterbird -r /home/tof/Facture mars.pdf",
                                  f.read())
                # snap / deb : pas de portail
                self.assertIsNone(mail.flatpak_app(["/snap/bin/thunderbird"]))
            finally:
                os.environ["PATH"] = old


def _tiff(entries_by_ifd: dict) -> bytes:
    """Petit bloc TIFF little-endian : {'0': [(tag, type, valeur)], 'exif': […], 'gps': […]}."""
    import struct as _s
    order = ["0", "exif", "gps"]
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}

    def raw(typ, v):
        if typ == 2:
            return v.encode() + b"\0"
        if typ == 3:
            return b"".join(_s.pack("<H", x) for x in (v if isinstance(v, list) else [v]))
        if typ == 4:
            return _s.pack("<I", v)
        if typ == 5:
            return b"".join(_s.pack("<II", *r) for r in (v if isinstance(v, list) else [v]))
        return bytes(v)
    ifds = {k: list(v) for k, v in entries_by_ifd.items()}
    if "exif" in ifds:
        ifds["0"].append((0x8769, 4, 0))
    if "gps" in ifds:
        ifds["0"].append((0x8825, 4, 0))
    offsets, pos = {}, 8
    for k in order:
        if k in ifds:
            offsets[k] = pos
            pos += 2 + 12 * len(ifds[k]) + 4
    data_start = pos
    blobs, out_ifds = b"", {}
    for k in order:
        if k not in ifds:
            continue
        body = _s.pack("<H", len(ifds[k]))
        for tag, typ, v in sorted(ifds[k]):
            if tag == 0x8769:
                v = offsets["exif"]
            if tag == 0x8825:
                v = offsets["gps"]
            r = raw(typ, v)
            count = len(r) // sizes[typ]
            if len(r) <= 4:
                body += _s.pack("<HHI", tag, typ, count) + r.ljust(4, b"\0")
            else:
                body += _s.pack("<HHII", tag, typ, count, data_start + len(blobs))
                blobs += r
        out_ifds[k] = body + b"\0\0\0\0"
    return b"II*\0" + _s.pack("<I", 8) + b"".join(out_ifds[k] for k in order if k in out_ifds) + blobs


class FileInfoTest(unittest.TestCase):
    """Pages « Propriétés de l'image » / « Propriétés audio et vidéo » (comme Nautilus 46)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _jpeg(self, name, w, h, exif=b"", xmp=b""):
        import struct as _s
        import subprocess
        path = os.path.join(self.d, name)
        subprocess.run(["convert", "-size", f"{w}x{h}", "xc:orange", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        segs = b""
        if exif:
            body = b"Exif\0\0" + exif
            segs += b"\xff\xe1" + _s.pack(">H", len(body) + 2) + body
        if xmp:
            body = b"http://ns.adobe.com/xap/1.0/\0" + xmp
            segs += b"\xff\xe1" + _s.pack(">H", len(body) + 2) + body
        with open(path, "wb") as f:
            f.write(data[:2] + segs + data[2:])
        return path

    def test_photo(self):
        from odysseus.backend import fileinfo
        exif = _tiff({"0": [(0x010F, 2, "Canon"), (0x0110, 2, "EOS 80D"), (0x0131, 2, "Adobe Photoshop 24.1 (Windows)"),
                            (0x0112, 3, 6)],
                      "exif": [(0x829A, 5, (1, 125)), (0x9202, 5, (3, 1)), (0x8827, 3, 400), (0x9209, 3, 16),
                               (0x9207, 3, 5), (0x920A, 5, (50, 1)), (0x9003, 2, "2015:04:17 12:20:19"),
                               (0xA402, 3, 1)],
                      "gps": [(1, 2, "N"), (2, 5, [(30, 1), (19, 1), (12, 1)]), (3, 2, "E"),
                              (4, 5, [(35, 1), (26, 1), (24, 1)]), (6, 5, (1000, 1))]})
        xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
               b'xmp:Rating="4"><dc:title><rdf:Alt><rdf:li xml:lang="x-default">Ad Deir</rdf:li></rdf:Alt></dc:title>'
               b'<dc:subject><rdf:Bag><rdf:li>Jordanie</rdf:li><rdf:li>Petra</rdf:li></rdf:Bag></dc:subject>'
               b'<dc:creator><rdf:Seq><rdf:li>Tof</rdf:li></rdf:Seq></dc:creator></rdf:Description></rdf:RDF></x:xmpmeta>')
        rows = dict(fileinfo.image_properties(self._jpeg("p.jpg", 1920, 1080, exif, xmp)))
        self.assertEqual(rows[tr("Type d'image")], "jpeg (JPEG)")
        self.assertEqual(rows[tr("Largeur")], ntr("{0} pixel", "{0} pixels", 1080).format(1080))   # tournée
        self.assertEqual(rows[tr("Hauteur")], ntr("{0} pixel", "{0} pixels", 1920).format(1920))
        self.assertEqual(rows[tr("Marque de l'appareil photo")], "Canon")
        self.assertEqual(rows[tr("Modèle de l'appareil photo")], "EOS 80D")
        self.assertEqual(rows[tr("Temps de pose")], "1/125 s")
        self.assertEqual(rows[tr("Ouverture focale")], "F2.8")
        self.assertEqual(rows[tr("Vitesse ISO")], "400")
        self.assertEqual(rows[tr("Flash déclenché")], tr("Non"))
        self.assertEqual(rows[tr("Distance focale")], "50 mm")
        self.assertEqual(rows[tr("Logiciel")], "Adobe Photoshop 24.1 (Windows)")
        self.assertEqual(rows[tr("Créé le")], "2015-04-17 12:20:19")
        self.assertEqual(rows[tr("Titre")], "Ad Deir")
        self.assertEqual(rows[tr("Mots-clés")], "Jordanie, Petra")
        self.assertEqual(rows[tr("Auteur")], "Tof")
        self.assertEqual(rows[tr("Classement")], "4")
        self.assertTrue(rows[tr("Coordonnées")].startswith("30.320000° " + tr("N") + " 35.440000° " + tr("E")))
        self.assertTrue(rows[tr("Coordonnées")].endswith("(1000 m)"))

    def test_plain_and_broken(self):
        from odysseus.backend import fileinfo
        rows = fileinfo.image_properties(self._jpeg("plain.jpg", 640, 480))
        self.assertEqual([k for k, _v in rows], [tr("Type d'image"), tr("Largeur"), tr("Hauteur")])
        bad = os.path.join(self.d, "faux.png")
        with open(bad, "wb") as f:
            f.write(b"pas une image")
        self.assertEqual(fileinfo.image_properties(bad)[0][0], tr("Oups ! Quelque chose s'est mal passé."))

    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg absent")
    def test_media(self):
        import subprocess
        from odysseus.backend import fileinfo
        mp3 = os.path.join(self.d, "03 Monospace.mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=157", "-metadata", "title=Monospace",
                        "-metadata", "artist=Bénabar", "-metadata", "album=Live au Grand Rex", "-metadata", "date=2004",
                        "-b:a", "192k", mp3], check=True)
        kind, rows = fileinfo.media_properties(mp3)
        rows = dict(rows)
        self.assertEqual(kind, "audio")
        self.assertEqual(rows[tr("Durée")], fileinfo.duration_text(157))
        self.assertNotIn(tr("Conteneur"), rows)              # MP3 brut : pas de conteneur, comme Nautilus
        self.assertEqual((rows[tr("Titre")], rows[tr("Artiste")], rows[tr("Album")], rows[tr("Année")]),
                         ("Monospace", "Bénabar", "Live au Grand Rex", "2004"))
        self.assertEqual(rows[tr("Codec audio")], "MPEG-1 Layer 3 (MP3)")
        self.assertEqual(rows[tr("Canaux")], tr("Mono"))
        mkv = os.path.join(self.d, "film.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=24000/1001:duration=2",
                        "-f", "lavfi", "-i", "sine=duration=2", "-ac", "6", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", mkv], check=True)
        kind, rows = fileinfo.media_properties(mkv)
        rows = dict(rows)
        self.assertEqual(kind, "both")
        self.assertEqual(rows[tr("Conteneur")], "Matroska")
        self.assertEqual(rows[tr("Dimensions")], "1920 × 1080")
        self.assertTrue(rows[tr("Codec vidéo")].startswith("H.264 ("), rows[tr("Codec vidéo")])   # avec le profil
        self.assertIn("23", rows[tr("Cadence")])
        self.assertEqual(rows[tr("Canaux")], tr("Ambiophonique") + " 5.1")
        self.assertEqual(fileinfo.duration_text(0), tr("0 seconde"))
        self.assertEqual(fileinfo.duration_text(3725), tr("{0} {1} {2}").format(
            ntr("{0} heure", "{0} heures", 1).format(1), ntr("{0} minute", "{0} minutes", 2).format(2),
            ntr("{0} seconde", "{0} secondes", 5).format(5)))



class DefaultAppAliasTest(unittest.TestCase):
    """« Toujours utiliser pour ce type de fichiers » sur un .m4a (audio/mp4) : une ancienne ligne pour
    l'alias audio/x-m4a gardait l'application d'avant (GIO ne la touche pas). Autre processus : HOME jetable."""

    def test_alias(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            apps = os.path.join(d, "share", "applications")
            os.makedirs(apps)
            os.makedirs(os.path.join(d, "config"))
            for a in ("ithaca", "rhythmbox"):
                with open(os.path.join(apps, a + ".desktop"), "w") as f:
                    f.write(f"[Desktop Entry]\nType=Application\nName={a}\nExec=true %U\n"
                            "MimeType=audio/mp4;audio/x-m4a;\n")
            with open(os.path.join(d, "config", "mimeapps.list"), "w") as f:
                f.write("[Default Applications]\naudio/x-m4a=rhythmbox.desktop\ntext/plain=gedit.desktop\n")
            code = ("from gi.repository import Gio\nfrom odysseus.defaultapp import set_default_app\n"
                    "set_default_app(Gio.DesktopAppInfo.new('ithaca.desktop'), 'audio/mp4')\n"
                    "print(Gio.AppInfo.get_default_for_type('audio/mp4', False).get_id())\n")
            env = dict(os.environ, HOME=d, XDG_CONFIG_HOME=os.path.join(d, "config"),
                       XDG_DATA_HOME=os.path.join(d, "share"), XDG_CURRENT_DESKTOP="GNOME")
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            self.assertEqual(out.stdout.strip(), "ithaca.desktop", out.stderr[-500:])
            with open(os.path.join(d, "config", "mimeapps.list")) as f:
                text = f.read()
            self.assertIn("audio/x-m4a=ithaca.desktop", text)
            self.assertIn("text/plain=gedit.desktop", text)        # les autres types ne bougent pas


class DefaultWithoutNautilusTest(unittest.TestCase):
    """Nautilus pas installé (KDE…) : couper « Gestionnaire de fichiers par défaut » levait TypeError, rien n'était coupé."""

    def test_off(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            apps = os.path.join(d, "share", "applications")
            os.makedirs(apps)
            code = ("from odysseus import defaultapp as a\n"
                    "open(a.os_apps + '/' + a.DESKTOP, 'w').write('[Desktop Entry]\\nType=Application\\nName=O\\n"
                    "Exec=true %U\\nMimeType=inode/directory;\\n')\n"
                    "a.NAUTILUS = 'absent.desktop'\n"
                    "print(a.set_default(True), a.is_default(), a.settings['dbus_file_manager'])\n"
                    "print(a.set_default(False), a.settings['dbus_file_manager'])\n"
                    "print(open(a.os_conf + '/mimeapps.list').read())\n").replace("a.os_apps", repr(apps)).replace(
                        "a.os_conf", repr(os.path.join(d, "config")))
            env = dict(os.environ, HOME=d, XDG_CONFIG_HOME=os.path.join(d, "config"), XDG_DATA_HOME=os.path.join(d, "share"),
                       XDG_CURRENT_DESKTOP="KDE")
            os.makedirs(os.path.join(d, "config"))
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            lines = out.stdout.splitlines()
            self.assertEqual(lines[:2], ["True True True", "True False"], out.stderr[-500:])
            self.assertNotIn("inode/directory", out.stdout)


class KeepRestoreTest(unittest.TestCase):
    def test_restore_expected_version(self):
        from pathlib import Path
        from odysseus.backend import keep

        with tempfile.TemporaryDirectory() as d:
            target = Path(d, "photo.jpg")
            backup = Path(d, "sauvegarde")
            backup.write_bytes(b"avant")
            keep.restore(str(backup), str(target))
            stamp = keep.Backups.stamp(str(target))
            target.write_bytes(b"modification")
            with self.assertRaises(OSError):
                keep.restore(str(backup), str(target), expected=stamp)
            self.assertEqual(target.read_bytes(), b"modification")
            target.unlink()
            with self.assertRaises(FileNotFoundError):
                keep.restore(str(backup), str(target), expected=stamp)
            self.assertFalse(target.exists())

    def test_restore_concurrent_save(self):
        """Un enregistrement pendant la copie de Ctrl+Z ou Rétablir reste prioritaire."""
        from pathlib import Path
        from unittest.mock import patch
        from odysseus.backend import fsinfo, keep

        sync = fsinfo.fsync
        for change in ("remplacement", "lien", "création"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                backup = Path(d, "sauvegarde")
                backup.write_bytes(b"avant")
                target = Path(d, "photo.jpg")
                if change != "création":
                    target.write_bytes(b"apres")
                other = Path(d, "autre.jpg")
                other.write_bytes(b"tiers")
                path = target
                if change == "lien":
                    path = Path(d, "alias.jpg")
                    path.symlink_to(target)

                def save_after_sync(tmp):
                    sync(tmp)
                    if change == "lien":
                        path.unlink()
                        path.symlink_to(other)
                    else:
                        other.replace(target)

                error = None
                with patch.object(fsinfo, "fsync", save_after_sync):
                    try:
                        keep.restore(str(backup), str(path))
                    except OSError as exc:
                        error = exc
                self.assertEqual(path.read_bytes(), b"tiers")
                if change == "lien":
                    self.assertTrue(path.is_symlink())
                    self.assertEqual(target.read_bytes(), b"apres")
                self.assertIsNotNone(error)
                self.assertEqual(backup.read_bytes(), b"avant")
                self.assertFalse(list(Path(d).glob(".odysseus-*")))


@unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg absent")
class TagsTest(unittest.TestCase):
    """Étiquettes audio (mutagen) : lecture, écriture, pochette, champs non touchés gardés, original intact
    si l'écriture échoue — pour chaque format."""

    FORMATS = {"mp3": ["-c:a", "libmp3lame"], "flac": ["-c:a", "flac"], "ogg": ["-c:a", "libvorbis"],
               "opus": ["-c:a", "libopus"], "m4a": ["-c:a", "aac"], "wav": ["-c:a", "pcm_s16le"]}

    def setUp(self):
        from odysseus.backend import tags
        if not tags.available():
            self.skipTest("mutagen absent")
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _make(self, ext):
        import subprocess
        path = os.path.join(self.d, f"piste.{ext}")
        meta = [] if ext == "wav" else ["-metadata", "title=Ancien titre", "-metadata", "artist=Bénabar",
                                        "-metadata", "genre=Chanson"]
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", *meta,
                        *self.FORMATS[ext], path], check=True)
        return path

    def test_formats(self):
        from odysseus.backend import tags
        png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
        for ext in self.FORMATS:
            with self.subTest(ext=ext):
                p = self._make(ext)
                before = tags.read(p)
                if ext != "wav":
                    self.assertEqual(before.get("title"), ["Ancien titre"])
                tags.write(p, {"title": ["Monospace"], "album": ["Live au Grand Rex"], "date": ["2004"],
                               "tracknumber": ["3"], "tracktotal": ["12"], "discnumber": ["1"],
                               "comment": ["Enregistré en public"], "albumartist": ["Bénabar"]},
                           cover=(png, "image/png"))
                got = tags.read(p)
                self.assertEqual(got["title"], ["Monospace"])
                self.assertEqual(got["album"], ["Live au Grand Rex"])
                self.assertEqual(got["date"], ["2004"])
                self.assertEqual((got["tracknumber"], got["tracktotal"]), (["3"], ["12"]))
                self.assertEqual(got["discnumber"], ["1"])
                self.assertEqual(got["comment"], ["Enregistré en public"])
                self.assertEqual(got["cover"][0], png)
                if ext != "wav":
                    self.assertEqual(got["artist"], ["Bénabar"])          # non touché : gardé
                    self.assertEqual(got["genre"], ["Chanson"])
                # effacer un champ, retirer la pochette, ne changer que le total des pistes
                tags.write(p, {"comment": [], "tracktotal": ["13"]}, cover=None)
                got = tags.read(p)
                self.assertNotIn("comment", got)
                self.assertNotIn("cover", got)
                self.assertEqual((got["tracknumber"], got["tracktotal"]), (["3"], ["13"]))
                self.assertEqual(got["title"], ["Monospace"])
                # version gardée puis remise (annulation) : octet pour octet
                from odysseus.backend import keep
                b = keep.Backups()
                self.addCleanup(__import__("shutil").rmtree, b.dir, True)
                with open(p, "rb") as f:
                    same = f.read()
                kept = b.keep(p)
                tags.write(p, {"title": ["Autre"]}, cover=(png, "image/png"))
                keep.restore(kept, p)
                with open(p, "rb") as f:
                    self.assertEqual(f.read(), same)
                self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus-")])

    def test_failure_keeps_original(self):
        from odysseus.backend import tags
        p = self._make("mp3")
        with open(p, "rb") as f:
            data = f.read()
        bad = os.path.join(self.d, "faux.mp3")
        with open(bad, "wb") as f:
            f.write(b"pas du son")
        with self.assertRaises(Exception):
            tags.write(bad, {"title": ["x"]})
        with open(bad, "rb") as f:
            self.assertEqual(f.read(), b"pas du son")
        self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus-")])
        with open(p, "rb") as f:
            self.assertEqual(f.read(), data)

    def test_merged(self):
        from odysseus.backend import tags
        vals = [{"album": ["A"], "title": ["x"]}, {"album": ["A"], "title": ["y"]}]
        self.assertEqual(tags.merged(vals, "album"), "A")
        self.assertIsNone(tags.merged(vals, "title"))
        self.assertEqual(tags.merged(vals, "genre"), "")


class PhotoMetaTest(unittest.TestCase):
    """Métadonnées des photos (GExiv2) : position retirée, tout retiré (orientation gardée), champs, date
    décalée — image identique au pixel près, original intact en cas d'échec, sauvegarde pour annuler."""

    def setUp(self):
        from odysseus.backend import photometa
        if not photometa.available():
            self.skipTest("GExiv2 absent")
        self.pm = photometa
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _photo(self, ext):
        import subprocess
        p = os.path.join(self.d, "photo." + ext)
        subprocess.run(["convert", "-size", "64x48", "plasma:fractal", "-seed", "3", p], check=True)
        md = self.pm._open(p)
        md.try_set_gps_info(35.44, 30.32, 1000.0)
        for tag, val in (("Exif.Image.Make", "Canon"), ("Exif.Image.Model", "EOS 80D"),
                         ("Exif.Image.Artist", "Tof"), ("Exif.Photo.DateTimeOriginal", "2015:04:17 12:20:19"),
                         ("Xmp.photoshop.City", "Petra"), ("Xmp.xmp.CreateDate", "2015-04-17T12:20:19-07:00")):
            md.try_set_tag_string(tag, val)
        md.try_set_orientation(self.pm._gexiv2().Orientation.ROT_90)
        md.save_file(p)
        return p

    @staticmethod
    def _pixels(p):
        import subprocess
        return subprocess.run(["convert", p, "-auto-orient", "rgb:-"], capture_output=True, check=True).stdout

    def test_strip_gps_keeps_rest_and_pixels(self):
        for ext in ("jpg", "png", "webp", "tif"):
            with self.subTest(ext=ext):
                p = self._photo(ext)
                before = self.pm.summary(p)
                self.assertIsNotNone(before["gps"])
                self.assertTrue(before["place"])
                pix = self._pixels(p)
                self.pm.write(p, strip_gps=True)
                after = self.pm.summary(p)
                self.assertIsNone(after["gps"])
                self.assertFalse(after["place"])
                self.assertEqual(after["author"], "Tof")
                self.assertIn("Canon", after["camera"])
                self.assertEqual(self._pixels(p), pix)           # image non retouchée
                self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus-")])

    def test_strip_all_keeps_orientation(self):
        p = self._photo("jpg")
        pix = self._pixels(p)
        self.pm.write(p, strip_all=True)
        md = self.pm._open(p)
        self.assertEqual(md.try_get_orientation(), self.pm._gexiv2().Orientation.ROT_90)
        info = self.pm.summary(p)
        self.assertEqual((info["gps"], info["camera"], info["author"], info["date"]), (None, "", "", ""))
        self.assertEqual(self._pixels(p), pix)

    def test_fields_shift_and_copy(self):
        p = self._photo("jpg")
        out = self.pm.write(p, dest=self.pm.copy_name(p, "sans position"), strip_gps=True,
                            fields={"author": "Christophe", "copyright": "© Tof 2026", "description": ""},
                            shift=2 * 3600)
        self.assertTrue(out.endswith("photo (sans position).jpg"))
        self.assertIsNotNone(self.pm.summary(p)["gps"])            # original intact
        info = self.pm.summary(out)
        self.assertEqual((info["author"], info["copyright"], info["gps"]), ("Christophe", "© Tof 2026", None))
        md = self.pm._open(out)
        self.assertEqual(md.try_get_tag_string("Exif.Photo.DateTimeOriginal"), "2015:04:17 14:20:19")
        self.assertEqual(md.try_get_tag_string("Xmp.xmp.CreateDate"), "2015-04-17T14:20:19-07:00")
        # même nom demandé une seconde fois : « (2) », jamais d'écrasement
        out2 = self.pm.write(p, dest=self.pm.copy_name(p, "sans position"), strip_gps=True)
        self.assertNotEqual(out2, out)

    def test_backup_restore_and_failure(self):
        p = self._photo("jpg")
        with open(p, "rb") as f:
            original = f.read()
        from odysseus.backend import keep
        b = keep.Backups()
        self.addCleanup(__import__("shutil").rmtree, b.dir, True)
        kept = b.keep(p)
        self.pm.write(p, strip_all=True)
        keep.restore(kept, p)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), original)
        bad = os.path.join(self.d, "faux.jpg")
        with open(bad, "wb") as f:
            f.write(b"pas une photo")
        with self.assertRaises(Exception):
            self.pm.write(bad, strip_gps=True)
        with open(bad, "rb") as f:
            self.assertEqual(f.read(), b"pas une photo")
        self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus-")])

    def test_shift_formats(self):
        from datetime import timedelta
        h = timedelta(hours=-3)
        self.assertEqual(self.pm._shift("2015:04:17 01:00:00", h), "2015:04:16 22:00:00")
        self.assertEqual(self.pm._shift("2015-04-17T01:00:00Z", h), "2015-04-16T22:00:00Z")
        self.assertEqual(self.pm._shift("2015-04-17", h), "2015-04-17")
        self.assertIsNone(self.pm._shift("n'importe quoi", h))


class TagsFromNameTest(unittest.TestCase):
    def test_names(self):
        from odysseus.backend.tags import from_filename as f
        self.assertEqual(f("03 - Monospace.mp3"), {"tracknumber": ["3"], "title": ["Monospace"]})
        self.assertEqual(f("03. Monospace.flac"), {"tracknumber": ["3"], "title": ["Monospace"]})
        self.assertEqual(f("Bénabar - 03 - Monospace.mp3"), {"tracknumber": ["3"], "title": ["Monospace"]})
        self.assertEqual(f("CD1-07 Le dîner.mp3"), {"discnumber": ["1"], "tracknumber": ["7"], "title": ["Le dîner"]})
        self.assertEqual(f("01_Intro.mp3"), {"tracknumber": ["1"], "title": ["Intro"]})
        self.assertEqual(f("Bénabar - Monospace.mp3"), {"title": ["Monospace"]})
        self.assertEqual(f("2004 - Live.mp3"), {"title": ["Live"]})           # une année n'est pas une piste
        self.assertEqual(f("Monospace.mp3"), {"title": ["Monospace"]})


class VideoTagsTest(unittest.TestCase):
    """Étiquettes des vidéos (demande de Tof) : MP4 par mutagen, MOV par ffmpeg (copie échangée), MKV par mkvpropedit (sur
    place, étiquettes des pistes gardées) ou, sans mkvtoolnix, par ffmpeg (copie sans réencoder) ; titre d'après
    le nom ; renommage par « [Titre] » = titre du FICHIER, pas d'une piste, titres de rippeurs écartés."""

    def setUp(self):
        import shutil
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg absent")
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _make(self, name, title="www.torrent9.to"):
        import subprocess
        path = os.path.join(self.d, name)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-metadata", f"title={title}", "-metadata:s:a:0", "title=Français AC3 5.1",
                        path], check=True)
        return path

    def test_mp4_and_mov(self):
        from odysseus.backend import tags
        if not tags.available():
            self.skipTest("mutagen absent")
        for name in ("film.mp4", "clip.mov"):
            with self.subTest(name=name):
                p = self._make(name)
                self.assertTrue(tags.supported(name) and tags.is_video(name) and not tags.in_place(p))
                tags.write(p, {"title": ["Le Dîner de cons"], "date": ["1998"], "genre": ["Comédie"]})
                v = tags.read(p)
                self.assertEqual((v["title"], v["date"], v["genre"]), (["Le Dîner de cons"], ["1998"], ["Comédie"]))

    def test_metadata_concurrent_save(self):
        """Une sauvegarde ou un lien redirigé pendant l'édition doit empêcher l'échange final."""
        from pathlib import Path
        from unittest.mock import patch
        from odysseus.backend import fsinfo, tags

        sync = fsinfo.fsync
        for ext in ("mp4", "mov", "mkv"):
            with self.subTest(ext=ext):
                if ext == "mp4" and not tags.available():
                    self.skipTest("mutagen absent")
                for change in ("lien", "remplacement"):
                    with self.subTest(change=change):
                        target = Path(self._make(change + "." + ext, "Avant"))
                        other = Path(self._make("montage-" + change + "." + ext, "Montage"))
                        before, saved = target.read_bytes(), other.read_bytes()
                        path = target
                        if change == "lien":
                            path = target.with_name("alias." + ext)
                            path.symlink_to(target)

                        def save_after_sync(tmp):
                            sync(tmp)
                            if change == "lien":
                                path.unlink()
                                path.symlink_to(other)
                            else:
                                other.replace(target)

                        with patch.object(tags, "mkvtoolnix", return_value=False), \
                                patch.object(fsinfo, "fsync", save_after_sync):
                            error = None
                            try:
                                tags.write(str(path), {"title": ["Titre modifié"]})
                            except OSError as e:
                                error = e
                        self.assertEqual(path.read_bytes(), saved)
                        if change == "lien":
                            self.assertTrue(path.is_symlink())
                            self.assertEqual(target.read_bytes(), before)
                        self.assertIsNotNone(error)
                        self.assertFalse(list(Path(self.d).glob(".odysseus-*")))

    def test_mkv_mkvpropedit(self):
        import shutil
        import subprocess
        from odysseus.backend import tags
        if not tags.mkvtoolnix():
            self.skipTest("mkvtoolnix absent")
        p = self._make("film.mkv")
        ino = os.stat(p).st_ino
        self.assertTrue(tags.in_place(p))
        before = tags.values_of(p)
        tags.write(p, {"title": ["Le Dîner, de cons"], "date": ["1998"], "genre": ["Comédie"]})
        self.assertEqual(os.stat(p).st_ino, ino)                     # sur place : le même fichier
        v = tags.read(p)
        self.assertEqual((v["title"], v["date"], v["genre"]), (["Le Dîner, de cons"], ["1998"], ["Comédie"]))
        xml = subprocess.run(["mkvextract", p, "tags", "-"], capture_output=True,
                             env=dict(os.environ, LC_ALL="C.UTF-8")).stdout
        self.assertGreaterEqual(xml.count(b"TrackUID"), 2)          # étiquettes des pistes gardées
        tags.write(p, {"genre": []})
        self.assertNotIn("genre", tags.read(p))
        tags.put_values(p, before)                                  # Ctrl+Z : les anciennes valeurs
        self.assertEqual(tags.values_of(p), before)
        self.assertTrue(shutil.which("ffprobe"))

    def _mkv_rich(self):
        """MKV comme en vrai : titre de segment, synopsis (DESCRIPTION), date complète, et une étiquette de
        COLLECTION (niveau 70) « TITLE=Ma Série » que ffprobe confondait avec le titre de l'épisode."""
        import subprocess
        src = self._make("src.mkv", title="Le vrai épisode")
        xml = os.path.join(self.d, "g.xml")
        with open(xml, "w", encoding="utf-8") as fh:
            fh.write('<?xml version="1.0" encoding="UTF-8"?><Tags>'
                     '<Tag><Targets><TargetTypeValue>70</TargetTypeValue></Targets>'
                     '<Simple><Name>TITLE</Name><String>Ma Série</String></Simple></Tag>'
                     '<Tag><Targets><TargetTypeValue>50</TargetTypeValue></Targets>'
                     '<Simple><Name>DESCRIPTION</Name><String>Synopsis long</String></Simple>'
                     '<Simple><Name>COMMENT</Name><String>note</String></Simple>'
                     '<Simple><Name>DATE</Name><String>2005-03-01</String></Simple>'
                     '<Simple><Name>DATE_RELEASED</Name><String>2005</String></Simple></Tag></Tags>')
        p = os.path.join(self.d, "rich.mkv")
        subprocess.run(["mkvmerge", "-q", "-o", p, "--global-tags", xml, "--title", "Le vrai épisode", src],
                       check=True, env=dict(os.environ, LC_ALL="C.UTF-8"))
        return p

    def test_mkv_undo_keeps_untouched_tags(self):
        """Audit de décembre 2026 : Ctrl+Z après une modification du TITRE seul effaçait le synopsis et la date
        complète (les 4 champs réécrits, DESCRIPTION / DATE retirés pour poser COMMENT / DATE_RELEASED)."""
        from odysseus.backend import tags
        if not tags.mkvtoolnix():
            self.skipTest("mkvtoolnix absent")
        p = self._mkv_rich()
        self.assertEqual(tags.read(p)["title"], ["Le vrai épisode"])          # pas « Ma Série » (niveau 70)
        before = tags.values_of(p)
        tags.write(p, {"title": ["Nouveau"]})
        self.assertEqual(tags.read(p)["title"], ["Nouveau"])                  # la modification se voit
        tags.write(p, {"comment": ["autre"]})
        self.assertEqual(tags.values_of(p)["tags"]["DESCRIPTION"], "Synopsis long")   # le synopsis reste
        tags.put_values(p, before)                                            # Ctrl+Z
        after = tags.values_of(p)
        self.assertEqual(after, before)
        self.assertEqual(after["tags"]["DATE"], "2005-03-01")
        self.assertEqual(after["title"], "Le vrai épisode")

    def test_mkv_control_characters_and_hard_links(self):
        from odysseus.backend import keep, tags
        if not tags.mkvtoolnix():
            self.skipTest("mkvtoolnix absent")
        p = self._make("ctl.mkv", title="t")
        tags.write(p, {"comment": ["a\x0bb\x01c"]})       # écrit sans les caractères de contrôle…
        tags.write(p, {"genre": ["Drame"]})               # … et le fichier reste modifiable ensuite
        self.assertEqual(tags.read(p)["comment"], ["abc"])
        os.link(p, os.path.join(self.d, "sauvegarde.mkv"))   # rsnapshot / Back In Time
        with self.assertRaises(keep.MultipleLinks):
            tags.write(p, {"title": ["x"]})

    def test_mov_title_seen_by_ffprobe(self):
        """MOV : le titre QuickTime (udta) n'était ni lu ni remplacé par mutagen — modification invisible."""
        from odysseus.backend import media, tags
        p = self._make("iphone.mov", title="Film")
        self.assertEqual(tags.read(p)["title"], ["Film"])
        tags.write(p, {"title": ["Nouveau titre"]})
        self.assertEqual((media.probe(p)["format"].get("tags") or {}).get("title"), "Nouveau titre")
        self.assertEqual(tags.read(p)["title"], ["Nouveau titre"])

    def test_mkv_without_mkvtoolnix(self):
        from odysseus.backend import tags
        p = self._make("sans.mkv")
        real = tags.mkvtoolnix
        tags.mkvtoolnix = lambda: False
        try:
            self.assertFalse(tags.in_place(p))
            ino = os.stat(p).st_ino
            tags.write(p, {"title": ["Par ffmpeg"], "comment": ["note"]})
            self.assertNotEqual(os.stat(p).st_ino, ino)             # copie échangée : l'original intact jusque-là
            v = tags.read(p)
            self.assertEqual((v["title"], v["comment"]), (["Par ffmpeg"], ["note"]))
            from odysseus.backend import media
            kinds = sorted(st.get("codec_type") for st in media.probe(p).get("streams", []))
            self.assertEqual(kinds, ["audio", "video"])              # aucune piste perdue
            self.assertEqual([f for f in os.listdir(self.d) if f.startswith(".")], [])
        finally:
            tags.mkvtoolnix = real

    def test_title_from_name(self):
        from odysseus.backend.tags import from_filename as f
        self.assertEqual(f("Mon.Film.2019.1080p.BluRay.x264-GRP.mkv"), {"title": ["Mon Film (2019)"]})
        self.assertEqual(f("Blade Runner 2049 (2017) MULTI 2160p.mkv"), {"title": ["Blade Runner 2049 (2017)"]})
        self.assertEqual(f("03 - Le Grand Bleu.mp4"), {"title": ["03 - Le Grand Bleu"]})   # pas une piste

    def test_rename_uses_file_title_only(self):
        from odysseus.backend import batchrename
        junk = self._make("a.mkv", title="www.torrent9.to")
        self.assertNotIn("title", batchrename.read_metadata(junk))     # ni le site, ni « Français AC3 5.1 »
        good = self._make("b.mkv", title="Le Grand Bleu")
        self.assertEqual(batchrename.read_metadata(good).get("title"), "Le Grand Bleu")


class PhotoMetaAuditTest(unittest.TestCase):
    """Audit 2.0 : fuites de position et pertes relevées par les agents, chacune reproduite ici."""

    def setUp(self):
        from odysseus.backend import photometa
        if not photometa.available():
            self.skipTest("GExiv2 absent")
        self.pm = photometa
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _img(self, name, fmt=None):
        import subprocess
        p = os.path.join(self.d, name)
        subprocess.run(["convert", "-size", "40x30", "xc:orange", p], check=True)
        return p

    def test_png_from_imagemagick_keeps_no_gps_text(self):
        import subprocess
        jpg = self._img("src.jpg")
        md = self.pm._open(jpg)
        md.try_set_gps_info(35.44, 30.32, 1000.0)
        md.save_file(jpg)
        png = os.path.join(self.d, "conv.png")
        subprocess.run(["convert", jpg, png], check=True)              # recopie l'EXIF en tEXt « exif:GPS… »
        self.pm.write(png, strip_gps=True)
        with open(png, "rb") as f:
            self.assertNotIn(b"GPSLatitude", f.read())

    def test_webp_city_removed(self):
        p = self._img("v.webp")
        md = self.pm._open(p)
        md.try_set_tag_string("Xmp.photoshop.City", "Petra")
        md.save_file(p)
        self.assertTrue(self.pm.summary(p)["place"])
        self.pm.write(p, strip_gps=True)
        with open(p, "rb") as f:
            self.assertNotIn(b"Petra", f.read())

    def test_xmp_only_and_drone_gps(self):
        p = self._img("drone.jpg")
        md = self.pm._open(p)
        md.try_register_xmp_namespace("http://www.dji.com/drone-dji/1.0/", "drone-dji")
        md.try_set_tag_string("Xmp.drone-dji.GpsLatitude", "30.32")
        md.try_set_tag_string("Xmp.exif.GPSLongitude", "35,26.4E")
        md.save_file(p)
        self.assertIsNotNone(self.pm.summary(p)["gps"])               # détectée, interrupteur coché
        self.pm.write(p, strip_gps=True)
        self.assertIsNone(self.pm.summary(p)["gps"])
        with open(p, "rb") as f:
            raw = f.read()
        self.assertNotIn(b"30.32", raw)

    def test_motion_photo_video_place(self):
        """« Photo animée » (Pixel, Samsung) : la petite vidéo collée au bout gardait la position."""
        import subprocess
        mov = os.path.join(self.d, "v.mov")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", "-metadata",
                        "location=+48.8583+002.2945/", mov], check=True)
        with open(mov, "rb") as f:
            video = f.read()
        self.assertIn(b"+48.8583", video)
        for change in ("strip_gps", "strip_all"):
            p = self._img(change + ".jpg")
            with open(p, "ab") as f:
                f.write(video)
            self.assertIsNotNone(self.pm.summary(p)["gps"])           # signalée même si la photo n'en a pas
            self.pm.write(p, **{change: True})
            with open(p, "rb") as f:
                raw = f.read()
            self.assertNotIn(b"+48.8583", raw, change)
            self.assertIsNone(self.pm.summary(p)["gps"])
            out = os.path.join(self.d, "apres.mov")
            with open(out, "wb") as f:
                f.write(raw[-len(video):])
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                               capture_output=True, text=True)
            self.assertAlmostEqual(float(r.stdout), 1.0, places=1)    # toujours lisible
            self.assertEqual(r.stderr, "")

    def test_sidecar_where_case_is_ignored(self):
        """NAS, clé : « photo.jpg.xmp » y répond aussi au nom de « photo.jpg.XMP ». Réécrit deux fois, il devenait
        « .XMP »."""
        photo, real = os.path.join(self.d, "photo.jpg"), os.path.isfile
        sides = [os.path.join(self.d, n) for n in ("photo.jpg.xmp", "photo.XMP")]
        for side in sides:
            open(side, "w").close()

        def isfile(p):
            return real(p) or os.path.basename(p).lower() in [n.lower() for n in os.listdir(os.path.dirname(p))]
        self.assertEqual(sorted(self.pm.sidecars(photo)), sorted(sides))
        from unittest.mock import patch
        with patch("os.path.isfile", isfile):
            self.assertEqual(sorted(self.pm.sidecars(photo)), sorted(sides))

    def test_symlink_readonly_and_sidecar(self):
        p = self._img("vraie.jpg")
        md = self.pm._open(p)
        md.try_set_gps_info(35.44, 30.32, 1000.0)
        md.save_file(p)
        side = os.path.join(self.d, "vraie.xmp")
        smd = self.pm._open(p)
        with open(side, "w") as f:
            f.write('<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                    'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
                    'xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:GPSLatitude="30,19.2N"/></rdf:RDF>'
                    '</x:xmpmeta><?xpacket end="w"?>')
        del smd
        os.chmod(p, 0o444)
        link = os.path.join(self.d, "lien.jpg")
        os.symlink("vraie.jpg", link)
        self.pm.write(link, strip_gps=True)
        self.assertTrue(os.path.islink(link))                         # le lien reste un lien
        self.assertIsNone(self.pm.summary(p)["gps"])                  # c'est la cible qui change
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o444)          # lecture seule gardée
        with open(side) as f:
            self.assertNotIn("GPSLatitude", f.read())                 # fichier XMP posé à côté

    def test_hard_link_refused(self):
        from odysseus.backend import keep
        p = self._img("a.jpg")
        os.link(p, os.path.join(self.d, "b.jpg"))
        with self.assertRaises(keep.MultipleLinks):
            self.pm.write(p, strip_all=True)

    def test_dashed_exif_date_keeps_time(self):
        from datetime import timedelta
        self.assertEqual(self.pm._shift("2015-04-17 12:20:19", timedelta(hours=3)), "2015-04-17 15:20:19")
        self.assertIsNone(self.pm._shift("9999:12:31 23:00:00", timedelta(hours=3)))


@unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg absent")
class TagsAuditTest(unittest.TestCase):
    """Audit 2.0 : étiquettes audio."""

    def setUp(self):
        from odysseus.backend import tags
        if not tags.available():
            self.skipTest("mutagen absent")
        self.tags = tags
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def _ff(self, name, *args):
        import subprocess
        p = os.path.join(self.d, name)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", *args, p], check=True)
        return p

    def test_undo_restores_bytes_with_second_picture(self):
        from mutagen.id3 import APIC, ID3
        from odysseus.backend import keep
        p = self._ff("a.mp3")
        t = ID3()
        t.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=b"\x89PNG\r\n\x1a\nFRONT"))
        t.add(APIC(encoding=3, mime="image/png", type=4, desc="dos", data=b"\x89PNG\r\n\x1a\nBACK"))
        t.save(p)
        with open(p, "rb") as f:
            original = f.read()
        b = keep.Backups()
        self.addCleanup(__import__("shutil").rmtree, b.dir, True)
        before = b.keep(p)
        self.tags.write(p, {"album": ["X"]})
        self.assertEqual(len(ID3(p).getall("APIC")), 2)              # pochette KEEP : rien n'est retiré
        keep.restore(before, p)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_id3_version_kept_and_raw_mp3(self):
        from mutagen.id3 import ID3
        p = self._ff("v24.mp3", "-id3v2_version", "4", "-metadata", "title=x")
        self.tags.write(p, {"album": ["A"]})
        self.assertEqual(ID3(p).version[:2], (2, 4))
        p3 = self._ff("v23.mp3", "-id3v2_version", "3", "-metadata", "date=2004")
        self.tags.write(p3, {"title": ["T"]})
        tg = ID3(p3)
        self.assertEqual(tg.version[:2], (2, 3))
        with open(p3, "rb") as f:
            raw3 = f.read()
        self.assertIn(b"TYER", raw3)                                  # vraie trame v2.3 de l'année
        self.assertNotIn(b"TDRC", raw3)                               # pas de trame v2.4 sous en-tête v2.3
        raw = self._ff("brut.mp3", "-write_id3v2", "0")
        self.tags.write(raw, {"title": ["Sans étiquette"]})          # MP3 sans ID3 : reconnu par son extension
        self.assertEqual(self.tags.read(raw)["title"], ["Sans étiquette"])

    def test_symlink_and_ogg_flac_and_mp4_track(self):
        flac = self._ff("vraie.flac")
        link = os.path.join(self.d, "lien.flac")
        os.symlink("vraie.flac", link)
        self.tags.write(link, {"title": ["T"]})
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.tags.read(flac)["title"], ["T"])
        oga = self._ff("x.oga", "-c:a", "flac")
        self.tags.write(oga, {"title": ["Ogg FLAC"]})
        self.assertEqual(self.tags.read(oga)["title"], ["Ogg FLAC"])
        m4a = self._ff("x.m4a", "-c:a", "aac")
        self.tags.write(m4a, {"tracknumber": ["3/12"]})
        self.assertEqual(self.tags.read(m4a)["tracknumber"], ["3"])

    def test_from_filename_more(self):
        f = self.tags.from_filename
        self.assertEqual(f("1-01 Title.mp3"), {"discnumber": ["1"], "tracknumber": ["1"], "title": ["Title"]})
        self.assertEqual(f("01 - Artist - Title.mp3"), {"tracknumber": ["1"], "title": ["Title"]})
        self.assertEqual(f("7 Seconds.mp3"), {"title": ["7 Seconds"]})
        self.assertEqual(f("99 Luftballons.mp3"), {"title": ["99 Luftballons"]})
        self.assertEqual(f("12 Monospace.mp3"), {"tracknumber": ["12"], "title": ["Monospace"]})

    def test_multi_values_text(self):
        self.assertEqual(self.tags.from_text("artist", "A; B"), ["A", "B"])
        self.assertEqual(self.tags.from_text("title", "A; B"), ["A; B"])


class FileInfoAuditTest(unittest.TestCase):
    """Audit 2.0 : lecteurs EXIF des Propriétés face à des fichiers abîmés ou peu courants."""

    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def test_png_raw_profile_and_big_tiff(self):
        import subprocess
        from odysseus.backend import fileinfo, photometa
        if not photometa.available():
            self.skipTest("GExiv2 absent")
        png = os.path.join(self.d, "g.png")
        subprocess.run(["convert", "-size", "40x30", "xc:red", png], check=True)
        md = photometa._open(png)
        md.try_set_tag_string("Exif.Image.Make", "Canon")            # exiv2 : bloc « Raw profile type exif »
        md.save_file(png)
        rows = dict(fileinfo.image_properties(png))
        self.assertEqual(rows.get(tr("Marque de l'appareil photo")), "Canon")
        tif = os.path.join(self.d, "big.tif")                          # IFD après 9 Mo d'image
        subprocess.run(["convert", "-size", "3000x1500", "plasma:", "-orient", "RightTop", tif], check=True)
        rows = dict(fileinfo.image_properties(tif))
        self.assertEqual(rows[tr("Largeur")], ntr("{0} pixel", "{0} pixels", 1500).format(1500))

    def test_hostile_values(self):
        from odysseus.backend import fileinfo
        self.assertEqual(fileinfo.aperture((3000, 1)), "")             # OverflowError avant
        self.assertEqual(fileinfo.metering([5, 5]), "")                # liste : TypeError avant
        self.assertEqual(fileinfo.exposure_mode([1, 2]), "")
        bad = os.path.join(self.d, "app1.jpg")
        with open(bad, "wb") as f:
            f.write(b"\xff\xd8\xff\xe1\x00\x01" + b"\0" * 1000)      # longueur 1 : lisait tout le fichier
        self.assertEqual(fileinfo.read_blocks(bad), (b"", b""))


class DefaultAppDesktopTest(unittest.TestCase):
    """Audit 2.0 : un « zorin-mimeapps.list » / « gnome-mimeapps.list » gardait l'ancienne application."""

    def test_desktop_file(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            apps = os.path.join(d, "share", "applications")
            os.makedirs(apps)
            os.makedirs(os.path.join(d, "config"))
            for a in ("ithaca", "rhythmbox"):
                with open(os.path.join(apps, a + ".desktop"), "w") as f:
                    f.write(f"[Desktop Entry]\nType=Application\nName={a}\nExec=true %U\n"
                            "MimeType=audio/mp4;audio/x-m4a;\n")
            with open(os.path.join(d, "config", "gnome-mimeapps.list"), "w") as f:
                f.write("# garder\n[Default Applications]\naudio/x-m4a=rhythmbox.desktop\ntext/plain=gedit.desktop\n")
            code = ("from gi.repository import Gio\nfrom odysseus.defaultapp import set_default_app\n"
                    "set_default_app(Gio.DesktopAppInfo.new('ithaca.desktop'), 'audio/mp4')\n"
                    "print(Gio.AppInfo.get_default_for_type('audio/mp4', False).get_id())\n")
            env = dict(os.environ, HOME=d, XDG_CONFIG_HOME=os.path.join(d, "config"),
                       XDG_DATA_HOME=os.path.join(d, "share"), XDG_CURRENT_DESKTOP="zorin:GNOME")
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            self.assertEqual(out.stdout.strip(), "ithaca.desktop", out.stderr[-400:])
            with open(os.path.join(d, "config", "gnome-mimeapps.list")) as f:
                text = f.read()
            self.assertNotIn("audio/x-m4a", text)
            self.assertIn("text/plain=gedit.desktop", text)
            self.assertIn("# garder", text)
