"""Audit de novembre 2026 (annuler / rétablir) : vraie classe FileActions sans interface, opérations
synchrones, HOME jetable. La corbeille par URI (trash:///) demande GVfs : lancer sous dbus-run-session,
gvfsd est démarré ici sur le HOME jetable (sans bus, les tests qui en dépendent sont sautés).

    dbus-run-session -- python3.12 -m unittest tests.test_undo_audit   (lance ce fichier à part)
"""

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

BASE = tempfile.mkdtemp(prefix="odysseus-undo-")
HOME = os.path.join(BASE, "home")
os.makedirs(HOME)
os.environ["HOME"] = HOME
os.environ["XDG_DATA_HOME"] = os.path.join(HOME, ".local/share")
os.environ["XDG_CONFIG_HOME"] = os.path.join(HOME, ".config")
os.environ["XDG_CACHE_HOME"] = os.path.join(HOME, ".cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib  # noqa: E402

from odysseus.backend import batchrename, fileops, folder_colors, folder_columns, folder_prefs, folder_sort  # noqa: E402
from odysseus.backend import fsinfo, trashwatch  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402
from odysseus.i18n import tr  # noqa: E402
from odysseus.ui import actions_files as af  # noqa: E402

GVFSD = DOCK = None
LOG: list = []


def setUpModule():
    """ODYSSEUS_DOCK=1 : la corbeille est surveillée, comme par le dock de GNOME. GVfs la suit alors par inotify, au lieu
    de la relire à chaque question si sa date a changé : deux façons de se tromper différentes."""
    global GVFSD, DOCK
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists("/usr/libexec/gvfsd"):
        GVFSD = subprocess.Popen(["/usr/libexec/gvfsd"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)
        if os.environ.get("ODYSSEUS_DOCK"):
            os.makedirs(os.environ["XDG_DATA_HOME"], exist_ok=True)      # sinon GVfs ne voit jamais la corbeille naître
            DOCK = subprocess.Popen(["gio", "monitor", "-d", "trash:///"], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            time.sleep(1.0)
    trashwatch.restart_gvfs_trash = lambda: False       # d'autres essais en ont un aussi ; et aucun ne doit y compter


def tearDownModule():
    for program in filter(None, (DOCK, GVFSD)):
        program.terminate()
    shutil.rmtree(BASE, ignore_errors=True)


def gvfs() -> bool:
    return GVFSD is not None and GVFSD.poll() is None


def restart_ours() -> bool:
    """`restart_gvfs_trash`, celui de ces essais seulement."""
    return subprocess.run(["pkill", "-P", str(GVFSD.pid), "-x", "gvfsd-trash"]).returncode == 0


class _Mgr:
    def __init__(self):
        self.current = None
        self.cancel_after = None        # annule le job au N-ième déplacement (voir test_cancel)

    def submit(self, title, func, done):
        j = Job(title, func)
        self.current = j
        j.run_sync()
        LOG.append(("job", j.state, j.error))
        done(j)
        return j


class _Sidebar:
    def refresh_trash_count(self):
        pass


class Win(af.FileActions):
    def __init__(self, answer="replace"):
        self.undo_stack, self.redo_stack = [], []
        self.sidebar = _Sidebar()
        self.answer = answer
        self.pane = None

    def lookup_action(self, name):
        return None

    def all_panes(self):
        return []

    def _watch_progress(self, job):
        pass

    def _ask_conflict(self, c):
        return (self.answer, True)


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(data)


def read(path):
    try:
        with open(path, errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def real_disk(case, where) -> bool:
    """Un vrai disque (ext4, vide) monté en where jusqu'à la fin du test. False là où ce n'est pas permis."""
    os.mkdir(where)
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    try:
        for cmd in (["truncate", "-s", "16M", f"{where}.img"], ["mkfs.ext4", "-q", f"{where}.img"],
                    ["mount", "-o", "loop", f"{where}.img", where]):
            subprocess.run(cmd, check=True, **quiet)
    except (OSError, subprocess.CalledProcessError):
        return False
    case.addCleanup(subprocess.run, ["umount", "-l", where], **quiet)
    return True


class UndoAuditTest(unittest.TestCase):
    def setUp(self):
        self.mgr = _Mgr()
        self._saved = (af.manager, af.toast, af.alert, af.finished_toast)
        af.manager = self.mgr
        af.toast = lambda win, msg, *a, **k: LOG.append(("toast", msg))
        af.alert = lambda win, title, text="", **k: LOG.append(("alert", title, text))
        af.finished_toast = lambda win, job, msg: LOG.append(("finished", job.state))
        LOG.clear()
        self.d = tempfile.mkdtemp(dir=HOME)          # même disque que la corbeille de HOME

    def tearDown(self):
        af.manager, af.toast, af.alert, af.finished_toast = self._saved

    def test_replace_then_undo_puts_original_back(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        src, dst = f"{self.d}/src", f"{self.d}/dst"
        write(f"{src}/a.txt", "NOUVEAU")
        write(f"{dst}/a.txt", "PRÉCIEUX")
        w = Win("replace")
        w.run_transfer([f"{src}/a.txt"], dst)
        self.assertEqual(read(f"{dst}/a.txt"), "NOUVEAU")
        w.undo()
        self.assertEqual(read(f"{dst}/a.txt"), "PRÉCIEUX")          # avant : fichier absent, perdu
        # déplacement avec remplacement
        write(f"{src}/b.txt", "NOUVEAU-B")
        write(f"{dst}/b.txt", "PRÉCIEUX-B")
        w.run_transfer([f"{src}/b.txt"], dst, move=True)
        w.undo()
        self.assertEqual(read(f"{src}/b.txt"), "NOUVEAU-B")
        self.assertEqual(read(f"{dst}/b.txt"), "PRÉCIEUX-B")
        self.assertEqual(w.redo_stack, [])                          # un remplacement ne se rejoue pas

    def test_undo_trash_restores_our_item_not_a_namesake(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        a, b = Win(), Win()
        write(f"{self.d}/rapport.txt", "A")
        a._trash_paths([f"{self.d}/rapport.txt"])
        write(f"{self.d}/rapport.txt", "B")
        b._trash_paths([f"{self.d}/rapport.txt"])
        a.undo()                                    # avant : remettait celui de B (le plus récent)
        self.assertEqual(read(f"{self.d}/rapport.txt"), "A")

    def test_undo_trash_of_a_link_and_what_it_leads_to(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w = Win()
        write(f"{self.d}/Privé/document", "d")
        os.symlink("Privé", f"{self.d}/Alias")
        w._trash_paths([f"{self.d}/Alias", f"{self.d}/Alias/document"])
        self.assertEqual((os.listdir(self.d), os.listdir(f"{self.d}/Privé")), (["Privé"], []))
        w.undo()
        self.assertTrue(os.path.islink(f"{self.d}/Alias"))
        self.assertEqual(read(f"{self.d}/Alias/document"), "d")

    def test_undo_replace_of_twins(self):
        """« Remplacer » des homonymes mis ensemble au même endroit, ou un dossier dont un élément est choisi aussi :
        chacun revient exactement où il était (avant : reste du dossier laissé à destination ou dans la corbeille ; et,
        le dossier d'abord, c'est l'homonyme du NOUVEAU dossier qui partait à la place de l'élément choisi)."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")

        def tree():
            return {f"{d}/{n}": read(f"{d}/{n}") for d, ds, fs in os.walk(self.d) for n in ds + fs}
        for folders, sources, dest in (("replace", ["A/x", "B/x", "C/x"], "D"), ("merge", ["A/P", "B/P", "C/P"], "vide"),
                                       ("replace", ["A/P", "B/P", "C/P"], "D"), ("replace", ["D/P/x", "A/P"], "D"),
                                       ("replace", ["Lien/x", "A/P"], "D"), ("merge", ["A/P", "B/P/x", "B/P"], "D"),
                                       ("replace", ["A/P", "D/P/x"], "D"), ("merge", ["A/P", "Lien/x"], "D")):
            for move in (True, False):
                with self.subTest(folders=folders, sources=sources, dest=dest, move=move):
                    shutil.rmtree(self.d)
                    for p in ("A/x", "B/x", "C/x", "D/x", "A/P/x", "A/P/a", "B/P/x", "B/P/b", "C/P/x", "D/P/x", "D/P/d"):
                        write(f"{self.d}/{p}", p)
                    os.mkdir(f"{self.d}/vide")
                    os.symlink("D/P", f"{self.d}/Lien")
                    before, w = tree(), Win()
                    w._ask_conflict = lambda c: (folders if c.src_is_dir and c.dst_is_dir else "replace", False)
                    w.run_transfer([f"{self.d}/{s}" for s in sources], f"{self.d}/{dest}", move=move)
                    self.assertNotEqual(tree(), before)
                    if {"D/P/x", "Lien/x"} & set(sources):
                        self.assertEqual(read(f"{self.d}/D/x"), "D/P/x")
                    LOG.clear()
                    w.undo()
                    self.assertEqual(tree(), before)
                    self.assertEqual([e for e in LOG if e[0] == "alert"], [])

    def test_interrupted_move_gives_everything_back(self):
        """Déplacement arrêté à n'importe quel moment (bouton, ou « Annuler » à une question) : ce que la copie entamée
        avait remplacé revient de la corbeille, Ctrl+Z ramène ce qui était déjà arrivé en entier, et rien d'autre n'a bougé.
        Avant : la copie restait à destination, l'ancien à la corbeille, et Ctrl+Z défaisait l'opération d'avant."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        real, stops = fileops._Copier.copy_file, 0

        def tree():
            return {f"{d}/{n}": read(f"{d}/{n}") for d, ds, fs in os.walk(self.d) for n in ds + fs}
        for folders, sources, dest in (("merge", ["A/P"], "D"), ("merge", ["A/P", "B/P", "C/P"], "D"),
                                       ("replace", ["A/P/s", "B/P/s"], "D/P"), ("merge", ["A/P", "B/P"], "vide"),
                                       ("merge", ["A/P", "B/P/x", "B/P"], "D"), ("merge", ["A/x", "B/x", "A/P"], "D")):
            for by_question in (False, True):
                for at in range(1, 20):
                    shutil.rmtree(self.d)
                    for p in ("A/x", "B/x", "D/x", "A/P/x", "A/P/a", "A/P/s/x", "A/P/s/a", "B/P/x", "B/P/b", "B/P/s/x",
                              "C/P/x", "D/P/x", "D/P/d", "D/P/s/x", "D/P/s/d"):
                        write(f"{self.d}/{p}", p)
                    os.mkdir(f"{self.d}/vide")
                    before, w, seen, previous = tree(), Win(), [], ("rename", "/avant", "/après")

                    def stop():
                        seen.append(1)
                        return len(seen) == at

                    def copy_file(copier, *a):
                        if not by_question and stop():
                            copier.job.cancel()
                        return real(copier, *a)
                    w._ask_conflict = lambda c: ("cancel" if by_question and stop() else
                                                 folders if c.src_is_dir and c.dst_is_dir else "replace", False)
                    w._push_undo(previous)
                    LOG.clear()
                    with mock.patch.object(fileops._Copier, "copy_file", copy_file):
                        w.run_transfer([f"{self.d}/{s}" for s in sources], f"{self.d}/{dest}", move=True)
                    if self.mgr.current.state != "cancelled":
                        break
                    with self.subTest(folders=folders, sources=sources, dest=dest, by_question=by_question, at=at):
                        stops += 1
                        if len(w.undo_stack) > 1:
                            w.undo()
                        self.assertEqual(w.undo_stack, [previous])
                        self.assertEqual(tree(), before)
                        # seul mot à dire : un homonyme resté chez lui, l'autre avait déjà pris la place de sa copie
                        told = [line for e in LOG if e[0] == "alert" for line in e[2].splitlines()]
                        self.assertEqual([m for m in told if not m.endswith(tr(
                            "Sa copie a changé ou disparu : original gardé")) or len(sources) == 1], [])
        self.assertGreater(stops, 40)

    def test_undo_trash_checks_the_folder(self):
        """Annuler une mise à la corbeille suit la même règle que les déplacements : dossier disparu recréé avec SES
        droits (0700 revenait en 0755), dossier remplacé ou lien redirigé refusés."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        for through, change in (("Privé", "disparu"), ("Privé", "remplacé"), ("Alias", "redirigé")):
            with self.subTest(change=change):
                shutil.rmtree(self.d)
                w, name = Win(), f"document {change}"
                write(f"{self.d}/Privé/{name}", "d")
                os.mkdir(f"{self.d}/Autre")
                os.chmod(f"{self.d}/Privé", 0o700)
                os.symlink("Privé", f"{self.d}/Alias")
                w._trash_paths([f"{self.d}/{through}/{name}"])
                LOG.clear()
                if change == "disparu":
                    os.rmdir(f"{self.d}/Privé")
                elif change == "remplacé":
                    os.rename(f"{self.d}/Privé", f"{self.d}/Archive")
                    os.mkdir(f"{self.d}/Privé")
                else:
                    os.unlink(f"{self.d}/Alias")
                    os.symlink("Autre", f"{self.d}/Alias")
                w.undo()
                state, error = LOG[0][1:]
                if change == "disparu":
                    self.assertEqual(read(f"{self.d}/Privé/{name}"), "d")
                    self.assertEqual(os.stat(f"{self.d}/Privé").st_mode & 0o777, 0o700)
                    self.assertEqual((state, error), ("done", ""))
                else:
                    self.assertEqual(os.listdir(f"{self.d}/Privé") + os.listdir(f"{self.d}/Autre"), [])
                    self.assertEqual(state, "failed")
                    self.assertIn(through, error)

    def test_trash_through_a_link_to_another_disk(self):
        """~/Vidéos -> autre disque : la corbeille note le VRAI chemin des éléments jetés à travers ce lien. Annuler une
        mise à la corbeille, ou un « Remplacer », ne les retrouvait pas : rien ne revenait, sans rien dire. Une clé, un
        NAS (kind) aussi, où rien d'autre que ce chemin ne les fait reconnaître ; et par un lien rangé sur ce disque."""
        disk = f"{self.d}/Disque"
        if not gvfs() or not real_disk(self, disk):
            self.skipTest("corbeille GVfs (dbus-run-session) et disque monté (root)")
        real = fsinfo.mounts
        for where in f"{self.d}/Vidéos", f"{disk}/raccourci":
            os.symlink(f"{disk}/Vidéos", where)
            for kind in None, "cifs", "vfat":
                mounts = lambda kind=kind: [(disk, kind)] * bool(kind) + real()          # noqa: E731
                with self.subTest(where, kind=kind), mock.patch.object(fsinfo, "mounts", mounts):
                    w = Win()
                    write(f"{disk}/Vidéos/film", "ancien")
                    write(f"{self.d}/film", "nouveau")
                    w._trash_paths([f"{where}/film"])
                    self.assertEqual(os.listdir(f"{disk}/Vidéos"), [])
                    w.undo()
                    self.assertEqual(read(f"{disk}/Vidéos/film"), "ancien")
                    w.answer = "replace"
                    w.run_transfer([f"{self.d}/film"], where, move=True)
                    self.assertEqual(read(f"{disk}/Vidéos/film"), "nouveau")
                    w.undo()
                    self.assertEqual((read(f"{disk}/Vidéos/film"), read(f"{self.d}/film")), ("ancien", "nouveau"))
                    # deux homonymes ensemble : le premier arrivé, remplacé par le second, revient aussi de la corbeille
                    write(f"{disk}/Vidéos/Série/film", "série")
                    os.makedirs(f"{disk}/Vidéos/Rangé", exist_ok=True)
                    w.run_transfer([f"{where}/Série/film", f"{self.d}/film"], f"{where}/Rangé", move=True)
                    self.assertEqual(read(f"{disk}/Vidéos/Rangé/film"), "nouveau")
                    w.undo()
                    self.assertEqual((read(f"{disk}/Vidéos/Série/film"), read(f"{self.d}/film")), ("série", "nouveau"))
                    shutil.rmtree(f"{disk}/Vidéos")

    def test_folder_of_a_live_session(self):
        """Session d'essai, poste figé (overlay) : à sa première modification, un dossier y change de date de création.
        C'est toujours le même : Ctrl+Z y remet ce qui en vient."""
        low, up, work, home = (f"{self.d}/{n}" for n in ("low", "up", "work", "home"))
        for p in (up, work, home):
            os.mkdir(p)
        write(f"{low}/Documents/a", "a")
        write(f"{low}/Images/i", "i")
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if subprocess.run(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir={low},upperdir={up},workdir={work}",
                           home], **quiet).returncode:
            self.skipTest("montage (root)")
        self.addCleanup(subprocess.run, ["umount", "-l", home], **quiet)
        w = Win()
        w.run_transfer([f"{home}/Documents/a"], f"{home}/Images", move=True)
        for _turn in range(2):
            w.undo()
            self.assertEqual((read(f"{home}/Documents/a"), os.listdir(f"{home}/Images")), ("a", ["i"]))
            w.redo()
            self.assertEqual((read(f"{home}/Images/a"), os.listdir(f"{home}/Documents")), ("a", []))
        self.assertEqual([e for e in LOG if e[0] == "alert"], [])

    def test_trash_and_undo_again_and_again(self):
        """Même nom jeté, rendu, rejeté : GVfs ne voyait plus le second, et Ctrl+Z ne rendait rien, sans le dire."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w = Win()
        write(f"{self.d}/encore.txt", "d")
        w._trash_paths([f"{self.d}/encore.txt"])
        for _turn in range(3):
            w.undo()
            self.assertEqual(read(f"{self.d}/encore.txt"), "d")
            w.redo()
            self.assertFalse(os.path.exists(f"{self.d}/encore.txt"))
        w.undo()
        self.assertEqual(read(f"{self.d}/encore.txt"), "d")

    def test_empty_trash(self):
        """Un dossier part d'un bloc (une demande par fichier, toutes refusées : 5 s pour 8 000), un simple fichier sans même
        demander à GVfs (il relit tout avant chacun : 50 s pour 4 000) ; le reste est dit."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w, asked = Win(), []
        for n in range(20):
            write(f"{self.d}/Gros/{n % 3}/{n}", "d")
        write(f"{self.d}/reste/x", "d"), write(f"{self.d}/seul", "d")
        w._trash_paths([f"{self.d}/{n}" for n in ("Gros", "reste", "seul")])
        kind = type(Gio.File.new_for_uri("trash:///"))
        real, everything = kind.delete, fileops.trash_items

        def ours(job):
            """Jamais la corbeille des autres disques branchés : celle de qui lance ces essais, ou d'essais voisins."""
            return [(info, f) for info, f in everything(job) if (fileops.trash_orig_path(info) or "").startswith(self.d)]

        def delete(f, cancel):
            asked.append(f.get_basename())
            if f.get_basename() == "reste" and refused:
                raise GLib.Error.new_literal(Gio.io_error_quark(), "refusé", Gio.IOErrorEnum.PERMISSION_DENIED)
            return real(f, cancel)
        with mock.patch.object(kind, "delete", delete, create=True), \
                mock.patch.object(fileops, "trash_items", ours), \
                mock.patch.object(af, "alert", lambda *_a, callback, **_k: callback("empty")):
            for refused, left in ((True, ["reste"]), (False, [])):
                asked.clear(), LOG.clear()
                with mock.patch.object(w, "_show_errors", lambda _title, errors: LOG.append(("reste", errors))):
                    w.empty_trash()
                self.assertEqual(LOG[-1], ("reste", [("reste", "refusé")]) if refused
                                 else ("toast", tr("Corbeille vidée")))
                self.assertEqual([info.get_name() for info, _f in ours(None)], left)
                self.assertEqual(sorted(asked), ["Gros", "reste"] if refused else ["reste"])

    def test_undo_trash_uri_reused_in_another_folder(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        a, b = Win(), Win()
        first = f"{self.d}/A/bilan.txt"
        other = f"{self.d}/B/bilan.txt"
        write(first, "A")
        a._trash_paths([first])
        uri = a.undo_stack[-1][2][first]
        gi.repository.Gio.File.new_for_uri(uri).delete(None)
        # Relire pour que GVfs constate la disparition avant de réutiliser le nom.
        self.assertNotIn(uri, [f.get_uri() for _, f in fileops.trash_items(None)])
        write(other, "B")
        b._trash_paths([other])
        if b.undo_stack[-1][2][other] != uri:
            self.skipTest("GVfs a attribué une autre URI")
        a.undo()
        self.assertFalse(os.path.lexists(other), "Ctrl+Z de A a sorti le fichier de B")
        self.assertFalse(os.path.lexists(first))
        b.undo()
        self.assertEqual(read(other), "B")

    def test_undo_trash_inode_given_to_another(self):
        """Supprimé pour de bon, l'élément jeté rend son inode : l'ext4 le redonne au prochain fichier. Jeté à son tour
        sous le même nom, celui-ci était pris pour le nôtre."""
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w, first, other = Win(), f"{self.d}/bilan.txt", f"{self.d}/B/bilan.txt"
        write(first, "A")
        w._trash_paths([first])
        uri = w.undo_stack[-1][2][first]
        gi.repository.Gio.File.new_for_uri(uri).delete(None)
        self.assertNotIn(uri, [f.get_uri() for _, f in fileops.trash_items(None)])
        write(other, "B")
        ours = w.undo_stack[-1][1][0].ident.root()
        ours.now = (ours.now[0], os.lstat(other).st_ino, *ours.now[2:])       # redonné : une fois sur deux en vrai
        fileops.trash(Job("", None), [other])
        w.undo()
        self.assertFalse(os.path.lexists(first), "Ctrl+Z a rendu le fichier d'un autre")
        self.assertIn(tr("n'est plus dans la corbeille"), str(LOG))

    def test_undo_after_item_left_trash_says_so(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w = Win()
        write(f"{self.d}/notes.txt", "x")
        w._trash_paths([f"{self.d}/notes.txt"])
        uri = w.undo_stack[-1][2][f"{self.d}/notes.txt"]
        gi.repository.Gio.File.new_for_uri(uri).delete(None)
        w.undo()
        self.assertTrue(any(tr("n'est plus dans la corbeille") in str(e) for e in LOG), LOG)

    def test_redo_after_failed_trash_undo_spares_new_file(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w = Win()
        path = f"{self.d}/brouillon.txt"
        write(path, "ancien")
        w._trash_paths([path])
        uri = w.undo_stack[-1][2][path]
        gi.repository.Gio.File.new_for_uri(uri).delete(None)
        w.undo()
        write(path, "nouveau")
        w.redo()
        self.assertEqual(read(path), "nouveau")
        self.assertFalse(w.redo_stack)

    def test_redo_while_trash_undo_pending(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        w = Win()
        path = f"{self.d}/plan.txt"
        write(path, "ancien")
        w._trash_paths([path])
        write(path, "nouveau")
        # Retenir seulement la restauration, comme sur un support lent.
        pending = []
        submit = self.mgr.submit
        self.mgr.submit = lambda *args: pending.append(args)
        w.undo()
        self.mgr.submit = submit
        w.redo()
        self.assertEqual(read(path), "nouveau")
        submit(*pending[0])
        self.assertEqual(read(f"{self.d}/plan (2).txt"), "ancien")
        w.redo()
        self.assertEqual(read(path), "nouveau")
        self.assertFalse(os.path.lexists(f"{self.d}/plan (2).txt"))

    def test_redo_copy_then_undo_spares_user_file(self):
        if not gvfs():
            self.skipTest("corbeille GVfs (dbus-run-session)")
        write(f"{self.d}/s/a.txt", "COPIE")
        os.makedirs(f"{self.d}/D")
        w = Win()
        w.run_transfer([f"{self.d}/s/a.txt"], f"{self.d}/D")
        w.undo()
        write(f"{self.d}/D/a.txt", "TRAVAIL")       # un éditeur enregistre au même nom
        w.redo()                                    # la copie revient en « a (2).txt »
        w.undo()
        self.assertEqual(read(f"{self.d}/D/a.txt"), "TRAVAIL")     # avant : mis à la corbeille
        self.assertFalse(os.path.exists(f"{self.d}/D/a (2).txt"))

    def test_cancelled_batch_rename_stays_undoable(self):
        """Arrêt au premier renommage sûr, même au milieu d'un échange de noms."""
        from types import SimpleNamespace
        from unittest.mock import patch

        rename = fileops._rename_new

        def rename_and_cancel(src, dst):
            rename(src, dst)
            self.mgr.current.cancel()

        for cycle in (False, True):
            with self.subTest(cycle=cycle):
                w = Win()
                folder = f"{self.d}/{cycle}"
                paths = [f"{folder}/{name}" for name in "abcd"]
                for path, name in zip(paths, "abcd"):
                    write(path, name)
                previous = ("rename", f"{folder}/ancien", paths[-1])
                w._push_undo(previous)
                pairs = list(zip(paths, "badc" if cycle else "wxyz"))
                sel = [SimpleNamespace(path=p, is_dir=False) for p in paths]
                with patch.object(af, "BatchRenameDialog") as dialog:
                    w.batch_rename(sel)
                    apply = dialog.call_args.args[2]
                with patch.object(fileops, "_rename_new", rename_and_cancel):
                    apply(pairs)
                self.assertEqual(self.mgr.current.state, "cancelled")
                expected = "abcd" if cycle else "bcdw"
                self.assertEqual(sorted(os.listdir(folder)), list(expected))
                self.assertEqual([read(f"{folder}/{n}") for n in expected],
                                 list("bacd" if cycle else "bcda"))
                self.assertEqual(w.undo_stack[-1][0], "batch-rename")
                w.undo()
                self.assertEqual(w.undo_stack, [previous])
                self.assertEqual([read(p) for p in paths], list("abcd"))

    def test_link_undo_after_drop_or_cancel(self):
        """Le dépôt et le menu doivent enregistrer uniquement les liens réellement créés."""
        from types import SimpleNamespace
        from unittest.mock import patch

        run_sync = Job.run_sync
        symlink = os.symlink

        def cancel_before_start(job):
            job.cancel()
            return run_sync(job)

        def link_and_cancel(src, dst):
            symlink(src, dst)
            self.mgr.current.cancel()

        for mode in ("drop", "cancel", "empty"):
            with self.subTest(mode=mode):
                w = Win()
                folder = f"{self.d}/{mode}"
                paths = [f"{folder}/a", f"{folder}/b"]
                for path in paths:
                    write(path, "original")
                previous = ("rename", f"{folder}/ancien", paths[0])
                w._push_undo(previous)
                if mode == "drop":
                    w.drop_files(paths, folder, "link")
                else:
                    w.pane = SimpleNamespace(current_dir=lambda: folder)
                    w._sel_paths = lambda: paths
                    if mode == "empty":
                        with patch.object(Job, "run_sync", cancel_before_start):
                            w.make_link()
                    else:
                        with patch.object(os, "symlink", link_and_cancel):
                            w.make_link()
                    self.assertEqual(self.mgr.current.state, "cancelled")
                links = [f"{folder}/{n}" for n in os.listdir(folder) if os.path.islink(f"{folder}/{n}")]
                self.assertEqual(len(links), {"drop": 2, "cancel": 1, "empty": 0}[mode])
                if links:
                    self.assertEqual(w.undo_stack[-1][0], "create")
                    self.assertCountEqual(w.undo_stack[-1][1], links)
                    w.undo()
                self.assertEqual(w.undo_stack, [previous])
                self.assertEqual(sorted(os.listdir(folder)), ["a", "b"])
                self.assertEqual([read(p) for p in paths], ["original", "original"])

    def test_cancelled_metadata_stays_undoable(self):
        """Interrompre après le premier fichier : Ctrl+Z doit laisser le renommage précédent intact."""
        from unittest.mock import patch
        from odysseus.backend import photometa, tags
        from odysseus.ui.actions_tools import ToolActions

        class ToolsWin(Win, ToolActions):
            pass

        def edit(path, *args, dest=None, job=None):
            # Simuler uniquement le codec, avec un nouvel inode comme lors d'une vraie réécriture.
            write(path + ".tmp", "modifié")
            os.replace(path + ".tmp", dest or path)
            self.mgr.current.cancel()
            return dest or path

        for kind in ("tags", "photo-meta", "create"):
            with self.subTest(kind=kind):
                w = ToolsWin()
                base = f"{self.d}/{kind}"
                first, second = f"{base}/a", f"{base}/b"
                write(first, "original")
                write(second, "suivant")
                previous = ("rename", f"{base}/ancien", second)
                w._push_undo(previous)
                if kind == "tags":
                    with patch.object(tags, "write", edit):
                        w.write_tags([first, second], {}, None, False)
                else:
                    with patch.object(photometa, "write", edit):
                        w.write_photo_meta([first, second], {}, "copie" if kind == "create" else "")
                self.assertEqual(self.mgr.current.state, "cancelled")
                out = first + " (copie)" if kind == "create" else first
                self.assertEqual(read(out), "modifié")
                self.assertEqual(w.undo_stack[-1][0], kind)
                w.undo()
                self.assertEqual(w.undo_stack, [previous])
                self.assertEqual(read(first), "original")
                self.assertEqual(read(second), "suivant")
                if kind == "create":
                    self.assertFalse(os.path.exists(out))

    def test_undo_stopped_after_one_file(self):
        """« Annuler » pendant le Ctrl+Z (ou Ctrl+Maj+Z) d'étiquettes ou d'un renommage multiple : la touche finit."""
        from unittest.mock import patch
        from odysseus.backend import keep, tags
        from odysseus.ui.actions_tools import ToolActions

        class ToolsWin(Win, ToolActions):
            pass

        def edit(path, *args, dest=None, job=None):
            write(path + ".tmp", "modifié")
            os.replace(path + ".tmp", dest or path)
            return dest or path

        def then_stop(call):
            def go(*args, **kw):
                call(*args, **kw)
                self.mgr.current.cancel()
            return go
        for at_redo in (False, True):
            with self.subTest(rétablir=at_redo):
                paths = [f"{self.d}/{at_redo}/{n}" for n in "ab"]
                for p in paths:
                    write(p, "original")
                w = ToolsWin()
                with patch.object(tags, "write", edit):
                    w.write_tags(paths, {}, None, False)
                if at_redo:
                    w.undo()
                key, stack, done = (w.redo, w.redo_stack, "modifié") if at_redo else (w.undo, w.undo_stack, "original")
                with patch.object(keep, "restore", then_stop(keep.restore)):
                    key()
                self.assertEqual([read(p) for p in paths].count(done), 1)
                key()
                self.assertEqual(([read(p) for p in paths], stack), ([done] * 2, []))
                # renommage multiple : « Annuler » arrive trop tard, mais l'autre pile le sait
                w._push_undo(("batch-rename", [(p, fileops.placed(fileops.rename(p, os.path.basename(p) * 2)))
                                               for p in paths]))
                if at_redo:
                    w.undo()
                with patch.object(fileops, "_rename_new", then_stop(fileops._rename_new)):
                    key()
                names = ["aa", "bb"] if at_redo else ["a", "b"]
                self.assertEqual((sorted(os.listdir(os.path.dirname(paths[0]))), stack), (names, []))
                self.assertEqual((w.undo_stack if at_redo else w.redo_stack)[-1][0], "batch-rename")

    def test_cancelled_move_stays_undoable(self):
        S, D = f"{self.d}/S", f"{self.d}/D"
        for i in range(10):
            write(f"{S}/f{i}.txt", str(i))
        os.makedirs(D)
        write(f"{self.d}/autre/r.txt", "R")
        w = Win()
        os.rename(f"{self.d}/autre/r.txt", f"{self.d}/autre/r2.txt")
        w._push_undo(("rename", f"{self.d}/autre/r.txt", f"{self.d}/autre/r2.txt"))
        orig = fileops._move_same_disk
        n = {"i": 0}

        def spy(*a, **k):
            orig(*a, **k)
            n["i"] += 1
            if n["i"] == 4:
                self.mgr.current._cancel.set()
        fileops._move_same_disk = spy
        try:
            w.run_transfer([f"{S}/f{i}.txt" for i in range(10)], D, move=True)
        finally:
            fileops._move_same_disk = orig
        self.assertEqual(len(os.listdir(D)), 4)
        w.undo()                                    # avant : annulait le renommage d'avant
        self.assertEqual(len(os.listdir(S)), 10)
        self.assertEqual(os.listdir(D), [])
        self.assertEqual(os.listdir(f"{self.d}/autre"), ["r2.txt"])

    def test_toast_undo_targets_its_own_entry(self):
        w = Win()
        write(f"{self.d}/x.txt", "x")
        first = ("rename", f"{self.d}/x0.txt", f"{self.d}/x.txt")
        w._push_undo(first)
        w._push_undo(("rename", f"{self.d}/y0.txt", f"{self.d}/y.txt"))
        w._undo_entry(first)                        # plus la dernière : rien n'est défait
        self.assertEqual(len(w.undo_stack), 2)
        self.assertTrue(os.path.exists(f"{self.d}/x.txt"))

    def test_case_only_rename_check(self):
        d = f"{self.d}/casse"
        write(f"{d}/photo.jpg", "x")
        # support insensible à la casse : « Photo.jpg » « existe » (c'est photo.jpg lui-même) → permis
        self.assertTrue(af._case_only(d, "Photo.jpg", "photo.jpg"))
        write(f"{d}/Photo.jpg", "y")
        self.assertFalse(af._case_only(d, "Photo.jpg", "photo.jpg"))   # deux fichiers distincts : refusé
        self.assertFalse(af._case_only(d, "autre.jpg", "photo.jpg"))   # pas un simple changement de casse


class FolderPrefsFollowTest(unittest.TestCase):
    """Couleur, emblème, tri, colonnes et vue sont rangés par CHEMIN : ils suivent le dossier renommé ou
    déplacé, comme dans Nautilus, et ne restent pas à l'ancien nom."""

    def setUp(self):
        if not gvfs():
            self.skipTest("GVfs absent (métadonnées des dossiers)")
        self.d = tempfile.mkdtemp(dir=HOME, prefix="prefs-")
        self.a = f"{self.d}/Rouge"
        os.makedirs(f"{self.a}/Photos/Été")
        for p in (self.a, f"{self.a}/Photos", f"{self.a}/Photos/Été"):
            self.paint(p)

    def paint(self, p, color="red"):
        folder_colors.set_color(p, color, lambda name: name.startswith("folder-"))
        folder_colors.toggle_emblem(p, "emblem-new")
        folder_sort.save(p, "size", True)
        folder_columns.save(p, ["size", "perms"], ["size", "perms"])

    def icon(self, p):
        folder_prefs.settle()
        return folder_colors.read(p).get("icon_name")

    def assertPainted(self, p):
        folder_prefs.settle()              # la fenêtre : folder_prefs.follow
        for x in (p, f"{p}/Photos", f"{p}/Photos/Été"):
            self.assertEqual(folder_colors.read(x), {"icon_name": "folder-red", "emblems": ["emblem-new"]}, x)
            self.assertEqual(folder_sort.get(x), ("size", True), x)
            self.assertEqual(folder_columns.get(x), (["size", "perms"], ["size", "perms"]), x)

    def assertClean(self, p):
        """Un dossier neuf créé à l'ancien nom n'hérite de rien."""
        folder_prefs.settle()
        os.makedirs(f"{p}/Photos")
        for x in (p, f"{p}/Photos"):
            self.assertEqual(folder_colors.read(x), {}, x)
            self.assertIsNone(folder_sort.get(x))
            self.assertIsNone(folder_columns.get(x))

    def test_back_from_the_trash(self):
        """Dossier jeté par erreur, ramené par Ctrl+Z ou « Restaurer » : couleur et emblèmes restaient à la corbeille."""
        for back in (lambda res: fileops.restore_trashed_uris(Job("", None), res.trash_uris),
                     lambda res: fileops.restore_from_trash(Job("", None), list(res.trash_uris.values()))):
            res = fileops.trash(Job("", None), [self.a])
            self.assertFalse(os.path.exists(self.a))
            self.assertEqual((back(res).created, res.errors), ([self.a], []))
            self.assertPainted(self.a)
            self.assertNotIn(res.trash_uris[self.a], [f.get_uri() for _i, f in fileops.trash_items(None)])

    def test_rename_and_undo(self):
        new = fileops.rename(self.a, "Bleu")
        self.assertPainted(new)
        self.assertPainted(fileops.rename(new, "Rouge"))
        fileops.rename(self.a, "Bleu")
        self.assertClean(self.a)

    def test_case_only_rename(self):
        self.assertPainted(fileops.rename(self.a, "rouge"))

    def test_move_same_disk_and_back(self):
        os.mkdir(f"{self.d}/dest")
        fileops.transfer(Job("t", None), [self.a], f"{self.d}/dest", lambda c: ("skip", False), move=True)
        self.assertPainted(f"{self.d}/dest/Rouge")
        fileops.move_new(f"{self.d}/dest/Rouge", self.a)      # Ctrl+Z
        self.assertPainted(self.a)
        fileops.move_new(self.a, f"{self.d}/dest/Rouge")
        self.assertClean(self.a)

    def test_move_by_copy(self):
        """Autre montage (EXDEV) : copie puis suppression."""
        os.mkdir(f"{self.d}/dest")
        real = fileops._rename_new

        def refuse(src, dst):
            if src == self.a:
                raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
            real(src, dst)
        with mock.patch.object(fileops, "_rename_new", refuse):
            fileops.transfer(Job("t", None), [self.a], f"{self.d}/dest", lambda c: ("skip", False), move=True)
        self.assertPainted(f"{self.d}/dest/Rouge")
        self.assertClean(self.a)

    def test_merge_keeps_destination(self):
        """Fusion : la destination garde SES réglages."""
        os.makedirs(f"{self.d}/dest/Rouge")
        self.paint(f"{self.d}/dest/Rouge", "blue")
        write(f"{self.a}/x.txt", "x")
        fileops.transfer(Job("t", None), [self.a], f"{self.d}/dest", lambda c: ("merge", False), move=True)
        self.assertEqual(self.icon(f"{self.d}/dest/Rouge"), "folder-blue")
        self.assertFalse(os.path.exists(self.a))

    def test_undo_merge_gives_colour_back(self):
        """Fusion annulée : le dossier recréé retrouve sa couleur, celle de la destination ne change pas."""
        from odysseus.ui import actions_files
        os.makedirs(f"{self.d}/dest/Rouge")
        self.paint(f"{self.d}/dest/Rouge", "blue")
        write(f"{self.a}/x.txt", "x")
        res = fileops.transfer(Job("t", None), [self.a], f"{self.d}/dest", lambda c: ("merge", False), move=True)
        self.assertFalse(os.path.exists(self.a))
        back = fileops.Result("move")
        actions_files._replay_moves(Job("t", None), back, res.new_moves, back=True)
        self.assertEqual((self.icon(self.a), self.icon(f"{self.d}/dest/Rouge")), ("folder-red", "folder-blue"))
        self.assertEqual(folder_colors.read(self.a)["emblems"], ["emblem-new"])

    def test_undo_nested_homonyms_give_colours_back(self):
        """Homonymes fusionnés un étage plus bas : chacun retrouve sa couleur."""
        from odysseus.ui import actions_files
        for there in ("", "P"):
            top = f"{self.d}/{there or 'vide'}"
            a, b = f"{top}/A/P/D", f"{top}/B/P/D"
            for d, colour in ((a, "red"), (b, "blue")):
                write(f"{d}/{colour}.txt", "x")
                self.paint(d, colour)
            os.makedirs(f"{top}/C/{there}")
            res = fileops.transfer(Job("t", None), [f"{top}/A/P", f"{top}/B/P"], f"{top}/C",
                                   lambda c: ("merge", False), move=True)
            fileops.mark_places(res)
            self.assertEqual(self.icon(f"{top}/C/P/D"), "folder-red")
            back = fileops.Result("move")
            actions_files._replay_moves(Job("t", None), back, res.new_moves, back=True)
            self.assertEqual((self.icon(a), self.icon(b), back.errors), ("folder-red", "folder-blue", []))

    def test_merge_by_copy_keeps_destination(self):
        os.makedirs(f"{self.d}/dest/Rouge")
        self.paint(f"{self.d}/dest/Rouge", "blue")
        write(f"{self.a}/x.txt", "x")
        with mock.patch.object(fileops, "_move_same_disk",
                               lambda s, d, _dd, _n, _c, _r, _di, to_copy: to_copy.append((s, d, False))):
            fileops.transfer(Job("t", None), [self.a], f"{self.d}/dest", lambda c: ("merge", False), move=True)
        self.assertTrue(os.path.exists(f"{self.d}/dest/Rouge/x.txt"))
        self.assertEqual(self.icon(f"{self.d}/dest/Rouge"), "folder-blue")

    def test_batch_swap(self):
        b = f"{self.d}/Bleu"
        os.mkdir(b)
        self.paint(b, "blue")
        done, errors = batchrename.apply([(self.a, "Bleu"), (b, "Rouge")])
        self.assertEqual((len(done), errors), (2, []))
        self.assertPainted(b)
        self.assertEqual(self.icon(self.a), "folder-blue")

    def test_delete_leaves_nothing(self):
        fileops.delete(Job("t", None), [self.a])
        self.assertClean(self.a)

    def test_restore_after_fallback(self):
        """Couleur notée dans metadata.json pendant une panne de GVfs : « Rétablir » l'efface aussi."""
        folder_colors._fb()[self.a] = {"icon_name": "folder-green"}
        folder_colors.restore(self.a)
        self.assertEqual(folder_colors.read(self.a), {})


if __name__ == "__main__":
    unittest.main()
