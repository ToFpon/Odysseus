"""Opérations destructrices, sur un arbre jetable : là où une erreur coûte des données.

Remplacer, fusionner, annuler en cours de route, déplacer entre deux systèmes de fichiers,
liens symboliques (ne jamais toucher la cible), renommer sur un nom pris, corbeille et annulation.
"""
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import Gio, GLib  # noqa: E402

from odysseus.backend import fileops, fsinfo  # noqa: E402
from odysseus.backend.engine import UMASK, Job  # noqa: E402


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}")
    return j.result


def ask(answer, for_all=True):
    return lambda c: (answer, for_all)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(path):
    """{chemin relatif: contenu ou '<lien> cible' ou '<dossier>'} : instantané d'une arborescence."""
    out = {}
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            p = os.path.join(root, name)
            rel = os.path.relpath(p, path)
            if os.path.islink(p):
                out[rel] = "<lien> " + os.readlink(p)
            elif os.path.isdir(p):
                out[rel] = "<dossier>"
            else:
                with open(p, "rb") as fh:
                    out[rel] = fh.read()
    return out


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w") as fh:
        fh.write(data)


def _purge_trash(prefix):
    """Les tests de corbeille passent par la VRAIE corbeille (GIO) : on en retire ce qu'ils y ont mis, même sans GVfs."""
    def ours(path: str) -> bool:
        return (path + "/").startswith(prefix.rstrip("/") + "/")
    fileops.expunge(Job("", None), [(info, f) for info, f in fileops.trash_items(None)
                                    if ours(info.get_attribute_byte_string("trash::orig-path") or "")])
    trash = os.path.join(GLib.get_user_data_dir(), "Trash")
    for note in os.scandir(f"{trash}/info") if os.path.isdir(f"{trash}/info") else ():
        if note.stat().st_mtime > time.time() - 3600:
            with open(note.path, errors="surrogateescape") as f:
                path = next((line[5:].strip() for line in f if line.startswith("Path=")), "")
            if ours(unquote(path)):
                left = f"{trash}/files/{note.name.removesuffix('.trashinfo')}"
                shutil.rmtree(left) if os.path.isdir(left) and not os.path.islink(left) else os.remove(left)
                os.remove(note.path)


class DestructiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.src = os.path.join(self.d, "src")
        self.dst = os.path.join(self.d, "dst")
        os.makedirs(self.dst)
        write(os.path.join(self.src, "a.txt"), "nouveau a")
        write(os.path.join(self.src, "sub", "b.txt"), "nouveau b")
        write(os.path.join(self.src, "sub", "c.txt"), "nouveau c")
        # en dehors de tout ce qu'on manipule : ne doit JAMAIS être touché
        self.outside = os.path.join(self.d, "precieux")
        write(os.path.join(self.outside, "ne-pas-effacer.txt"), "important")
        self.outside_snapshot = tree(self.outside)

    def tearDown(self):
        self.assertEqual(tree(self.outside), self.outside_snapshot, "un fichier hors opération a été modifié")
        _purge_trash(self.d)
        self.tmp.cleanup()

    def test_copy_from_a_disc(self):
        """CD, image ISO : tout y est en lecture seule. La copie, non, comme avec Nautilus (avant, on ne pouvait rien y
        renommer, ni la jeter) ; un programme le reste. Ailleurs, les droits sont ceux de l'original."""
        real = os.statvfs
        modes = {"sub/install.sh": 0o555, "a.txt": 0o444, "sub/b.txt": 0o400, "sub/c.txt": 0o444, "sub": 0o555, "": 0o500}
        write(os.path.join(self.src, "sub", "install.sh"), "#!/bin/sh")
        for name, mode in modes.items():
            os.utime(os.path.join(self.src, name), (1e9, 1e9))
            os.chmod(os.path.join(self.src, name), mode)

        def disc(path):
            v = real(path)
            fields = {n: getattr(v, n) for n in dir(v) if n.startswith("f_")}
            return SimpleNamespace(**{**fields, "f_flag": v.f_flag | os.ST_RDONLY * str(path).startswith(self.src)})
        file, program = 0o666 & ~UMASK, 0o777 & ~UMASK
        for name, wanted in (("disque", modes), ("CD", {**dict.fromkeys(modes, file), "sub/install.sh": program,
                                                        "sub": program, "": program})):
            os.mkdir(os.path.join(self.dst, name))
            with mock.patch.object(os, "statvfs", disc if name == "CD" else real):
                run(lambda j: fileops.transfer(j, [self.src], os.path.join(self.dst, name), ask("replace")))
            got = {n: os.stat(os.path.join(self.dst, name, "src", n)) for n in modes}
            self.assertEqual({n: oct(s.st_mode & 0o777) for n, s in got.items()}, {n: oct(m) for n, m in wanted.items()})
            self.assertEqual({s.st_mtime for s in got.values()}, {1e9})
        for name in ("src", "dst/disque/src"):                  # à refermer pour le ménage d'un simple utilisateur
            for sub in ("", "sub"):
                os.chmod(os.path.join(self.d, name, sub), 0o700)

    # -- remplacer ---------------------------------------------------------
    def test_replace_dir_by_file(self):
        write(os.path.join(self.dst, "a.txt", "dedans.txt"), "dossier existant")   # dossier nommé a.txt
        run(lambda j: fileops.transfer(j, [os.path.join(self.src, "a.txt")], self.dst, ask("replace")))
        self.assertTrue(os.path.isfile(os.path.join(self.dst, "a.txt")))
        self.assertEqual(open(os.path.join(self.dst, "a.txt")).read(), "nouveau a")

    def test_replace_file_by_dir(self):
        write(os.path.join(self.dst, "sub"), "fichier existant")
        run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("replace")))
        self.assertEqual(tree(os.path.join(self.dst, "sub")), tree(os.path.join(self.src, "sub")))

    def test_skip_keeps_everything(self):
        write(os.path.join(self.dst, "src", "a.txt"), "ancien a")
        write(os.path.join(self.dst, "src", "sub", "b.txt"), "ancien b")
        before = tree(self.dst)
        run(lambda j: fileops.transfer(j, [self.src], self.dst, ask("skip")))
        self.assertEqual(tree(self.dst), before)

    def test_replace_failure_keeps_existing(self):
        """Disque plein au milieu d'un remplacement : l'élément existant doit rester intact."""
        write(os.path.join(self.dst, "sub", "b.txt"), "ancien b")
        write(os.path.join(self.dst, "sub", "seul-ici.txt"), "ancien seul")
        before = tree(os.path.join(self.dst, "sub"))
        real = fileops._Copier.copy_file

        def full_disk(self_, src, dst, s):
            if src.endswith("c.txt"):
                raise OSError(28, "No space left on device")
            return real(self_, src, dst, s)
        fileops._Copier.copy_file = full_disk
        try:
            j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst,
                                                     ask("replace"))).run_sync()
        finally:
            fileops._Copier.copy_file = real
        self.assertEqual(tree(os.path.join(self.dst, "sub")), before, "remplacement raté : ancien perdu")
        self.assertFalse([n for n in os.listdir(self.dst) if ".odysseus-" in n], "fichier temporaire laissé")
        self.assertTrue(os.path.exists(os.path.join(self.src, "sub", "c.txt")))
        self.assertIn(j.state, ("done", "failed"))

    def test_cancel_after_staging_keeps_existing_folder(self):
        """Annuler pendant la dernière copie des métadonnées, juste avant le remplacement."""
        src = os.path.join(self.src, "sub")
        write(os.path.join(self.dst, "sub", "ancien.txt"), "à conserver")
        before = tree(self.dst)
        original = tree(self.src)
        real = shutil.copystat
        job = Job("test", lambda j: fileops.transfer(j, [src], self.dst, ask("replace")))

        def cancel_at_end(source, target, **kwargs):
            real(source, target, **kwargs)
            if source == src:
                job.cancel()

        with mock.patch.object(shutil, "copystat", cancel_at_end), mock.patch.object(
                fileops, "_retire", return_value=False):
            job.run_sync()
        self.assertEqual(job.state, "cancelled")
        self.assertEqual(tree(self.dst), before)
        self.assertEqual(tree(self.src), original)
        self.assertFalse(job.partial.new_items)

    def test_replace_dir_name_never_missing(self):
        """Dossier remplacé par un dossier : échange atomique, le nom visé existe à tout instant."""
        write(os.path.join(self.dst, "sub", "vieux.txt"), "vieux")
        target = os.path.join(self.dst, "sub")
        gaps, real = [], os.rename

        def watched(a, b, *k, **kw):
            real(a, b, *k, **kw)
            if not os.path.lexists(target):
                gaps.append((a, b))
        os.rename = watched
        try:
            run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("replace")))
        finally:
            os.rename = real
        self.assertEqual(gaps, [], "le dossier visé a disparu entre deux renommages")
        self.assertEqual(tree(target), tree(os.path.join(self.src, "sub")))
        self.assertFalse([n for n in os.listdir(self.dst) if ".odysseus-" in n])

    def test_replace_dir_without_exchange_support(self):
        """Système de fichiers sans RENAME_EXCHANGE (FAT…) : repli en deux renommages, rien perdu."""
        write(os.path.join(self.dst, "sub", "vieux.txt"), "vieux")
        real = fileops._exchange
        fileops._exchange = lambda a, b: False
        try:
            run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("replace")))
        finally:
            fileops._exchange = real
        self.assertEqual(tree(os.path.join(self.dst, "sub")), tree(os.path.join(self.src, "sub")))
        self.assertFalse([n for n in os.listdir(self.dst) if ".odysseus-" in n])

    def test_move_replace_same_disk(self):
        write(os.path.join(self.dst, "sub", "vieux.txt"), "vieux")
        run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("replace"), move=True))
        self.assertFalse(os.path.exists(os.path.join(self.src, "sub")))
        self.assertEqual(sorted(os.listdir(os.path.join(self.dst, "sub"))), ["b.txt", "c.txt"])
        self.assertFalse([n for n in os.listdir(self.dst) if ".odysseus-" in n])

    # -- fusionner ---------------------------------------------------------
    def test_merge_nested_skip_files(self):
        """Fusion des dossiers, mais les fichiers en conflit gardent l'ancienne version."""
        write(os.path.join(self.dst, "src", "sub", "b.txt"), "ancien b")
        write(os.path.join(self.dst, "src", "sub", "garde.txt"), "à garder")
        answers = {"dir": ("merge", False), "file": ("skip", False)}
        run(lambda j: fileops.transfer(j, [self.src], self.dst,
                                       lambda c: answers["dir" if c.src_is_dir and c.dst_is_dir else "file"]))
        sub = os.path.join(self.dst, "src", "sub")
        self.assertEqual(open(os.path.join(sub, "b.txt")).read(), "ancien b")
        self.assertEqual(open(os.path.join(sub, "garde.txt")).read(), "à garder")
        self.assertEqual(open(os.path.join(sub, "c.txt")).read(), "nouveau c")
        self.assertEqual(open(os.path.join(self.dst, "src", "a.txt")).read(), "nouveau a")

    def test_merge_nested_replace_files(self):
        write(os.path.join(self.dst, "src", "sub", "b.txt"), "ancien b")
        write(os.path.join(self.dst, "src", "sub", "garde.txt"), "à garder")
        run(lambda j: fileops.transfer(j, [self.src], self.dst,
                                       lambda c: ("merge", False) if c.src_is_dir and c.dst_is_dir
                                       else ("replace", False)))
        sub = os.path.join(self.dst, "src", "sub")
        self.assertEqual(open(os.path.join(sub, "b.txt")).read(), "nouveau b")
        self.assertEqual(open(os.path.join(sub, "garde.txt")).read(), "à garder")

    def test_move_merge_keeps_unmoved_sources(self):
        """Déplacer en fusionnant avec « ignorer » : ce qui n'a pas été déplacé reste à la source."""
        write(os.path.join(self.dst, "src", "sub", "b.txt"), "ancien b")
        run(lambda j: fileops.transfer(j, [self.src], self.dst,
                                       lambda c: ("merge", False) if c.src_is_dir and c.dst_is_dir
                                       else ("skip", False), move=True))
        self.assertEqual(open(os.path.join(self.src, "sub", "b.txt")).read(), "nouveau b")
        self.assertEqual(open(os.path.join(self.dst, "src", "sub", "b.txt")).read(), "ancien b")
        self.assertTrue(os.path.exists(os.path.join(self.dst, "src", "sub", "c.txt")))

    # -- annuler en cours de route ----------------------------------------------
    def _big(self, path, mb=300):
        with open(path, "wb") as fh:
            block = os.urandom(1 << 20)
            for _ in range(mb):
                fh.write(block)

    def _cancel_during(self, func, after=8 << 20):
        """Annule la tâche quand « after » octets ont été copiés : au milieu du gros fichier, quelle
        que soit la vitesse du disque (un délai fixe ne marche plus quand la copie est trop rapide)."""
        j = Job("x", func)
        real = fileops._Copier.tick

        def tick(self_, force=False):
            if self_.done >= after:
                j.cancel()
            return real(self_, force)
        fileops._Copier.tick = tick
        try:
            th = threading.Thread(target=j.run_sync)
            th.start()
            th.join(30)
        finally:
            fileops._Copier.tick = real
        self.assertFalse(th.is_alive(), "l'annulation n'a pas abouti")
        return j

    def test_cancel_copy_leaves_no_partial_file(self):
        big = os.path.join(self.src, "gros.bin")
        self._big(big)
        h = digest(big)
        j = self._cancel_during(lambda j: fileops.transfer(j, [big], self.dst, ask("cancel")))
        self.assertEqual(j.state, "cancelled")
        self.assertEqual(digest(big), h, "la source a été modifiée")
        left = os.listdir(self.dst)
        self.assertFalse(left, f"fichier partiel laissé : {left}")

    def test_cancel_move_keeps_source(self):
        other = "/dev/shm" if os.path.isdir("/dev/shm") and \
            os.stat("/dev/shm").st_dev != os.stat(self.d).st_dev else None
        if other is None:
            self.skipTest("pas de second système de fichiers")
        big = os.path.join(self.src, "gros.bin")
        self._big(big, 200)
        h = digest(big)
        dest = tempfile.mkdtemp(dir=other)
        try:
            self._cancel_during(lambda j: fileops.transfer(j, [self.src], dest, ask("cancel"), move=True))
            # quel que soit le moment de l'annulation : chaque fichier existe, intact, d'un côté ou de l'autre
            for rel in ("gros.bin", os.path.join("sub", "b.txt"), os.path.join("sub", "c.txt"), "a.txt"):
                here, there = os.path.join(self.src, rel), os.path.join(dest, "src", rel)
                self.assertTrue(os.path.exists(here) or os.path.exists(there), f"{rel} perdu")
            if os.path.exists(big):
                self.assertEqual(digest(big), h, "source abîmée par un déplacement annulé")
            else:
                self.assertEqual(digest(os.path.join(dest, "src", "gros.bin")), h)
        finally:
            import shutil
            shutil.rmtree(dest, ignore_errors=True)

    # -- déplacer entre deux systèmes de fichiers ----------------------------------
    def test_move_across_filesystems(self):
        other = "/dev/shm" if os.path.isdir("/dev/shm") and \
            os.stat("/dev/shm").st_dev != os.stat(self.d).st_dev else None
        if other is None:
            self.skipTest("pas de second système de fichiers")
        before = tree(self.src)
        dest = tempfile.mkdtemp(dir=other)
        try:
            run(lambda j: fileops.transfer(j, [self.src], dest, ask("cancel"), move=True))
            self.assertFalse(os.path.exists(self.src))
            self.assertEqual(tree(os.path.join(dest, "src")), before)
        finally:
            import shutil
            shutil.rmtree(dest, ignore_errors=True)

    # -- liens symboliques ----------------------------------------------------------
    def test_delete_folder_with_link_to_outside(self):
        os.symlink(self.outside, os.path.join(self.src, "lien-dossier"))
        os.symlink(os.path.join(self.outside, "ne-pas-effacer.txt"), os.path.join(self.src, "lien-fichier"))
        run(lambda j: fileops.delete(j, [self.src]))
        self.assertFalse(os.path.lexists(self.src))
        # tearDown vérifie que « precieux » est intact

    def test_delete_link_itself(self):
        link = os.path.join(self.d, "lien")
        os.symlink(self.outside, link)
        run(lambda j: fileops.delete(j, [link]))
        self.assertFalse(os.path.lexists(link))

    def test_copy_and_move_keep_links_as_links(self):
        os.symlink(self.outside, os.path.join(self.src, "lien-dossier"))
        run(lambda j: fileops.transfer(j, [self.src], self.dst, ask("cancel")))
        copied = os.path.join(self.dst, "src", "lien-dossier")
        self.assertTrue(os.path.islink(copied))
        self.assertEqual(os.readlink(copied), self.outside)

    def test_replace_through_link_does_not_touch_target(self):
        """Remplacer un lien qui pointe vers un dossier : on remplace le lien, pas le contenu pointé."""
        os.symlink(self.outside, os.path.join(self.dst, "sub"))
        run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("replace")))
        self.assertFalse(os.path.islink(os.path.join(self.dst, "sub")))
        self.assertTrue(os.path.isfile(os.path.join(self.dst, "sub", "b.txt")))

    def test_merge_into_link_does_not_write_into_target(self):
        """Fusionner dans un lien vers un dossier extérieur ne doit rien écrire dans ce dossier."""
        os.symlink(self.outside, os.path.join(self.dst, "sub"))
        run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst,
                                       lambda c: ("merge", False) if c.src_is_dir and c.dst_is_dir
                                       else ("skip", False)))

    # -- noms déjà pris -------------------------------------------------------------
    def test_rename_onto_existing_refuses(self):
        a, b = os.path.join(self.d, "un.txt"), os.path.join(self.d, "deux.txt")
        write(a, "un")
        write(b, "deux")
        with self.assertRaises(Exception):
            fileops.rename(a, "deux.txt")
        self.assertEqual(open(b).read(), "deux")
        self.assertEqual(open(a).read(), "un")

    def test_rename_does_not_overwrite_new_name(self):
        """Un nom apparu après la vérification n'est jamais écrasé (fichier, ou lien vers la source)."""
        real_lexists, real_listdir = os.path.lexists, os.listdir
        for case in ("fichier apparu", "lien vers la source apparu"):
            with self.subTest(case):
                folder = os.path.join(self.d, "renommer " + case)
                a, b = os.path.join(folder, "a.txt"), os.path.join(folder, "b.txt")
                write(a, "contenu de a")

                def appear():
                    if case == "fichier apparu":
                        write(b, "apparu entre-temps")
                    else:
                        os.symlink(a, b)

                def lexists(p):
                    out = real_lexists(p)  # « libre » ici…
                    if p == b and not real_lexists(b):
                        appear()           # … puis le nom est pris, avant le renommage
                    return out

                def listdir(p="."):
                    out = real_listdir(p)  # le nom est libre dans cette liste
                    if case != "fichier apparu" and p == folder and not real_lexists(b):
                        appear()
                    return out
                with mock.patch("os.path.lexists", lexists), mock.patch("os.listdir", listdir):
                    with self.assertRaises(fileops.ToolError) as ctx:
                        fileops.rename(a, "b.txt")
                self.assertIn("b.txt", str(ctx.exception))
                self.assertEqual(sorted(os.listdir(folder)), ["a.txt", "b.txt"])  # rien d'autre créé
                with open(a) as fh:
                    self.assertEqual(fh.read(), "contenu de a")
                if case == "fichier apparu":
                    with open(b) as fh:
                        self.assertEqual(fh.read(), "apparu entre-temps")
                else:
                    self.assertEqual(os.readlink(b), a)  # le lien est resté un lien

    def test_rename_new_fallback_refuses_existing_name(self):
        """Là où renameat2 n'existe pas (FAT, FUSE…), `_rename_new` vérifie le nom juste avant de renommer."""
        a, b = os.path.join(self.d, "a.txt"), os.path.join(self.d, "b.txt")
        write(a, "contenu de a")
        write(b, "contenu de b")
        with mock.patch.object(fileops, "_rename2", return_value=False):
            with self.assertRaises(FileExistsError):
                fileops._rename_new(a, b)
            with open(a) as fh:
                self.assertEqual(fh.read(), "contenu de a")
            with open(b) as fh:
                self.assertEqual(fh.read(), "contenu de b")
            fileops._rename_new(a, os.path.join(self.d, "c.txt"))  # nom libre : renommé
        self.assertEqual(sorted(n for n in os.listdir(self.d) if n.endswith(".txt")), ["b.txt", "c.txt"])

    def test_make_folder_and_file_on_existing_refuse(self):
        write(os.path.join(self.d, "pris.txt"), "contenu")
        with self.assertRaises(Exception):
            fileops.make_file(self.d, "pris.txt")
        with self.assertRaises(Exception):
            fileops.make_folder(self.d, "pris.txt")
        self.assertEqual(open(os.path.join(self.d, "pris.txt")).read(), "contenu")

    def test_new_document_from_template_keeps_existing(self):
        """Nom pris après la vérification « libre » : le modèle n'est jamais copié par-dessus ni à travers un lien."""
        template = os.path.join(self.d, "modele.txt")
        write(template, "contenu du modèle")
        precious = os.path.join(self.d, "ailleurs", "precieux.txt")
        write(precious, "à ne pas toucher")
        broken = os.path.join(self.d, "ailleurs", "cree-a-travers-le-lien.txt")
        real_lexists = os.path.lexists
        cases = {"fichier apparu": lambda p: write(p, "apparu entre-temps"),
                 "lien vers un fichier": lambda p: os.symlink(precious, p),
                 "lien cassé": lambda p: os.symlink(broken, p)}
        for case, appear in cases.items():
            for source in (template, ""):  # avec modèle, et document vide
                with self.subTest(case, modele=bool(source)):
                    folder = os.path.join(self.d, f"nouveau {case} {bool(source)}")
                    os.makedirs(folder)
                    path = os.path.join(folder, "rapport.txt")

                    def lexists(p):
                        out = real_lexists(p)  # « libre » ici…
                        if p == path and not out:
                            appear(path)       # … puis le nom est pris, avant la création
                        return out
                    with mock.patch("os.path.lexists", lexists):
                        with self.assertRaises(fileops.ToolError) as ctx:
                            fileops.make_file(folder, "rapport.txt", source)
                    self.assertIn("rapport.txt", str(ctx.exception))
                    self.assertEqual(os.listdir(folder), ["rapport.txt"])  # rien d'autre créé
                    if case == "fichier apparu":
                        with open(path) as fh:
                            self.assertEqual(fh.read(), "apparu entre-temps")
                    else:
                        self.assertTrue(os.path.islink(path))  # le lien est resté un lien
                    with open(precious) as fh:
                        self.assertEqual(fh.read(), "à ne pas toucher")
                    self.assertFalse(real_lexists(broken))
                    with open(template) as fh:
                        self.assertEqual(fh.read(), "contenu du modèle")

    def test_merge_reports_only_what_it_created(self):
        """Fusion : l'annulation ne doit viser que ce qui a été ajouté, pas le dossier existant."""
        write(os.path.join(self.dst, "sub", "garde.txt"), "à garder")
        res = run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("merge")))
        self.assertEqual(sorted(res.new_items), sorted([os.path.join(self.dst, "sub", "b.txt"),
                                                        os.path.join(self.dst, "sub", "c.txt")]))
        res = run(lambda j: fileops.transfer(j, [os.path.join(self.src, "a.txt")], self.dst, ask("skip")))
        self.assertEqual(res.new_items, [os.path.join(self.dst, "a.txt")])

    def test_move_merge_reports_leaf_moves(self):
        write(os.path.join(self.dst, "sub", "garde.txt"), "à garder")
        res = run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("merge"),
                                             move=True))
        folder = res.new_moves.pop(0)           # le dossier source retiré : à recréer par Ctrl+Z, jamais à déplacer
        self.assertEqual(folder, (os.path.join(self.src, "sub"), os.path.join(self.dst, "sub")))
        self.assertTrue(folder[0].folder)
        self.assertEqual(sorted(res.new_moves),
                         sorted([(os.path.join(self.src, "sub", n), os.path.join(self.dst, "sub", n))
                                 for n in ("b.txt", "c.txt")]))

    def test_copy_into_new_folder_reports_the_folder(self):
        res = run(lambda j: fileops.transfer(j, [os.path.join(self.src, "sub")], self.dst, ask("cancel")))
        self.assertEqual(res.new_items, [os.path.join(self.dst, "sub")])

    def test_move_link_into_its_target(self):
        target = os.path.join(self.d, "cible")
        os.makedirs(target)
        link = os.path.join(self.src, "raccourci")
        os.symlink(target, link)
        run(lambda j: fileops.transfer(j, [link], target, ask("cancel"), move=True))
        self.assertEqual(os.readlink(os.path.join(target, "raccourci")), target)
        self.assertFalse(os.path.lexists(link))

    def test_move_into_itself_refuses(self):
        before = tree(self.src)
        j = Job("x", lambda j: fileops.transfer(j, [self.src], os.path.join(self.src, "sub"), ask("cancel"),
                                                 move=True)).run_sync()
        self.assertEqual(j.state, "failed")
        self.assertEqual(tree(self.src), before)

    # -- liens symboliques vers le même dossier, remplacements qui échouent -------------------
    def test_move_to_same_folder_through_link_changes_nothing(self):
        docs = os.path.join(self.d, "Documents")
        write(os.path.join(docs, "Projet", "rapport.txt"), "précieux")
        write(os.path.join(docs, "Projet", "sub", "x.txt"), "x")
        os.symlink(docs, os.path.join(self.d, "Docs-lien"))
        before = tree(docs)
        for answer in ("replace", "merge"):
            run(lambda j: fileops.transfer(j, [os.path.join(docs, "Projet")], os.path.join(self.d, "Docs-lien"),
                                           ask(answer), move=True))
            self.assertEqual(tree(docs), before, f"déplacement sur lui-même ({answer})")

    def test_copy_to_same_folder_through_link_makes_a_copy(self):
        docs = os.path.join(self.d, "Documents")
        write(os.path.join(docs, "rapport.txt"), "précieux")
        os.symlink(docs, os.path.join(self.d, "Docs-lien"))
        run(lambda j: fileops.transfer(j, [os.path.join(docs, "rapport.txt")], os.path.join(self.d, "Docs-lien"),
                                       ask("merge")))
        self.assertEqual(open(os.path.join(docs, "rapport.txt")).read(), "précieux")
        self.assertEqual(len(os.listdir(docs)), 2, "« rapport (copie).txt » attendu")

    def test_failed_nested_replace_keeps_sources_on_move(self):
        other = tempfile.mkdtemp(dir="/dev/shm") if os.path.isdir("/dev/shm") else None
        if not other or os.stat(other).st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        try:
            write(os.path.join(other, "A", "S", "f1.txt"), "f1")
            write(os.path.join(other, "A", "S", "f2.txt"), "f2")
            os.mkfifo(os.path.join(other, "A", "S", "tube"))       # erreur : le remplacement échoue
            write(os.path.join(self.dst, "A", "S"), "un fichier S")
            answers = iter(["merge", "replace"])
            Job("x", lambda j: fileops.transfer(j, [os.path.join(other, "A")], self.dst,
                                                lambda c: (next(answers), False), move=True)).run_sync()
            for n in ("f1.txt", "f2.txt"):
                self.assertTrue(os.path.exists(os.path.join(other, "A", "S", n)), f"{n} perdu")
            self.assertEqual(open(os.path.join(self.dst, "A", "S")).read(), "un fichier S")
        finally:
            shutil.rmtree(other, ignore_errors=True)

    # -- corbeille et annulation ------------------------------------------------------
    def _trash_supported(self):
        try:
            f = Gio.File.new_for_path(os.path.join(self.d, "essai"))
            write(f.get_path(), "x")
            f.trash(None)
            return True
        except Exception:  # noqa: BLE001
            return False

    def test_trash_then_restore_does_not_overwrite_new_file(self):
        if not self._trash_supported() or "trash" not in Gio.Vfs.get_default().get_supported_uri_schemes():
            self.skipTest("corbeille GIO indisponible")
        p = os.path.join(self.d, "doc.txt")
        write(p, "version jetée")
        res = run(lambda j: fileops.trash(j, [p]))
        self.assertFalse(os.path.exists(p))
        write(p, "nouvelle version")          # nom réutilisé entre-temps
        run(lambda j: fileops.restore_trashed_paths(j, list(res.trashed)))
        self.assertEqual(open(p).read(), "nouvelle version", "la restauration a écrasé le nouveau fichier")
        restored = [n for n in os.listdir(self.d) if n.startswith("doc") and n != "doc.txt"]
        self.assertTrue(restored, "l'élément jeté n'a pas été restauré à côté")


class ConcurrentTest(unittest.TestCase):
    """Deux opérations lancées en même temps (une par fenêtre) vers le même nom. Une barrière
    retient chaque opération juste après sa vérification « le nom est libre » jusqu'à ce que
    l'autre ait vérifié aussi : les deux croient le nom libre. Avant : contenus mélangés dans un
    même fichier, ou premier fichier écrasé par le second renommage — et, pour un déplacement, les
    sources supprimées ensuite."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.dest = os.path.join(self.d, "dest")
        os.makedirs(self.dest)
        # deux fichiers DIFFÉRENTS du même nom, assez gros pour que les écritures se chevauchent
        self.contents = {"un": os.urandom(3 << 20), "deux": os.urandom(3 << 20)}
        self.sources = []
        for folder, data in self.contents.items():
            path = os.path.join(self.d, folder, "rapport.pdf")
            write(path, data)
            self.sources.append(path)

    def tearDown(self):
        self.tmp.cleanup()

    def _race(self, dest, move, checks):
        target = os.path.join(dest, "rapport.pdf")
        barrier = threading.Barrier(2, timeout=5)
        real = os.path.lexists
        seen: dict = {}
        lock = threading.Lock()

        def lexists(p):
            if os.fspath(p) != target:
                return real(p)
            me = threading.get_ident()
            with lock:
                n = seen[me] = seen.get(me, 0) + 1
            if n <= checks:                        # vérifications d'avant la création : « libre »
                if n == checks:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                return False
            return real(p)

        errors = []

        def go(src):
            try:
                run(lambda j: fileops.transfer(j, [src], dest, ask("rename", False), move=move))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        with mock.patch("os.path.lexists", lexists):
            threads = [threading.Thread(target=go, args=(s,)) for s in self.sources]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual(errors, [])
        got = sorted(tree(dest).values())
        self.assertEqual(got, sorted(self.contents.values()), "un fichier a été écrasé ou mélangé")
        self.assertEqual(sorted(os.listdir(dest)), ["rapport (2).pdf", "rapport.pdf"])

    def test_two_copies_same_name(self):
        self._race(self.dest, move=False, checks=1)
        for src in self.sources:
            self.assertTrue(os.path.exists(src))

    def test_two_moves_same_disk(self):
        self._race(self.dest, move=True, checks=2)
        for src in self.sources:
            self.assertFalse(os.path.exists(src))

    def test_two_moves_across_filesystems(self):
        other = "/dev/shm" if os.path.isdir("/dev/shm") and \
            os.stat("/dev/shm").st_dev != os.stat(self.d).st_dev else None
        if other is None:
            self.skipTest("pas de second système de fichiers")
        dest = tempfile.mkdtemp(dir=other)
        try:
            self._race(dest, move=True, checks=1)
            for src in self.sources:
                self.assertFalse(os.path.exists(src))
        finally:
            import shutil
            shutil.rmtree(dest, ignore_errors=True)


class ConcurrentArchiveTest(unittest.TestCase):
    """Deux compressions lancées en même temps vers le même nom d'archive : avant, la seconde
    écrasait la première (tar.gz…) ou AJOUTAIT ses fichiers dedans (7z, commande « a »)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.sources = []
        for folder in ("un", "deux"):
            path = os.path.join(self.d, folder, f"fichier-{folder}.txt")
            write(path, folder * 1000)
            self.sources.append(path)

    def tearDown(self):
        self.tmp.cleanup()

    def _race(self, fmt):
        from odysseus.backend import archive
        out = os.path.join(self.d, "sauvegarde." + fmt)
        barrier = threading.Barrier(2, timeout=5)
        real = os.path.lexists
        seen: dict = {}
        lock = threading.Lock()

        def lexists(p):
            if os.fspath(p) != out:
                return real(p)
            me = threading.get_ident()
            with lock:
                first = me not in seen
                seen[me] = True
            if first:
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                return False
            return real(p)
        made, errors = [], []

        def go(src):
            try:
                made.append(run(lambda j: archive.create(j, [src], out, archive.CreateOptions(fmt=fmt))))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        with mock.patch("os.path.lexists", lexists):
            threads = [threading.Thread(target=go, args=(s,)) for s in self.sources]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(len(set(made)), 2, f"les deux compressions ont visé la même archive : {made}")
        contents = sorted(sorted(e.path for e in archive.list_archive(m).entries if not e.is_dir) for m in made)
        self.assertEqual(contents, [["fichier-deux.txt"], ["fichier-un.txt"]])
        self.assertEqual(sorted(n for n in os.listdir(self.d) if n.startswith(".")), [], "temporaire oublié")

    def test_two_7z_same_name(self):
        self._race("7z")

    def test_two_tar_gz_same_name(self):
        self._race("tar.gz")


class KilledTest(unittest.TestCase):
    """Odysseus tué net (SIGKILL : AppArmor, OOM, fin de session) au pire moment, dans un vrai
    processus séparé : rien de tronqué sous un vrai nom, aucune source supprimée sans que son
    résultat soit en place."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _killed(self, code):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prog = ("import os, signal, sys\n"
                f"sys.path.insert(0, {root!r})\n"
                "from odysseus.backend import fileops, archive\n"
                "from odysseus.backend.engine import Job\n"
                "def die(*a, **k):\n    os.kill(os.getpid(), signal.SIGKILL)\n" + code)
        r = subprocess.run([sys.executable, "-c", prog], capture_output=True, timeout=120)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr.decode()[-500:])

    def test_copy_killed_midway_leaves_no_truncated_file(self):
        src = os.path.join(self.d, "src", "film.mkv")
        write(src, os.urandom(40 << 20))
        before = digest(src)
        dest = os.path.join(self.d, "dest")
        os.makedirs(dest)
        # tué après 16 Mo écrits sur 40
        self._killed(
            "real = fileops._Copier.tick\n"
            "def tick(self, force=False):\n"
            "    if self.done > (16 << 20):\n        die()\n"
            "    return real(self, force)\n"
            "fileops._Copier.tick = tick\n"
            f"Job('t', lambda j: fileops.transfer(j, [{src!r}], {dest!r}, lambda c: ('skip', True))).run_sync()\n")
        self.assertEqual(digest(src), before)
        visible = [n for n in os.listdir(dest) if not n.startswith(".")]
        self.assertEqual(visible, [], "fichier tronqué laissé sous son vrai nom")

    def test_7z_delete_after_killed_before_placing_keeps_sources(self):
        srcdir = os.path.join(self.d, "photos")
        for i in range(3):
            write(os.path.join(srcdir, f"img{i}.jpg"), os.urandom(4096))
        snap = tree(srcdir)
        out = os.path.join(self.d, "photos.7z")
        # tué juste avant que l'archive terminée soit posée sous son vrai nom
        self._killed(
            "fileops.place_new = die\n"
            f"o = archive.CreateOptions(fmt='7z', delete_after=True)\n"
            f"Job('t', lambda j: archive.create(j, [{srcdir!r}], {out!r}, o)).run_sync()\n")
        self.assertEqual(tree(srcdir), snap, "sources supprimées alors que l'archive n'est pas en place")


class PowerLossOrderTest(unittest.TestCase):
    """Coupure de courant : ce qui n'est que dans le cache du noyau est perdu. Un original n'est
    supprimé qu'APRÈS que sa nouvelle version a été forcée sur le disque (flush_to_disk / syncfs)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.events = []
        real_flush = fileops.flush_to_disk

        def flush(path):
            self.events.append("flush")
            real_flush(path)
        # « supprimer après », sur un support sans corbeille
        for name, new in (("flush_to_disk", flush),
                          ("throw", lambda _job, paths: self.events.append("suppression") or list(paths))):
            p = mock.patch.object(fileops, name, new)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_move_across_filesystems_flushes_before_removing_source(self):
        other = "/dev/shm" if os.path.isdir("/dev/shm") and \
            os.stat("/dev/shm").st_dev != os.stat(self.d).st_dev else None
        if other is None:
            self.skipTest("pas de second système de fichiers")
        src = os.path.join(self.d, "photo.jpg")
        write(src, os.urandom(1 << 20))
        dest = tempfile.mkdtemp(dir=other)
        real_prune = fileops._prune_moved
        with mock.patch.object(fileops, "_prune_moved",
                               lambda *a: (self.events.append("suppression source"), real_prune(*a))[1]):
            try:
                run(lambda j: fileops.transfer(j, [src], dest, ask("cancel"), move=True))
            finally:
                import shutil
                shutil.rmtree(dest, ignore_errors=True)
        self.assertEqual(self.events, ["flush", "suppression source"])

    def test_failed_syncfs_keeps_whole_batch(self):
        """Une erreur différée peut ne remonter qu’une fois, même si on rappelle syncfs."""
        if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(self.d).st_dev:
            self.skipTest("pas de second système de fichiers")
        sources = [os.path.join(self.d, f"photo-{i}") for i in range(64)]
        for src in sources:
            write(src, "original")
        before = tree(self.d)

        def syncfs(fd):
            if len(self.events) == 1:
                ctypes.set_errno(errno.EIO)
                return -1
            return 0

        with tempfile.TemporaryDirectory(dir="/dev/shm") as dest, mock.patch.object(
                fileops, "_syncfs", syncfs), mock.patch.object(os, "sync"):
            job = Job("test", lambda j: fileops.transfer(j, sources, dest, ask("cancel"), move=True)).run_sync()
            self.assertEqual(len(os.listdir(dest)), len(sources))
            self.assertEqual(len(os.listdir(self.d)), len(sources), "originaux supprimés malgré EIO")
            self.assertEqual(tree(self.d), before)
            self.assertEqual(job.state, "failed")
            self.assertEqual(self.events, ["flush"])
            self.assertFalse(job.partial.new_moves)

    def test_missing_flush_directory_is_an_error(self):
        with mock.patch.object(os, "sync"), self.assertRaises(FileNotFoundError):
            fileops.flush_to_disk(os.path.join(self.d, "absent", "photo.jpg"))

    def test_many_items_moved_with_few_flushes(self):
        other = "/dev/shm" if os.path.isdir("/dev/shm") and \
            os.stat("/dev/shm").st_dev != os.stat(self.d).st_dev else None
        if other is None:
            self.skipTest("pas de second système de fichiers")
        srcs = []
        for i in range(150):
            srcs.append(os.path.join(self.d, f"f{i:03}.txt"))
            write(srcs[-1], f"fichier {i}")
        dest = tempfile.mkdtemp(dir=other)
        real_prune = fileops._prune_moved
        with mock.patch.object(fileops, "_prune_moved",
                               lambda *a: (self.events.append("suppression"), real_prune(*a))[1]):
            try:
                run(lambda j: fileops.transfer(j, srcs, dest, ask("cancel"), move=True))
                self.assertEqual(len(os.listdir(dest)), 150)
            finally:
                import shutil
                shutil.rmtree(dest, ignore_errors=True)
        self.assertFalse(any(os.path.exists(s_) for s_ in srcs))
        self.assertEqual(self.events, (["flush"] + ["suppression"] * 64) * 2 + ["flush"] + ["suppression"] * 22)

    def test_compress_delete_after_flushes_first(self):
        from odysseus.backend import archive
        src = os.path.join(self.d, "doc.txt")
        for fmt in ("7z", "tar.gz"):
            self.events.clear()
            write(src, "contenu")
            run(lambda j: archive.create(j, [src], os.path.join(self.d, f"a.{fmt}"),
                                         archive.CreateOptions(fmt=fmt, delete_after=True)))
            self.assertEqual(self.events, ["flush", "suppression"], fmt)
            self.assertFalse(os.path.exists(src))

    def test_extract_delete_archive_after_flushes_first(self):
        from odysseus.backend import archive
        src = os.path.join(self.d, "doc.txt")
        write(src, "contenu")
        arch = run(lambda j: archive.create(j, [src], os.path.join(self.d, "a.zip"),
                                            archive.CreateOptions(fmt="zip")))
        run(lambda j: archive.extract(j, arch, archive.ExtractOptions(
            dest=os.path.join(self.d, "sortie"), delete_after=True)))
        self.assertEqual(self.events, ["flush", "suppression"])
        self.assertFalse(os.path.exists(arch))


class FatKeyTest(unittest.TestCase):
    """Copie vers une « clé USB » FAT32 : vraie image mkfs.vfat montée avec fusefat (sans droits
    root ni module noyau). Ignoré si les outils manquent."""

    def setUp(self):
        if not (shutil.which("mkfs.vfat") and shutil.which("fusefat") and shutil.which("fusermount")):
            self.skipTest("mkfs.vfat / fusefat indisponibles")
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        img = os.path.join(self.d, "cle.img")
        with open(img, "wb") as fh:
            fh.truncate(32 * 1024 * 1024)
        subprocess.run(["mkfs.vfat", "-F", "32", img], check=True, capture_output=True)
        self.key = os.path.join(self.d, "cle")
        os.makedirs(self.key)
        r = subprocess.run(["fusefat", "-o", "rw+", img, self.key], capture_output=True)
        if r.returncode or fsinfo.fs_type(self.key) not in fsinfo.FAT:
            self.tmp.cleanup()
            self.skipTest("montage fusefat impossible")
        self.src = os.path.join(self.d, "src")
        os.makedirs(self.src)

    def tearDown(self):
        subprocess.run(["fusermount", "-uz", self.key], capture_output=True)      # GVfs peut être en train d'y regarder
        self.tmp.cleanup()

    def copy(self, names, move=False):
        return Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, n) for n in names], self.key,
                                                    ask("cancel"), move=move)).run_sync()

    def test_detected_as_fat(self):
        self.assertTrue(fsinfo.is_fat(self.key))
        self.assertTrue(fsinfo.is_windows_like(os.path.join(self.key, "pas", "encore", "là")))
        self.assertFalse(fsinfo.is_fat(self.src))

    def test_names_differing_by_case_do_not_overwrite(self):
        write(os.path.join(self.src, "Photo.jpg"), "majuscule")
        write(os.path.join(self.src, "photo.jpg"), "minuscule")
        write(os.path.join(self.src, "album", "IMG.png"), "1")
        write(os.path.join(self.src, "album", "img.png"), "2")
        j = self.copy(["Photo.jpg", "photo.jpg", "album"])
        self.assertEqual(j.state, "done", j.error)
        top = sorted(n for n in os.listdir(self.key) if n.lower().startswith("photo"))
        self.assertEqual(len(top), 2, top)
        self.assertEqual(sorted(open(os.path.join(self.key, n)).read() for n in top), ["majuscule", "minuscule"])
        self.assertEqual(sorted(open(os.path.join(self.key, "album", n)).read()
                                for n in os.listdir(os.path.join(self.key, "album"))), ["1", "2"])

    def test_forbidden_characters_replaced(self):
        write(os.path.join(self.src, "rapport: v2?.txt"), "r")
        write(os.path.join(self.src, "dossier*", "a|b.txt"), "ab")
        write(os.path.join(self.src, "fin."), "f")
        j = self.copy(["rapport: v2?.txt", "dossier*", "fin."])
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(tree(self.key), {"rapport_ v2_.txt": b"r", "dossier_": "<dossier>",
                                          os.path.join("dossier_", "a_b.txt"): b"ab", "fin": b"f"})

    def test_archive_with_links(self):
        """Une clé n'a pas de liens symboliques : ils sont signalés, le reste est extrait (avant : « Échec », rien)."""
        from odysseus.backend import archive
        write(os.path.join(self.src, "note.txt"), "note")
        os.symlink("note.txt", os.path.join(self.src, "lien"))
        lot = os.path.join(self.d, "lot.tar")
        subprocess.run(["tar", "-cf", lot, "note.txt", "lien"], cwd=self.src, check=True)
        j = Job("x", lambda j: archive.extract(j, lot, archive.ExtractOptions(dest=self.key, subfolder="never",
                                                                              delete_after=True))).run_sync()
        self.assertEqual((j.state, j.skipped_links), ("done", [("lien", "")]), j.error)
        self.assertEqual(tree(self.key), {"note.txt": b"note"})
        self.assertTrue(os.path.exists(lot))

    def test_interrupted_move_leaves_nothing(self):
        """Déplacement d'un dossier arrêté en route : la clé est rendue comme elle était, noms changés compris."""
        for n in ("a", "sous: titre/b?.txt", "sous: titre/Photo.jpg", "sous: titre/photo.jpg", "fin./c"):
            write(os.path.join(self.src, "album", n), n)
        write(os.path.join(self.key, "ancien.txt"), "là")
        before, there, real = tree(self.src), tree(self.key), fileops._Copier.copy_file
        for at in range(1, 6):
            seen = []

            def copy_file(copier, *a):
                seen.append(1)
                if len(seen) == at:
                    copier.job.cancel()
                return real(copier, *a)
            with mock.patch.object(fileops._Copier, "copy_file", copy_file):
                j = self.copy(["album"], move=True)
            self.assertEqual((j.state, tree(self.src), tree(self.key)), ("cancelled", before, there))
        self.assertEqual(self.copy(["album"], move=True).state, "done")
        self.assertEqual((tree(self.src), len(tree(self.key))), ({}, len(before) + 1))

    def test_key_reached_through_symlink(self):
        """Clé atteinte par un lien (« ~/Clé → /media/… ») : reconnue comme FAT quand même."""
        link = os.path.join(self.d, "lien-cle")
        os.symlink(self.key, link)
        write(os.path.join(self.src, "rapport: v2?.txt"), "r")
        j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, "rapport: v2?.txt")], link,
                                                 ask("cancel"))).run_sync()
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(os.listdir(self.key), ["rapport_ v2_.txt"])

    def _kernel_vfat_lookup(self):
        """Imite le vfat du noyau monté en utf8 (clés USB sous Ubuntu / Zorin) : chercher un nom
        tient compte de la casse, mais créer un nom qui ne diffère que par la casse est refusé.
        (fusefat, lui, retrouve le nom quelle que soit la casse.)"""
        real = os.path.lexists

        def lexists(p):
            folder, name = os.path.split(os.path.abspath(p))
            if folder.startswith(self.key) and real(folder) and os.path.isdir(folder):
                return name in os.listdir(folder)
            return real(p)
        os.path.lexists = lexists
        self.addCleanup(setattr, os.path, "lexists", real)

    def test_case_with_case_sensitive_lookup(self):
        """Le cas vu sur une vraie clé : « Photo.jpg : Le fichier existe » au lieu de « (2) »."""
        self._kernel_vfat_lookup()
        write(os.path.join(self.src, "Photo.jpg"), "majuscule")
        write(os.path.join(self.src, "photo.jpg"), "minuscule")
        j = self.copy(["Photo.jpg", "photo.jpg"])
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(j.result.errors, [])
        self.assertEqual(sorted(open(os.path.join(self.key, n)).read() for n in os.listdir(self.key)),
                         ["majuscule", "minuscule"])

    def test_existing_name_in_other_case_is_a_conflict(self):
        """« PHOTO.JPG » déjà sur la clé, on copie « photo.jpg » : c'est un conflit (question), pas
        un écrasement silencieux ni une erreur."""
        self._kernel_vfat_lookup()
        write(os.path.join(self.key, "PHOTO.JPG"), "ancien")
        write(os.path.join(self.src, "photo.jpg"), "nouveau")
        seen = []

        def asker(c):
            seen.append(os.path.basename(c.dst))
            return ("skip", True)
        j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, "photo.jpg")], self.key,
                                                 asker)).run_sync()
        self.assertEqual(seen, ["PHOTO.JPG"])
        self.assertEqual(tree(self.key), {"PHOTO.JPG": b"ancien"})
        j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, "photo.jpg")], self.key,
                                                 ask("rename"))).run_sync()
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(sorted(tree(self.key).values()), [b"ancien", b"nouveau"])

    def test_extract_name_in_other_case(self):
        """« PHOTO.JPG » déjà sur la clé, « photo.jpg » dans l'archive : l'extraction échouait (« Le fichier existe »)."""
        import zipfile

        from odysseus.backend import archive
        self._kernel_vfat_lookup()
        with zipfile.ZipFile(self.d + "/lot.zip", "w") as z:
            z.writestr("photo.jpg", "nouveau")
        both, left = {"PHOTO.JPG": b"ancien", "photo (2).jpg": b"nouveau"}, {"PHOTO.JPG": b"ancien"}
        with mock.patch.object(fileops, "_retire", lambda _place: False):
            for mode, answer, wanted in (("ask", "replace", {"PHOTO.JPG": b"nouveau"}), ("ask", "rename", both),
                                         ("ask", "skip", left), ("overwrite", "", {"PHOTO.JPG": b"nouveau"}),
                                         ("rename", "", both), ("skip", "", left),
                                         ("rename_existing", "", {"photo (2).jpg": b"ancien", "photo.jpg": b"nouveau"})):
                with self.subTest(mode + " " + answer):
                    there, seen = os.path.join(self.key, mode + answer), []
                    write(os.path.join(there, "PHOTO.JPG"), "ancien")

                    def asker(c):
                        seen.append(os.path.basename(c.dst))
                        return answer, False
                    o = archive.ExtractOptions(dest=there, subfolder="never", overwrite=mode, ask=asker)
                    j = Job("x", lambda j: archive.extract(j, self.d + "/lot.zip", o)).run_sync()
                    self.assertEqual((j.state, j.error, tree(there)), ("done", "", wanted))
                    self.assertEqual(seen, ["PHOTO.JPG"] if mode == "ask" else [])

    def test_extract_into_folder_in_other_case(self):
        """« PROJET » sur la clé, « projet.zip » : un dossier neuf « projet (2) », pas un échec ni un mélange."""
        import zipfile

        from odysseus.backend import archive
        self._kernel_vfat_lookup()
        with zipfile.ZipFile(self.d + "/projet.zip", "w") as z:
            z.writestr("a.txt", "A")
            z.writestr("b.txt", "B")
        for sub in ("smart", "always"):
            for mode in ("rename", "overwrite"):
                with self.subTest(sub + " " + mode):
                    there = os.path.join(self.key, sub + mode)
                    write(os.path.join(there, "PROJET", "ancien.txt"), "ancien")
                    o = archive.ExtractOptions(dest=there, subfolder=sub, overwrite=mode)
                    j = Job("x", lambda j: archive.extract(j, self.d + "/projet.zip", o)).run_sync()
                    self.assertEqual((j.state, j.error, sorted(os.listdir(there)), os.listdir(there + "/PROJET")),
                                     ("done", "", ["PROJET", "projet (2)"], ["ancien.txt"]))

    def test_rename_case_only_with_case_sensitive_lookup(self):
        self._kernel_vfat_lookup()
        write(os.path.join(self.key, "photo.jpg"), "x")
        fileops.rename(os.path.join(self.key, "photo.jpg"), "Photo.jpg")
        self.assertEqual(os.listdir(self.key), ["Photo.jpg"])
        write(os.path.join(self.key, "autre.jpg"), "y")
        with self.assertRaises(Exception):
            fileops.rename(os.path.join(self.key, "autre.jpg"), "PHOTO.JPG")
        self.assertEqual(open(os.path.join(self.key, "Photo.jpg")).read(), "x")

    def test_cleaned_names_that_collide_are_renamed(self):
        """« a:b.txt » et « a_b.txt », « fin. » et « fin » : même nom une fois nettoyés."""
        for n in ("a:b.txt", "a_b.txt", "fin.", "fin"):
            write(os.path.join(self.src, "lot", n), n)
        j = self.copy(["lot"])
        self.assertEqual(j.state, "done", j.error)
        got = {n: open(os.path.join(self.key, "lot", n)).read() for n in os.listdir(os.path.join(self.key, "lot"))}
        self.assertEqual(sorted(got.values()), sorted(["a:b.txt", "a_b.txt", "fin.", "fin"]), got)
        self.assertEqual(len(got), 4)

    def test_symlink_gives_clear_error_and_move_keeps_it(self):
        write(os.path.join(self.src, "projet", "vrai.txt"), "v")
        os.symlink("vrai.txt", os.path.join(self.src, "projet", "lien"))
        j = self.copy(["projet"], move=True)
        self.assertEqual(j.state, "done", j.error)
        self.assertTrue(any("liens symboliques" in m or "symbolic" in m for _p, m in j.result.errors),
                        j.result.errors)
        self.assertEqual(open(os.path.join(self.key, "projet", "vrai.txt")).read(), "v")
        # le lien n'a pas pu être copié : il reste à la source (et seulement lui)
        self.assertTrue(os.path.islink(os.path.join(self.src, "projet", "lien")))
        self.assertFalse(os.path.exists(os.path.join(self.src, "projet", "vrai.txt")))

    def test_file_over_4gb_refused_up_front(self):
        big = os.path.join(self.src, "film.mkv")
        with open(big, "wb") as fh:
            fh.truncate(fsinfo.FAT_MAX_FILE + 1)      # fichier creux : rien à lire
        write(os.path.join(self.src, "petit.txt"), "p")
        t = time.monotonic()
        j = self.copy(["film.mkv", "petit.txt"], move=True)
        self.assertLess(time.monotonic() - t, 5, "le refus doit venir avant la copie")
        self.assertEqual(j.state, "done", j.error)
        self.assertTrue(any("4" in m for _p, m in j.result.errors), j.result.errors)
        self.assertEqual(sorted(os.listdir(self.key)), ["petit.txt"], "fichier partiel laissé sur la clé")
        self.assertEqual(os.path.getsize(big), fsinfo.FAT_MAX_FILE + 1, "source touchée")

    def test_rename_changing_only_case(self):
        write(os.path.join(self.key, "photo.jpg"), "x")
        out = fileops.rename(os.path.join(self.key, "photo.jpg"), "Photo.jpg")
        self.assertEqual(os.listdir(self.key), ["Photo.jpg"])
        self.assertEqual(open(out).read(), "x")
        write(os.path.join(self.key, "autre.jpg"), "y")
        with self.assertRaises(Exception):
            fileops.rename(os.path.join(self.key, "autre.jpg"), "PHOTO.JPG")    # vrai conflit
        self.assertEqual(open(os.path.join(self.key, "Photo.jpg")).read(), "x")


class NtfsFuseTest(unittest.TestCase):
    """Image NTFS montée avec ntfs-3g : FUSE sans RENAME_EXCHANGE, le remplacement d'un dossier
    passe par le repli en deux renommages, sur un vrai système de fichiers. (fusefat ne convient pas
    ici : il perd le contenu d'un dossier non vide qu'on renomme.)"""

    def setUp(self):
        if not (shutil.which("mkfs.ntfs") and shutil.which("ntfs-3g") and shutil.which("fusermount")):
            self.skipTest("mkfs.ntfs / ntfs-3g indisponibles")
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        img = os.path.join(self.d, "disque.img")
        with open(img, "wb") as fh:
            fh.truncate(16 * 1024 * 1024)
        subprocess.run(["mkfs.ntfs", "-F", "-Q", img], check=True, capture_output=True)
        self.key = os.path.join(self.d, "disque")
        os.makedirs(self.key)
        r = subprocess.run(["ntfs-3g", img, self.key], capture_output=True)
        if r.returncode or not (fsinfo.fs_type(self.key) or "").startswith("fuse"):
            self.tmp.cleanup()
            self.skipTest("montage ntfs-3g impossible")
        self.src = os.path.join(self.d, "src")

    def tearDown(self):
        subprocess.run(["fusermount", "-uz", self.key], capture_output=True)      # GVfs peut être en train d'y regarder
        self.tmp.cleanup()

    def test_replace_folder_without_exchange(self):
        write(os.path.join(self.key, "docs", "vieux.txt"), "vieux")
        write(os.path.join(self.src, "docs", "sous", "neuf.txt"), "neuf")
        os.makedirs(os.path.join(self.key, "essai"))
        self.assertFalse(fileops._exchange(os.path.join(self.key, "essai"), os.path.join(self.key, "docs")))
        os.rmdir(os.path.join(self.key, "essai"))
        j = Job("x", lambda j: fileops.transfer(j, [os.path.join(self.src, "docs")], self.key,
                                                 ask("replace"))).run_sync()
        self.assertEqual(j.state, "done", j.error)
        got = {k: v for k, v in tree(self.key).items() if not k.startswith(("$", ".Trash"))}
        self.assertEqual(got, {"docs": "<dossier>", os.path.join("docs", "sous"): "<dossier>",
                               os.path.join("docs", "sous", "neuf.txt"): b"neuf"})
        # l'ancien dossier remplacé est dans la corbeille du disque, pas perdu
        trashed = [k for k in tree(self.key) if k.startswith(".Trash") and k.endswith("vieux.txt")]
        self.assertEqual(len(trashed), 1, tree(self.key))
        # repli sans échange atomique (renameat2 absent sous FUSE) : le nom visé reste valable
        write(os.path.join(self.key, "b", "vieux.txt"), "vieux")
        write(os.path.join(self.key, "nouveau", "n.txt"), "n")
        fileops._swap_into(os.path.join(self.key, "nouveau"), os.path.join(self.key, "b"))
        self.assertEqual(tree(os.path.join(self.key, "b")), {"n.txt": b"n"})
        self.assertFalse(os.path.exists(os.path.join(self.key, "nouveau")))


class FsInfoTest(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(fsinfo.safe_name('a:b?c*d"e<f>g|h\\i'), "a_b_c_d_e_f_g_h_i")
        self.assertEqual(fsinfo.safe_name("fin. . "), "fin")
        self.assertEqual(fsinfo.safe_name("..."), "_")
        self.assertEqual(fsinfo.safe_name("Été 2024 — vacances.jpg"), "Été 2024 — vacances.jpg")

    def test_removes_first(self):
        """NAS monté par le système ou par GVfs : « remplacer » y supprime l'ancien fichier avant de poser le nouveau."""
        mounts = [("/run/user/1000/gvfs", "fuse.gvfsd-fuse"), ("/mnt/nas", "cifs"), ("/mnt/vieux", "nfs4"), ("/", "ext4")]
        with mock.patch.object(fsinfo, "mounts", return_value=mounts):
            gvfs = "/run/user/1000/gvfs/"
            self.assertEqual([p for p in (gvfs + "smb-share:server=nas,share=photos/a", gvfs + "sftp:host=nas/a",
                                          gvfs + "dav:host=nas/a", gvfs + "ftp:host=nas/a", "/mnt/nas/a", "/mnt/vieux/a",
                                          "/home/tof/a") if fsinfo.removes_first(p)],
                             [gvfs + "smb-share:server=nas,share=photos/a", gvfs + "sftp:host=nas/a", "/mnt/nas/a"])

    def test_fs_type_longest_prefix(self):
        self.assertIsNotNone(fsinfo.fs_type("/"))
        pts = [p for p, _k in fsinfo.mounts()]
        self.assertEqual(pts, sorted(pts, key=len, reverse=True))
        self.assertEqual(fsinfo.fs_type("/proc/self"), "proc")

    def test_through_a_shortcut(self):
        """« ~/Vidéos » mène au NAS, « ~/Clé » à une clé : les fichiers qu'on y voit y sont. Rien n'est demandé au NAS (il
        bloquerait, éteint), et le raccourci lui-même est ici."""
        d, readlink = tempfile.mkdtemp(), os.readlink
        self.addCleanup(shutil.rmtree, d)
        for folder in "nas/Vidéos/Été", "clé", "x":
            os.makedirs(f"{d}/{folder}")
        for name, target in (("Vidéos", f"{d}/nas/Vidéos"), ("x/relatif", "../Vidéos/Été"), ("Clé", "clé"),
                             ("boucle", "boucle2"), ("boucle2", "boucle"), ("nas/dehors", d)):
            os.symlink(target, f"{d}/{name}")
        gvfs = f"{d}/gvfs"
        os.symlink(f"{gvfs}/smb-share:server=nas,share=photos", f"{d}/Photos")
        os.symlink(f"{gvfs}/google-drive:host=x", f"{d}/Drive")
        mounts = [(f"{d}/nas", "nfs4"), (f"{d}/clé", "vfat"), (gvfs, "fuse.gvfsd-fuse"), ("/", "ext4")]

        def local(path, **more):
            self.assertFalse(path.startswith((f"{d}/nas", gvfs)), path)
            return readlink(path, **more)
        with mock.patch.object(fsinfo, "mounts", return_value=mounts), mock.patch.object(os, "readlink", local):
            for path in "Vidéos/a", "Vidéos/", "x/relatif/a/b", "nas/a", "nas/dehors/x":
                self.assertEqual((fsinfo.trust(f"{d}/{path}"), fsinfo.mount_point(f"{d}/{path}")),
                                 ("network", f"{d}/nas"), path)
            for path in "Vidéos", "x/relatif", "Photos":              # le raccourci : ici ; où il mène : sur le réseau
                self.assertEqual((fsinfo.trust(f"{d}/{path}"), fsinfo.is_network(f"{d}/{path}")), ("firm", True), path)
            for path in "boucle", "boucle/x", "absent/x", "x", "":
                self.assertEqual((fsinfo.trust(f"{d}/{path}"), fsinfo.is_network(f"{d}/{path}")), ("firm", False), path)
            self.assertEqual([fsinfo.is_fat(f"{d}/Clé/a"), fsinfo.is_fat(f"{d}/Clé")], [True, False])
            self.assertEqual([fsinfo.is_samba(f"{d}/Photos/a"), fsinfo.answers_late(f"{d}/Photos/a")], [True, False])
            # renommé ou remplacé à l'instant : ce qu'on retient de ses dossiers ne vaut pas pour lui
            for name in "neuf", "x/relatif", "clé":
                with self.subTest(name):
                    fsinfo.is_network(f"{d}/{name}")
                    if os.path.lexists(f"{d}/{name}"):
                        os.rename(f"{d}/{name}", f"{d}/x/ancien-{os.path.basename(name)}")
                    self.assertEqual([fsinfo.is_network(f"{d}/{name}"), fsinfo.trust(f"{d}/{name}/a") == "network"],
                                     [False, False])
                    os.symlink(f"{d}/nas/Vidéos", f"{d}/{name}")
                    self.assertEqual([fsinfo.trust(f"{d}/{name}/a"), fsinfo.is_network(f"{d}/{name}")], ["network", True])
            self.assertEqual(fsinfo.volume_key(f"{d}/Photos/"), f"{gvfs}/smb-share:server=nas,share=photos")
            # le raccourci vers Drive, déplacé, n'emporte pas ce qui est là-bas
            self.assertEqual([n for n in ("Drive", "Drive/", "Drive/x", "Photos/") if fsinfo.is_gio_only(f"{d}/{n}")],
                             ["Drive/", "Drive/x"])
            self.assertEqual(fsinfo.by_uri(f"{d}/Drive"), f"{d}/Drive")

    @unittest.skipUnless(shutil.which("sshfs") and os.path.exists("/usr/lib/openssh/sftp-server"), "sshfs")
    def test_sshfs_is_asked_again(self):
        """Dossier distant monté par sshfs : il garde ses réponses vingt secondes ; ce qu'un collègue y enregistre
        entre-temps se voit quand même."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for folder in "serveur", "ici":
            os.mkdir(f"{d}/{folder}")
        write(f"{d}/ssh", "#!/bin/sh\nexec /usr/lib/openssh/sftp-server\n")
        os.chmod(f"{d}/ssh", 0o755)
        mounted = subprocess.run(["sshfs", "-o", f"ssh_command={d}/ssh", f"moi@serveur:{d}/serveur", f"{d}/ici"],
                                 capture_output=True, timeout=20)
        if mounted.returncode:
            self.skipTest("montage sshfs impossible")
        self.addCleanup(subprocess.run, ["fusermount", "-uz", f"{d}/ici"])
        doc = f"{d}/ici/doc"
        write(f"{d}/serveur/doc", "avant")
        before = fileops._state(doc, fsinfo.trust(doc))
        write(f"{d}/serveur/doc", "enregistré depuis")
        self.assertEqual(os.lstat(doc).st_size, before[1])                 # voilà ce qu'il répond de lui-même
        self.assertNotEqual(fileops._state(doc, fsinfo.trust(doc)), before)

    def test_every_folder_is_asked_again(self):
        """En NFS, un dossier rangé ailleurs par un collègue garde son numéro : tous ceux du chemin sont redemandés, de
        haut en bas, sinon l'on vide l'ancien « E » à sa nouvelle place, au lieu du nouveau (vu sur un vrai NFS)."""
        for kind, folders in ("nfs4", ["/mnt/nas/", "/mnt/nas/U", "/mnt/nas/U/E"]), ("cifs", []), ("ext4", None):
            with mock.patch.object(fsinfo, "mounts", return_value=[("/mnt/nas", kind), ("/", "ext4")]), \
                    mock.patch.object(fsinfo, "_asked", ("", 0.0)), \
                    mock.patch.object(fsinfo, "full_stat", return_value=None) as stat:
                for name in "P", "Q":                      # une fois par rafale
                    fsinfo.ask_server(f"/mnt/nas/U/E/{name}")
                want = [] if folders is None else [*folders, "/mnt/nas/U/E/P", "/mnt/nas/U/E/Q"]
                self.assertEqual([c.args[0] for c in stat.call_args_list], want, kind)

    def test_folder_read_to_check_a_file(self):
        """NFS : le nom d'un fichier se vérifie en lisant son dossier (`ask_server`). Une fois pour mille fichiers, encore s'il a
        changé, tout de suite après une question ou un outil ; et rien n'est ouvert de façon que le serveur nous le confie."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for i in range(50):
            write(f"{d}/{i}", "x")
        reads, scandir, opened, clock = [], os.scandir, os.open, [1000.0]

        def looked(count: int, later: float = 0) -> int:
            clock[0] += later
            reads.clear()
            for i in range(count):
                fsinfo.ask_server(f"{d}/{i}")
            return len(reads)

        def direct(path, flags, *more, **at):
            self.assertTrue(flags & os.O_DIRECT, path)
            return opened(path, flags, *more, **at)
        with mock.patch.object(fsinfo, "mounts", return_value=[(d, "nfs4"), ("/", "ext4")]), \
                mock.patch.object(os, "scandir", lambda p=".": reads.append(p) or scandir(p)), \
                mock.patch.object(fsinfo, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
                mock.patch.dict(fsinfo._listed, clear=True), mock.patch.object(fsinfo, "_doubt", 0.0):
            self.assertEqual(looked(50), 1)
            self.assertEqual(looked(50, later=5), 0, "le dossier n'a pas changé")
            os.remove(f"{d}/49")
            self.assertEqual(looked(49), 0, "la rafale continue")
            fsinfo.look_again(listed=False)
            self.assertEqual(looked(49), 0, "un lot de fichiers à nous : la rafale continue")
            self.assertEqual(looked(49, later=0.2), 1)
            os.remove(f"{d}/48")
            clock[0] += 0.01
            fsinfo.look_again()
            self.assertEqual(looked(48), 1, "une question vient de rester ouverte")
            with mock.patch.object(os, "scandir", lambda p: clock.append(clock.pop() + 1) or reads.append(p) or scandir(p)):
                reads.clear()                              # dix mille fichiers : une seconde pour le lire
                for i in range(40):                        # un outil, qui vérifie chacun de ceux qu'il réécrit
                    write(f"{d}/{i}.neuf", "x")
                    clock[0] += 0.1
                    fsinfo.look_again()
                    fsinfo.ask_server(f"{d}/{i}")
                self.assertLess(len(reads), 5)
            write(f"{d}/neuf", "x")                        # à nous, posé depuis : relu
            fsinfo.ask_server(f"{d}/neuf")
            os.rename(f"{d}/neuf", f"{d}/0")
            fsinfo.ask_server(f"{d}/0")
            with mock.patch.object(os, "open", direct), fsinfo.reading(f"{d}/1") as f:
                self.assertEqual((f.read(), fcntl.fcntl(f.fileno(), fcntl.F_GETFL) & os.O_DIRECT), (b"x", 0))
            numbers = {**fsinfo._listed[d][4], "2": 1}     # un noyau qui n'en démord pas, dossier lu ou non
            fsinfo._listed[d] = (*fsinfo._listed[d][:4], numbers)
            with mock.patch.object(os, "scandir", lambda _p: contextlib.nullcontext([SimpleNamespace(name="2", inode=lambda: 1)])):
                with self.assertRaises(OSError) as caught:
                    fsinfo.ask_server(f"{d}/2")
            self.assertEqual(caught.exception.errno, errno.ESTALE)


class AuditFileopsTest(unittest.TestCase):
    """Trouvailles de l'audit (novembre 2026)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_short_write_is_completed(self):
        """Écriture courte (support presque plein) : le reste du bloc est écrit, jamais un fichier
        troué « déplacé » dont l'original est supprimé."""
        data = os.urandom(3 << 20)
        src = os.path.join(self.d, "a", "gros.bin")
        write(src, data)
        dest = os.path.join(self.d, "b")
        os.makedirs(dest)
        real_write = os.write
        state = {"short": True}

        def short_write(fd, buf):
            if state["short"] and len(buf) > 4096:
                state["short"] = False
                return real_write(fd, bytes(buf[: len(buf) // 3]))
            return real_write(fd, buf)
        no_cfr = mock.patch("os.copy_file_range", side_effect=OSError(18, "EXDEV"))
        real_rename = fileops._rename_new

        def exdev(a, b):       # autre disque : copie par blocs
            if os.path.abspath(a) == src:
                raise OSError(18, "EXDEV")
            return real_rename(a, b)
        with no_cfr, mock.patch("os.write", short_write), mock.patch.object(fileops, "_rename_new", exdev):
            run(lambda j: fileops.transfer(j, [src], dest, ask("skip"), move=True))
        self.assertFalse(state["short"], "l'écriture courte n'a pas été simulée")
        self.assertEqual(open(os.path.join(dest, "gros.bin"), "rb").read(), data)

    def test_partial_move_undoes_as_move(self):
        """Dossier en partie déplacé (un fichier spécial reste) : l'annulation ramène les fichiers
        déplacés, elle ne les met pas à la corbeille comme une copie."""
        src = os.path.join(self.d, "src", "Photos")
        for i in range(3):
            write(os.path.join(src, f"img{i}.jpg"), b"precieux %d" % i)
        os.mkfifo(os.path.join(src, "tube"))
        dest = os.path.join(self.d, "dest")
        os.makedirs(dest)
        import errno as _errno
        real_rename = fileops._rename_new

        def exdev(a, b):       # comme deux disques (ou un montage bind) : copie puis suppression
            if os.path.abspath(a) == src:
                raise OSError(_errno.EXDEV, "EXDEV")
            return real_rename(a, b)
        with mock.patch.object(fileops, "_rename_new", exdev):
            j = Job("t", lambda j: fileops.transfer(j, [src], dest, ask("skip"), move=True)).run_sync()
        res = j.result
        moved = sorted(os.path.basename(s) for s, _d in res.new_moves)
        self.assertEqual(moved, ["img0.jpg", "img1.jpg", "img2.jpg"], res.new_moves)
        for s, d in res.new_moves:
            fileops.move_new(d, s)
        self.assertEqual(sorted(os.listdir(src)), ["img0.jpg", "img1.jpg", "img2.jpg", "tube"])

    def test_concurrent_new_folders_do_not_merge(self):
        """Deux copies en même temps de dossiers du même nom : la seconde repose le conflit au lieu de
        fusionner en silence (annuler l'une jetait les fichiers de l'autre)."""
        dest = os.path.join(self.d, "dest")
        os.makedirs(dest)
        srcs = []
        for w in ("un", "deux"):
            write(os.path.join(self.d, w, "Photos", w + ".jpg"), w.encode())
            srcs.append(os.path.join(self.d, w, "Photos"))
        target = os.path.join(dest, "Photos")
        real, seen, barrier, asked = os.path.lexists, {}, threading.Barrier(2, timeout=5), []

        def lexists(p):
            if os.fspath(p) != target:
                return real(p)
            me = threading.get_ident()
            seen[me] = seen.get(me, 0) + 1
            if seen[me] == 1:
                barrier.wait()
                return False
            return real(p)

        def go(s):
            Job("t", lambda j: fileops.transfer(
                j, [s], dest, lambda c: (asked.append(c), ("rename", False))[1])).run_sync()
        with mock.patch("os.path.lexists", lexists):
            ts = [threading.Thread(target=go, args=(s,)) for s in srcs]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(sorted(os.listdir(dest)), ["Photos", "Photos (2)"])
        self.assertEqual(len(os.listdir(target)), 1)
        self.assertEqual(len(asked), 1)

    def test_move_new_other_disk_never_truncates(self):
        """Annuler un déplacement vers un autre disque, disque plein : rien sous le vrai nom, l'élément
        reste où il est (avant : shutil.move laissait un fichier tronqué sous le vrai nom)."""
        import errno as _errno
        src = os.path.join(self.d, "video.mkv")
        write(src, os.urandom(1 << 20))
        dst = os.path.join(self.d, "cle", "video.mkv")
        os.makedirs(os.path.dirname(dst))

        def exdev(a, b):
            raise OSError(_errno.EXDEV, "EXDEV")

        def full(_copier, a, b, _stat):
            with open(b, "wb") as f:
                f.write(b"x" * 1000)
            raise OSError(_errno.ENOSPC, "ENOSPC")
        with mock.patch.object(fileops, "_rename_new", exdev), mock.patch.object(fileops._Copier, "copy_file", full):
            with self.assertRaisesRegex(OSError, "ENOSPC"):
                fileops.move_new(src, dst)
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual(os.listdir(os.path.dirname(dst)), [])
        self.assertTrue(os.path.exists(src))


class Audit2FileopsTest(unittest.TestCase):
    """Second audit (novembre 2026) : régressions des corrections précédentes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)        # après le démontage (les nettoyages vont à rebours)

    def test_growing_and_proc_files_copy(self):
        """Un fichier qui grossit pendant la copie (journal) ou un fichier de /proc (taille 0 annoncée) :
        copiés tels qu'ils étaient lus, pas refusés comme « copie incomplète »."""
        log = os.path.join(self.d, "src", "app.log")
        write(log, b"ligne\n" * 1000)
        real_read = fileops.os.copy_file_range if hasattr(os, "copy_file_range") else None
        dest = os.path.join(self.d, "dest")
        os.makedirs(dest)
        grown = {"done": False}

        def cfr(fin, fout, count, *a):
            n = real_read(fin, fout, count, *a)
            if not grown["done"]:
                grown["done"] = True
                with open(log, "ab") as fh:          # l'application écrit encore pendant la copie
                    fh.write(b"encore\n" * 100)
            return n
        if real_read is not None:
            with mock.patch("os.copy_file_range", cfr):
                run(lambda j: fileops.transfer(j, [log], dest, ask("skip")))
            self.assertTrue(os.path.exists(os.path.join(dest, "app.log")))
        run(lambda j: fileops.transfer(j, ["/proc/self/status"], dest, ask("skip")))
        self.assertGreater(os.path.getsize(os.path.join(dest, "status")), 0)

    def _bind(self, src, mnt):
        os.makedirs(mnt, exist_ok=True)
        if subprocess.run(["mount", "--bind", src, mnt], capture_output=True).returncode != 0:
            self.skipTest("mount --bind impossible ici")
        self.addCleanup(lambda: subprocess.run(["umount", mnt], capture_output=True))

    def test_bind_mount_move_into_itself_refused(self):
        real = os.path.join(self.d, "real")
        write(os.path.join(real, "proj", "inner", "f.txt"), b"x")
        mnt = os.path.join(self.d, "vue")
        self._bind(real, mnt)
        j = Job("t", lambda j: fileops.transfer(j, [os.path.join(real, "proj")],
                                                os.path.join(mnt, "proj", "inner"), ask("skip"), move=True)).run_sync()
        self.assertNotEqual(j.state, "done")
        self.assertEqual(os.listdir(os.path.join(real, "proj", "inner")), ["f.txt"])

    def test_bind_mount_merge_onto_itself_keeps_data(self):
        """Fusionner puis remplacer un dossier avec lui-même vu par un montage « bind » : rien n'est perdu."""
        real = os.path.join(self.d, "real")
        write(os.path.join(real, "garde", "g.txt"), b"precieux")
        mnt = os.path.join(self.d, "vue")
        self._bind(real, mnt)
        answers = iter([("merge", False), ("replace", True)])
        Job("t", lambda j: fileops.transfer(j, [os.path.join(real, "garde")], mnt,
                                            lambda c: next(answers, ("replace", True)), move=True)).run_sync()
        self.assertEqual(open(os.path.join(real, "garde", "g.txt"), "rb").read(), b"precieux")


if __name__ == "__main__":
    unittest.main()


class SlowDeviceCopyTest(unittest.TestCase):
    """Clé USB / téléphone (retour de Tof, 1.8.6) : vers une clé, la barre allait à 96 % d'un coup puis
    restait bloquée, et « Annuler » finissait par copier quand même ; vers un téléphone en recovery (MTP),
    « Erreur d'entrée/sortie » à la fin (renommage du nom caché refusé)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.big = os.path.join(self.d, "src", "rom.zip")
        os.makedirs(os.path.dirname(self.big))
        with open(self.big, "wb") as fh:
            fh.write(os.urandom(1 << 20) * 40)          # 40 Mo : plusieurs blocs de 8 Mo
        self.dest = os.path.join(self.d, "cle")
        os.makedirs(self.dest)

    def _patch(self, name, value):
        real = getattr(fsinfo, name)
        setattr(fsinfo, name, value)
        self.addCleanup(setattr, fsinfo, name, real)

    def test_stream_copies_at_device_pace(self):
        self._patch("is_removable_or_slow", lambda _p: True)
        calls = []
        real = fileops._flush_range
        fileops._flush_range = lambda *a: (calls.append(a), real(*a))[1]
        self.addCleanup(setattr, fileops, "_flush_range", real)
        run(lambda j: fileops.transfer(j, [self.big], self.dest, ask("cancel")))
        self.assertEqual(digest(os.path.join(self.dest, "rom.zip")), digest(self.big))
        self.assertGreaterEqual(len(calls), 5, "chaque bloc doit partir vers le support")
        self.assertEqual(os.listdir(self.dest), ["rom.zip"])

    def test_cancel_during_final_flush_places_nothing(self):
        """Annulé pendant la mise sur disque du dernier bloc : rien n'est posé (avant, le renommage passait)."""
        self._patch("is_removable_or_slow", lambda _p: True)
        holder = {}
        real = fileops.os.fdatasync

        def slow_sync(fd):
            holder["job"].cancel()                       # l'utilisateur annule pendant que la clé écrit
            return real(fd)
        fileops.os.fdatasync = slow_sync
        self.addCleanup(setattr, fileops.os, "fdatasync", real)
        j = Job("test", lambda j: fileops.transfer(j, [self.big], self.dest, ask("cancel")))
        holder["job"] = j
        j.run_sync()
        self.assertEqual(j.state, "cancelled")
        self.assertEqual(os.listdir(self.dest), [], "ni fichier posé ni nom caché laissé")

    def test_gvfs_device_sends_directly(self):
        """Téléphone / appareil photo : copie par GIO sous le vrai nom, sans nom caché ni renommage."""
        self._patch("copies_by_gio", lambda _p: True)
        real = fileops._rename_new

        def no_rename(*_a):
            raise OSError(5, "Erreur d'entrée/sortie")    # ce que répond le MTP d'un recovery
        fileops._rename_new = no_rename
        self.addCleanup(setattr, fileops, "_rename_new", real)
        res = run(lambda j: fileops.transfer(j, [os.path.dirname(self.big)], self.dest, ask("cancel")))
        self.assertEqual(digest(os.path.join(self.dest, "src", "rom.zip")), digest(self.big))
        self.assertEqual(sorted(os.listdir(os.path.join(self.dest, "src"))), ["rom.zip"])
        self.assertFalse(res.errors)
        # remplacer : GIO écrase, comme Nautilus
        with open(self.big, "ab") as fh:
            fh.write(b"v2")
        run(lambda j: fileops.transfer(j, [self.big], os.path.join(self.dest, "src"), ask("replace")))
        self.assertEqual(digest(os.path.join(self.dest, "src", "rom.zip")), digest(self.big))

    def test_webdav_paths_copy_by_gio(self):
        """Nextcloud / Murena (comptes en ligne de GNOME, montés en dav:) : copie par GIO comme les téléphones.
        Banc wsgidav + gvfsd-fuse à 30 ms : 20 petits fichiers en 19 s par FUSE, 3,7 s par GIO."""
        self._patch("mounts", lambda: [("/run/user/1000/gvfs", "fuse.gvfsd-fuse"), ("/", "ext4")])
        base = "/run/user/1000/gvfs/"
        for share, gio, device in (("dav:host=cloud.example,ssl=true,user=tof,prefix=%2Fremote.php", True, False),
                                   ("davs:host=cloud.example", True, False), ("mtp:host=Pixel", True, True),
                                   ("smb-share:server=nas,share=photos", False, False), ("sftp:host=x", False, False)):
            self.assertEqual(fsinfo.copies_by_gio(base + share + "/Photos"), gio, share)
            self.assertEqual(fsinfo.is_gvfs_device(base + share + "/Photos"), device, share)
        self.assertFalse(fsinfo.copies_by_gio("/home/tof/gvfs/dav:host=x/a"))     # pas sous gvfsd-fuse

    def test_fresh_folder_skips_per_file_checks(self):
        """Dans un dossier qu'on vient de créer (en exclusif), aucun nom n'est vérifié un par un : sur WebDAV
        par FUSE, chaque vérification est une requête au serveur."""
        src = os.path.join(self.d, "lot")
        os.makedirs(src)
        for i in range(5):
            with open(os.path.join(src, f"f{i}.txt"), "w") as fh:
                fh.write(str(i))
        checked = []
        real = os.path.lexists

        def lexists(p):
            checked.append(p)
            return real(p)
        self._patch("copies_by_gio", lambda _p: True)
        with mock.patch("os.path.lexists", lexists):
            run(lambda j: fileops.transfer(j, [src], self.dest, ask("cancel")))
        inside = [p for p in checked if p.startswith(os.path.join(self.dest, "lot") + os.sep)
                  and not os.path.basename(p).startswith(".")]
        self.assertEqual(inside, [])
        self.assertEqual(sorted(os.listdir(os.path.join(self.dest, "lot"))), [f"f{i}.txt" for i in range(5)])

    def test_fresh_folder_race_still_asks(self):
        """Un fichier apparu dans le dossier juste créé (autre copie lancée en même temps) n'est pas écrasé :
        la création exclusive refuse le nom et la question est posée, par FUSE comme par GIO."""
        src = os.path.join(self.d, "lot")
        os.makedirs(src)
        with open(os.path.join(src, "a.txt"), "w") as fh:
            fh.write("nouveau")
        for gio in (False, True):
            dest = os.path.join(self.d, f"dest-{gio}")
            os.makedirs(dest)
            real_mkdir = os.mkdir

            def mkdir(p, *a, **k):
                real_mkdir(p, *a, **k)
                if p == os.path.join(dest, "lot"):
                    with open(os.path.join(p, "a.txt"), "w") as fh:
                        fh.write("précieux")
            asked = []
            with mock.patch("os.mkdir", mkdir), mock.patch.object(fsinfo, "copies_by_gio", lambda _p, g=gio: g):
                run(lambda j: fileops.transfer(j, [src], dest, lambda c: (asked.append(c), ("skip", True))[1]))
            with open(os.path.join(dest, "lot", "a.txt")) as fh:
                self.assertEqual(fh.read(), "précieux", f"gio={gio}")
            self.assertEqual(len(asked), 1, f"gio={gio}")

    def test_gio_source_gone_keeps_concurrent_file(self):
        """La source disparaît après le stat. GIO échoue avant de créer le fichier de destination."""
        self._patch("copies_by_gio", lambda _p: True)
        src = os.path.join(self.d, "lot")
        os.mkdir(src)
        with open(os.path.join(src, "a.txt"), "w") as fh:
            fh.write("source")
        real = fileops._Copier._gio_copy

        def concurrent(copier, source, dest, overwrite=False):
            with open(dest, "x") as fh:
                fh.write("précieux")
            os.rename(source, source + ".déplacé")
            return real(copier, source, dest, overwrite=overwrite)

        with mock.patch.object(fileops._Copier, "_gio_copy", concurrent):
            res = run(lambda j: fileops.transfer(j, [src], self.dest, ask("cancel")))
        self.assertTrue(res.errors)
        dest = os.path.join(self.dest, "lot", "a.txt")
        self.assertTrue(os.path.isfile(dest), "l’échec de la copie a effacé le fichier concurrent")
        with open(dest) as fh:
            self.assertEqual(fh.read(), "précieux")

    def cancel_after(self, sent: int) -> int:
        """Annule après `sent` octets, comme GVfs les annonce à un téléphone : par blocs (GIO, en local, ne dit rien avant
        la fin). Renvoie ce qui est parti."""
        self._patch("copies_by_gio", lambda _p: True)
        done = []

        def copy(src, target, _flags, cancel, progress, _data=None):
            with open(src.get_path(), "rb") as a, open(target.get_path(), "wb") as b:
                while block := a.read(8 << 20):
                    b.write(block)
                    done.append(len(block))
                    if sum(done) >= sent:
                        j.cancel()
                    progress(sum(done), 40 << 20)
                    if cancel.is_cancelled():
                        raise GLib.Error.new_literal(Gio.io_error_quark(), "coupé", Gio.IOErrorEnum.CANCELLED)
        j = Job("test", lambda j: fileops.transfer(j, [self.big], self.dest, ask("cancel")))
        with mock.patch.object(Gio.File, "copy", copy):
            j.run_sync()
        self.assertEqual(j.state, "cancelled")
        return sum(done)

    def test_gvfs_device_cancel_leaves_nothing(self):
        self.assertEqual(self.cancel_after(8 << 20), 8 << 20, "coupé tout de suite")
        self.assertEqual(os.listdir(self.dest), [], "envoi interrompu : rien sur l'appareil")

    def test_cancel_once_everything_is_sent(self):
        """Tout est parti, l'appareil finit de l'écrire : le couper là laissait un fichier complet dont on ne savait rien.
        Il arrive ; une copie le garde, comme ceux d'avant (un déplacement le retire)."""
        self.cancel_after(40 << 20)
        self.assertEqual(os.path.getsize(os.path.join(self.dest, "rom.zip")), 40 << 20)
