#!/usr/bin/env python3
"""Test de fumée de l'interface : pilote une vraie fenêtre (sous xvfb-run) et signale toute exception.

    xvfb-run -a python3 tests/ui_smoke.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="odysseus-ui-")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "home", ".config")
os.environ["XDG_CACHE_HOME"] = os.path.join(TMP, "home", ".cache")
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "home", ".local", "share")
os.makedirs(os.environ["HOME"])
GVFSD = DRIVE = DOCK = None
if os.environ.get("ODYSSEUS_UI_GVFS") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import fake_drive
    import fake_onedrive
    if not fake_drive.missing():                 # monté par l'étape google_drive
        DRIVE = fake_drive.prepare(TMP, fake_onedrive.OneDrive if os.environ.get("ODYSSEUS_CLOUD") == "onedrive" else
                                   fake_drive.Drive)
    # corbeille GVfs (trash:///) sur le HOME jetable : gvfsd lancé ici, avec cet environnement
    # (lancé à part, il garde le vrai HOME et montre la vraie corbeille). Sous dbus-run-session.
    GVFSD = subprocess.Popen(["/usr/libexec/gvfsd"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    if os.environ.get("ODYSSEUS_DOCK"):          # la corbeille surveillée, comme par le dock de GNOME (undo_audit_cases)
        os.makedirs(os.environ["XDG_DATA_HOME"])
        DOCK = subprocess.Popen(["gio", "monitor", "-d", "trash:///"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        time.sleep(1)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk  # noqa: E402

errors = []


def hook(t, v, tb):
    errors.append("".join(traceback.format_exception(t, v, tb)))
    sys.__excepthook__(t, v, tb)


sys.excepthook = hook

from odysseus.app import OdysseusApp  # noqa: E402
from odysseus.ui.jobs import manager  # noqa: E402
from odysseus.i18n import ntr, tr  # noqa: E402
from odysseus.settings import settings  # noqa: E402

D = os.path.join(TMP, "data")
os.makedirs(os.path.join(D, "dossier A", "sous"))
os.makedirs(os.path.join(D, "dossier B"))
for i in range(30):
    with open(os.path.join(D, f"fichier {i}.txt"), "w") as f:
        f.write(f"ligne {i} bonjour odysseus\n" * 5)
with open(os.path.join(D, "dossier A", "sous", "profond.md"), "w") as f:
    f.write("le mot caché\n")
with open(os.path.join(D, ".cache"), "w") as f:
    f.write("x")
import cairo  # noqa: E402

s = cairo.PDFSurface(os.path.join(D, "doc.pdf"), 595, 842)
c = cairo.Context(s)
for i in range(3):
    c.move_to(50, 100)
    c.show_text(f"page {i + 1}")
    c.show_page()
s.finish()
s = cairo.ImageSurface(cairo.FORMAT_RGB24, 320, 200)
c = cairo.Context(s)
c.set_source_rgb(0.2, 0.5, 0.8)
c.paint()
s.write_to_png(os.path.join(D, "image.png"))
subprocess.run(["7z", "a", "-bd", os.path.join(D, "paquet.zip"), os.path.join(D, "dossier A")],
               capture_output=True)

app = OdysseusApp()
steps = []
log = []


def step(fn):
    steps.append(fn)
    return fn


class Wait:
    """Les étapes sont des générateurs : « yield Wait(s) » rend la main à la vraie boucle GLib."""
    def __init__(self, seconds=0.4, until=None):
        self.seconds = seconds
        self.until = until


def pump(seconds=0.4):
    return Wait(seconds)


def pretend(folder, kind):
    """`folder` passe pour un support de ce type (table des montages imitée). Rend la fonction qui y met fin."""
    from odysseus.backend import fsinfo
    real = fsinfo.mounts
    fsinfo.mounts = lambda: [(folder, kind)] + real()

    def back():
        fsinfo.mounts = real
    return back


def _over(_manager, job):
    job.over = True


manager.connect("job-finished", _over)


def wait_jobs(timeout=20):
    """Toutes finies, et la fenêtre l'a su : machine chargée, Ctrl+Z partait avant que l'opération soit dans l'historique."""
    return Wait(timeout, until=lambda: all(hasattr(j, "over") for j in manager.jobs))


# Les « Gtk-CRITICAL » (widget ajouté deux fois…) ne lèvent pas d'exception Python : on relit
# notre propre sortie d'erreur pour les compter comme des échecs, avec ou sans domaine.
CRITICALS = []
_err_r, _err_w = os.pipe()
_err_orig = os.dup(2)
os.dup2(_err_w, 2)


def _tee_stderr():
    with os.fdopen(_err_r, "rb", 0) as f:
        for line in iter(f.readline, b""):
            os.write(_err_orig, line)
            if b"-CRITICAL **" in line or b": CRITICAL **" in line:
                CRITICALS.append(line.decode("utf-8", "replace").strip())


threading.Thread(target=_tee_stderr, daemon=True).start()


def check(cond, msg):
    if not cond:
        errors.append("ÉCHEC : " + msg)
        print("✗", msg)
    else:
        print("✓", msg)


def run_all(win):
    def driver():
        for fn in steps:
            del win.undo_stack[:-10]           # il en garde 30 : à sa limite, compter ses entrées ne dit plus rien
            log.append(fn.__name__)
            gen = fn(win)
            if gen is not None and hasattr(gen, "__next__"):
                yield from gen
            yield Wait(0.3)

    it = driver()

    def tick():
        try:
            w = next(it)
        except StopIteration:
            app.quit()
            return False
        except Exception:
            errors.append(traceback.format_exc())
            app.quit()
            return False
        start = time.time()

        def poll():
            if w.until is not None:
                if w.until() or time.time() - start > w.seconds:
                    GLib.timeout_add(50, tick)
                    return False
                return True
            GLib.timeout_add(50, tick)
            return False
        if w.until is not None:
            GLib.timeout_add(50, poll)
        else:
            GLib.timeout_add(int(w.seconds * 1000), poll)
        return False
    tick()
    return False


@step
def ouverture(win):
    p = win.pane
    # attendre la fin du chargement, pas un délai fixe : machine chargée, la liste était encore vide
    yield Wait(10, until=lambda: not p.model.loading and len(p.model.items) > 0)
    check(p.location == D, "ouverture du dossier")
    names = [r.name for r in p.model.items]
    check("dossier A" == names[0] and "dossier B" == names[1], "dossiers en premier")
    check(".cache" not in names, "fichiers cachés masqués")
    check(names.index("fichier 2.txt") < names.index("fichier 10.txt"), "tri naturel (2 avant 10)")


@step
def caches(win):
    win.activate_action("win.show-hidden", None)
    yield pump(0.3)
    check(".cache" in [r.name for r in win.pane.model.items], "Ctrl+H affiche les cachés")
    win.activate_action("win.show-hidden", None)


@step
def vues(win):
    for mode in ("grid", "columns", "list"):
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
        yield pump(0.5)
        check(win.pane.view_mode == mode, f"vue {mode}")


@step
def bouton_colonnes(win):
    win.columns_btn.set_active(True)
    yield pump(0.5)
    check(win.pane.view_mode == "columns", "bouton vue en colonnes")
    win.columns_btn.set_active(False)
    yield pump(0.5)
    check(win.pane.view_mode == "list" and not win.columns_btn.get_active(), "retour à la liste par le bouton")
    # audit : dossier ouvert DANS les colonnes, puis retour à la liste : c'est bien lui qui s'affiche
    p = win.pane
    sub = tempfile.mkdtemp(dir=D, prefix="colonne ")
    open(os.path.join(sub, "seul-ici.txt"), "w").close()
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    p.set_view_mode("columns")
    yield pump(0.4)
    p.columns_location(sub)               # clic sur un dossier dans les colonnes
    yield pump(0.2)
    p.set_view_mode("list")
    yield Wait(5, until=lambda: not p.model.loading and p.model.location == sub)
    names = [r.name for r in p.model.items]
    check(p.location == sub and names == ["seul-ici.txt"],
          f"colonnes → liste : contenu du dossier affiché ({names[:3]})")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    shutil.rmtree(sub)                     # les étapes suivantes (tri) comptent sur le contenu de D
    yield Wait(5, until=lambda: all(r.name != os.path.basename(sub) for r in p.model.items))


@step
def tri(win):
    win.activate_action("win.sort-by", GLib.Variant.new_string("size"))
    yield pump(0.2)
    win.activate_action("win.sort-reverse", None)
    yield pump(0.2)
    win.activate_action("win.sort-reverse", None)
    win.activate_action("win.sort-by", GLib.Variant.new_string("name"))
    yield pump(0.2)
    check(win.pane.model.items[0].name == "dossier A", "tri par nom rétabli")
    lv = win.pane.list_view
    lv.view.sort_by_column(lv.columns["size"], Gtk.SortType.DESCENDING)   # clic sur l'en-tête « Taille »
    yield pump(0.3)
    m = win.pane.model
    check(m.sort_key == "size" and m.sort_reverse, "tri par clic sur l'en-tête")
    lv.view.sort_by_column(lv.columns["name"], Gtk.SortType.ASCENDING)
    yield pump(0.3)
    check(m.sort_key == "name" and not m.sort_reverse
          and win.pane.model.items[0].name == "dossier A", "retour au tri par nom par l'en-tête")


@step
def tri_par_dossier(win):
    """Chaque dossier garde son tri, comme dans Nautilus (mêmes métadonnées GVfs)."""
    from odysseus.backend import folder_sort
    p = win.pane
    root = p.location
    sub = os.path.join(root, "dossier A")
    win.activate_action("win.sort-by", GLib.Variant.new_string("size"))
    win.activate_action("win.sort-reverse", None)
    yield pump(0.3)
    check(folder_sort.get(root) == ("size", True), f"tri enregistré pour le dossier ({folder_sort.get(root)})")
    check((settings["sort_key"], settings["sort_reverse"]) == ("name", False), "tri par défaut inchangé")
    by = folder_sort._read_gvfs(root)[0]
    check(by == "size" or folder_sort._fb().get(root, {}).get("key") == "size",
          f"tri écrit pour Nautilus ou dans sort.json ({by})")
    p.open(sub)
    yield pump(0.5)
    check((p.model.sort_key, p.model.sort_reverse) == ("name", False), "autre dossier : tri par défaut")
    check(win.lookup_action("sort-by").get_state().get_string() == "name"
          and not win.lookup_action("sort-reverse").get_state().get_boolean(), "menu Trier : tri du dossier affiché")
    settings.data["sort_key"] = "date"
    settings["sort_reverse"] = True                 # Préférences → Tri par défaut : « Dernière modification »
    yield pump(0.3)
    check((p.model.sort_key, p.model.sort_reverse) == ("date", True), "tri par défaut suivi par un dossier sans tri")
    p.go_back()
    yield pump(0.5)
    check((p.model.sort_key, p.model.sort_reverse) == ("size", True)
          and win.lookup_action("sort-by").get_state().get_string() == "size", "retour : le dossier retrouve son tri")
    names = [r.name for r in p.model.items if not r.is_dir]
    sizes = [r.size for r in p.model.items if not r.is_dir]
    check(sizes == sorted(sizes, reverse=True), f"fichiers du plus gros au plus petit ({names[:4]})")
    # menu contextuel du fond : sous-menu « Trier »
    from odysseus.ui import menus
    m = menus._background_menu(win, p)
    labels = []
    for i in range(m.get_n_items()):
        sec = m.get_item_link(i, "section")
        for j in range(sec.get_n_items() if sec else 0):
            if sec.get_item_link(j, "submenu") is not None:
                labels.append(sec.get_item_attribute_value(j, "label", None).get_string())
    check(tr("Trier") in labels, f"sous-menu Trier dans le menu du fond ({labels})")
    win.activate_action("win.sort-by", GLib.Variant.new_string("name"))
    win.activate_action("win.sort-reverse", None)
    settings.data["sort_key"] = "name"
    settings["sort_reverse"] = False
    yield pump(0.3)
    check((p.model.sort_key, p.model.sort_reverse) == ("name", False), "tri par nom rétabli")


@step
def filtre(win):
    win.search_btn.set_active(True)
    win.search_entry.set_text("fichier 1")
    yield pump(0.4)
    names = sorted(r.name for r in win.pane.model.items)
    # comme Nautilus : chaque mot dans le nom (« fichier 21 » contient « fichier » et « 1 »)
    check(len(names) == 12 and "fichier 21.txt" in names, f"filtre instantané ({len(names)} éléments)")
    win.search_entry.set_text("2 FIC")
    yield pump(0.4)
    names = [r.name for r in win.pane.model.items]
    check(len(names) == 12 and all("fichier" in n and "2" in n for n in names),
          f"plusieurs mots, dans n'importe quel ordre, casse ignorée ({len(names)} éléments)")
    win.recursive_btn.set_active(True)
    win.search_entry.set_text("md prof")
    yield pump(1.5)
    check(win.pane.mode == "search" and [r.name for r in win.pane.model.items] == ["profond.md"],
          "recherche récursive à plusieurs mots")
    win.search_btn.set_active(False)
    win.recursive_btn.set_active(False)
    yield pump(0.5)
    check(win.pane.mode == "fs" and win.pane.location == D, "retour au dossier après la recherche")


@step
def recherche_double_panneau(win):
    """Le champ est commun aux deux panneaux, même quand ils affichent le même dossier."""
    left = win.pane
    win.workspace.set_dual(True)
    right = win.workspace.other(left)
    yield Wait(5, until=lambda: not right.model.loading)
    left.focus_view()
    yield pump(0.2)
    win.search_btn.set_active(True)
    win.search_entry.set_text("fichier 1")
    yield Wait(3, until=lambda: bool(left.model.filter_text))
    check(bool(left.model.filter_text), "filtre actif à gauche")
    right.focus_view()
    yield pump(0.3)
    check(win.pane is right, "panneau droit actif")
    win.search_btn.set_active(False)
    yield pump(0.3)
    check(not left.model.filter_text and not right.model.filter_text,
          "fermer la recherche après changement de panneau ne laisse aucun filtre invisible")
    # Le délai de recherche récursive ne doit pas transporter la requête de droite à gauche.
    win.recursive_btn.set_active(True)
    win.search_btn.set_active(True)
    win.search_entry.set_text("md prof")
    yield Wait(3, until=lambda: bool(getattr(win, "_search_id", 0)))
    check(bool(getattr(win, "_search_id", 0)), "recherche différée à droite")
    left.focus_view()
    yield pump(0.7)
    check(win.pane is left and left.mode == "fs" and not win.search_bar.get_search_mode(),
          "aucune recherche différée dans le panneau de gauche")
    win.search_btn.set_active(False)
    win.recursive_btn.set_active(False)
    left.focus_view()
    yield pump(0.2)
    win.workspace.set_dual(False)
    yield pump(0.3)


@step
def navigation(win):
    p = win.pane
    p.open(os.path.join(D, "dossier A"))
    yield pump(0.4)
    win.activate_action("win.up", None)
    yield pump(0.4)
    check(p.location == D, "dossier parent")
    check(win.up_btn.get_visible() and win.up_btn.get_action_name() == "win.up", "bouton « Dossier parent »")
    settings["up_button"] = False
    check(not win.up_btn.get_visible(), "bouton « Dossier parent » masqué par le réglage, en direct")
    settings["up_button"] = True
    win.activate_action("win.back", None)
    yield pump(0.4)
    check(p.location == os.path.join(D, "dossier A"), "précédent")
    win.activate_action("win.back", None)
    yield pump(0.4)
    # « // » en tête (habitude de Windows : « //serveur/partage ») : l'application se figeait pour de bon
    from odysseus.app import _inside_archive
    check(not p.open("//serveur-absent/partage") and not _inside_archive("//serveur-absent/partage"),
          "« //serveur/partage » : introuvable, sans figer")
    p.open("/" + D)
    yield pump(0.4)
    check(p.location == D, f"« // » en tête ramené à « / » ({p.location})")
    # boutons latéraux de la souris (8 / 9)
    before = p.location
    p.open(os.path.join(D, "dossier B"))
    yield pump(0.4)
    win._mouse_nav(8, 400.0, 300.0)
    yield pump(0.4)
    check(p.location == before, "bouton « précédent » de la souris")
    win._mouse_nav(9, 400.0, 300.0)
    yield pump(0.4)
    check(p.location == os.path.join(D, "dossier B"), "bouton « suivant » de la souris")
    p.open(D)
    yield pump(0.4)


@step
def retour_a_sa_place(win):
    """« Précédent » (bouton, souris) : comme Nautilus, le dossier d'où l'on vient est sélectionné et la vue reprend
    son défilement (demande de Tof : on repartait du début de la liste)."""
    p = win.pane
    big = os.path.join(D, "beaucoup")
    for i in range(300):
        os.makedirs(os.path.join(big, f"d{i:03d}"), exist_ok=True)
    os.makedirs(os.path.join(big, "d250", "fond"), exist_ok=True)
    for mode in ("list", "grid"):
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
        p.open(big)
        yield Wait(5, until=lambda: not p.model.loading and p.model.get_n_items() == 300)
        yield pump(0.3)
        p.select_names(["d250"])
        yield Wait(5, until=lambda: p.active_view.get_vadjustment().get_value() > 100)     # machine chargée
        yield pump(0.3)
        adj = p.active_view.get_vadjustment()
        left = adj.get_value()
        check(left > 100, f"{mode} : défilé jusqu'à d250 ({left:.0f})")
        p.open(os.path.join(big, "d250", "fond"))
        yield pump(0.6)
        win.activate_action("win.back", None)
        yield Wait(5, until=lambda: abs(p.active_view.get_vadjustment().get_value() - left) < 2)
        yield pump(0.3)
        adj = p.active_view.get_vadjustment()
        sel = [r.name for r in p.selected_recs()]
        check(p.location == big and sel == ["d250"], f"{mode} : retour, dossier visité sélectionné ({sel})")
        check(abs(adj.get_value() - left) < 2, f"{mode} : défilement repris ({adj.get_value():.0f} / {left:.0f})")
        win.activate_action("win.forward", None)
        yield pump(0.6)
        check(p.location == os.path.join(big, "d250", "fond"), f"{mode} : « Suivant » inchangé")
        win.activate_action("win.back", None)
        yield pump(0.4)
        win.activate_action("win.back", None)
        yield pump(0.8)
        sel = [r.name for r in p.selected_recs()]
        check(p.location == D and sel == ["beaucoup"], f"{mode} : deux « Précédent » : « beaucoup » sélectionné ({sel})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    p.open(D)
    yield pump(0.4)
    shutil.rmtree(big)


@step
def creation_renommage(win):
    from odysseus.backend import fileops
    p = win.pane
    path = fileops.make_folder(D, "Nouveau")
    yield pump(0.8)
    check(any(r.name == "Nouveau" for r in p.model.items), "surveillance : nouveau dossier visible")
    fileops.rename(path, "Renommé")
    yield pump(0.8)
    names = [r.name for r in p.model.items]
    check("Renommé" in names and "Nouveau" not in names, "surveillance : renommage visible")


@step
def copie(win):
    COPIED = "fichier 1" + tr(" (copie)") + ".txt"
    win.run_transfer([os.path.join(D, "fichier 1.txt")], os.path.join(D, "dossier B"))
    yield wait_jobs()
    check(os.path.exists(os.path.join(D, "dossier B", "fichier 1.txt")), "copie")
    ob = win.ops_btn
    yield pump(0.3)
    check(not ob.get_visible() or (ob.done_icon.get_visible() and ob.done_icon.get_icon_name() == "object-select-symbolic"),
          f"bouton des opérations : icône « terminé » une fois fini, jamais vide ({ob.get_visible()}, {ob.done_icon.get_icon_name()})")
    win.run_transfer([os.path.join(D, "fichier 1.txt")], D)
    yield wait_jobs()
    check(os.path.exists(os.path.join(D, COPIED)), "copie au même endroit : « (copie) »")
    win.run_transfer([os.path.join(D, COPIED)], os.path.join(D, "dossier B"), move=True)
    yield wait_jobs()
    check(os.path.exists(os.path.join(D, "dossier B", COPIED)), "déplacement")
    win.undo()
    yield wait_jobs()
    check(os.path.exists(os.path.join(D, COPIED)), "annulation du déplacement")


@step
def annuler_retablir(win):
    src, dst = os.path.join(D, "fichier 7.txt"), os.path.join(D, "dossier B", "fichier 7.txt")
    win.run_transfer([src], os.path.join(D, "dossier B"), move=True)
    yield wait_jobs()
    yield pump(0.1)
    check(os.path.exists(dst), "déplacement à annuler")
    check(win.lookup_action("undo").get_enabled() and win.undo_label(win.undo_stack[-1]) ==
          tr("Annuler le déplacement"), "menu : « Annuler le déplacement »")
    win.undo()
    yield wait_jobs()
    yield pump(0.1)
    check(os.path.exists(src) and win.lookup_action("redo").get_enabled(), "annulation, Rétablir disponible")
    win.redo()
    yield wait_jobs()
    check(os.path.exists(dst) and not os.path.exists(src), "rétablir refait le déplacement")
    win.undo()
    yield wait_jobs()
    check(os.path.exists(src), "nouvelle annulation après rétablissement")


@step
def dossier_bloque(win):
    """Un dossier qui ne répond plus (stat figé sur une clé ou un montage réseau) ne doit pas geler
    l'autre panneau : l'attente du verrou de lecture est plafonnée."""
    from odysseus.backend import scanner
    gate = threading.Event()
    real = scanner.scan_local
    lent = os.path.join(D, "dossier A")

    def scan(path, cancel, with_stat=True):
        if path == lent:
            gate.wait(20)          # simule un périphérique qui ne répond pas
        return real(path, cancel, with_stat)
    scanner.scan_local = scan
    try:
        win.activate_action("win.dual", None)
        yield pump(0.5)
        p = win.pane
        other = win.workspace.other(p)
        p.open(lent)
        yield pump(0.2)
        t0 = time.monotonic()
        other.open(os.path.join(D, "dossier B"))
        yield Wait(5, until=lambda: not other.model.loading)
        waited = time.monotonic() - t0
        check(not other.model.loading and waited < 2, f"panneau non gelé par un dossier bloqué ({waited:.1f} s)")
        check(p.model.loading, "le dossier bloqué attend toujours (normal)")
    finally:
        gate.set()
        scanner.scan_local = real
    yield pump(0.5)
    win.activate_action("win.dual", None)
    yield pump(0.3)
    win.pane.open(D)
    yield pump(0.5)


@step
def telephone_mtp(win):
    """Téléphone en MTP (Pixel 7 d'un utilisateur : fenêtre figée en entrant dans DCIM) : l'appareil ne traite
    qu'une demande à la fois. Ni surveillance (posée depuis le fil principal, elle attendait derrière le
    comptage de DCIM/Camera) ni comptage des sous-dossiers. Imité : un dossier déclaré « téléphone »."""
    phone = os.path.join(TMP, "gvfs", "mtp:host=Pixel")
    os.makedirs(os.path.join(phone, "DCIM", "Camera"), exist_ok=True)
    for i in range(3):
        open(os.path.join(phone, "DCIM", "Camera", f"PXL_{i}.jpg"), "w").close()
    back = pretend(os.path.dirname(phone), "fuse.gvfsd-fuse")
    p = win.pane
    try:
        p.open(os.path.join(phone, "DCIM"))
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.4)
        cam = next((r for r in p.model.all if r.name == "Camera"), None)
        check(cam is not None, "DCIM lu")
        check(p.model._monitor is None, "téléphone : aucune surveillance posée (elle figeait la fenêtre)")
        check(cam is not None and cam.get("count") == -1 and not cam.get("count_pending"),
              "téléphone : Camera n'est pas compté (le téléphone reste libre)")
        p.open(os.path.join(phone, "DCIM", "Camera"))
        yield Wait(5, until=lambda: not p.model.loading)
        check(len(p.model.all) == 3, "Camera s'ouvre")
        win.run_transfer([os.path.join(D, "fichier 1.txt")], os.path.join(phone, "DCIM", "Camera"))
        yield Wait(8, until=lambda: any(r.name == "fichier 1.txt" for r in p.model.all))
        check(any(r.name == "fichier 1.txt" for r in p.model.all),
              "copie vers le téléphone : le dossier est relu (pas de surveillance pour la voir)")
    finally:
        back()
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    yield pump(0.3)
    check(p.model._monitor is not None, "dossier local : surveillance toujours posée")


@step
def telephone_occupe(win):
    """Un téléphone ne répond à rien tant qu'un envoi n'est pas fini (GVfs garde son verrou). « Renommer » l'interrogeait
    depuis le fil principal, une fois par lettre tapée : fenêtre figée jusqu'à la fin. Imité : un dossier « téléphone »
    dont les appels système attendent `free` ; ceux du fil principal sont notés — il ne doit y en avoir aucun."""
    phone = os.path.join(TMP, "gvfs", "mtp:host=Occupé")
    os.makedirs(phone)
    for n in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
        with open(os.path.join(phone, n), "w") as f:
            f.write(n)
    back = pretend(os.path.dirname(phone), "fuse.gvfsd-fuse")
    free, asked, real, box = threading.Event(), [], {}, {}
    free.set()

    def spy(name):
        real[name] = getattr(os, name)

        def call(path=".", *a, **k):
            if isinstance(path, str) and path.startswith(phone):
                if threading.current_thread() is threading.main_thread():
                    asked.append((box.get("step"), name))
                else:
                    free.wait(10)
            return real[name](path, *a, **k)
        setattr(os, name, call)
    for name in ("stat", "lstat", "listdir", "scandir", "mkdir", "rename", "open", "access", "readlink"):
        spy(name)
    p = win.pane

    def names():
        return sorted(r.name for r in p.model.all)

    def ask(action, *texts):
        """Ouvre la boîte du nom, tape chaque texte lettre par lettre ; box["ok"] : ce qu'elle en a pensé. Valide."""
        def entry(w):
            if isinstance(w, Adw.EntryRow):
                return w
            c = w.get_first_child()
            while c is not None and (r := entry(c)) is None:
                c = c.get_next_sibling()
            return r if c is not None else None
        box["step"], box["ok"] = action, []
        before = list(Gtk.Window.list_toplevels())
        win.activate_action(action, None)
        yield pump(0.4)
        d = next(w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog))
        for text in texts:
            for i in range(1, len(text) + 1):
                entry(d).set_text(text[:i])
            box["ok"].append(d.get_response_enabled("ok"))
        d.response("ok")
        d.close()
        yield pump(0.3)
    try:
        p.open(phone)
        yield Wait(5, until=lambda: len(p.model.all) == 4)
        yield pump(0.3)
        p.select_names(["a.jpg"])
        free.clear()                                # un envoi commence : le téléphone ne répond plus
        yield from ask("win.rename", "b.jpg", "vacances.jpg")
        check(box["ok"] == [False, True], f"téléphone occupé : nom déjà pris vu dans la liste affichée ({box['ok']})")
        check("a.jpg" in real["listdir"](phone) and manager.running, "le renommage attend son tour, dans un fil")
        free.set()
        yield Wait(8, until=lambda: "vacances.jpg" in names() and p.selected_recs())
        check([r.name for r in p.selected_recs()] == ["vacances.jpg"], "puis il est fait, l'élément sélectionné")
        for action, name in (("win.undo", "a.jpg"), ("win.redo", "vacances.jpg"), ("win.undo", "a.jpg")):
            box["step"] = action
            win.activate_action(action, None)
            yield Wait(8, until=lambda n=name: n in names() and not manager.running)
            check(name in names() and len(names()) == 4, f"{action} : {names()}")
        # « Annuler » pendant l'attente : trop tard pour l'arrêter, mais Ctrl+Z défait bien CE renommage-là
        for action, name in (("win.rename", "tard.jpg"), ("win.undo", "a.jpg"), ("win.redo", "tard.jpg")):
            free.clear()
            if action == "win.rename":
                p.select_names(["a.jpg"])
                yield from ask(action, name)
            else:
                win.activate_action(action, None)
                yield pump(0.3)
            for job in list(manager.running):
                job.cancel()
            free.set()
            yield Wait(8, until=lambda n=name: n in names() and not manager.running)
            check(name in names() and len(names()) == 4, f"{action}, annulé trop tard : {names()}")
        box["step"] = "win.undo"
        win.activate_action("win.undo", None)
        yield Wait(8, until=lambda: "a.jpg" in names() and not manager.running)
        check("a.jpg" in names(), f"l'historique suit : Ctrl+Z défait le dernier renommage ({names()})")
        # arrivé sur le téléphone depuis la lecture : absent de la liste, c'est l'opération qui refuse
        with open(os.path.join(phone, "pris.jpg"), "w") as f:
            f.write("nouveau")
        p.select_names(["b.jpg"])
        before = list(Gtk.Window.list_toplevels())
        yield from ask("win.rename", "pris.jpg")
        yield wait_jobs()
        yield pump(0.4)
        said = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
        check(len(said) == 1 and "pris.jpg" in said[0].get_body() and "b.jpg" in real["listdir"](phone),
              f"nom pris entre-temps : refusé, avec un message ({[w.get_body() for w in said]})")
        with open(os.path.join(phone, "pris.jpg")) as f:
            check(f.read() == "nouveau", "et rien n'est écrasé")
        _close_alerts()
        yield from ask("win.new-folder", "a.jpg", "Photos")
        check(box["ok"] == [False, True], "nouveau dossier : nom déjà pris refusé")
        yield Wait(8, until=lambda: "Photos" in names() and p.selected_recs())
        check([r.name for r in p.selected_recs()] == ["Photos"], "nouveau dossier créé et sélectionné")
        yield from ask("win.new-empty-file", "notes.txt")
        yield Wait(8, until=lambda: "notes.txt" in names())
        p.select_names(["c.jpg", "d.jpg"])
        yield from ask("win.new-folder-with-selection", "Vrac")
        yield Wait(8, until=lambda: "Vrac" in names() and "d.jpg" not in names())
        check(sorted(real["listdir"](os.path.join(phone, "Vrac"))) == ["c.jpg", "d.jpg"], "dossier avec la sélection")
        box["step"] = "renommage multiple"
        p.select_names(["a.jpg", "b.jpg"])
        before = list(Gtk.Window.list_toplevels())
        win.activate_action("win.rename", None)
        yield pump(0.8)
        d = next(w for w in Gtk.Window.list_toplevels() if w not in before and type(w).__name__ == "BatchRenameDialog")
        d.replace_mode.set_active(True)
        d.find_entry.set_text("a.jpg")
        d.replace_entry.set_text("pris.jpg")
        yield pump(0.3)
        check(d.problems and not d.rename_button.get_sensitive(), "renommage multiple : conflit vu dans la liste")
        d.replace_entry.set_text("z.jpg")
        yield pump(0.3)
        d._apply()
        yield Wait(8, until=lambda: "z.jpg" in names())
        check("z.jpg" in names() and "b.jpg" in names(), f"renommage multiple fait ({names()})")
        check(not asked, f"le téléphone n'est jamais interrogé depuis le fil principal ({len(asked)} fois : "
              f"{sorted(set(asked), key=str)})")
    finally:
        free.set()
        for name, fn in real.items():
            setattr(os, name, fn)
        back()
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def nas_releve(win):
    """NAS (retour d'un utilisateur) : photos copiées d'une fenêtre vers le NAS ouvert dans une AUTRE fenêtre,
    absentes jusqu'à F5 ; supprimée, la photo restait affichée. inotify ne voit rien de ce que GIO fait sur un
    partage et GVfs n'a pas de surveillance pour smb : après nos opérations, les dossiers réseau de toutes les
    fenêtres sont relus. Imité : un dossier déclaré « réseau », sa surveillance retirée. Et le glisser vers un
    smb://… ouvert par son URI était refusé au survol (rien ne se passait)."""
    nas = os.path.join(TMP, "nas-photos")
    os.makedirs(nas, exist_ok=True)
    open(os.path.join(nas, "deja.jpg"), "w").close()
    back = pretend(nas, "cifs")
    app = win.get_application()
    w2 = app._new_window(nas)
    p2 = w2.pane
    try:
        yield Wait(5, until=lambda: not p2.model.loading and any(r.name == "deja.jpg" for r in p2.model.all))
        yield pump(0.3)
        if p2.model._monitor is not None:          # aveugle, comme sur un vrai partage smb
            p2.model._monitor.cancel()
            p2.model._monitor = None
        src = os.path.join(D, "fichier 1.txt")
        win.run_transfer([src], nas)
        yield Wait(8, until=lambda: any(r.name == "fichier 1.txt" for r in p2.model.all))
        check(any(r.name == "fichier 1.txt" for r in p2.model.all),
              "NAS dans une autre fenêtre : la copie apparaît sans F5")
        os.makedirs(os.path.join(TMP, "nas-retour"), exist_ok=True)
        win.run_transfer([os.path.join(nas, "fichier 1.txt")], os.path.join(TMP, "nas-retour"), move=True)
        yield Wait(8, until=lambda: not any(r.name == "fichier 1.txt" for r in p2.model.all))
        check(not any(r.name == "fichier 1.txt" for r in p2.model.all),
              "NAS : l'élément parti du partage disparaît sans F5")
        # glisser vers smb://… ouvert par son URI : accepté au survol (avant : « aucune action », dépôt jamais reçu)
        saved_mode, saved_loc = p2.mode, p2.location
        p2.mode, p2.location = "remote", "smb://nas.local/photos"
        p2.current_dir = lambda: nas
        try:
            check(bool(p2.preferred_action(None, None)), "smb://… ouvert par son URI : dépôt accepté au survol")
            check(p2.drop_dir() == nas, "smb://… : déposé dans son chemin FUSE")
        finally:
            p2.mode, p2.location = saved_mode, saved_loc
            del p2.current_dir
    finally:
        back()
        w2.close()
    yield pump(0.3)


@step
def partage_gele(win):
    """Partage réseau qui ne répond plus (NAS éteint, Wi-Fi coupé) : Nautilus se fige. Imité par une
    vraie image FAT montée avec fusefat, processus FUSE gelé (SIGSTOP) : tout appel système sur ses
    chemins bloque, comme sur un cifs / GVfs mort. Déclarée « réseau » pour le test. Chaque geste doit
    rendre la main tout de suite ; un garde-fou dégèle au bout de 14 s pour ne pas bloquer le test."""
    import signal
    from odysseus.backend import folder_columns, folder_sort, fsinfo
    from odysseus.ui import common, icons, menus
    from odysseus.ui.archive_window import open_archive_window
    from odysseus.ui.properties import PropertiesDialog
    if not (shutil.which("mkfs.vfat") and shutil.which("fusefat") and shutil.which("fusermount")):
        log.append("partage gelé : fusefat indisponible, sauté")
        return
    img, nas = os.path.join(TMP, "nas.img"), os.path.join(os.environ["HOME"], "NAS")
    os.makedirs(nas, exist_ok=True)
    subprocess.run(["truncate", "-s", "8M", img], check=True)
    subprocess.run(["mkfs.vfat", img], check=True, capture_output=True)
    proc = subprocess.Popen(["fusefat", "-f", "-o", "rw+", img, nas],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    house = tempfile.mkdtemp(dir=TMP)              # un dossier d'ici, avec un raccourci vers le NAS
    link = os.path.join(house, "NAS")
    os.symlink(nas, link)
    with open(os.path.join(house, "note.txt"), "w") as fh:
        fh.write("d'ici")
    yield Wait(5, until=lambda: os.path.ismount(nas))
    if not os.path.ismount(nas):
        proc.kill()
        log.append("partage gelé : montage fusefat impossible, sauté")
        return
    for d in ("photos", "docs", "froid"):
        os.mkdir(os.path.join(nas, d))
    open(os.path.join(nas, "photos", "vacances.jpg"), "w").close()
    fsinfo.NETWORK.add("fuse.fusefat")
    bm = os.path.join(os.environ["HOME"], ".config", "gtk-3.0", "bookmarks")
    os.makedirs(os.path.dirname(bm), exist_ok=True)
    old_bm = open(bm).read() if os.path.exists(bm) else None
    with open(bm, "a") as fh:
        fh.write(GLib.filename_to_uri(os.path.join(nas, "docs"), None) + "\n")
    p = win.pane
    p.open(os.path.join(nas, "photos"))
    yield Wait(5, until=lambda: not p.model.loading)
    check(any(r.name == "vacances.jpg" for r in p.model.all), "partage lu avant la panne")
    subprocess.run(["sh", "-c", "sync; echo 2 > /proc/sys/vm/drop_caches"], capture_output=True)  # « froid » jamais vu
    os.kill(proc.pid, signal.SIGSTOP)
    guard = threading.Timer(14, lambda: os.kill(proc.pid, signal.SIGCONT))
    guard.start()
    gestures = []

    def timed(name, fn):
        t0 = time.monotonic()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            gestures.append((name, f"erreur {e}"))
            return
        gestures.append((name, time.monotonic() - t0))
    try:
        timed("clic dans le panneau", p._check_location)
        timed("emblèmes (dossier parent)", lambda: icons._parent_writable(os.path.join(nas, "photos", "vacances.jpg")))
        timed("barre latérale (montage / démontage)", win.sidebar._fill_devices)
        timed("signets relus", win.sidebar._fill_bookmarks)
        timed("tri / colonnes du dossier", lambda: (folder_sort.get(os.path.join(nas, "froid")),
                                                    folder_columns.get(os.path.join(nas, "froid"))))
        # écritures aussi (issue ToFpon/Odysseus#83) : le geste rend la main, le choix va au fichier de repli
        timed("tri du dossier enregistré", lambda: folder_sort.save(os.path.join(nas, "froid"), "size", True))
        timed("colonnes du dossier enregistrées",
              lambda: folder_columns.save(os.path.join(nas, "froid"), ["size", "date"], ["size", "date", "type"]))
        timed("colonnes du dossier retirées", lambda: folder_columns.clear(os.path.join(nas, "froid")))
        timed("glisser au-dessus (déplacer ou copier)",
              lambda: p._decide_action(None, os.path.join(nas, "docs"), [os.path.join(D, "fichier 1.txt")]))
        timed("ouvrir un dossier du partage", lambda: p.open(os.path.join(nas, "froid")))
        yield pump(0.5)
        timed("Autres emplacements", lambda: p.open("other-locations:///"))
        yield pump(0.5)
        timed("retour au dossier gelé", lambda: p.open(os.path.join(nas, "froid")))
        yield pump(0.3)
        timed("ouvert par un raccourci", lambda: p.open(os.path.join(link, "froid")))
        yield pump(0.3)
        timed("clic dans ce panneau", p._check_location)
        timed("glisser au-dessus du raccourci",
              lambda: p._decide_action(None, os.path.join(link, "docs"), [os.path.join(D, "fichier 1.txt")]))
        timed("dossier local à côté", lambda: p.open(D))
        yield Wait(3, until=lambda: not p.model.loading)
        check(not p.model.loading, "dossier local lu pendant que le partage est gelé (pas de verrou retenu)")
        # le dossier où se trouve le raccourci, « ~ » le plus souvent : y suivre chaque lien n'en finissait pas
        timed("dossier où se trouve le raccourci", lambda: p.open(house))
        yield Wait(3, until=lambda: not p.model.loading)
        rec = next((r for r in p.model.all if r.path == link), None)
        check(not p.model.loading and len(p.model.all) == 2 and rec.is_dir and not rec.is_broken_link,
              "dossier avec un raccourci vers le partage gelé : lu, le raccourci y est un dossier")
        beats = [time.monotonic()]
        beat = GLib.timeout_add(50, lambda: bool(beats.append(time.monotonic()) or True))
        fsinfo.is_network(link + " 2")          # F2 le demande avant : « rien ici » ne doit pas être retenu
        os.rename(link, link + " 2")                                   # vu par la surveillance du dossier
        yield Wait(2, until=lambda: any(r.path == link + " 2" for r in p.model.all))
        p.select_names(["NAS 2"])
        yield pump(0.5)
        win.activate_action("win.preview", None)
        yield pump(0.5)
        timed("menu du raccourci", lambda: menus.context_menu(win, p, True))
        timed("application par défaut d'une photo du partage",
              lambda: common._default_app(Gio.File.new_for_path(os.path.join(link, "photos", "vacances.jpg"))))
        win.activate_action("win.preview", None)
        yield pump(0.2)
        GLib.source_remove(beat)
        gestures.append(("raccourci renommé, choisi, aperçu", max(b - a for a, b in zip(beats, beats[1:]))))
        os.rename(link + " 2", link)
        timed("chemin complété par Tab",
              lambda: (win.pathbar.entry.set_text(os.path.join(house, "N")), win.pathbar._complete()))
        check(win.pathbar.entry.get_text() == link + "/", "Tab : le raccourci est proposé comme un dossier")
        shown_ = []
        timed("propriétés du raccourci", lambda: shown_.append(PropertiesDialog(win, [link])))
        yield pump(0.2)
        shown_[0].close()
        w = open_archive_window(win.get_application(), os.path.join(D, "paquet.zip"), win)
        timed("dossier du partage dans la fenêtre d'archive", lambda: w.folder.navigate(os.path.join(link, "froid")))
        yield pump(0.2)
        w.close()
        # chercher dans ce dossier, le copier : le raccourci n'est suivi nulle part
        p.start_search("note", True)
        yield Wait(3, until=lambda: p.model.all)
        check([r.name for r in p.model.all] == ["note.txt"], "recherche dans ce dossier : aboutit")
        twin = tempfile.mkdtemp(dir=TMP)
        win.run_transfer([house], twin)
        yield Wait(3, until=lambda: not manager.running)
        check(not manager.running and os.path.islink(os.path.join(twin, os.path.basename(house), "NAS")),
              "ce dossier copié, raccourci compris")

        class FakeMount:                  # le partage vu par GIO : on note la demande de démontage
            asked = []

            def get_name(self):
                return "NAS"

            def get_icon(self):
                return Gio.ThemedIcon.new("folder-remote")

            def get_root(self):
                return Gio.File.new_for_path(nas)

            def can_eject(self):
                return False

            def unmount_with_operation(self, flags, *_a):
                self.asked.append(flags)

        class FakeRow:
            mount, volume, target = FakeMount(), None, nas
        p.open(os.path.join(nas, "photos"))
        yield pump(0.3)
        timed("éjecter le partage", lambda: win.sidebar.eject(FakeRow()))
        yield Wait(3, until=lambda: FakeMount.asked)
        check(FakeMount.asked and FakeMount.asked[0] & Gio.MountUnmountFlags.FORCE,
              "éjecter un partage muet : démontage demandé tout de suite, forcé (pas de « Démonter quand même ? » en boucle)")
        check(not p.location.startswith(nas), "éjecter : le panneau a quitté le partage")
    finally:
        guard.cancel()
        os.kill(proc.pid, signal.SIGCONT)
    slow = [f"{n} ({t if isinstance(t, str) else f'{t:.1f} s'})" for n, t in gestures
            if isinstance(t, str) or t > 0.6]
    check(not slow, "partage gelé : la fenêtre répond à chaque geste" + (" — figée : " + ", ".join(slow) if slow else ""))
    yield pump(0.5)
    p.open(D)
    yield pump(0.3)

    def asleep():
        """Un NAS dont les disques dorment : il répond, mais au bout d'une seconde."""
        subprocess.run(["sh", "-c", "sync; echo 2 > /proc/sys/vm/drop_caches"], capture_output=True)
        os.kill(proc.pid, signal.SIGSTOP)
        threading.Timer(1, lambda: os.kill(proc.pid, signal.SIGCONT)).start()

    def texts(w):
        out = [w.get_title(), w.get_subtitle()] if isinstance(w, Adw.ActionRow) else []
        c = w.get_first_child()
        while c is not None:
            out += texts(c)
            c = c.get_next_sibling()
        return out
    asleep()
    begun = time.monotonic()
    d = PropertiesDialog(win, [os.path.join(nas, "photos", "vacances.jpg")])
    d.present(win)
    check(time.monotonic() - begun < 0.6 and tr("Permissions") not in texts(d), "NAS endormi : ses propriétés s'ouvrent")
    yield Wait(5, until=lambda: tr("Permissions") in texts(d))
    check(tr("Permissions") in texts(d) and tr("Dernière modification") in texts(d), "puis la fiche, quand il répond")
    d.close()
    yield pump(0.5)
    asleep()
    win.drop_files([os.path.join(D, "fichier 1.txt")], os.path.join(link, "docs"), "auto")
    yield Wait(8, until=lambda: not manager.running)
    check(os.path.exists(os.path.join(nas, "docs", "fichier 1.txt")), "NAS endormi : ce qu'on y dépose y arrive")
    subprocess.run(["fusermount", "-u", nas], capture_output=True)
    proc.wait(5)
    fsinfo.NETWORK.discard("fuse.fusefat")
    if old_bm is None:
        os.remove(bm)
    else:
        with open(bm, "w") as fh:
            fh.write(old_bm)
    yield pump(0.5)


@step
def conflits(win):
    answers = iter([("skip", False), ("rename", False), ("replace", True)])
    win._conflict_dialog = lambda c, reply, *_: reply(*next(answers))
    src = os.path.join(D, "fichier 2.txt")
    dst = os.path.join(D, "dossier B")
    with open(os.path.join(dst, "fichier 2.txt"), "w") as f:
        f.write("ancien")
    win.run_transfer([src], dst)
    yield wait_jobs()
    check(open(os.path.join(dst, "fichier 2.txt")).read() == "ancien", "conflit : ignorer")
    win.run_transfer([src], dst)
    yield wait_jobs()
    check(os.path.exists(os.path.join(dst, "fichier 2 (2).txt")), "conflit : garder les deux")
    win.run_transfer([src, os.path.join(D, "fichier 3.txt")], dst)
    yield wait_jobs()
    check(open(os.path.join(dst, "fichier 2.txt")).read().startswith("ligne"), "conflit : remplacer")


@step
def couleurs(win):
    from odysseus.backend import folder_colors
    p = win.pane
    p.model.select_names(["dossier A"])
    yield pump(0.2)
    win.activate_action("win.folder-color", GLib.Variant.new_string("violet"))
    yield pump(0.6)
    meta = folder_colors.read(os.path.join(D, "dossier A"))
    check(bool(meta.get("icon_uri") or meta.get("icon_name")), f"couleur de dossier ({meta})")
    win.activate_action("win.emblem", GLib.Variant.new_string("emblem-favorite"))
    yield pump(0.4)
    check("emblem-favorite" in folder_colors.read(os.path.join(D, "dossier A")).get("emblems", []), "emblème")
    win.activate_action("win.folder-restore", None)
    yield pump(0.3)
    check(not folder_colors.read(os.path.join(D, "dossier A")), "couleur par défaut")


@step
def selection_et_menus(win):
    from odysseus.ui import menus
    p = win.pane
    p.model.select_names(["fichier 3.txt", "doc.pdf"])
    yield pump(0.2)
    check(len(p.selected_recs()) == 2, "sélection")
    m = menus.context_menu(win, p, True)
    check(m.get_n_items() > 3, "menu contextuel fichiers")
    p.model.select_names(["doc.pdf"])
    m = menus.context_menu(win, p, True)
    check(m.get_n_items() > 3, "menu contextuel PDF")
    m = menus.context_menu(win, p, False)
    check(m.get_n_items() > 1, "menu contextuel du fond")
    win._on_context_menu(p, 100.0, 100.0, True)
    yield pump(0.3)
def _marks(widget, out):
    if widget.has_css_class("copy-mark") and widget.get_mapped():
        out.append(widget)
    c = widget.get_first_child()
    while c is not None:
        _marks(c, out)
        c = c.get_next_sibling()
    return out


@step
def autres_emplacements_et_barre_info(win):
    from odysseus.ui import menus
    p = win.pane
    p.model.select_names(["dossier A", "dossier B"])
    yield pump(0.8)
    check(p.status_text().startswith(ntr("{0} dossier sélectionné", "{0} dossiers sélectionnés", 2).format(2)),
          "barre d'info : dossiers sélectionnés")
    p.model.select_names(["dossier A", "fichier 3.txt"])
    yield pump(0.3)
    check(", " in p.status_text(), "barre d'info : dossiers et autres éléments")
    check(menus.folder_menu().get_n_items() >= 3, "menu ⋮ de la barre de chemin")
    p.open("other-locations:///")
    yield pump(0.8)
    check(p.mode == "other" and p.stack.get_visible_child_name() == "other", "page Autres emplacements")
    check(p.pages["other-locations:///"].dev_list.get_first_child() is not None, "Autres emplacements : disques listés")
    win.activate_action("win.back", None)
    yield pump(0.6)
    check(p.mode == "fs" and p.location == D, "retour depuis Autres emplacements")


@step
def marque_copie(win):
    p = win.pane
    p.model.select_names(["fichier 3.txt", "fichier 4.txt"])
    yield pump(0.2)
    win.clip(False)
    yield pump(0.3)
    on = [m for m in _marks(p, []) if m.has_css_class("copied")]
    check(len(on) == 2, f"barre devant les éléments copiés ({len(on)})")
    win.clip(True)
    yield pump(0.3)
    on = [m for m in _marks(p, []) if m.has_css_class("copied")]
    check(not on, "pas de barre pour les éléments coupés")
    win.clip(False)
    from odysseus import features
    features.set_enabled("copy_mark", False)
    yield pump(0.3)
    check(not _marks(p, []), "marque des copies désactivable")
    features.set_enabled("copy_mark", True)
    from odysseus.ui import clipboard
    clipboard.state.clear()


@step
def apercu_proprietes(win):
    p = win.pane
    p.model.select_names(["image.png"])
    win.activate_action("win.preview", None)
    yield pump(1.5)
    check(win.preview is not None and win.preview.get_visible(), "panneau d'aperçu")
    p.model.select_names(["doc.pdf"])
    yield pump(1.5)
    win.activate_action("win.preview", None)
    win.activate_action("win.properties", None)
    yield pump(0.8)
@step
def double_panneau(win):
    win.activate_action("win.dual", None)
    yield pump(0.6)
    ws = win.workspace
    check(ws.dual and len(ws.panes) == 2, "double panneau")
    other = ws.other()
    other.open(os.path.join(D, "dossier B"))
    yield pump(0.5)
    ws.active.model.select_names(["fichier 5.txt"])
    win.to_other(False)
    yield wait_jobs()
    check(os.path.exists(os.path.join(D, "dossier B", "fichier 5.txt")), "copie vers l'autre panneau")
    win.activate_action("win.switch-pane", None)
    yield pump(0.3)
    check(ws.active is other, "changement de panneau")
    win.activate_action("win.dual", None)
    yield pump(0.3)
    check(not ws.dual, "retour en panneau simple")


@step
def double_panneau_deux_dossiers(win):
    """Idée de Tof : deux dossiers sélectionnés + double panneau → le 1er à gauche, le 2e à droite ;
    trois, ou un fichier dans le lot : double panneau ordinaire. Le panneau de gauche gardé n'est plus sorti
    puis remis dans la fenêtre en revenant au panneau simple (saccade)."""
    ws = win.workspace
    p = ws.active
    p.open(D)
    yield pump(0.5)
    p.model.select_names(["dossier A", "dossier B"])
    win.activate_action("win.dual", None)
    yield pump(0.8)
    left, right = ws.paned.get_start_child(), ws.paned.get_end_child()
    check(ws.dual and left.location == os.path.join(D, "dossier A") and right.location == os.path.join(D, "dossier B"),
          f"deux dossiers : A à gauche, B à droite ({left.location} | {right and right.location})")
    ws.set_active(left)
    win.activate_action("win.dual", None)
    yield pump(0.4)
    check(not ws.dual and ws.paned.get_start_child() is left and ws.paned.get_end_child() is None,
          "retour en panneau simple : le panneau de gauche reste en place")
    win.activate_action("win.back", None)
    yield pump(0.5)
    p = ws.active
    p.model.select_names(["dossier A", "fichier 1.txt"])
    win.activate_action("win.dual", None)
    yield pump(0.6)
    check(ws.dual and ws.active.location == D and ws.other().location == D,
          "un dossier et un fichier : double panneau ordinaire")
    win.activate_action("win.dual", None)
    yield pump(0.4)
    os.makedirs(os.path.join(D, "dossier C"), exist_ok=True)
    yield pump(0.6)
    ws.active.model.select_names(["dossier A", "dossier B", "dossier C"])
    win.activate_action("win.dual", None)
    yield pump(0.6)
    check(ws.dual and ws.active.location == D and ws.other().location == D,
          "trois dossiers : double panneau ordinaire")
    win.activate_action("win.dual", None)
    yield pump(0.4)
    os.rmdir(os.path.join(D, "dossier C"))
    yield pump(0.4)


@step
def archives(win):
    p = win.pane
    p.open(os.path.join(D, "paquet.zip"))
    yield pump(2.0)
    check(p.mode == "archive" and any(r.name == "dossier A" for r in p.model.items), "archive parcourue")
    p.activate_position(0)
    yield pump(0.5)
    check(p.inner == "dossier A", "dossier dans l'archive")
    win.activate_action("win.close-archive", None)
    yield pump(0.6)
    p.model.select_names(["paquet.zip"])
    win.activate_action("win.extract-here", None)
    yield wait_jobs()
    yield pump(0.5)
    check(os.path.isdir(os.path.join(D, "paquet")) or os.path.isdir(os.path.join(D, "dossier A (2)"))
          or any(n.startswith("paquet") and os.path.isdir(os.path.join(D, n)) for n in os.listdir(D))
          or os.path.exists(os.path.join(D, "dossier A", "sous", "profond.md")), "extraire ici")


@step
def fenetre_archive(win):
    """Double-clic sur une archive : sa petite fenêtre (comme Archive Browser) — arbre de l'archive à
    gauche, dossier à droite ; glisser (préparé d'avance), extraire vers le dossier de droite."""
    from odysseus.ui.archive_window import ArchiveWindow
    app = win.get_application()
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    rec = [r for r in p.model.items if r.name == "paquet.zip"][0]
    win._on_activated(p, rec)
    yield Wait(5, until=lambda: any(isinstance(w, ArchiveWindow) for w in app.get_windows()))
    aws = [w for w in app.get_windows() if isinstance(w, ArchiveWindow)]
    check(len(aws) == 1 and p.mode == "fs" and p.location == D, "archive dans sa propre fenêtre, dossier gardé")
    if not aws:
        return
    aw = aws[0]
    yield Wait(5, until=lambda: aw.listing is not None)
    names = [aw._entry_at(i).name for i in range(aw.selection.get_n_items())]
    check(names == ["dossier A"] and aw.folder.path == D, f"arbre de l'archive, dossier de l'archive à droite ({names})")
    aw._on_activate(aw.view, 0)                       # double-clic sur un dossier : déplié sur place
    yield pump(0.3)
    names = [aw._entry_at(i).name for i in range(aw.selection.get_n_items())]
    check(names == ["dossier A", "sous"], f"dossier déplié dans l'arbre ({names})")
    aw.filter.set_text("profond")
    yield pump(0.5)
    found = [aw._entry_at(i).path for i in range(aw.selection.get_n_items())]
    check(found == ["dossier A/sous/profond.md"], f"filtre : chemin complet du résultat ({found})")
    aw.filter.set_text("")
    yield pump(0.5)
    win._on_activated(p, rec)
    yield pump(0.3)
    check(len([w for w in app.get_windows() if isinstance(w, ArchiveWindow)]) == 1,
          "même archive : la fenêtre existante revient devant")
    aw.selection.unselect_all()
    aw.select_paths(["dossier A"])
    yield Wait(8, until=lambda: aw.drag.cached("dossier A") is not None)
    cached = aw.drag.cached("dossier A")
    check(cached is not None and os.path.exists(os.path.join(cached, "sous", "profond.md")),
          "sélection extraite d'avance pour le glisser")
    paths = aw.drag.files_for(aw._items())
    check(paths == [cached], f"glisser : fichiers prêts ({paths})")
    dest = tempfile.mkdtemp(dir=D, prefix="depot ")
    aw.copy_into(paths, dest)                        # déposé dans le dossier de droite
    yield wait_jobs()
    yield pump(0.3)
    check(os.path.exists(os.path.join(dest, "dossier A", "sous", "profond.md")), "déposé dans un dossier")
    aw.folder.navigate(dest)
    yield pump(0.6)
    check(any(it.rec.name == "dossier A" for it in aw.folder.store), "dossier de droite suivi après la copie")
    # nouveau dossier dans le panneau de droite : question posée sur la fenêtre d'archive
    before = list(Gtk.Window.list_toplevels())
    aw.folder.activate_action("folder.new-folder", None)          # clic droit → « Nouveau dossier… »
    yield pump(0.5)
    dlg = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
    check(len(dlg) == 1 and dlg[0].get_transient_for() is aw, "nouveau dossier : question sur la fenêtre d'archive")
    if dlg:
        def entry(w):
            if isinstance(w, Adw.EntryRow):
                return w
            c = w.get_first_child()
            while c is not None:
                r = entry(c)
                if r is not None:
                    return r
                c = c.get_next_sibling()
        entry(dlg[0]).set_text("rangement")
        dlg[0].response("ok")
        dlg[0].close()
        yield pump(0.8)
        sel = aw.folder.selection.get_selected_item()
        check(os.path.isdir(os.path.join(dest, "rangement")) and sel is not None and sel.rec.name == "rangement",
              "nouveau dossier créé et sélectionné à droite")
    aw.selection.unselect_all()
    aw.select_paths(["dossier A/sous/profond.md"])
    aw.extract(selection=True)
    yield wait_jobs()
    yield pump(0.3)
    check(os.path.isfile(os.path.join(dest, "profond.md")), f"extraire la sélection à droite ({os.listdir(dest)})")
    dest2 = tempfile.mkdtemp(dir=D, prefix="tout ")
    aw.folder.navigate(dest2)
    aw.extract(selection=False)
    yield wait_jobs()
    yield pump(0.3)
    got = [os.path.relpath(os.path.join(r, f), dest2) for r, _d, fs in os.walk(dest2) for f in fs]
    check(any(g.endswith(os.path.join("sous", "profond.md")) for g in got), f"tout extraire à droite ({got})")
    # déjà là : la question des copies, posée sur la fenêtre d'archive (avant : « dossier A (2) » sans rien demander)
    asked = []

    def answer(c, reply, parent=None):
        asked.append((os.path.basename(c.dst), c.src_is_dir and c.dst_is_dir, parent))
        reply("merge" if c.src_is_dir and c.dst_is_dir else "replace", True)
    old_dialog = win._conflict_dialog
    win._conflict_dialog = answer
    before, mine = sorted(os.listdir(dest2)), os.path.join(dest2, got[0])
    with open(mine, "w") as fh:
        fh.write("retouché")
    aw.extract(selection=False)
    yield wait_jobs()
    yield pump(0.3)
    win._conflict_dialog = old_dialog
    check(asked and asked[0][1] and asked[0][2] is aw, f"tout extraire de nouveau : « Fusionner ? » sur la fenêtre d'archive ({asked})")
    check(sorted(os.listdir(dest2)) == before, f"fusionné, pas de « (2) » ({os.listdir(dest2)})")
    check(open(mine).read() != "retouché" and win.undo_label(win.undo_stack[-1]) == tr("Annuler l'extraction"),
          "remplacé, et le menu dit « Annuler l'extraction »")
    if os.environ.get("ODYSSEUS_UI_GVFS"):
        win.undo()
        yield wait_jobs()
        check(open(mine).read() == "retouché" and win.undo_stack[-1][0] == "extract",
              "Ctrl+Z : l'ancien revient de la corbeille ; l'extraction d'avant reste à annuler")
    root = aw.drag.root
    aw.close()
    yield Wait(3, until=lambda: aw not in app.get_windows())
    check(aw not in app.get_windows() and os.path.exists(cached),
          "fenêtre fermée ; fichiers glissés gardés (une copie peut encore les lire)")
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    settings["archive_window"] = False
    win._on_activated(p, rec)
    yield Wait(5, until=lambda: p.mode == "archive")
    check(p.mode == "archive", "réglage coupé : l'archive s'ouvre dans le panneau")
    settings["archive_window"] = True
    win.activate_action("win.close-archive", None)
    yield pump(0.5)


@step
def lien_casse(win):
    """Lien dont la cible n'existe pas : « Lien (brisé) », pas d'« Ouvrir avec », et à l'ouverture la
    question de Nautilus (le mettre à la corbeille)."""
    from odysseus.ui import views
    folder = tempfile.mkdtemp(dir=D, prefix="liens ")
    os.symlink("/nulle/part/folder-color-revival.py", os.path.join(folder, "casse.py"))
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading and p.model.items)
    rec = p.model.items[0]
    check(rec.is_broken_link and views.cell_text("type", rec, p) == tr("Lien (brisé)"),
          f"lien cassé reconnu ({views.cell_text("type", rec, p)})")
    before = list(Gtk.Window.list_toplevels())
    win._on_activated(p, rec)
    yield pump(0.4)
    dlg = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
    check(len(dlg) == 1 and "folder-color-revival.py" in (dlg[0].get_body() or ""),
          "ouvrir un lien cassé : la question de Nautilus, avec sa cible")
    for d in dlg:
        d.response("cancel")
        d.close()
    yield pump(0.3)
    check(os.path.lexists(os.path.join(folder, "casse.py")), "« Annuler » : le lien reste")
    p.model.select_names(["casse.py"])
    before = list(Gtk.Window.list_toplevels())
    win.activate_action("win.properties", None)
    yield pump(0.6)
    props = [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]

    def titles(w):
        out = []
        if isinstance(w, Adw.PreferencesRow):
            out.append(w.get_title())
        c = w.get_first_child()
        while c is not None:
            out += titles(c)
            c = c.get_next_sibling()
        return out
    shown_titles = titles(props[0]) if props else []
    check(props and tr("Ouvrir avec") not in shown_titles and tr("Dernière modification") in shown_titles,
          f"propriétés d'un lien cassé : ses dates, pas d'« Ouvrir avec » ({shown_titles})")
    for w in props:
        w.close()
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def partage_samba(win):
    """Options de partage d'un dossier (Samba, comme nautilus-share) avec le vrai `net usershare`."""
    import shutil as _sh
    from odysseus.backend import usershare
    from odysseus.ui import icons, menus, share_dialog
    if not _sh.which("net") or subprocess.run(["pgrep", "-x", "smbd"], capture_output=True).returncode:
        print("(Samba absent : étape sautée)")
        return
    folder = os.path.join(D, "a partager")
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o700)
    name = "odysmoke%d" % os.getpid()
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["a partager"])
    yield pump(0.2)
    m = menus.context_menu(win, p, True)
    actions = []
    for i in range(m.get_n_items()):
        sec = m.get_item_link(i, "section")
        for j in range(sec.get_n_items() if sec else 0):
            v = sec.get_item_attribute_value(j, "action", None)
            if v is not None:
                actions.append(v.get_string())
    check("win.share-folder" in actions, "clic droit sur un dossier : « Options de partage… »")
    win.activate_action("win.share-folder", None)
    yield pump(0.5)
    d = share_dialog._last
    check(d is not None and not d.share_row.get_active() and d.name_row.get_text() == "a partager",
          "fenêtre de partage : pas encore partagé, nom proposé = celui du dossier")
    d.share_row.set_active(True)
    d.name_row.set_text(name)
    d.write_row.set_active(True)
    if d.guests:
        d.guest_row.set_active(True)
    yield pump(0.2)
    before = list(Gtk.Window.list_toplevels())
    d.action.emit("clicked")
    yield pump(0.4)
    ask = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
    check(len(ask) == 1, "droits manquants du dossier : question avant de les ajouter")
    for a in ask:
        a.response("add")
        a.close()
    yield pump(0.8)
    try:
        sh = usershare.refresh().get(folder)
        check(sh is not None and sh.name == name and sh.writable and os.stat(folder).st_mode & 0o777 != 0o700,
              f"dossier partagé en écriture, droits ajoutés ({oct(os.stat(folder).st_mode & 0o777)})")
        rec = [r for r in p.model.items if r.name == "a partager"][0]
        check("emblem-shared" in icons.emblems_for(rec), "emblème « partagé » sur le dossier")
        p.model.select_names(["a partager"])
        win.activate_action("win.share-folder", None)
        yield pump(0.5)
        d = share_dialog._last
        check(d.share_row.get_active() and d.name_row.get_text() == name
              and d.action.get_label() == tr("Modifier le partage"), "déjà partagé : la fenêtre le montre")
        d.share_row.set_active(False)
        yield pump(0.2)
        d.action.emit("clicked")
        yield pump(0.8)
        check(usershare.refresh().get(folder) is None and os.stat(folder).st_mode & 0o777 == 0o700,
              f"partage arrêté, droits du dossier remis ({oct(os.stat(folder).st_mode & 0o777)})")
    finally:
        subprocess.run(["net", "usershare", "delete", name], capture_output=True)


@step
def fonction_bloquee(win):
    """Samba absent (seulement « net », de samba-common-bin, comme sur bien des Zorin) : interrupteur
    grisé et éteint dans Préférences → Fonctionnalités, pas d'« Options de partage… »."""
    from odysseus import features
    from odysseus.ui import menus
    from odysseus.ui.dialogs import PreferencesDialog
    saved = features.LIBS["lib:smbd"]
    features.LIBS["lib:smbd"] = "/nulle/part/smbd"
    try:
        check(features.blocked("samba_share") and not features.available("samba_share")
              and features.missing_tools("samba_share") == ["lib:smbd"], "sans le serveur Samba : bloqué")
        d = PreferencesDialog()
        d.set_transient_for(win)
        d.present()
        yield pump(0.6)

        def find(w):
            if isinstance(w, Adw.SwitchRow) and w.get_title() == tr("Partage réseau (Samba)"):
                return w
            c = w.get_first_child()
            while c is not None:
                r = find(c)
                if r is not None:
                    return r
                c = c.get_next_sibling()
        row = find(d)

        def switch(w):
            if isinstance(w, Gtk.Switch):
                return w
            c = w.get_first_child()
            while c is not None:
                r = switch(c)
                if r is not None:
                    return r
                c = c.get_next_sibling()
        sw = switch(row) if row else None
        check(sw is not None and not sw.get_sensitive() and not row.get_active(),
              "Préférences : interrupteur du partage grisé et éteint")
        d.close()
        p = win.pane
        p.open(D)
        yield Wait(5, until=lambda: not p.model.loading)
        p.model.select_names(["dossier A"])
        m = menus.context_menu(win, p, True)
        acts = [m.get_item_link(i, "section").get_item_attribute_value(j, "action", None).get_string()
                for i in range(m.get_n_items()) if m.get_item_link(i, "section")
                for j in range(m.get_item_link(i, "section").get_n_items())
                if m.get_item_link(i, "section").get_item_attribute_value(j, "action", None)]
        check("win.share-folder" not in acts, "sans Samba : pas d'« Options de partage… »")
    finally:
        features.LIBS["lib:smbd"] = saved


@step
def emblemes_droits(win):
    """Comme Nautilus : cadenas (non modifiable), croix (non lisible), lien — plusieurs à la suite,
    après le nom. Le bac à sable tourne en root (qui a tous les droits) : on se fait passer pour
    l'utilisateur 1000."""
    from odysseus.ui import icons
    if os.getuid():
        print("- fichiers à d'autres utilisateurs, impossibles sans être root : test sauté")
        return
    folder = tempfile.mkdtemp(dir=D, prefix="droits ")
    for name, mode, owner in (("a moi.txt", 0o644, 1000), ("systeme", 0o755, 0), ("lost+found", 0o700, 0)):
        path = os.path.join(folder, name)
        if name.endswith(".txt"):
            open(path, "w").close()
        else:
            os.mkdir(path)
        os.chmod(path, mode)
        os.chown(path, owner, owner)
    os.symlink("systeme", os.path.join(folder, "lien"))
    os.chown(folder, 1000, 1000)             # dossier à l'utilisateur : comme Stockage_Linux
    # dans un dossier de root (comme /) : pas de cadenas, seulement la croix sur l'illisible
    for name, mode in (("usr", 0o755), ("secret", 0o700)):
        os.mkdir(os.path.join(folder, "systeme", name))
        os.chmod(os.path.join(folder, "systeme", name), mode)
    saved = icons._ids
    icons._ids = (1000, {1000})
    icons._parent_cache.clear()
    try:
        p = win.pane
        p.open(folder)
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.5)
        shown_ems = {}

        def walk(w):
            if w.has_css_class("name-cell") and getattr(w, "_rec", None) is not None:
                box = w.get_last_child()
                names, c = [], box.get_first_child()
                while c is not None:
                    if c.get_visible():
                        names.append(c.get_icon_name())
                    c = c.get_next_sibling()
                shown_ems[w._rec.name] = names if box.get_visible() else []
            c = w.get_first_child()
            while c is not None:
                walk(c)
                c = c.get_next_sibling()
        walk(p.list_view.view)
        expected = {"a moi.txt": [], "systeme": ["emblem-readonly"],
                    "lost+found": ["emblem-readonly", "emblem-unreadable"],
                    "lien": ["emblem-symbolic-link", "emblem-readonly"]}
        check(shown_ems == expected, f"emblèmes des droits comme Nautilus ({shown_ems})")
        p.open(os.path.join(folder, "systeme"))
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.5)
        shown_ems.clear()
        walk(p.list_view.view)
        check(shown_ems == {"usr": [], "secret": ["emblem-unreadable"]},
              f"dossier de root : pas de cadenas, croix sur l'illisible ({shown_ems})")
    finally:
        icons._ids = saved
        icons._parent_cache.clear()


@step
def sommes_de_controle(win):
    """Fenêtre « Empreintes » (clic droit) : empreintes calculées en une lecture ; coller l'empreinte
    publiée → verdict automatique sur la pastille ; clic droit sur SHA256SUMS → « Vérifier les
    sommes de contrôle… » et fenêtre de résultats."""
    import hashlib
    from odysseus.ui import menus
    folder = tempfile.mkdtemp(dir=D, prefix="empreintes ")
    iso = os.path.join(folder, "zorin.iso")
    with open(iso, "wb") as f:
        f.write(os.urandom(2 << 20))
    data = open(iso, "rb").read()
    sha, md5 = hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["zorin.iso"])
    yield pump(0.2)
    m = menus.context_menu(win, p, True)
    actions = [m.get_item_link(i, "section").get_item_attribute_value(j, "action").unpack()
               for i in range(m.get_n_items())
               for j in range(m.get_item_link(i, "section").get_n_items())
               if m.get_item_link(i, "section").get_item_attribute_value(j, "action") is not None]
    check("win.checksums" in actions, "menu : « Empreintes et comparaison… » sur un fichier")
    before = list(Gtk.Window.list_toplevels())
    win.activate_action("win.checksums", None)
    yield pump(0.2)
    cw = [w for w in Gtk.Window.list_toplevels() if w not in before and type(w).__name__ == "ChecksumWindow"]
    check(len(cw) == 1 and not cw[0].get_modal(), "fenêtre « Empreintes » à part, non modale")
    w = cw[0]
    # collée avant la fin du calcul : pastille grise, puis verdict quand les empreintes arrivent
    w.entry.set_text(f"SHA256 (zorin.iso) = {sha}")
    yield Wait(10, until=lambda: w.verdict is True)
    check(w.verdict is True and w.badge.has_css_class("ok") and w.rows["SHA-256"].has_css_class("success"),
          f"empreinte publiée collée : verdict vert sans clic ({w.result.get_title()}, {w.badge.get_css_classes()})")
    check(w.digests.get("MD5") == md5 and w.rows["MD5"].get_subtitle() == md5,
          "empreintes MD5 / SHA-1 / SHA-256 / SHA-512 affichées")
    check(bool(w.sums.get_description()) and "…" not in w.sums.get_description(),
          f"texte d'aide mis à jour après le calcul ({w.sums.get_description()})")
    w.entry.emit("changed")
    yield pump(0.4)
    check(w.verdict is True and w.badge.has_css_class("ok"), "verdict gardé après un « changed » sans changement")
    w.entry.set_text(md5.upper())
    yield Wait(2, until=lambda: w.verdict is True and w.rows["MD5"].has_css_class("success"))
    check(w.rows["MD5"].has_css_class("success") and not w.rows["SHA-256"].has_css_class("success"),
          "MD5 en majuscules reconnu, ligne MD5 mise en avant")
    # 64 caractères faux : SHA3-256 et BLAKE2s sont calculés en plus avant de conclure
    w.entry.set_text("0" * 64)
    yield Wait(10, until=lambda: w.verdict is False)
    check(w.verdict is False and w.badge.has_css_class("ko") and "SHA3-256" in w.digests,
          f"empreinte fausse : verdict rouge ({w.result.get_title()})")
    w.entry.set_text("bonjour")
    yield pump(0.4)
    check(w.verdict == "unknown" and w.badge.has_css_class("unknown"), "empreinte non reconnue : pastille orange")
    w.entry.set_text("")
    yield pump(0.4)
    check(w.verdict is None and not w.result.get_visible(), "champ vidé : verdict effacé")
    w.close()
    yield pump(0.3)
    with open(os.path.join(folder, "SHA256SUMS"), "w") as f:
        f.write(f"{sha}  zorin.iso\n{'0' * 64}  absent.iso\n")
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["SHA256SUMS"])
    yield pump(0.2)
    m = menus.context_menu(win, p, True)
    actions = [m.get_item_link(i, "section").get_item_attribute_value(j, "action").unpack()
               for i in range(m.get_n_items())
               for j in range(m.get_item_link(i, "section").get_n_items())
               if m.get_item_link(i, "section").get_item_attribute_value(j, "action") is not None]
    check("win.verify-checksums" in actions, "menu : « Vérifier les sommes de contrôle… » sur SHA256SUMS")
    before = list(Gtk.Window.list_toplevels())
    win.activate_action("win.verify-checksums", None)
    yield wait_jobs()
    yield pump(0.5)
    res = [w for w in Gtk.Window.list_toplevels() if w not in before and type(w).__name__ == "ChecksumResults"]
    check(len(res) == 1 and [r["status"] for r in res[0].results] == ["ok", "missing"],
          f"vérification : fenêtre de résultats ({[r['status'] for r in res[0].results] if res else None})")
    for w in res:
        w.close()
    from odysseus import features
    features.set_enabled("checksums", False)
    m = menus.context_menu(win, p, True)
    actions = [m.get_item_link(i, "section").get_item_attribute_value(j, "action").unpack()
               for i in range(m.get_n_items())
               for j in range(m.get_item_link(i, "section").get_n_items())
               if m.get_item_link(i, "section").get_item_attribute_value(j, "action") is not None]
    check("win.verify-checksums" not in actions and "win.checksums" not in actions, "sommes de contrôle désactivables")
    features.set_enabled("checksums", True)
    yield pump(0.2)


@step
def quitter_double_panneau_focus(win):
    """Sortie du double panneau, focus dans la recherche alors qu'un panneau l'avait avant
    (« Error finding last focus widget of GtkPaned ») : le focus reste dans le champ, sans
    resélectionner le texte ; focus dans le panneau retiré → rendu au panneau gardé."""
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    if not win.is_dual():
        win.activate_action("win.dual", None)
        yield pump(0.5)
    win.workspace.other(win.pane).focus_view()
    yield pump(0.2)
    win.search_bar.set_search_mode(True)
    win.search_entry.set_text("abc")
    win.search_entry.grab_focus()
    win.search_entry.select_region(3, 3)
    yield pump(0.3)
    win.activate_action("win.dual", None)
    yield pump(0.5)
    focus = win.get_focus()
    check(not win.is_dual() and focus is not None and focus.is_ancestor(win.search_entry),
          f"sortie du double panneau : focus gardé dans la recherche ({type(focus).__name__})")
    bounds = win.search_entry.get_selection_bounds()
    check(not bounds or bounds[0] == bounds[1], f"texte de la recherche non resélectionné ({bounds})")
    win.search_entry.set_text("")
    win.search_bar.set_search_mode(False)
    yield pump(0.3)
    win.activate_action("win.dual", None)
    yield pump(0.5)
    other = win.workspace.other(win.pane)
    other.focus_view()
    win.workspace.set_active(win.pane)
    yield pump(0.2)
    win.activate_action("win.dual", None)
    yield pump(0.5)
    focus = win.get_focus()
    check(focus is not None and focus.is_ancestor(win.pane), "focus du panneau retiré rendu au panneau gardé")


@step
def recherche_changement_vue(win):
    """Le texte du champ et les fichiers visibles doivent rester cohérents à travers F9."""
    base = tempfile.mkdtemp(dir=D, prefix="filtre ")
    for name in ("note.txt", "photo.jpg"):
        open(os.path.join(base, name), "w").close()
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    win.recursive_btn.set_active(False)
    win.search_bar.set_search_mode(True)
    win.search_entry.set_text("note")
    yield Wait(5, until=lambda: p.model.filter_text == "note")
    win.columns_btn.set_active(True)
    col = p.miller.active_column
    yield Wait(5, until=lambda: not col.model.loading)
    check([r.name for r in col.model.items] == ["note.txt"], "liste → colonnes : filtre conservé")
    win.search_entry.set_text("photo")
    yield Wait(5, until=lambda: col.model.filter_text == "photo")
    win.columns_btn.set_active(False)
    yield Wait(5, until=lambda: not p.model.loading)
    check([r.name for r in p.model.items] == ["photo.jpg"], "colonnes → liste : filtre modifié repris")
    win.columns_btn.set_active(True)
    yield Wait(5, until=lambda: not p.miller.active_column.model.loading)
    win.search_bar.set_search_mode(False)
    win.columns_btn.set_active(False)
    yield Wait(5, until=lambda: not p.model.loading)
    check(len(p.model.items) == 2, "recherche fermée en colonnes : aucun filtre invisible au retour")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_retour_local(win):
    """Décocher Sous-dossiers retire aussitôt les résultats imbriqués puis sélectionne le meilleur local."""
    root = tempfile.mkdtemp(dir=D, prefix="retour local ")
    os.makedirs(os.path.join(root, "ailleurs", "Photo"))
    os.mkdir(os.path.join(root, "Photos"))
    p = win.pane
    p.open(root)
    yield Wait(5, until=lambda: not p.model.loading)
    win.recursive_btn.set_active(True)
    win.search_bar.set_search_mode(True)
    win.search_entry.set_text("Photo")
    yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Photo"])
    check([r.name for r in p.selected_recs()] == ["Photo"], "recherche récursive : Photo imbriqué")
    win.recursive_btn.set_active(False)
    check("Photo" not in [r.name for r in p.selected_recs()], "retour local : Photo imbriqué écarté immédiatement")
    yield Wait(5, until=lambda: not p.model.loading)
    check([r.name for r in p.selected_recs()] == ["Photos"], "retour local : Photos sélectionné après lecture")
    win.search_entry.emit("activate")
    yield pump(0.5)
    check(p.location == os.path.join(root, "Photos"), "une seule Entrée ouvre Photos")
    win.search_bar.set_search_mode(False)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_fleche_immediate(win):
    """La flèche suit la dernière lettre saisie, même avant le signal différé de Gtk.SearchEntry."""
    root = tempfile.mkdtemp(dir=D, prefix="flèche ")
    for name in ("Photo", "Photos"):
        os.mkdir(os.path.join(root, name))
    p = win.pane
    for recursive in (False, True):
        p.open(root)
        yield Wait(5, until=lambda: not p.model.loading)
        win.recursive_btn.set_active(recursive)
        win.search_bar.set_search_mode(True)
        win.search_entry.grab_focus()
        win.search_entry.set_text("Photo")
        yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Photo"])
        check([r.name for r in p.selected_recs()] == ["Photo"], "avant la flèche : Photo sélectionné")
        win.search_entry.insert_text("s", 5)
        handled = win._on_search_key(None, Gdk.KEY_Down, 0, 0)
        if recursive:
            focus = win.get_focus()
            check(handled and not p.selected_recs() and focus is not None and focus.is_ancestor(win.search_entry),
                  "↓ attend les nouveaux résultats récursifs dans le champ")
            yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Photos"])
            handled = win._on_search_key(None, Gdk.KEY_Up, 0, 0)
        focus = win.get_focus()
        check(handled and focus is not None and focus.is_ancestor(p.active_view)
              and [r.name for r in p.selected_recs()] == ["Photos"],
              "la flèche rejoint Photos et non Photo")
        win.search_bar.set_search_mode(False)
    win.recursive_btn.set_active(False)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_navigation_immediate(win):
    """Une saisie en attente ne doit jamais filtrer le dossier ouvert entre-temps."""
    root = tempfile.mkdtemp(dir=D, prefix="navigation ")
    dest = os.path.join(root, "autre")
    os.mkdir(dest)
    for name in ("Photo", "Musique"):
        os.mkdir(os.path.join(dest, name))
    p = win.pane
    win.recursive_btn.set_active(False)
    win.search_bar.set_search_mode(True)
    p.open(dest)
    yield Wait(5, until=lambda: not p.model.loading)
    check(win.search_bar.get_search_mode(), "champ encore vide conservé en changeant de dossier")
    win.search_entry.set_text("Musique")
    yield Wait(3, until=lambda: [r.name for r in p.model.items] == ["Musique"])
    check([r.name for r in p.model.items] == ["Musique"], "la nouvelle saisie filtre le dossier courant")
    win.search_bar.set_search_mode(False)
    for recursive in (False, True):
        p.open(root)
        yield Wait(5, until=lambda: not p.model.loading)
        win.recursive_btn.set_active(recursive)
        win.search_bar.set_search_mode(True)
        win.search_entry.set_text("Photo")
        if recursive:
            yield Wait(3, until=lambda: bool(getattr(win, "_search_id", 0)))
            check(bool(getattr(win, "_search_id", 0)), "délai actif avant de changer de dossier")
        p.open(dest)
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.7)
        check(not win.search_bar.get_search_mode() and p.mode == "fs" and p.location == dest
              and {r.name for r in p.model.items} == {"Photo", "Musique"},
              f"changement de dossier avant la recherche : tous les éléments visibles (récursif={recursive})")
        win.search_bar.set_search_mode(False)
    win.recursive_btn.set_active(False)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_effacement(win):
    """Les résultats imbriqués ne doivent plus être sélectionnés pendant la relecture du dossier."""
    root = tempfile.mkdtemp(dir=D, prefix="effacement ")
    os.makedirs(os.path.join(root, "Photos", "Vacances"))
    p = win.pane
    p.open(root)
    yield Wait(5, until=lambda: not p.model.loading)
    win.recursive_btn.set_active(True)
    for fermer in (False, True):
        win.search_bar.set_search_mode(True)
        win.search_entry.set_text("Vacances")
        yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Vacances"])
        check([r.name for r in p.selected_recs()] == ["Vacances"], "résultat imbriqué sélectionné")
        if fermer:
            win.search_bar.set_search_mode(False)
        else:
            win.search_entry.set_text("")
            win._on_search_key(None, Gdk.KEY_Down, 0, 0)
        # Avant le prochain tour de boucle GTK, la lecture locale n'a pas encore livré ses lignes.
        check(p.mode == "fs" and not p.selected_recs() and not p.model.items,
              f"aucun ancien résultat accessible pendant la relecture (fermeture={fermer})")
        yield Wait(5, until=lambda: not p.model.loading)
        check([r.name for r in p.model.items] == ["Photos"], "seul le dossier local est affiché")
    win.recursive_btn.set_active(False)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_entree_immediate(win):
    """La dernière lettre change le meilleur résultat avant le signal différé de Gtk.SearchEntry."""
    root = tempfile.mkdtemp(dir=D, prefix="saisie ")
    for name in ("Photo", "Photos"):
        os.mkdir(os.path.join(root, name))
    p = win.pane
    for recursive in (False, True):
        p.open(root)
        yield Wait(5, until=lambda: not p.model.loading)
        win.recursive_btn.set_active(recursive)
        win.search_bar.set_search_mode(True)
        win.search_entry.set_text("Photo")
        yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Photo"])
        check([r.name for r in p.selected_recs()] == ["Photo"], "recherche initiale sur Photo")
        win.search_entry.insert_text("s", 5)
        win.search_entry.emit("activate")
        if recursive:
            yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["Photos"])
            yield pump(0.7)  # laisser passer aussi le signal différé et les 350 ms
            check(p.mode == "search" and [r.name for r in p.selected_recs()] == ["Photos"],
                  "Entrée immédiate : relance la recherche récursive sans ouvrir Photo")
            win.search_entry.emit("activate")
        yield pump(0.5)
        check(p.location == os.path.join(root, "Photos"), f"Entrée ouvre Photos ({p.location})")
        win.search_bar.set_search_mode(False)
    win.recursive_btn.set_active(False)
    yield pump(0.2)


@step
def recherche_comme_nautilus(win):
    """Signalé par un utilisateur : taper « u » dans / doit sélectionner usr (le meilleur résultat),
    Entrée l'ouvre, et la recherche se termine (avant : le filtre « u » restait sur /usr, où seul
    « include » s'affichait). Dans le dossier, puis dans les sous-dossiers."""
    root = tempfile.mkdtemp(dir=D, prefix="racine ")
    for d in ("usr", "run", "bin.usr-is-merged", "lib.usr-is-merged", "etc"):
        os.makedirs(os.path.join(root, d))
    usr_children = ("bin", "games", "include", "lib", "share", "src")
    for d in usr_children:
        os.makedirs(os.path.join(root, "usr", d))
    p = win.pane
    for recursive in (False, True):
        p.open(root)
        yield Wait(5, until=lambda: not p.model.loading)
        win.recursive_btn.set_active(recursive)
        win.search_bar.set_search_mode(True)
        yield pump(0.2)
        win.search_entry.set_text("u")
        yield Wait(5, until=lambda: [r.name for r in p.selected_recs()] == ["usr"])
        how = "sous-dossiers" if recursive else "dossier"
        check([r.name for r in p.selected_recs()] == ["usr"],
              f"recherche ({how}) : « u » sélectionne usr d'office ({[r.name for r in p.selected_recs()]})")
        win.search_entry.emit("activate")
        yield Wait(5, until=lambda: p.location == os.path.join(root, "usr") and not p.model.loading)
        yield pump(0.4)
        names = sorted(r.name for r in p.model.items)
        check(p.location == os.path.join(root, "usr") and not win.search_bar.get_search_mode()
              and names == sorted(usr_children),
              f"recherche ({how}) : Entrée ouvre usr, recherche terminée, tout son contenu ({names})")
    win.recursive_btn.set_active(False)
    yield pump(0.2)


@step
def signets_doublons_thunar(win):
    """Thunar met souvent les dossiers de l'utilisateur en signets : comme Nautilus, ils ne sont pas
    affichés une seconde fois, et le fichier des signets (partagé avec Thunar) n'est pas touché."""
    from odysseus.backend import bookmarks
    home = os.environ["HOME"]
    docs, projets = os.path.join(home, "Documents"), os.path.join(home, "Projets")
    os.makedirs(docs, exist_ok=True)
    os.makedirs(projets, exist_ok=True)
    os.makedirs(os.environ["XDG_CONFIG_HOME"], exist_ok=True)
    with open(os.path.join(os.environ["XDG_CONFIG_HOME"], "user-dirs.dirs"), "w") as f:
        f.write('XDG_DOCUMENTS_DIR="$HOME/Documents"\n')
    GLib.reload_user_special_dirs_cache()
    os.makedirs(os.path.dirname(bookmarks.BOOKMARKS_FILE), exist_ok=True)
    content = f"{GLib.filename_to_uri(docs)}\n{GLib.filename_to_uri(projets)}\n"
    with open(bookmarks.BOOKMARKS_FILE, "w") as f:
        f.write(content)
    sb = win.sidebar
    sb.fill_places()
    sb._fill_bookmarks()
    yield pump(0.5)

    def targets(lb):
        out, r = [], lb.get_first_child()
        while r is not None:
            out.append(getattr(r, "target", None))
            r = r.get_next_sibling()
        return out
    check(docs in targets(sb.places_list), "Documents parmi les emplacements")
    check(targets(sb.bm_list) == [projets],
          f"signets : Documents (doublon de Thunar) masqué, Projets affiché ({targets(sb.bm_list)})")
    check(open(bookmarks.BOOKMARKS_FILE).read() == content, "fichier des signets intact (Thunar garde les siens)")
    os.unlink(bookmarks.BOOKMARKS_FILE)
    os.unlink(os.path.join(os.environ["XDG_CONFIG_HOME"], "user-dirs.dirs"))
    GLib.reload_user_special_dirs_cache()
    sb.fill_places()
    yield pump(0.3)


@step
def ce_pc_et_bureau(win):
    """Barre latérale : Bureau et « Ce PC » en option, suivis en direct ; la page « Ce PC »
    montre dossiers et disques, avec l'espace libre lu en asynchrone."""
    from odysseus.settings import settings
    from odysseus.ui.sidebar import SidebarRow

    def targets():
        out, row = [], win.sidebar.places_list.get_first_child()
        while row is not None:
            if isinstance(row, SidebarRow) and row.get_visible():
                out.append(row.target)
            row = row.get_next_sibling()
        return out
    desktop = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
    check("computer:///" not in targets() and desktop not in targets(), "par défaut : ni « Ce PC » ni Bureau")
    settings["sidebar_this_pc"] = True
    settings["sidebar_desktop"] = True
    yield pump(0.3)
    t = targets()
    check(t and t[0] == "computer:///", f"« Ce PC » en tête de la barre latérale ({t[:2]})")
    check(desktop in t or not os.path.isdir(desktop or "/nulle/part"), "Bureau affiché sur demande")
    p = win.pane
    p.open("computer:///")
    yield pump(1.0)
    check(p.stack.get_visible_child_name() == "computer", "page « Ce PC » affichée")
    page = p.pages["computer:///"]
    folders = page.sections["folders"][1]
    drives = page.sections["drives"][1]
    n_folders = 0
    c = folders.get_first_child()
    while c is not None:
        n_folders += 1
        c = c.get_next_sibling()
    root = drives.get_first_child()
    check(n_folders >= 1 and root is not None and root.place.target == "/", "Ce PC : dossiers et disque système")
    check(all(w.get_visible() for w in page.sections["folders"]), "Ce PC : dossiers affichés par défaut")
    settings["this_pc_folders"] = False
    yield pump(0.2)
    tile = drives.get_first_child()           # tuiles recréées par _fill
    check(not any(w.get_visible() for w in page.sections["folders"]) and tile is not None and tile.get_mapped(),
          "Ce PC : dossiers masqués en direct, disques toujours là")
    settings["this_pc_folders"] = True
    yield pump(0.2)
    check(all(w.get_visible() for w in page.sections["folders"]), "Ce PC : dossiers revenus")
    root = drives.get_first_child()
    check(root.bar.get_visible() and 0 < root.bar.get_value() <= 1,
          f"Ce PC : espace du disque système ({root.info.get_text()})")
    check(win.sidebar.current == "computer:///", "barre latérale : « Ce PC » sélectionné")
    check(not win.sidebar.other_list.get_visible(), "« Ce PC » affiché : « Autres emplacements » masqué")
    check(hasattr(page, "address") and page.address.get_ancestor(type(page)) is page,
          "Ce PC : barre « Se connecter à un serveur »")
    # emplacement réseau découvert (Freebox…) : tuile dans « Emplacements réseau », un clic l'ouvre
    from odysseus.backend.scanner import Rec
    rec = Rec("Freebox", None, True)
    rec.uri = "smb://freebox/"
    opened = []
    real_open = p.open
    p.open = lambda loc, *a, **k: opened.append(loc)
    try:
        page._net_recs = [rec]
        page._fill()
        net = page.sections["network"][1]
        tile = net.get_first_child()
        while tile is not None and tile.place.target != "smb://freebox/":
            tile = tile.get_next_sibling()
        check(tile is not None and page.sections["network"][0].get_visible(), "Ce PC : réseau découvert affiché")
        if tile is not None:
            page._activate(tile)
        check(opened == ["smb://freebox/"], f"Ce PC : clic sur un emplacement réseau ({opened})")
    finally:
        p.open = real_open
        page._net_recs = []
    folders.emit("child-activated", folders.get_first_child())
    yield pump(0.5)
    check(p.mode == "fs" and p.location == os.path.expanduser("~"), "Ce PC : clic sur un dossier l'ouvre")
    # menu de l'espace vide : « Ouvrir en tant qu'administrateur » (admin:// absent du bac à sable :
    # la fonctionnalité est déclarée disponible le temps du test)
    from odysseus.ui import menus
    from odysseus import features
    real = features.available
    features.available = lambda fid: True if fid == "admin" else real(fid)
    try:
        m = menus._background_menu(win, p)
    finally:
        features.available = real
    actions = [a.unpack() for i in range(m.get_n_items())
               for j in range(m.get_item_link(i, "section").get_n_items())
               if (a := m.get_item_link(i, "section").get_item_attribute_value(j, "action")) is not None]
    check("win.open-admin-folder" in actions, "menu de l'espace vide : « Ouvrir en tant qu'administrateur »")
    settings["sidebar_this_pc"] = False
    settings["sidebar_desktop"] = False
    yield pump(0.3)
    check("computer:///" not in targets() and desktop not in targets(), "options coupées : retirés en direct")
    check(win.sidebar.other_list.get_visible(), "« Ce PC » coupé : « Autres emplacements » revient")
    # libellés fixes lisibles en entier, quelle que soit la langue (« Autres emplacements »…), même
    # avec une police plus grande (Zorin : texte agrandi), et suivis en direct
    gs = Gtk.Settings.get_default()
    font = gs.get_property("gtk-font-name")
    gs.set_property("gtk-font-name", "Sans 15")
    yield pump(0.6)
    short = []
    for lb in (win.sidebar.places_list, win.sidebar.other_list):
        r = lb.get_first_child()
        while r is not None:
            if hasattr(r, "label") and r.label.get_layout().is_ellipsized():
                short.append(r.label.get_text())
            r = r.get_next_sibling()
    check(not short, f"barre latérale : libellés fixes en entier ({short or 'aucun abrégé'})")
    gs.set_property("gtk-font-name", font)
    yield pump(0.3)


@step
def espace_sous_le_dernier(win):
    """Comme Nautilus : défilé tout en bas, il reste sous le dernier élément de quoi loger la
    barre d'info (elle ne cache pas la dernière ligne)."""
    folder = tempfile.mkdtemp(dir=D, prefix="beaucoup ")
    for i in range(150):
        open(os.path.join(folder, f"fichier {i:03}.txt"), "w").close()
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    for mode, cls in (("list", "row"), ("grid", "child"), ("columns", "row")):
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
        yield pump(0.6)
        sws = []

        def walk(w):
            if isinstance(w, Gtk.ScrolledWindow) and w.get_mapped():
                sws.append(w)
            c = w.get_first_child()
            while c is not None:
                walk(c)
                c = c.get_next_sibling()
        # en colonnes : celle de ce dossier, pas /tmp, plus longue, où d'autres programmes écrivent au même moment
        walk(p.miller.columns[-1] if mode == "columns" else p)
        sw = max(sws, key=lambda w: w.get_vadjustment().get_upper())
        adj = sw.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        yield pump(0.6)
        bottom = 0

        def rows(w):
            nonlocal bottom
            if w.get_css_name() == cls and w.get_mapped():
                ok, b = w.compute_bounds(sw)
                if ok:
                    bottom = max(bottom, b.get_y() + b.get_height())
            c = w.get_first_child()
            while c is not None:
                rows(c)
                c = c.get_next_sibling()
        rows(sw)
        gap = sw.get_height() - bottom
        check(gap >= 30, f"vue {mode} : espace sous le dernier élément ({gap:.0f} px)")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield pump(0.3)


@step
def extractions_un_seul_toast(win):
    """Plusieurs archives extraites d'un coup : un seul toast à la fin, pas un par archive."""
    import zipfile
    from odysseus.ui import actions_archives
    folder = tempfile.mkdtemp(dir=D, prefix="lot archives ")
    names = [f"archive {i}.zip" for i in range(1, 4)]
    for n in names:
        with zipfile.ZipFile(os.path.join(folder, n), "w") as z:
            z.writestr("a.txt", "a")
            z.writestr("b.txt", "b")
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    shown_toasts = []
    real = actions_archives.toast
    actions_archives.toast = lambda _w, text, *a, **k: shown_toasts.append(text)
    try:
        p.model.select_names(names)
        win.activate_action("win.extract-here", None)
        yield wait_jobs()
        yield pump(0.5)
    finally:
        actions_archives.toast = real
    dirs = sorted(n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n)))
    check(dirs == ["archive 1", "archive 2", "archive 3"], f"extraire ici × 3 ({dirs})")
    check(len(shown_toasts) == 1, f"extractions : un seul toast ({shown_toasts})")


@step
def corbeille(win):
    p = win.pane
    p.open(D)
    yield Wait(10, until=lambda: not p.model.loading)
    p.model.select_names(["fichier 7.txt"])
    win.activate_action("win.trash", None)
    yield wait_jobs()
    yield pump(0.5)
    check(not os.path.exists(os.path.join(D, "fichier 7.txt")), "mise à la corbeille")


@step
def outils(win):
    p = win.pane
    p.model.select_names(["doc.pdf"])
    for a in ("pdf-compress", "pdf-merge", "pdf-watermark", "pdf-pages"):
        win.activate_action("win." + a, None)
        yield pump(0.6)
    # fusion : nom avec « & » affiché (il était vide), et le même PDF deux fois : la ligne glissée est la bonne
    from odysseus.ui.pdf_dialogs import MergeDialog
    amp = os.path.join(D, "Tom & Jerry.pdf")
    shutil.copy(os.path.join(D, "doc.pdf"), amp)
    merge = MergeDialog(win, [amp, amp])
    first, second = merge.rows
    check("&amp;" in first.get_title(), f"fusion : nom protégé ({first.get_title()})")
    check(merge.drop_on(second.key, first) and merge.rows == [second, first], "fusion : même PDF deux fois, bonne ligne")
    os.remove(amp)
    win.content_search(D)
    yield pump(0.3)
    sw = [w for w in Gtk.Window.list_toplevels() if type(w).__name__ == "ContentSearchWindow"]
    check(bool(sw), "fenêtre de recherche de contenu")
    if sw:
        sw[0].entry.set_text("bonjour")
        sw[0].start()
        end = time.time() + 5
        while sw[0]._running and time.time() < end:
            yield pump(0.1)
        check(sw[0].store.get_n_items() > 0, f"résultats de recherche ({sw[0].store.get_n_items()})")
        # remplacement : ligne vidée proposée, texte invalide signalé, aperçu à refaire si le texte change
        w = sw[0]
        d2 = os.path.join(D, "remplacer")
        os.makedirs(d2, exist_ok=True)
        with open(os.path.join(d2, "a.txt"), "w") as f:
            f.write("effacer\ngarder\n")
        w._set_folder(d2)
        w.mode_replace.set_active(True)
        w.entry.set_text("effacer")
        w.start()
        yield Wait(5, until=lambda: not w._running)
        check(w.store.get_n_items() == 1 and w.store.get_item(0).after == "" and w.apply_btn.get_sensitive(),
              "remplacer par rien : la ligne est proposée")
        w.replace.set_text("autre")
        check(not w.apply_btn.get_sensitive(), "texte de remplacement changé : aperçu à refaire")
        w.replace.set_text("")
        check(w.apply_btn.get_sensitive(), "texte de l'aperçu remis : remplacement possible")
        w._replace({it.m.path: {it.m.line: it.m.text} for it in [w.store.get_item(0)]}, False)
        yield pump(1.2)
        with open(os.path.join(d2, "a.txt")) as f:
            check(f.read() == "\ngarder\n", "ligne vidée")
        w.regex.set_active(True)
        w.entry.set_text("garder")
        w.replace.set_text(r"\g<nom>")
        w.start()
        yield Wait(3, until=lambda: not w._running)
        check(not w._running and "nom" in w.status.get_text(), f"remplacement invalide signalé ({w.status.get_text()})")
        shutil.rmtree(d2)
        w.close()
    p.model.select_names(["image.png"])
    win.activate_action("win.annotate", None)
    yield pump(0.6)
    ann = [w for w in Gtk.Window.list_toplevels() if type(w).__name__ == "AnnotateWindow"]
    check(bool(ann), "fenêtre d'annotation")
    for w in ann:
        w.dirty = False
        w.close()
    win.activate_action("app.preferences", None)
    app.activate_action("preferences", None)
    yield pump(0.5)
    # onglet Composants : programmes groupés par usage, une commande pour tout ce qui manque
    from odysseus import features
    from odysseus.ui.dialogs import PreferencesDialog
    real = features.present
    features.present = lambda name: name not in ("qpdf", "lz4") and real(name)
    try:
        prefs = PreferencesDialog()
        cmd = getattr(prefs, "install_command", "")
        check("qpdf" in cmd and "lz4" in cmd and cmd.startswith(("sudo apt install ", "sudo pacman -S ")),
              f"composants : commande d'installation de ce qui manque ({cmd})")
        prefs.destroy()
    finally:
        features.present = real
    # listes déroulantes : choix longs en entier (libadwaita les abrégeait), coche sur le choix actuel
    from odysseus.ui.common import combo_row
    cw = Adw.PreferencesWindow(transient_for=win)
    cg = Adw.PreferencesGroup()
    crow = combo_row("Standard-Unterordner", ["Intelligent (bei mehreren Elementen)", "Immer", "Nie"], 0)
    cg.add(crow)
    cpage = Adw.PreferencesPage()
    cpage.add(cg)
    cw.add(cpage)
    cw.present()
    yield pump(0.5)
    crow.activate()
    yield pump(0.6)

    def combo_state():
        out = []

        def walk(x):
            if hasattr(x, "_check"):
                out.append((x._label.get_label(), x._label.get_layout().is_ellipsized(), x._check.get_opacity()))
            c = x.get_first_child()
            while c is not None:
                walk(c)
                c = c.get_next_sibling()
        walk(crow)
        return out
    st = combo_state()
    check(len(st) == 3 and not any(e for _l, e, _o in st) and [o for *_x, o in st] == [1, 0, 0],
          f"liste déroulante : texte entier, coche sur le choix actuel ({st})")
    crow.set_selected(2)
    yield pump(0.3)
    st = combo_state()
    check([o for *_x, o in st] == [0, 0, 1], f"liste déroulante : la coche suit le choix ({st})")
    cw.destroy()
    check(features.install_command("pdf_merge") == "" or "qpdf" in features.install_command("pdf_merge"),
          f"fusion PDF : jamais « python3-pypdf » réclamé ({features.install_command('pdf_merge')})")
    win.activate_action("win.shortcuts", None)
    yield pump(0.3)
@step
def annoter_ecriture_interrompue(win):
    """Annoter : une vraie erreur d'écriture à l'enregistrement laisse l'image d'origine intacte (PNG et JPEG),
    sans fichier caché ; sans erreur, l'enregistrement remplace bien l'image."""
    import json
    from gi.repository import GdkPixbuf
    base = tempfile.mkdtemp(dir=D, prefix="annoter ")
    if shutil.which("convert"):
        from odysseus.ui.annotate import AnnotateWindow
        scan = os.path.join(base, "scan.tif")
        subprocess.run(["convert", "-size", "40x40", "xc:red", "xc:blue", scan], check=True)
        with open(scan, "rb") as f:
            before = f.read()
        w, asked = AnnotateWindow(None, scan), []
        w.save_as = lambda: asked.append(True)
        w.save(scan)
        with open(scan, "rb") as f:
            check(asked and f.read() == before, "annoter un TIFF de plusieurs pages : « Enregistrer sous », rien de perdu")
        w.destroy()
        os.remove(scan)
    for name, fmt in (("a.png", "png"), ("b.jpg", "jpeg")):
        data = GLib.Bytes.new(os.urandom(500 * 500 * 4))        # bruit : le fichier dépasse la limite posée plus bas
        GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, True, 8, 500, 500, 2000).savev(
            os.path.join(base, name), fmt, [], [])
    # RLIMIT_FSIZE vaut pour tout le processus, fils compris : le scénario tourne dans un processus à part qui
    # pose la limite lui-même (jamais preexec_fn : interblocage possible dans un parent à plusieurs fils)
    child = """
import json, os, resource, signal, sys
sys.path.insert(0, sys.argv[1])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GdkPixbuf
Adw.init()
from odysseus.ui import annotate
# gdk-pixbuf récent (Arch) : un programme à part écrit l'image, gardé pour les suivantes. Né sous la limite, il la garderait
for fmt in ("png", "jpeg"):
    GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 8, 8).save_to_bufferv(fmt, [], [])
alerts = []
annotate.alert = lambda w, title, msg="": alerts.append(title)
annotate.toast = lambda *a, **k: None
out = {}
for name in sys.argv[3:]:
    path = os.path.join(sys.argv[2], name)
    alerts.clear()
    with open(path, "rb") as f:
        original = f.read()
    w = annotate.AnnotateWindow(None, path)
    w.dirty = True
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (len(original) // 2, hard))
    w.save(path)
    resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    got = {"alerts": len(alerts), "dirty": w.dirty, "left": sorted(os.listdir(sys.argv[2]))}
    try:
        with open(path, "rb") as f:
            got["intact"] = f.read() == original
    except OSError:
        got["intact"] = False
    w.save(path)
    got["saved_later"] = not w.dirty
    out[name] = got
print(json.dumps(out))
"""
    r = subprocess.run([sys.executable, "-c", child, ROOT, base, "a.png", "b.jpg"], capture_output=True, text=True,
                       timeout=60)
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        res = {}
        check(False, f"annoter : le processus d'essai a répondu ({r.returncode}) {r.stderr[-300:]}")
    for name, got in res.items():
        check(got["intact"], f"annoter : {name} intact après l'erreur d'écriture")
        check(got["alerts"] == 1 and got["dirty"], f"annoter : {name} erreur signalée, reste à enregistrer")
        check(not [n for n in got["left"] if n.startswith(".odysseus")], f"annoter : aucun fichier caché ({got['left']})")
        check(got["saved_later"], f"annoter : {name} enregistré une fois l'erreur passée")
        check(GdkPixbuf.Pixbuf.new_from_file(os.path.join(base, name)).get_width() == 500,
              f"annoter : {name} lisible après l'enregistrement")
@step
def telechargement_change_de_type(win):
    """Firefox : « x.zip » vide d'abord, puis « x.zip.part » renommé par-dessus. La ligne doit
    prendre le type (et l'icône) du vrai fichier, pas rester « fichier vide »."""
    import zipfile
    folder = tempfile.mkdtemp(dir=D, prefix="telechargements ")
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    open(os.path.join(folder, "paquet.zip"), "w").close()
    part = os.path.join(folder, "paquet.zip.part")
    with zipfile.ZipFile(part, "w") as z:
        z.writestr("lisezmoi.txt", "bonjour")
    yield pump(1.0)
    rec = next((r for r in p.model.items if r.name == "paquet.zip"), None)
    check(rec is not None and rec.content_type == "application/x-zerosize", "téléchargement : zip vide d'abord")
    os.replace(part, os.path.join(folder, "paquet.zip"))
    yield pump(1.0)
    rec = next((r for r in p.model.items if r.name == "paquet.zip"), None)
    names = sorted(r.name for r in p.model.items)
    check(rec is not None and rec.content_type == "application/zip" and names == ["paquet.zip"],
          f"téléchargement terminé : type du zip ({rec and rec.content_type}, {names})")


@step
def copie_partielle_rafraichit(win):
    """Copie / déplacement terminés avec des erreurs (ici un fichier spécial) : la vue de la
    destination et celle de la source doivent quand même se mettre à jour."""
    src = os.path.join(D, "lot partiel")
    os.makedirs(src)
    for n in ("un.txt", "deux.txt"):
        with open(os.path.join(src, n), "w") as f:
            f.write(n)
    os.mkfifo(os.path.join(src, "tube"))
    dest = tempfile.mkdtemp(dir=D, prefix="cle vide ")     # comme une clé vide
    p = win.pane
    p.open(dest)
    yield Wait(5, until=lambda: not p.model.loading)
    check(p.stack.get_visible_child_name() == "empty", "dossier vide affiché")
    win.run_transfer([src], dest)
    yield wait_jobs()
    yield pump(1.0)
    _close_alerts()
    check("lot partiel" in [r.name for r in p.model.items] and p.stack.get_visible_child_name() == "list",
          f"copie dans un dossier vide : la liste apparaît ({p.stack.get_visible_child_name()})")
    shutil.rmtree(os.path.join(dest, "lot partiel"))
    yield pump(1.0)
    check(p.stack.get_visible_child_name() == "empty", "dernier élément supprimé : « Dossier vide »")
    p.open(src)
    yield Wait(5, until=lambda: not p.model.loading)
    # autre système de fichiers (comme une clé) : le tube ne peut pas être copié, il reste
    other = tempfile.mkdtemp(dir="/dev/shm") if os.path.isdir("/dev/shm") else tempfile.mkdtemp()
    win.run_transfer([os.path.join(src, n) for n in ("un.txt", "deux.txt", "tube")], other, move=True)
    yield wait_jobs()
    yield pump(1.0)
    _close_alerts()
    names = sorted(r.name for r in p.model.items)
    check(names == ["tube"], f"déplacement avec erreurs : source rafraîchie ({names})")
    shutil.rmtree(other, ignore_errors=True)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


def _close_alerts():
    for w in Gtk.Window.list_toplevels():
        if type(w).__name__ in ("MessageDialog", "AlertDialog") or isinstance(w, Adw.MessageDialog):
            w.close()


@step
def icones_presentes(win):
    """Chaque icône symbolique citée dans le code existe dans le thème : GNOME en retire à chaque version (la coche de
    « Terminé », emblem-ok-symbolic, en 50), et une case vide ne se voit que là-bas."""
    import re
    import odysseus
    from odysseus.ui import icons
    names = set()
    for folder, _dirs, files in os.walk(os.path.dirname(odysseus.__file__)):
        for f in files:
            if f.endswith(".py"):
                with open(os.path.join(folder, f), encoding="utf-8") as fh:
                    names |= set(re.findall(r'"([a-z0-9-]+-symbolic)"', fh.read()))
    gone = sorted(n for n in names if not icons.has_icon(n))
    check(names and not gone, f"icônes : les {len(names)} citées dans le code sont dans le thème ({', '.join(gone) or 'aucune absente'})")
    yield Wait(0)


@step
def dialogues_fenetres(win):
    """Les dialogues sont de vraies fenêtres rattachées à la fenêtre principale (comme Nautilus 46 :
    le thème du système s'y applique), et la question « Remplacer ? » n'est pas cachée par la
    fenêtre de progression."""
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)

    def opened(before):
        return [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]
    cases = [("win.properties", ["doc.pdf"]), ("win.compress", ["doc.pdf"]), ("win.pdf-watermark", ["doc.pdf"]),
             ("win.rename", ["doc.pdf"]), ("win.delete", ["doc.pdf"]), ("win.shortcuts", []),
             ("win.open-with", ["image.png"]), ("app.preferences", []), ("app.about", [])]
    for action, names in cases:
        p.model.select_names(names) if names else p.unselect_all()
        before = list(Gtk.Window.list_toplevels())
        if action.startswith("app."):
            app.activate_action(action[4:], None)
        else:
            win.activate_action(action, None)
        yield pump(0.6)
        new = opened(before)
        check(len(new) == 1 and new[0].get_transient_for() is win,
              f"{action} : vraie fenêtre posée sur la fenêtre principale ({[type(w).__name__ for w in new]})")
        for w in new:
            w.close()
        yield pump(0.3)
    check(os.path.exists(os.path.join(D, "doc.pdf")), "fermer la confirmation ne supprime rien")

    from odysseus.backend import fileops
    from odysseus.ui.jobs import ProgressWindow
    if win.progress_window is None:
        win.progress_window = ProgressWindow(win)
    pw = win.progress_window
    pw.present()
    yield pump(0.3)
    replies = []
    c = fileops.Conflict(os.path.join(D, "image.png"), os.path.join(D, "doc.pdf"), False, False, False)
    before = list(Gtk.Window.list_toplevels())
    type(win)._conflict_dialog(win, c, lambda r, a: replies.append(r))   # (remplacée plus haut)
    yield pump(0.4)
    q = [w for w in opened(before) if w is not pw]
    check(len(q) == 1 and not pw.get_visible(), "« Remplacer ? » : la fenêtre de progression s'efface")
    check(not pw.get_realized(), "effacée pour de bon : sa fenêtre X est détruite (Mutter pouvait la laisser là)")
    for w in q:
        w.response("skip")
    yield pump(0.3)
    check(replies == ["skip"], f"réponse transmise ({replies})")
    pw.set_visible(False)

    # opération en cours : la fenêtre de progression ne revient qu'après la fermeture de la question (présentée dans le
    # même instant puis recachée, elle restait à l'écran avec une image de la question, vu chez Tof après « Fusionner »)
    import threading
    from odysseus.ui.jobs import RESHOW_AFTER_QUESTION_MS, manager
    gate = threading.Event()
    job = manager.submit("essai", lambda j: gate.wait(20))
    job.file_operation = True
    job.progress_shown = True
    pw._mine.add(id(job))           # opération de CETTE fenêtre (watch, sans le délai d'apparition)
    yield pump(0.2)
    before = list(Gtk.Window.list_toplevels())
    type(win)._conflict_dialog(win, c, lambda r, a: replies.append(r))
    yield pump(0.4)
    q = [w for w in opened(before) if w is not pw]
    check(len(q) == 1 and not pw.get_visible(), "opération en cours : progression effacée pendant la question")
    for w in q:
        w.response("skip")
    yield pump(0.1)
    check(not pw.get_visible(), "question fermée : progression pas remontrée dans le même instant")
    yield pump(RESHOW_AFTER_QUESTION_MS / 1000 + 0.4)
    check(pw.get_visible(), "puis remontrée, l'animation de fermeture passée")
    gate.set()
    yield Wait(5, until=lambda: job.state == "done")
    yield Wait(3, until=lambda: not pw.get_visible())
    check(not pw.get_visible() and not pw.get_realized(), "opération finie : progression cachée, fenêtre X détruite")

    # opération finie à peine la fenêtre apparue (photo de 1,7 Mo vers un téléphone, chez Tof) : cachée aussitôt, elle
    # restait à l'écran, jamais dessinée (sous Mutter : tests/ui_wm.py) ; elle reste maintenant le temps d'être vue
    gate = threading.Event()
    job = manager.submit("copie courte", lambda j: gate.wait(20))
    job.file_operation = True
    pw.watch(job, 0.1)
    yield Wait(3, until=pw.get_visible)
    gate.set()
    yield Wait(5, until=lambda: job.state == "done")
    yield pump(0.1)
    row = pw.rows.get(id(job))
    check(pw.get_visible() and row is not None, "copie finie à peine la fenêtre montrée : pas un éclair")
    check(row is not None and row.cancel_btn.get_visible() and not row.cancel_btn.get_sensitive(),
          "« Annuler » reste en place, grisé : « Journal » ne glisse pas sous la souris")
    yield Wait(3, until=lambda: not pw.get_visible())
    check(not pw.get_visible() and not pw.get_realized() and not pw.rows, "puis elle s'en va")


@step
def grille_noms_dans_la_case(win):
    """Vue grille : un nom sur plusieurs lignes reste dans la case en surbrillance. La boîte centrée ne
    recevait que sa largeur naturelle, plus étroite que celle de la mesure : une ligne de plus,
    qui débordait sous la sélection (selon la police : reproduit en « Sans 12 »)."""
    folder = tempfile.mkdtemp(dir=D, prefix="grille ")
    for n in ("un-deux-trois-quatre-cinq-six.txt", "photo 2026-10-24 12-30-45.png", "Orchis-theme-master.zip",
              "Aurores boréales dans la région de Sápmi en Finlande.jpg", "x-y.txt",
              "a-b-c-d-e-f-g-h-i-j-k-l-m-n-o.txt", "Arromanches-les-Bains, Normandie.jpg",
              "Mes documents importants-copie.tar.gz", "Facture-2026-10-24-électricité.pdf",
              "Très-long-nom-de-fichier-avec-des-tirets-partout.odt", "IMG_20261024_123045_HDR_portrait.jpg"):
        open(os.path.join(folder, n), "w").close()
    gs = Gtk.Settings.get_default()
    font = gs.get_property("gtk-font-name")
    p = win.pane
    mode = p.view_mode
    try:
        for f in ("Sans 8", "Sans 9", "Sans 10", "Sans 11", "Sans 12", "Sans 13", "Sans 14"):
            gs.set_property("gtk-font-name", f)
            p.open(folder)
            yield Wait(5, until=lambda: not p.model.loading)
            win.activate_action("win.view-mode", GLib.Variant.new_string("grid"))
            yield pump(1.0)
            bad = []

            def walk(w):
                if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_wrap() and w.get_ancestor(Gtk.GridView):
                    child = w.get_parent().get_parent()
                    ok, b = w.compute_bounds(child)
                    if ok and b.get_y() + b.get_height() > child.get_height() + 0.5:
                        bad.append(w.get_label())
                c = w.get_first_child()
                while c is not None:
                    walk(c)
                    c = c.get_next_sibling()
            walk(p)
            check(not bad, f"grille ({f}) : les noms restent dans leur case ({bad or 'aucun ne déborde'})")
    finally:
        gs.set_property("gtk-font-name", font)
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
    yield pump(0.3)


@step
def plusieurs_fichiers_un_lecteur(win):
    """Plusieurs vidéos / morceaux ouverts ensemble : UN seul lancement du lecteur par défaut (VLC…)
    avec tous les fichiers, dans l'ordre naturel des noms ((2) avant (10), pistes 01, 02…)."""
    from odysseus.ui.common import launch_defaults

    def known(ctype, name):
        """GIO relit la liste des applications quand il la voit changer : pas toujours tout de suite."""
        return Wait(5, until=lambda: (a := Gio.AppInfo.get_default_for_type(ctype, False)) and a.get_id() == name)
    log = os.path.join(TMP, "lecteur.log")
    apps = os.path.join(os.environ["XDG_DATA_HOME"], "applications")
    os.makedirs(apps, exist_ok=True)
    script = os.path.join(TMP, "lecteur.sh")       # une ligne par lancement, les noms reçus dans l'ordre
    with open(script, "w") as f:
        f.write(f'#!/bin/sh\nfor a; do printf "%s|" "$(basename "$a")"; done >> {log}\necho >> {log}\n')
    os.chmod(script, 0o755)
    with open(os.path.join(apps, "lecteur-test.desktop"), "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Lecteur test\n"
                f"Exec={script} %F\nMimeType=video/mp4;audio/mpeg;\n")
    mimeapps = os.path.join(os.environ["XDG_CONFIG_HOME"], "mimeapps.list")
    old = open(mimeapps).read() if os.path.exists(mimeapps) else "[Default Applications]\n"
    with open(mimeapps, "w") as f:
        f.write(old.rstrip("\n") + "\nvideo/mp4=lecteur-test.desktop\naudio/mpeg=lecteur-test.desktop\n")
    subprocess.run(["update-desktop-database", apps], capture_output=True)
    folder = tempfile.mkdtemp(dir=D, prefix="videos ")
    names = ["Clip (10).mp4", "Clip (2).mp4", "Clip (1).mp4", "02 - Deux.mp3", "01 - Un.mp3"]
    for i, n in enumerate(names):
        with open(os.path.join(folder, n), "wb") as f:
            f.write(b"\0" * (100 * (i + 1)))
    open(log, "w").close()
    files = [Gio.File.new_for_path(os.path.join(folder, n)) for n in names]
    yield known("video/mp4", "lecteur-test.desktop")
    left = launch_defaults(win, files)
    yield Wait(5, until=lambda: open(log).read().count("\n") >= 1)
    yield pump(0.5)
    runs = [line for line in open(log).read().splitlines() if line]
    want = "01 - Un.mp3|02 - Deux.mp3|Clip (1).mp4|Clip (2).mp4|Clip (10).mp4|"
    check(not left and runs == [want],
          f"plusieurs fichiers : un seul lancement du lecteur, dans l'ordre des noms ({runs}, restés : {len(left)})")
    # par l'interface : sélection (ordre du modèle trié par taille) puis Entrée
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading)
    open(log, "w").close()
    p.model.select_names(names)
    win.open_selected()
    yield Wait(5, until=lambda: open(log).read().count("\n") >= 1)
    yield pump(0.5)
    runs = [line for line in open(log).read().splitlines() if line]
    check(runs == [want], f"Entrée sur la sélection : un seul lecteur, ordre des noms ({runs})")
    open(log, "w").close()
    p.model.select_names(names)
    win._on_pane_activated(p, [r for r in p.model.items if r.name == "Clip (2).mp4"][0])
    yield Wait(5, until=lambda: open(log).read().count("\n") >= 1)
    yield pump(0.5)
    runs = [line for line in open(log).read().splitlines() if line]
    check(runs == [want], f"double-clic dans la sélection : toute la sélection, un seul lecteur ({runs})")
    # VLC (« une seule instance ») : une liste de lecture .m3u, lue depuis le début dans l'ordre
    vlc_log = os.path.join(TMP, "vlc.log")
    vscript = os.path.join(TMP, "vlc.sh")
    with open(vscript, "w") as f:
        f.write(f'#!/bin/sh\necho "$#|$1|$2" >> {vlc_log}\ncat "$2" >> {vlc_log}\n')
    os.chmod(vscript, 0o755)
    with open(os.path.join(apps, "vlc-test.desktop"), "w") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName=VLC test\nExec={vscript} --started-from-file %U\n"
                "MimeType=video/x-matroska;\n")
    with open(mimeapps, "a") as f:
        f.write("video/x-matroska=vlc-test.desktop\n")
    subprocess.run(["update-desktop-database", apps], capture_output=True)
    mkv = ["Épisode 10.mkv", "Épisode 2.mkv", "Épisode 1.mkv"]
    for n in mkv:
        with open(os.path.join(folder, n), "wb") as f:
            f.write(b"\x1a\x45\xdf\xa3" + b"\0" * 64)
    open(vlc_log, "w").close()
    yield known("video/x-matroska", "vlc-test.desktop")
    left = launch_defaults(win, [Gio.File.new_for_path(os.path.join(folder, n)) for n in mkv])
    yield Wait(5, until=lambda: "#EXTM3U" in open(vlc_log).read())
    yield pump(0.3)
    lines = open(vlc_log).read().splitlines()
    got = [GLib.filename_from_uri(line)[0].rsplit("/", 1)[-1] for line in lines if line.startswith("file://")]
    check(not left and lines and lines[0].startswith("2|--started-from-file|") and lines[0].endswith(".m3u")
          and got == ["Épisode 1.mkv", "Épisode 2.mkv", "Épisode 10.mkv"],
          f"VLC : une liste de lecture .m3u dans l'ordre des noms ({lines[:1]}, {got})")


@step
def application_par_defaut(win):
    """Ouvrir un fichier lance directement l'application par défaut de son type (comme Nautilus),
    sans passer par le choix « Ouvrir avec… » du portail."""
    marker = os.path.join(TMP, "lance.txt")
    apps = os.path.join(os.environ["XDG_DATA_HOME"], "applications")
    os.makedirs(apps, exist_ok=True)
    with open(os.path.join(apps, "visionneuse-test.desktop"), "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Visionneuse test\n"
                f"Exec=sh -c 'echo \"$1\" > {marker}' sh %f\nMimeType=image/png;\n")
    with open(os.path.join(os.environ["XDG_CONFIG_HOME"], "mimeapps.list"), "w") as f:
        f.write("[Default Applications]\nimage/png=visionneuse-test.desktop\n")
    subprocess.run(["update-desktop-database", apps], capture_output=True)
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    before = list(Gtk.Window.list_toplevels())
    rec = [r for r in p.model.items if r.name == "image.png"][0]
    win._on_activated(p, rec)
    yield Wait(5, until=lambda: os.path.exists(marker))
    check(os.path.exists(marker) and open(marker).read().strip() == os.path.join(D, "image.png"),
          "double-clic : l'application par défaut est lancée directement")
    new = [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]
    check(not new, f"pas de fenêtre « Ouvrir avec… » ({[type(w).__name__ for w in new]})")
    from odysseus.ui.dialogs import AppChooser
    ch = AppChooser(win, "image/png", [os.path.join(D, "image.png")])
    row = ch.default_row
    check(row.get_active() and not row.get_sensitive(),
          "« Ouvrir avec… » : application par défaut choisie → interrupteur allumé et grisé")
    others = [a for a in Gio.AppInfo.get_all() if a.get_id() != "visionneuse-test.desktop" and a.should_show()]
    if others:
        ch._selected(ch.chooser, others[0])
        check(not row.get_active() and row.get_sensitive(), "autre application → interrupteur éteint et actif")
    ch.destroy()
    from odysseus.ui.menus import context_menu
    p.model.select_names(["image.png"])
    m = context_menu(win, p, True)
    first = m.get_item_link(0, "section")
    labels = [first.get_item_attribute_value(i, "label").get_string() for i in range(first.get_n_items())]
    check(labels[:2] == [tr("Ouvrir avec {0}").format("Visionneuse test"), tr("Ouvrir avec…")],
          f"menu comme Nautilus : {labels[:2]}")


@step
def annuler_sans_ecraser(win):
    """Annuler ne doit jamais écraser ni emporter ce qui existait (retours de l'agent de test)."""
    from odysseus.backend import fileops
    base = os.path.join(D, "annulation")
    os.makedirs(os.path.join(base, "A", "sous"))
    os.makedirs(os.path.join(base, "B", "sous"))
    for path, text in ((os.path.join(base, "a.txt"), "original"), (os.path.join(base, "A", "sous", "nouveau.txt"), "n"),
                       (os.path.join(base, "B", "sous", "garde.txt"), "à garder")):
        with open(path, "w") as f:
            f.write(text)
    # renommage puis réutilisation de l'ancien nom
    target = fileops.rename(os.path.join(base, "a.txt"), "b.txt")
    win._push_undo(("rename", os.path.join(base, "a.txt"), target))
    with open(os.path.join(base, "a.txt"), "w") as f:
        f.write("créé entre-temps")
    win.undo()
    yield pump(0.4)
    _close_alerts()
    check(open(os.path.join(base, "a.txt")).read() == "créé entre-temps" and os.path.exists(target),
          "annuler un renommage n'écrase pas un fichier créé entre-temps")
    # copie avec fusion, puis annulation
    win._conflict_dialog = lambda c, reply: reply("merge", True)
    win.run_transfer([os.path.join(base, "A", "sous")], os.path.join(base, "B"))
    yield wait_jobs()
    check(os.path.exists(os.path.join(base, "B", "sous", "nouveau.txt")), "fusion faite")
    win.undo()
    yield wait_jobs()
    yield pump(0.4)
    check(os.path.exists(os.path.join(base, "B", "sous", "garde.txt")) and
          not os.path.exists(os.path.join(base, "B", "sous", "nouveau.txt")),
          "annuler une fusion ne retire que ce qui a été ajouté")
    del win._conflict_dialog


@step
def etiquettes_audio(win):
    """« Modifier les étiquettes… » : deux MP3, album changé pour les deux, pistes numérotées dans l'ordre
    des noms, titres différents gardés ; Ctrl+Z remet tout, Rétablir refait."""
    import shutil
    import subprocess
    from odysseus.backend import tags
    from odysseus.ui import menus, tag_dialog
    if not shutil.which("ffmpeg") or not tags.available():
        print("(étiquettes : ffmpeg ou mutagen absent, étape sautée)")
        return
    base = os.path.join(D, "musique")
    os.makedirs(base)
    paths = []
    for i, t in ((2, "Deux"), (10, "Dix")):
        p = os.path.join(base, f"piste {i}.mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", "-metadata", f"title={t}",
                        "-metadata", "album=Ancien", p], check=True)
        paths.append(p)
    win.pane.open(base)
    yield Wait(5, until=lambda: len(win.pane.model.items) == 2)
    win.pane.select_names(["piste 2.mp3", "piste 10.mp3"])
    yield pump(0.3)
    model = menus.context_menu(win, win.pane, True)
    check(_menu_has(model, "win.edit-tags"), "clic droit sur des MP3 : « Modifier les étiquettes… »")
    tag_dialog._last = None
    win.activate_action("win.edit-tags", None)
    yield Wait(3, until=lambda: tag_dialog._last is not None)
    d = tag_dialog._last
    check(d is not None, "fenêtre « Modifier les étiquettes » ouverte")
    if d is None:
        return
    yield Wait(5, until=lambda: bool(d.values))
    check(d.entries["album"].get_text() == "Ancien", "album commun affiché")
    check(d.entries["title"].get_text() == "" and
          d.entries["title"].get_title() == tr("{0} (valeurs différentes)").format(tr("Titre")),
          f"titres différents signalés ({d.entries['title'].get_title()!r})")
    d.entries["album"].set_text("Live au Grand Rex")
    d._number()
    check(d.action.get_sensitive(), "« Enregistrer » actif après une modification")
    d._save()
    yield wait_jobs()
    yield pump(0.3)
    a, b = tags.read(paths[0]), tags.read(paths[1])
    check(a["album"] == b["album"] == ["Live au Grand Rex"], "album écrit dans les deux fichiers")
    check((a["tracknumber"], b["tracknumber"], a["tracktotal"]) == (["1"], ["2"], ["2"]),
          f"pistes 1 et 2 dans l'ordre des noms (« piste 2 » avant « piste 10 ») ({a.get('tracknumber')}, "
          f"{b.get('tracknumber')})")
    check((a["title"], b["title"]) == (["Deux"], ["Dix"]), "titres différents gardés")
    check(win.undo_stack and win.undo_stack[-1][0] == "tags", "entrée d'annulation")
    win.undo()
    yield wait_jobs()
    yield pump(0.3)
    a = tags.read(paths[0])
    check(a["album"] == ["Ancien"] and "tracknumber" not in a, f"Ctrl+Z : anciennes étiquettes ({a})")
    win.redo()
    yield wait_jobs()
    yield pump(0.3)
    check(tags.read(paths[1])["album"] == ["Live au Grand Rex"], "Rétablir : de nouveau modifiées")
    win.pane.open(D)
    yield pump(0.5)


@step
def etiquettes_video(win):
    """Vidéos (demande de Tof) : « Modifier les étiquettes… » sur un MKV — seuls titre / année / genre /
    commentaire, pas d'affiche ; titre d'après le nom ; écrit sur place (mkvpropedit) ; Ctrl+Z remet l'ancien
    titre (valeurs, pas une copie), Rétablir le refait."""
    import shutil
    import subprocess
    from odysseus.backend import tags
    from odysseus.ui import menus, tag_dialog
    if not shutil.which("ffmpeg") or not tags.mkvtoolnix():
        print("(étiquettes vidéo : ffmpeg ou mkvtoolnix absent, étape sautée)")
        return
    base = os.path.join(D, "films")
    os.makedirs(base)
    p = os.path.join(base, "Le.Grand.Bleu.1988.1080p.BluRay.x264.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=1",
                    "-c:v", "libx264", "-preset", "ultrafast", "-metadata", "title=www.torrent9.to", p], check=True)
    win.pane.open(base)
    yield Wait(5, until=lambda: len(win.pane.model.items) == 1)
    win.pane.select_names([os.path.basename(p)])
    yield pump(0.3)
    check(_menu_has(menus.context_menu(win, win.pane, True), "win.edit-tags"),
          "clic droit sur un MKV : « Modifier les étiquettes… »")
    tag_dialog._last = None
    win.activate_action("win.edit-tags", None)
    yield Wait(3, until=lambda: tag_dialog._last is not None)
    d = tag_dialog._last
    if d is None:
        check(False, "fenêtre des étiquettes vidéo ouverte")
        return
    yield Wait(5, until=lambda: bool(d.values))
    check(set(d.entries) == {"title", "date", "genre", "comment"},
          f"vidéo : titre, année, genre, commentaire seulement ({sorted(d.entries)})")
    check(not d.cover_stack.get_visible(), "MKV : pas d'affiche proposée")
    check(d.entries["title"].get_text() == "www.torrent9.to", "titre actuel affiché")
    d._fill_from_names()
    check(d.entries["title"].get_text() == "Le Grand Bleu (1988)",
          f"titre d'après le nom ({d.entries['title'].get_text()!r})")
    d.entries["date"].set_text("1988")
    d._save()
    yield wait_jobs()
    yield pump(0.3)
    v = tags.read(p)
    check(v.get("title") == ["Le Grand Bleu (1988)"] and v.get("date") == ["1988"], f"écrit dans le MKV ({v})")
    check(win.undo_stack and win.undo_stack[-1][0] == "tags", "entrée d'annulation")
    win.undo()
    yield wait_jobs()
    yield pump(0.3)
    v = tags.read(p)
    check(v.get("title") == ["www.torrent9.to"] and "date" not in v, f"Ctrl+Z : ancien titre ({v})")
    win.redo()
    yield wait_jobs()
    yield pump(0.3)
    check(tags.read(p).get("title") == ["Le Grand Bleu (1988)"], "Rétablir : de nouveau modifié")
    # F2 sur CE fichier seul : son titre proposé sous le champ du nom (demande de Tof)
    win._title_offer = None
    win.pane.select_names([os.path.basename(p)])
    yield pump(0.2)
    win.activate_action("win.rename", None)
    yield Wait(8, until=lambda: win._title_offer is not None and win._title_offer[1].get_visible())
    offer = win._title_offer
    check(offer is not None and offer[1].get_visible(), "F2 sur une vidéo : « Utiliser le titre : … » proposé")
    if offer is not None and offer[1].get_visible():
        offer[1].emit("clicked")
        yield pump(0.1)
        check(offer[0].get_text() == "Le Grand Bleu (1988).mkv", f"nom pris du titre ({offer[0].get_text()!r})")
        offer[0].emit("entry-activated")
        yield Wait(5, until=lambda: os.path.exists(os.path.join(base, "Le Grand Bleu (1988).mkv")))
        check(os.path.exists(os.path.join(base, "Le Grand Bleu (1988).mkv")), "renommé d'après son titre")
    win.pane.open(D)
    yield pump(0.5)


def _menu_has(model, action) -> bool:
    for i in range(model.get_n_items()):
        if model.get_item_attribute_value(i, "action", None) is not None and \
                model.get_item_attribute_value(i, "action", None).get_string() == action:
            return True
        for link in ("section", "submenu"):
            sub = model.get_item_link(i, link)
            if sub is not None and _menu_has(sub, action):
                return True
    return False


@step
def metadonnees_photos(win):
    """« Métadonnées des photos… » : la position est signalée puis retirée (auteur changé au passage),
    l'image n'est pas retouchée ; Ctrl+Z remet l'original, Rétablir refait."""
    import subprocess
    from odysseus.backend import photometa
    from odysseus.ui import menus, photo_meta_dialog
    if not photometa.available():
        print("(métadonnées des photos : GExiv2 absent, étape sautée)")
        return
    base = os.path.join(D, "photos")
    os.makedirs(base)
    p = os.path.join(base, "petra.jpg")
    subprocess.run(["convert", "-size", "64x48", "xc:orange", p], check=True)
    md = photometa._open(p)
    md.try_set_gps_info(35.44, 30.32, 1000.0)
    md.try_set_tag_string("Exif.Image.Make", "Canon")
    md.save_file(p)
    with open(p, "rb") as f:
        original = f.read()
    side = os.path.join(base, "petra.xmp")           # darktable, digiKam… : porte aussi la position
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           '<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:GPSLatitude="30,19.2N"/></rdf:RDF>'
           '</x:xmpmeta>')
    with open(side, "w") as f:
        f.write(xmp)
    win.pane.open(base)
    yield Wait(5, until=lambda: len(win.pane.model.items) == 2)
    win.pane.select_names(["petra.jpg"])
    yield pump(0.3)
    check(_menu_has(menus.context_menu(win, win.pane, True), "win.photo-metadata"),
          "clic droit sur une photo : « Métadonnées des photos… »")
    photo_meta_dialog._last = None
    win.activate_action("win.photo-metadata", None)
    yield Wait(3, until=lambda: photo_meta_dialog._last is not None)
    d = photo_meta_dialog._last
    check(d is not None, "fenêtre ouverte")
    if d is None:
        return
    yield Wait(5, until=lambda: bool(d.infos))
    check(tr("position GPS") in d.reveal.get_label(), f"position signalée ({d.reveal.get_label()!r})")
    check(d.strip_gps.get_active(), "« Retirer la position » coché d'office")
    d.entries["author"].set_text("Tof")
    d._apply()
    yield wait_jobs()
    yield pump(0.3)
    info = photometa.summary(p)
    check(info["gps"] is None and info["author"] == "Tof" and "Canon" in info["camera"],
          f"position retirée, auteur écrit, appareil gardé ({info})")
    win.undo()
    yield wait_jobs()
    yield pump(0.3)
    with open(p, "rb") as f:
        check(f.read() == original, "Ctrl+Z : photo d'origine remise à l'identique")
    with open(side) as f:
        check(f.read() == xmp, "Ctrl+Z : fichier XMP d'à côté remis aussi")
    win.redo()
    yield wait_jobs()
    yield pump(0.3)
    check(photometa.summary(p)["gps"] is None, "Rétablir : position de nouveau retirée")
    with open(side) as f:
        check("GPSLatitude" not in f.read(), "Rétablir : fichier XMP compris")
    win.pane.open(D)
    yield pump(0.5)


@step
def proprietes_image(win):
    """Propriétés d'une image : ligne « Propriétés de l'image » en bas, page avec type et dimensions
    (comme l'extension image-properties de Nautilus 46), lue dans un fil."""
    from odysseus.ui.properties import PropertiesDialog
    d = PropertiesDialog(win, [os.path.join(D, "image.png")])
    d.present(win)
    page = d.nav.find_page("details")
    check(page is not None and page.get_title() == tr("Propriétés de l'image"), "ligne « Propriétés de l'image »")
    yield Wait(5, until=lambda: page is not None and _labels(page) and tr("Largeur") in _labels(page))
    labels = _labels(page) if page is not None else []
    check(tr("Type d'image") in labels and tr("Hauteur") in labels, f"page de l'image remplie ({labels})")
    check(ntr("{0} pixel", "{0} pixels", 320).format(320) in labels, "largeur 320 pixels")
    d.close()
    txt = os.path.join(D, "fichier 1.txt")
    d = PropertiesDialog(win, [txt])
    d.present(win)
    yield pump(0.3)
    check(d.nav.find_page("details") is None, "texte : pas de page de détails")
    d.close()


def _labels(widget) -> list:
    """Titres et sous-titres des lignes sous un widget."""
    out = []
    stack = [widget]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.ActionRow):
            out += [w.get_title(), w.get_subtitle() or ""]
        c = w.get_first_child()
        while c is not None:
            stack.append(c)
            c = c.get_next_sibling()
    return out


@step
def droits(win):
    """Propriétés : un lien ne change jamais les droits de sa cible ; le bit d'exécution d'une
    catégorie n'est pas ajouté en changeant l'accès d'une autre."""
    import stat
    from odysseus.ui.properties import PropertiesDialog
    base = os.path.join(D, "droits")
    os.makedirs(base)
    tgt = os.path.join(base, "secret.txt")
    with open(tgt, "w") as f:
        f.write("clé")
    os.chmod(tgt, 0o600)
    os.symlink(tgt, os.path.join(base, "lien"))
    script = os.path.join(base, "script.sh")
    with open(script, "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod(script, 0o744)
    d = PropertiesDialog(win, [os.path.join(base, "lien")])
    d.present(win)
    yield pump(0.8)
    for r in getattr(d, "_access_rows", []):
        r.set_selected(2)
    yield pump(0.3)
    check(stat.S_IMODE(os.stat(tgt).st_mode) == 0o600, "propriétés d'un lien : la cible garde ses droits")
    d.close()
    d = PropertiesDialog(win, [script])
    d.present(win)
    yield pump(0.8)
    d._access_rows[2].set_selected(0)
    yield pump(0.3)
    check(stat.S_IMODE(os.stat(script).st_mode) == 0o740,
          f"0744, « autres : aucun » → 0740 ({oct(stat.S_IMODE(os.stat(script).st_mode))})")
    d.close()
    # une seule catégorie change, les autres gardent leurs bits exacts (même « -wx », « -w- »)
    for name, is_dir, mode, row, value, expected in (("d754", True, 0o754, 0, 2, 0o554),
                                                       ("d733", True, 0o733, 1, 0, 0o703),
                                                       ("f620", False, 0o620, 2, 1, 0o624)):
        path = os.path.join(base, name)
        if is_dir:
            os.makedirs(path)
        else:
            open(path, "w").close()
        os.chmod(path, mode)
        d = PropertiesDialog(win, [path])
        d.present(win)
        yield pump(0.5)
        d._access_rows[row].set_selected(value)
        yield pump(0.2)
        got = stat.S_IMODE(os.stat(path).st_mode)
        check(got == expected, f"{oct(mode)}, ligne {row} → {value} : {oct(got)} (attendu {oct(expected)})")
        d.close()
    d = PropertiesDialog(win, [script])
    d.present(win)
    yield pump(0.5)
    d.exec_row.set_active(False)
    yield pump(0.2)
    check(stat.S_IMODE(os.stat(script).st_mode) == 0o640, f"exécution retirée : 0640 ({oct(os.stat(script).st_mode & 0o777)})")
    d.close()
    # disposition de Nautilus : résumé en tête, permissions sur une page à part, fichiers inclus
    tree = os.path.join(base, "arbre")
    os.makedirs(os.path.join(tree, "sous"))
    for f, m in (("a.txt", 0o600), ("sous/b.sh", 0o700)):
        with open(os.path.join(tree, f), "w") as fh:
            fh.write("x")
        os.chmod(os.path.join(tree, f), m)
    os.chmod(os.path.join(tree, "sous"), 0o700)
    os.symlink(tgt, os.path.join(tree, "lien"))
    d = PropertiesDialog(win, [tree])
    d.present(win)
    yield Wait(3, until=lambda: "…" not in d.summary.get_label())
    from odysseus.backend.engine import human_size
    size = sum(os.lstat(os.path.join(tree, f)).st_size for f in ("a.txt", "sous/b.sh", "lien"))
    want = ntr("{0} élément, de taille {1}", "{0} éléments, totalisant {1}", 4).format("4", human_size(size))
    check(d.summary.get_label() == want, f"résumé sous le nom ({d.summary.get_label()!r})")
    check(d.perm_summary.get_label() == tr("Création et suppression des fichiers"),
          f"ligne Permissions : accès du propriétaire ({d.perm_summary.get_label()!r})")
    d.nav.push_by_tag("permissions")
    yield pump(0.4)
    check(d.nav.get_visible_page().get_tag() == "permissions", "page « Définir des permissions personnalisées »")
    d.enclosed_button.emit("clicked")
    yield pump(0.4)
    rows = d._enclosed_rows
    for (kind, shift), (r, choices) in rows.items():          # fichiers : rw-r--r-- ; dossiers : rwxr-xr-x
        want_bits = {("files", 6): 6, ("files", 3): 4, ("files", 0): 4,
                     ("dirs", 6): 7, ("dirs", 3): 5, ("dirs", 0): 5}[(kind, shift)]
        r.set_selected([b for _l, b in choices].index(want_bits))
    d._enclosed_go()
    yield Wait(5, until=lambda: stat.S_IMODE(os.stat(os.path.join(tree, "sous", "b.sh")).st_mode) == 0o744)
    got = {f: oct(stat.S_IMODE(os.lstat(os.path.join(tree, f)).st_mode)) for f in ("", "a.txt", "sous", "sous/b.sh")}
    check(got == {"": "0o755", "a.txt": "0o644", "sous": "0o755", "sous/b.sh": "0o744"},
          f"permissions des fichiers inclus (exécution des fichiers gardée) ({got})")
    check(stat.S_IMODE(os.stat(tgt).st_mode) == 0o600, "fichiers inclus : la cible d'un lien n'est pas touchée")
    d.close()


@step
def noms_non_utf8(win):
    """Noms de fichiers non UTF-8 (anciennes clés, archives Windows) : affichés avec « � », sans
    exception (avant : lignes vides, titre figé, propriétés et copie impossibles)."""
    base = os.path.join(D, "non-utf8")
    os.makedirs(base)
    bad_dir = os.path.join(os.fsencode(base), b"dossier-\xe9t\xe9")
    os.makedirs(bad_dir)
    with open(os.path.join(bad_dir, b"f\xe9.txt"), "w") as f:
        f.write("x")
    p = win.pane
    p.open(os.fsdecode(bad_dir))
    yield Wait(5, until=lambda: not p.model.loading)
    names = [r.name for r in p.model.items]
    check(len(names) == 1, f"dossier non UTF-8 lu ({len(names)} élément)")
    p.model.select_names(names)
    yield pump(0.3)
    win.activate_action("win.copy", None)
    win.activate_action("win.properties", None)
    yield pump(0.6)
    for w in Gtk.Window.list_toplevels():
        if type(w).__name__ == "PropertiesDialog":
            w.close()
    check("�" in win.get_title(), f"titre affichable ({win.get_title()!r})")
    # F2 puis « Renommer » sans rien changer : le champ montre « f�.txt », le vrai nom doit rester
    win.activate_action("win.rename", None)
    yield pump(0.4)
    for w in Gtk.Window.list_toplevels():
        if isinstance(w, Adw.MessageDialog) and w.get_heading() == tr("Renommer"):
            w.response("ok")
    yield pump(0.4)
    check(os.listdir(bad_dir) == [b"f\xe9.txt"], f"renommer sans changement garde le vrai nom ({os.listdir(bad_dir)})")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def precedent_avec_focus_texte(win):
    """Le renvoi des touches au champ de saisie se fait au clavier seulement : avec le focus dans la
    recherche, l'action « Précédent » (bouton, souris) navigue toujours."""
    p = win.pane
    p.open(os.path.join(D, "dossier A"))
    yield Wait(5, until=lambda: not p.model.loading)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    win.activate_action("win.search", None)
    yield pump(0.3)
    win.search_entry.grab_focus()
    win.activate_action("win.back", None)
    yield pump(0.6)
    check(p.location == os.path.join(D, "dossier A"), f"Précédent navigue malgré le focus texte ({p.location})")
    win.search_entry.set_text("")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_remplacement(win):
    """Un déplacement avec remplacement laisse un seul résultat, sans reprendre la sélection de la cible."""
    from odysseus.backend import fileops
    p = win.pane
    for chosen in ("source", "cible"):
        base = tempfile.mkdtemp(dir=D, prefix="remplacement ")
        paths = {}
        for folder in ("source", "cible", "témoin"):
            os.mkdir(os.path.join(base, folder))
            paths[folder] = os.path.join(base, folder, "note.txt")
            with open(paths[folder], "w") as f:
                f.write(folder)
        p.open(base)
        yield Wait(5, until=lambda: not p.model.loading)
        p.start_search("note.txt", recursive=True)
        yield Wait(5, until=lambda: len(p.model.items) == 3)
        rows = {r.path: r for r in p.model.items}
        source, witness = rows[paths["source"]], rows[paths["témoin"]]
        p.model.select_recs([rows[paths[chosen]], witness])
        os.replace(paths["source"], paths["cible"])
        win._update_searches(fileops.Result("move", moved=[(paths["source"], paths["cible"])]))
        check(len(p.model.items) == 2 and source in p.model.items and source.path == paths["cible"],
              f"recherche ({chosen}) : seul le résultat déplacé subsiste avec le témoin")
        expected = [source, witness] if chosen == "source" else [witness]
        check(set(p.selected_recs()) == set(expected),
              f"recherche ({chosen}) : seuls les fichiers sélectionnés encore présents restent sélectionnés")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_permutation(win):
    """Le résultat sélectionné reste le même fichier quand le parent et ses enfants changent de nom."""
    from odysseus.backend import batchrename, fileops
    base = tempfile.mkdtemp(dir=D, prefix="recherche ")
    parent = os.path.join(base, "Photos")
    a, b = [os.path.join(parent, name) for name in ("A", "B")]
    for folder in (a, b):
        os.makedirs(folder)
        open(os.path.join(folder, "image.jpg"), "w").close()
    original = os.path.join(a, "image.jpg")
    inode = os.stat(original).st_ino
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    p.start_search("image.jpg", recursive=True)
    yield Wait(5, until=lambda: len(p.model.items) == 2)
    p.model.select_recs([r for r in p.model.items if r.path == original])
    pairs = [(parent, "Album"), (a, "B"), (b, "A")]
    for action in ("renommage", "annulation"):
        done, errors = batchrename.apply(pairs)
        check(not errors, f"{action} du lot sans erreur")
        win._update_searches(fileops.Result("rename", moved=done))
        selected = p.selected_recs()
        check(len(selected) == 1 and os.path.isfile(selected[0].path)
              and os.stat(selected[0].path).st_ino == inode,
              f"recherche après {action} : le fichier sélectionné reste le même malgré son homonyme")
        pairs = [(new, os.path.basename(old)) for old, new in done]
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def onglets_permutation(win):
    """Deux onglets sous des dossiers échangés doivent rester sur les mêmes fichiers."""
    from odysseus.backend import batchrename, fileops
    base = tempfile.mkdtemp(dir=D, prefix="échange ")
    a, b = [os.path.join(base, name) for name in ("A", "B")]
    for folder in (a, b):
        os.makedirs(os.path.join(folder, "Photos"))
        open(os.path.join(folder, "Photos", os.path.basename(folder)), "w").close()
    tabs = [win.new_tab(os.path.join(folder, "Photos")) for folder in (a, b)]
    panes = [ws.active for ws in tabs]
    try:
        yield Wait(5, until=lambda: all(not p.model.loading for p in panes))
        pairs = [(a, "B"), (b, "A")]
        for action in ("échange", "annulation"):
            done, errors = batchrename.apply(pairs)
            check(not errors, f"{action} des dossiers sans erreur")
            win._follow_moves(fileops.Result("rename", moved=done))
            yield Wait(5, until=lambda: all(not p.model.loading for p in panes))
            targets = (b, a) if action == "échange" else (a, b)
            for p, marker, folder in zip(panes, ("A", "B"), targets):
                names = [r.name for r in p.model.items]
                check(p.location == os.path.join(folder, "Photos") and names == [marker],
                      f"{action} : onglet {marker} resté sur son contenu ({names})")
            pairs = [(new, os.path.basename(old)) for old, new in done]
        panes[0].open(os.path.join(a, "Photos"))
        yield Wait(5, until=lambda: not panes[0].model.loading)
        done, errors = batchrename.apply([(a, "Album"), (os.path.join(a, "Photos"), "Portraits")])
        check(not errors, "renommage du parent et du sous-dossier sans erreur")
        os.mkdir(os.path.join(base, "Album", "Photos"))  # ancien nom repris entre-temps
        win._follow_moves(fileops.Result("rename", moved=done[::-1]))  # parent en premier
        yield Wait(5, until=lambda: not panes[0].model.loading)
        check(panes[0].location == os.path.join(base, "Album", "Portraits"),
              "l’onglet suit le dossier renommé le plus précis")
    finally:
        for ws in reversed(tabs):
            win.tab_view.close_page(win.tab_view.get_page(ws))
    yield pump(0.3)


@step
def fusion_partielle_suivie(win):
    """Fusion en partie ignorée, renommée puis annulée : onglet, tri et signet suivent chaque dossier à sa
    vraie place (avant : dossier déplacé mais signet cassé, ou signet vers l'homonyme déjà là)."""
    from odysseus.backend import bookmarks, folder_sort
    base = os.path.realpath(tempfile.mkdtemp(dir=D, prefix="fusion "))
    a, dest = os.path.join(base, "A"), os.path.join(base, "dest")
    for d in ("A/Photos", "A/Libre", "A/Pris", "dest/A/Photos", "dest/A/Pris"):
        os.makedirs(os.path.join(base, d))
        open(os.path.join(base, d, "f"), "w").close()
    watched = [os.path.join(a, n) for n in ("Libre", "Photos", "Pris")]
    for d in watched:
        bookmarks.toggle(d)
        folder_sort.save(d, "size", True)
    ws = win.new_tab(watched[1])
    pane = ws.active
    answers = {"A": "merge", "Libre": "merge", "Photos": "rename", "Pris": "skip"}
    real, run, jobs = win._ask_conflict, win._run, []
    win._run = lambda *a_, **k: jobs.append(run(*a_, **k))
    win._ask_conflict = lambda c, *a_, **k: (answers[os.path.basename(c.src)], False)
    try:
        yield Wait(5, until=lambda: not pane.model.loading)
        win.run_transfer([a], dest, move=True)
        yield Wait(8, until=lambda: jobs[0].state not in ("pending", "running"))
        there = [os.path.join(dest, "A", "Libre"), os.path.join(dest, "A", "Photos (2)"), watched[2]]
        yield Wait(5, until=lambda: pane.location == there[1])       # il a pu remonter un instant au dossier parent
        check(pane.location == there[1], f"fusion : l'onglet suit le dossier renommé ({pane.location})")
        marks = [b.path for b in bookmarks.load()]
        check(all(d in marks for d in there) and not any(d in marks for d in watched[:2]),
              f"fusion : chaque signet à sa vraie place ({marks})")
        check([folder_sort.get(d) for d in there] == [("size", True)] * 3, "fusion : le tri suit aussi")

        # annulée en cours : ce qui est déjà parti est suivi
        c = os.path.join(base, "C")
        os.makedirs(os.path.join(c, "Seul"))
        os.makedirs(os.path.join(dest, "C"))
        for d in (os.path.join(base, "Z"), os.path.join(dest, "Z")):
            os.makedirs(d)
            open(os.path.join(d, "f"), "w").close()
        bookmarks.toggle(os.path.join(c, "Seul"))
        win._ask_conflict = lambda k, *a_, **kw: ("merge" if k.src_is_dir else "cancel", False)
        win.run_transfer([c, os.path.join(base, "Z")], dest, move=True)
        yield Wait(8, until=lambda: jobs[1].state == "cancelled")
        yield pump(0.5)
        marks = [b.path for b in bookmarks.load()]
        check(jobs[1].state == "cancelled" and os.path.join(dest, "C", "Seul") in marks and not os.path.exists(c),
              f"déplacement annulé : signet du dossier déjà parti suivi ({marks})")
    finally:
        win._ask_conflict = real
        del win._run
        for b in bookmarks.load():
            if b.path and b.path.startswith(base):
                bookmarks.toggle(b.path)
        win.tab_view.close_page(win.tab_view.get_page(ws))
    yield pump(0.3)


@step
def long_retrait_suivi(win):
    """Vers un autre disque, les originaux partent un par un : le dossier affiché disparaît, puis ses parents, bien avant
    la fin. L'onglet remonte, et le suit quand même à la fin (avant : il restait en haut)."""
    from odysseus.backend import fileops
    base = os.path.realpath(tempfile.mkdtemp(dir=D, prefix="long "))
    shown, dest = os.path.join(base, "A", "Photos", "Été"), os.path.join(base, "dest")
    os.makedirs(shown)
    os.makedirs(os.path.join(dest, "A"))
    open(os.path.join(shown, "f"), "w").close()
    ws = win.new_tab(shown)
    pane, up = ws.active, []
    real, ask = fileops._prune_moved, win._ask_conflict

    def prune(*a):
        out = real(*a)
        for _ in range(250):                  # dans le fil de l'opération : le panneau a le temps de remonter
            if pane.location == base:
                break
            time.sleep(0.02)
        up.append(pane.location)
        return out
    fileops._prune_moved = prune
    win._ask_conflict = lambda *_a, **_k: ("merge", False)
    try:
        yield Wait(5, until=lambda: not pane.model.loading)
        win.run_transfer([os.path.join(base, "A")], dest, move=True)
        yield wait_jobs()
        there = os.path.join(dest, "A", "Photos", "Été")
        yield Wait(5, until=lambda: pane.location == there)
        check((up, pane.location) == ([base], there), f"long retrait : l'onglet remonte puis suit ({up}, {pane.location})")

        # disparu avant l'opération : ce n'est pas elle qui l'a déplacé, l'onglet reste où il est
        shutil.rmtree(os.path.join(dest, "A"))
        yield Wait(5, until=lambda: pane.location == dest)
        os.makedirs(there)
        win.run_transfer([os.path.join(dest, "A")], base, move=True)
        yield wait_jobs()
        yield pump(0.5)
        check(os.path.isdir(shown) and pane.location == dest, f"homonyme recréé puis déplacé : pas suivi ({pane.location})")
    finally:
        fileops._prune_moved, win._ask_conflict = real, ask
        win.tab_view.close_page(win.tab_view.get_page(ws))
    yield pump(0.3)


@step
def disparu_avec_ses_parents(win):
    """« rm -rf » d'un dossier au-dessus de celui qu'on regarde : le panneau remonte toujours jusqu'à un dossier qui
    existe (avant, il restait plus d'une fois sur deux sur l'un de ceux qui venaient de partir). Vidé puis recréé aussitôt
    (compilation, git) : il y reste, et le surveille toujours."""
    base, missed = os.path.realpath(tempfile.mkdtemp(dir=D, prefix="disparu ")), []

    def remove(top, pause):
        for folder, _dirs, files in os.walk(top, topdown=False):
            for n in files:
                os.remove(os.path.join(folder, n))
            os.rmdir(folder)
            time.sleep(pause)
    for i, pause in enumerate([0] * 8 + [0.001, 0.003, 0.05, 0.15]):
        shown = os.path.join(base, str(i), "A", "Photos", "Été")
        os.makedirs(shown)
        open(os.path.join(shown, "f"), "w").close()
        ws = win.new_tab(shown)
        yield Wait(5, until=lambda: not ws.active.model.loading)
        threading.Thread(target=remove, args=(os.path.join(base, str(i), "A"), pause)).start()
        yield Wait(2, until=lambda: ws.active.location == os.path.join(base, str(i)))
        if ws.active.location != os.path.join(base, str(i)):
            missed.append(ws.active.location[len(base):])
        win.tab_view.close_page(win.tab_view.get_page(ws))
        yield pump(0.02)
    check(not missed, f"dossier effacé avec ses parents : l'onglet remonte ({missed})")
    shown = os.path.join(base, "build", "cible")
    os.makedirs(shown)
    ws = win.new_tab(shown)
    yield Wait(5, until=lambda: not ws.active.model.loading)
    shutil.rmtree(shown)
    os.mkdir(shown)
    yield pump(0.5)
    open(os.path.join(shown, "neuf"), "w").close()
    yield Wait(2, until=lambda: any(r.name == "neuf" for r in ws.active.model.all))
    check(ws.active.location == shown and [r.name for r in ws.active.model.all] == ["neuf"],
          f"vidé puis recréé : l'onglet y reste et le suit ({ws.active.location[len(base):]})")
    win.tab_view.close_page(win.tab_view.get_page(ws))
    yield pump(0.1)
    shutil.rmtree(base)


@step
def deplacement_annule_en_route(win):
    """Déplacement d'un dossier vers un autre disque annulé au milieu : la copie entamée disparaît de la clé (et de la
    vue, même ouverte dedans), l'original est complet, Ctrl+Z ne touche pas à l'opération d'avant. Ce qui a été modifié
    sur la clé entre-temps y reste, et c'est dit."""
    from odysseus.backend import fileops
    if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(D).st_dev:
        print("- pas de second disque : étape sautée")
        return
    base, key = tempfile.mkdtemp(dir=D, prefix="annule "), tempfile.mkdtemp(dir="/dev/shm")
    names = [f"{d}/{i:02}" for d in ("Été", "Hiver") for i in range(15)]
    for n in names:
        os.makedirs(os.path.dirname(os.path.join(base, "Photos", n)), exist_ok=True)
        with open(os.path.join(base, "Photos", n), "w") as fh:
            fh.write(n)
    real, run, jobs = fileops._Copier.copy_file, win._run, []

    def slow(copier, *a):
        time.sleep(0.05)
        return real(copier, *a)
    fileops._Copier.copy_file = slow
    win._run = lambda *a_, **k: jobs.append(run(*a_, **k))
    tabs, said, stack = [win.new_tab(key), win.new_tab(key)], [], list(win.undo_stack)
    pane, inside = (ws.active for ws in tabs)
    try:
        yield Wait(5, until=lambda: not pane.model.loading and not inside.model.loading)
        for touched in (False, True):
            before = Gtk.Window.list_toplevels()
            win.run_transfer([os.path.join(base, "Photos")], key, move=True)
            job = jobs[-1]
            job.subscribe(lambda j: said.append(j.status))
            yield Wait(8, until=lambda: "Photos" in [r.name for r in pane.model.items])
            inside.open(os.path.join(key, "Photos"))
            yield Wait(8, until=lambda: sum(len(f) for _r, _d, f in os.walk(key)) >= 8)
            check(job.state == "running" and inside.location == os.path.join(key, "Photos"),
                  "déplacement en route, dossier d'arrivée ouvert")
            there = [os.path.join(r, n) for r, _d, f in os.walk(key) for n in f if not n.startswith(".")]
            if touched:                        # le travail de quelqu'un, dans la copie : même taille, même date
                s = os.stat(there[0])
                with open(there[0], "r+b") as fh:
                    fh.write(b"V2")
                os.utime(there[0], ns=(s.st_atime_ns, s.st_mtime_ns))
            job.cancel()
            yield Wait(8, until=lambda: job.state == "cancelled")
            left = there[:1] if touched else []
            yield Wait(5, until=lambda: [r.name for r in pane.model.items] == ["Photos"] * len(left) and
                       inside.location == (os.path.join(key, "Photos") if left else key))
            now = [os.path.join(r, n) for r, _d, f in os.walk(key) for n in f]
            check(job.state == "cancelled" and now == left and (left or os.listdir(key) == []),
                  f"annulé : plus rien sur la clé, sauf ce qui y a été modifié ({touched}, {now})")
            check([r.name for r in pane.model.items] == ["Photos"] * len(left), "annulé : la vue de la clé suit")
            check(inside.location == (os.path.join(key, "Photos") if left else key),
                  f"annulé : le dossier retiré n'est plus ouvert ({inside.location})")
            check(sorted(os.path.relpath(os.path.join(r, n), os.path.join(base, "Photos"))
                         for r, _d, f in os.walk(os.path.join(base, "Photos")) for n in f) == sorted(names),
                  "annulé : l'original est complet")
            check(win.undo_stack == stack, "annulé : rien à défaire, l'opération d'avant reste la dernière")
            alerts = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
            told = [(w.get_heading(), w.get_body()) for w in alerts]
            check(told == [(tr("{0} : annulé").format(job.title), os.path.basename(there[0]) + " : " + tr(
                "Copie différente de l'original : laissée à destination"))] * len(left),
                f"annulé : ce qui reste sur la clé est signalé, une fois ({told})")
            for w in alerts:
                w.close()
        check(tr("Retrait de la copie entamée…") in said, "annulé : la progression dit ce qu'elle fait")
    finally:
        fileops._Copier.copy_file = real
        del win._run
        for ws in tabs:
            win.tab_view.close_page(win.tab_view.get_page(ws))
        shutil.rmtree(key, ignore_errors=True)
    yield pump(0.3)


@step
def renommage_multiple(win):
    """Plusieurs éléments + F2 : le dialogue « Renommer » de Nautilus (modèle, numérotation, rechercher /
    remplacer, conflits), renommage en une opération, Ctrl+Z / Ctrl+Maj+Z."""
    from odysseus.backend import batchrename as br
    base = os.path.join(D, "multi")
    os.makedirs(os.path.join(base, "Dossier"))
    for n in ("IMG_2.jpg", "IMG_10.jpg", "IMG_1.jpg", "garde.txt"):
        open(os.path.join(base, n), "w").close()
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["IMG_2.jpg", "IMG_10.jpg", "IMG_1.jpg", "Dossier"])
    yield pump(0.2)
    check(win.lookup_action("rename").get_enabled(), "renommer actif avec plusieurs éléments")
    before = list(Gtk.Window.list_toplevels())
    win.activate_action("win.rename", None)
    yield pump(0.5)
    dlg = [w for w in Gtk.Window.list_toplevels() if w not in before and type(w).__name__ == "BatchRenameDialog"]
    check(len(dlg) == 1, "F2 sur plusieurs éléments : dialogue de renommage multiple")
    if not dlg:
        return
    d = dlg[0]
    check(not d.rename_button.get_sensitive(), "rien ne change : « Renommer » grisé")
    d.name_entry.set_text("Vacances ")
    d.name_entry.set_position(-1)
    d.activate_action("rename.tag-num2", None)
    yield pump(0.3)
    check(d.name_entry.get_text() == "Vacances " + br.tag_text("num2") and d.numbering.get_reveal_child(),
          f"balise ajoutée, ordre de numérotation proposé ({d.name_entry.get_text()!r})")
    shown_new = [r._new.get_text() for r in d.rows]
    check(shown_new == ["Vacances 01", "Vacances 02.jpg", "Vacances 03.jpg", "Vacances 04.jpg"],
          f"aperçu dans l'ordre naturel, extensions gardées ({shown_new})")
    # effacer dans une balise l'efface d'un bloc
    n = len(d.name_entry.get_text())
    d.name_entry.get_delegate().delete_text(n - 2, n - 1)
    yield pump(0.2)
    check(d.name_entry.get_text() == "Vacances ", f"balise effacée d'un bloc ({d.name_entry.get_text()!r})")
    # conflit avec un fichier qui n'est pas renommé
    d.replace_mode.set_active(True)
    yield pump(0.2)
    d.find_entry.set_text("IMG_1.jpg")
    d.replace_entry.set_text("garde.txt")
    yield pump(0.3)
    check(d.conflict_box.get_visible() and not d.rename_button.get_sensitive(),
          f"conflit signalé, « Renommer » grisé ({d.conflict_label.get_text()!r})")
    d.find_entry.set_text("IMG")
    d.replace_entry.set_text("Photo")
    yield pump(0.3)
    check(not d.conflict_box.get_visible() and d.rename_button.get_sensitive(), "rechercher / remplacer sans conflit")
    d.rename_button.emit("clicked")
    yield Wait(5, until=lambda: os.path.exists(os.path.join(base, "Photo_10.jpg")))
    yield pump(0.5)
    names = sorted(os.listdir(base))
    check(names == ["Dossier", "Photo_1.jpg", "Photo_10.jpg", "Photo_2.jpg", "garde.txt"], f"renommés ({names})")
    win.activate_action("win.undo", None)
    yield Wait(5, until=lambda: os.path.exists(os.path.join(base, "IMG_10.jpg")))
    names = sorted(os.listdir(base))
    check(names == ["Dossier", "IMG_1.jpg", "IMG_10.jpg", "IMG_2.jpg", "garde.txt"], f"annulé d'un coup ({names})")
    yield pump(0.3)
    win.activate_action("win.redo", None)
    yield Wait(5, until=lambda: os.path.exists(os.path.join(base, "Photo_10.jpg")))
    names = sorted(os.listdir(base))
    check(names == ["Dossier", "Photo_1.jpg", "Photo_10.jpg", "Photo_2.jpg", "garde.txt"], f"rétabli ({names})")
    yield pump(0.3)


@step
def renommage_validation_immediate(win):
    """Entrée avant le prochain aperçu doit valider la saisie courante, conflits compris."""
    from odysseus.backend.batchrename import Item
    from odysseus.ui.batch_rename import BatchRenameDialog
    base = os.path.join(D, "validation rapide")
    os.mkdir(base)
    a, b, taken = [os.path.join(base, name) for name in ("IMG1", "IMG2", "Photo1")]
    for path in (a, b, taken):
        open(path, "w").close()
    for text in ("Photos", "Photo"):
        calls = []
        d = BatchRenameDialog(win, [Item(a), Item(b)], calls.append)
        d.present()
        d.replace_mode.set_active(True)
        d.find_entry.set_text("IMG")
        d.replace_entry.set_text("Phot")
        yield pump(0.2)
        d.replace_entry.set_text(text)
        d.replace_entry.emit("activate")   # même tour de boucle, avant le délai de 60 ms
        if text == "Photos":
            check(calls == [[(a, "Photos1"), (b, "Photos2")]], "Entrée immédiate : dernier texte pris en compte")
        else:
            check(not calls and d.conflict_box.get_visible() and not d.rename_button.get_sensitive(),
                  "Entrée immédiate : conflit avec Photo1 détecté avant validation")
        if d.get_visible():
            d.close()
        yield pump(0.1)


@step
def outils_image(win):
    """Outils image : menu sur des images, redimensionner + convertir en une fois, originaux intacts."""
    import shutil as _sh
    import subprocess as _sp
    if not (_sh.which("convert") and _sh.which("identify")):
        print("(outils image : ImageMagick absent, sauté)")
        return
    from odysseus.ui import menus
    base = os.path.join(D, "images")
    os.makedirs(base)
    for n in ("a.png", "b [1].png"):
        _sp.run(["convert", "-size", "200x100", "xc:red", os.path.join(base, n)], check=True)
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["a.png", "b [1].png"])
    yield pump(0.2)
    m = menus.context_menu(win, p, True)
    labels = []

    def walk(model):
        for i in range(model.get_n_items()):
            v = model.get_item_attribute_value(i, "label", None)
            if v:
                labels.append(v.get_string())
            for link in ("section", "submenu"):
                sub = model.get_item_link(i, link)
                if sub:
                    walk(sub)
    walk(m)
    check(tr("Outils image") in labels and tr("Convertir…") in labels, "menu « Outils image » sur des images")
    before = list(Gtk.Window.list_toplevels())
    win.activate_action("win.image-resize", None)
    yield pump(0.5)
    dlg = [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]
    check(len(dlg) == 1, "fenêtre « Redimensionner les images »")
    from odysseus.ui import image_dialog
    d = image_dialog._last
    d.scale.set_value(50)
    d.convert.set_enable_expansion(True)
    d.fmt.set_selected(0)          # JPEG
    yield pump(0.2)
    check(d.quality.get_sensitive() and d.action.get_sensitive(), "qualité réglable vers JPEG, bouton actif")
    d.action.emit("clicked")
    suf = tr(" (redimensionnée)")
    yield Wait(10, until=lambda: os.path.exists(os.path.join(base, f"b [1]{suf}.jpg")))
    yield pump(0.5)
    names = sorted(os.listdir(base))
    check(names == sorted([f"a{suf}.jpg", "a.png", f"b [1]{suf}.jpg", "b [1].png"]),
          f"images enregistrées à côté, originaux intacts ({names})")
    out = _sp.run(["identify", "-format", "%w %h %m", os.path.join(base, f"a{suf}.jpg")],
                  capture_output=True, text=True).stdout
    check(out == "100 50 JPEG", f"redimensionnée et convertie ({out})")
    yield pump(0.3)


@step
def panneau_suit_le_dossier(win):
    """Un panneau ouvert dans un dossier renommé (par Odysseus) le suit ; mis à la corbeille, il remonte."""
    base = os.path.join(D, "suivre")
    os.makedirs(os.path.join(base, "Projet", "src"))
    os.makedirs(os.path.join(base, "Vieux"))
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    win.activate_action("win.dual", None)
    yield pump(0.6)
    other = win.workspace.other(p)
    other.open(os.path.join(base, "Projet", "src"))
    yield pump(0.6)
    from odysseus.backend import bookmarks
    marked = lambda: {b.path for b in bookmarks.load()}  # noqa: E731
    bookmarks.toggle(os.path.join(base, "Projet"))
    p.model.select_names(["Projet"])
    real = win.ask_name
    win.ask_name = lambda heading, initial, action, callback, *a, **k: callback("Projet 2026")
    win.activate_action("win.rename", None)
    win.ask_name = real
    yield pump(0.8)
    check(other.location == os.path.join(base, "Projet 2026", "src"), f"renommage suivi ({other.location})")
    check(os.path.join(base, "Projet 2026") in marked() and os.path.join(base, "Projet") not in marked(),
          "renommage : le signet du dossier le suit")
    win.undo()
    yield pump(0.6)
    check(other.location == os.path.join(base, "Projet", "src"), f"annuler le renommage : suivi ({other.location})")
    check(os.path.join(base, "Projet") in marked(), "annuler le renommage : le signet revient")
    bookmarks.toggle(os.path.join(base, "Projet"))
    win.redo()
    yield pump(0.6)
    check(other.location == os.path.join(base, "Projet 2026", "src"), f"rétablir le renommage : suivi ({other.location})")
    other.open(os.path.join(base, "Vieux"))
    yield pump(0.6)
    win._trash_paths([os.path.join(base, "Vieux")])
    yield wait_jobs()
    yield pump(1.0)
    check(other.location == base, f"dossier mis à la corbeille : le panneau remonte ({other.location})")
    win.activate_action("win.dual", None)
    yield pump(0.4)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def nouveau_dossier_depuis_le_debut(win):
    """Ouvrir un dossier après avoir défilé dans un autre : la vue repart du début (Gtk.ListView
    gardait la position de défilement du dossier précédent)."""
    base = os.path.join(D, "defiler")
    for sub in ("A", "B"):
        os.makedirs(os.path.join(base, sub))
        for i in range(300):
            open(os.path.join(base, sub, f"f{i:03d}.txt"), "w").close()
    p = win.pane
    p.open(os.path.join(base, "A"))
    yield Wait(5, until=lambda: not p.model.loading)
    yield pump(0.5)
    adj = p.list_view.get_vadjustment()
    adj.set_value(adj.get_upper())
    yield pump(0.3)
    check(adj.get_value() > 0, "défilé vers le bas")
    p.open(os.path.join(base, "B"))
    yield Wait(5, until=lambda: not p.model.loading)
    yield pump(0.5)
    check(p.list_view.get_vadjustment().get_value() == 0,
          f"nouveau dossier affiché depuis le début ({p.list_view.get_vadjustment().get_value()})")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def executer_comme_programme(win):
    """Script exécutable : « Exécuter comme un programme » dans le menu, lancé dans un terminal depuis
    son dossier ; pas pour un fichier non exécutable."""
    import odysseus.ui.actions_files as af
    from odysseus.ui import menus
    base = os.path.join(D, "scripts")
    os.makedirs(base)
    script = os.path.join(base, "mon script.sh")
    with open(script, "w") as f:
        f.write("#!/bin/sh\necho bonjour\n")
    os.chmod(script, 0o755)
    with open(os.path.join(base, "notes.sh"), "w") as f:
        f.write("#!/bin/sh\n")
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)

    def labels():
        m = menus.context_menu(win, p, True)
        out = []
        def walk(model):
            for i in range(model.get_n_items()):
                lbl = model.get_item_attribute_value(i, "label", None)
                if lbl is not None:
                    out.append(lbl.unpack())
                for link in ("section", "submenu"):
                    sub = model.get_item_link(i, link)
                    if sub is not None:
                        walk(sub)
        walk(m)
        return out
    p.model.select_names(["mon script.sh"])
    yield pump(0.2)
    check(tr("Exécuter comme un programme") in labels(), "menu : « Exécuter comme un programme » (script exécutable)")
    launched = []
    real_popen, real_find = af.subprocess.Popen, af.find_terminal
    af.subprocess.Popen = lambda argv, **kw: launched.append((argv, kw))
    af.find_terminal = lambda: "gnome-terminal"
    try:
        win.activate_action("win.run-program", None)
    finally:
        af.subprocess.Popen, af.find_terminal = real_popen, real_find
    check(launched and launched[0][0][:2] == ["gnome-terminal", "--"] and script in launched[0][0]
          and launched[0][1].get("cwd") == base, f"lancé dans un terminal depuis son dossier ({launched})")
    p.model.select_names(["notes.sh"])
    yield pump(0.2)
    check(tr("Exécuter comme un programme") not in labels(), "pas pour un script non exécutable")
    # double-clic sur un programme binaire (ELF sans extension, AppImage) : lancé directement, comme Nautilus 46 ;
    # un script exécutable, lui, s'ouvre dans l'éditeur (application par défaut)
    shutil.copy("/bin/true", os.path.join(base, "mon programme"))
    shutil.copy("/bin/true", os.path.join(base, "Outil.AppImage"))
    shutil.copy("/bin/true", os.path.join(base, "pas exécutable"))
    os.chmod(os.path.join(base, "pas exécutable"), 0o644)
    p.reload() if hasattr(p, "reload") else p.open(base)
    yield Wait(5, until=lambda: not p.model.loading and any(r.name == "Outil.AppImage" for r in p.model.items))
    launched, opened = [], []
    real_popen, real_open = af.subprocess.Popen, af.open_with_default
    af.subprocess.Popen = lambda argv, **kw: launched.append((argv, kw))
    af.open_with_default = lambda parent, path, *a, **k: opened.append(path)
    try:
        for name in ("mon programme", "Outil.AppImage", "mon script.sh", "pas exécutable"):
            win._on_activated(p, [r for r in p.model.items if r.name == name][0])
    finally:
        af.subprocess.Popen, af.open_with_default = real_popen, real_open
    progs = [argv[0] for argv, _kw in launched]
    check(progs == [os.path.join(base, "mon programme"), os.path.join(base, "Outil.AppImage")]
          and all(kw.get("cwd") == base for _a, kw in launched), f"double-clic : programmes lancés ({progs})")
    check(opened == [script, os.path.join(base, "pas exécutable")],
          f"script exécutable et fichier non exécutable : application par défaut ({opened})")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)



@step
def analyser_avec_moly(win):
    """Idée de l'utilisateur allemand (comme clamtk-gnome) : « Analyser avec Moly » dans le clic droit, seulement si
    Moly est installé ; les éléments choisis passés à `moly`."""
    import odysseus.ui.actions_files as af
    from odysseus import features
    from odysseus.ui import menus
    base = os.path.join(D, "a-analyser")
    os.makedirs(os.path.join(base, "dossier"))
    with open(os.path.join(base, "facture.pdf"), "w") as f:
        f.write("x")
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)
    p.model.select_names(["facture.pdf", "dossier"])
    yield pump(0.2)

    def labels():
        out = []
        def walk(model):
            for i in range(model.get_n_items()):
                lbl = model.get_item_attribute_value(i, "label", None)
                if lbl is not None:
                    out.append(lbl.unpack())
                for link in ("section", "submenu"):
                    sub = model.get_item_link(i, link)
                    if sub is not None:
                        walk(sub)
        walk(menus.context_menu(win, p, True))
        return out
    old_path = os.environ.get("PATH", "")
    check(not shutil.which("moly") and tr("Analyser avec Moly") not in labels()
          and features.blocked("moly_scan"), "Moly absent : pas d'entrée, fonctionnalité grisée")
    bindir = os.path.join(D, "faux-moly")
    os.makedirs(bindir)
    with open(os.path.join(bindir, "moly"), "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(bindir, "moly"), 0o755)
    os.environ["PATH"] = bindir + os.pathsep + old_path
    launched = []
    real_popen = af.subprocess.Popen
    try:
        check(tr("Analyser avec Moly") in labels() and not features.blocked("moly_scan"),
              "Moly installé : « Analyser avec Moly » dans le clic droit")
        af.subprocess.Popen = lambda argv, **kw: launched.append((argv, kw))
        win.activate_action("win.moly-scan", None)
        check(launched and launched[0][0][0].endswith("/moly")
              and sorted(launched[0][0][1:]) == sorted([os.path.join(base, "dossier"), os.path.join(base, "facture.pdf")]),
              f"éléments choisis passés à Moly ({launched})")
        features.set_enabled("moly_scan", False)
        check(tr("Analyser avec Moly") not in labels(), "fonctionnalité coupée : plus d'entrée")
    finally:
        features.set_enabled("moly_scan", True)
        af.subprocess.Popen = real_popen
        os.environ["PATH"] = old_path


@step
def ajouter_a_la_file(win):
    """Demande de Tof : « Ajouter à la file d'Ithaca » sur de la musique, « Ajouter à la file de Nausicaa » sur des
    vidéos (dossiers : les deux), seulement si le lecteur est installé ; `PROGRAMME --enqueue CHEMIN…`."""
    import odysseus.ui.actions_files as af
    from odysseus import features
    from odysseus.ui import menus
    base = os.path.join(D, "a-ecouter")
    os.makedirs(os.path.join(base, "album"))
    for n in ("chanson.mp3", "autre.flac", "film.mkv"):
        with open(os.path.join(base, n), "w") as f:
            f.write("x")
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)

    def labels(names):
        p.model.select_names(names)
        out = []
        def walk(model):
            for i in range(model.get_n_items()):
                lbl = model.get_item_attribute_value(i, "label", None)
                if lbl is not None:
                    out.append(lbl.unpack())
                for link in ("section", "submenu"):
                    sub = model.get_item_link(i, link)
                    if sub is not None:
                        walk(sub)
        walk(menus.context_menu(win, p, True))
        return out
    ith, nau = tr("Ajouter à la file d'Ithaca"), tr("Ajouter à la file de Nausicaa")
    old_path = os.environ.get("PATH", "")
    check(not shutil.which("ithaca") and ith not in labels(["chanson.mp3"]) and features.blocked("ithaca_queue"),
          "Ithaca absent : pas d'entrée, fonctionnalité grisée")
    bindir = os.path.join(D, "faux-lecteurs")
    os.makedirs(bindir)
    for prog in ("ithaca", "nausicaa"):
        with open(os.path.join(bindir, prog), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(bindir, prog), 0o755)
    os.environ["PATH"] = bindir + os.pathsep + old_path
    launched = []
    real_popen = af.subprocess.Popen
    try:
        got = labels(["chanson.mp3", "autre.flac"])
        check(ith in got and nau not in got, f"musique : Ithaca seulement ({[g for g in got if 'file' in g]})")
        got = labels(["film.mkv"])
        check(nau in got and ith not in got, "vidéo : Nausicaa seulement")
        got = labels(["album"])
        check(ith in got and nau in got, "dossier : les deux")
        got = labels(["chanson.mp3", "film.mkv"])
        check(ith not in got and nau not in got, "musique et vidéo mélangées : aucun des deux")
        af.subprocess.Popen = lambda argv, **kw: launched.append((argv, kw))
        p.model.select_names(["chanson.mp3", "autre.flac"])
        yield pump(0.1)
        win.activate_action("win.ithaca-enqueue", None)
        check(launched and launched[-1][0][0].endswith("/ithaca") and launched[-1][0][1] == "--enqueue"
              and sorted(launched[-1][0][2:]) == sorted([os.path.join(base, "chanson.mp3"), os.path.join(base, "autre.flac")]),
              f"morceaux passés à Ithaca avec --enqueue ({launched[-1:]})")
        p.model.select_names(["film.mkv"])
        yield pump(0.1)
        win.activate_action("win.nausicaa-enqueue", None)
        check(launched[-1][0][0].endswith("/nausicaa") and launched[-1][0][1:] == ["--enqueue", os.path.join(base, "film.mkv")],
              f"vidéo passée à Nausicaa avec --enqueue ({launched[-1:]})")
        features.set_enabled("ithaca_queue", False)
        check(ith not in labels(["chanson.mp3"]), "fonctionnalité coupée : plus d'entrée")
    finally:
        features.set_enabled("ithaca_queue", True)
        af.subprocess.Popen = real_popen
        os.environ["PATH"] = old_path

@step
def menu_barre_laterale(win):
    """Menu contextuel de la barre latérale : les entrées n'étaient pas grisées par erreur (actions
    posées sur la liste, menu attaché à la barre) ; ouvrir dans un onglet / une nouvelle fenêtre."""
    from odysseus.ui.sidebar import SidebarRow
    sb = win.sidebar
    row = sb.places_list.get_first_child()
    while row is not None and not (isinstance(row, SidebarRow) and row.target and "://" not in row.target):
        row = row.get_next_sibling()

    class Fake:
        def set_state(self, _s):
            pass
    ok, pt = row.compute_point(sb.places_list, Graphene.Point().init(5, 5))
    sb._on_menu(Fake(), 1, pt.x, pt.y, sb.places_list)
    yield pump(0.3)
    pages = win.tab_view.get_n_pages()
    check(sb.activate_action("side.tab", None), "barre latérale : « Ouvrir dans un nouvel onglet » actif")
    yield pump(0.4)
    check(win.tab_view.get_n_pages() == pages + 1, "nouvel onglet ouvert depuis la barre latérale")
    win.activate_action("win.close-tab", None)
    nwin = len(win.get_application().get_windows())
    check(sb.activate_action("side.window", None), "barre latérale : « Ouvrir dans une nouvelle fenêtre » actif")
    yield pump(0.6)
    wins = win.get_application().get_windows()
    check(len(wins) == nwin + 1, "nouvelle fenêtre ouverte")
    for w in wins:
        if w is not win and type(w).__name__ == "MainWindow":
            w.destroy()
    for w in Gtk.Window.list_toplevels():
        if isinstance(w, Gtk.PopoverMenu):
            w.popdown()
    yield pump(0.3)
    check(win.lookup_action("open-window") is not None, "menu des dossiers : « Ouvrir dans une nouvelle fenêtre »")
    if sb.recent_row is None or getattr(sb, "_privacy", None) is None:
        print("- « Récents » ou réglage de GNOME indisponible : test sauté")
    else:
        priv = sb._privacy
        was = priv.get_boolean("remember-recent-files")
        priv.set_boolean("remember-recent-files", False)
        yield pump(0.3)
        check(not sb.recent_row.get_visible(), "« Récents » masqué quand l'historique des fichiers est désactivé")
        priv.set_boolean("remember-recent-files", True)
        yield pump(0.3)
        check(sb.recent_row.get_visible(), "« Récents » réaffiché avec l'historique")
        priv.set_boolean("remember-recent-files", was)


@step
def courriel_et_telephone(win):
    """« Courriel… » (xdg-email avec pièces jointes) pour des fichiers ; « Envoyer vers <téléphone> »
    avec GSConnect (faux service D-Bus), comme l'extension de GSConnect pour Nautilus."""
    import odysseus.ui.actions_files as af
    from odysseus.backend import gsconnect
    from odysseus.ui import menus
    base = os.path.join(D, "envoi")
    os.makedirs(os.path.join(base, "dossier"))
    for n in ("photo.jpg", "notes.txt"):
        with open(os.path.join(base, n), "w") as f:
            f.write("x")
    p = win.pane
    p.open(base)
    yield Wait(5, until=lambda: not p.model.loading)

    def labels():
        out = []

        def walk(model):
            for i in range(model.get_n_items()):
                lbl = model.get_item_attribute_value(i, "label", None)
                if lbl is not None:
                    out.append(lbl.unpack())
                for link in ("section", "submenu"):
                    sub = model.get_item_link(i, link)
                    if sub is not None:
                        walk(sub)
        walk(menus.context_menu(win, p, True))
        return out
    p.model.select_names(["photo.jpg", "notes.txt"])
    yield pump(0.2)
    check(tr("Courriel…") in labels(), "menu : « Courriel… » pour des fichiers")
    launched = []
    real, real_which = af.subprocess.Popen, af.shutil.which
    af.subprocess.Popen = lambda argv, **kw: launched.append(argv)
    af.shutil.which = lambda name: "/usr/bin/" + name      # xdg-email absent du bac à sable
    try:
        win.activate_action("win.email", None)
        for _ in range(50):                    # commande préparée dans un fil (Flatpak : document-export)
            if launched:
                break
            yield pump(0.05)
    finally:
        af.subprocess.Popen, af.shutil.which = real, real_which
    check(launched and launched[0][0] == "xdg-email" and launched[0].count("--attach") == 2,
          f"courriel : xdg-email avec les deux pièces jointes ({launched})")
    p.model.select_names(["dossier"])
    yield pump(0.2)
    check(tr("Courriel…") not in labels(), "pas de « Courriel… » pour un dossier")
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        print("- pas de bus de session : test GSConnect sauté")
    else:
        journal = os.path.join(TMP, "gsconnect.log")
        fake = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "fake_gsconnect.py"), journal])
        try:
            yield Wait(8, until=lambda: bool(gsconnect.devices.capable()))
            check(gsconnect.devices.capable() == [(gsconnect.SERVICE_PATH + "/Device/pixeltest", "Pixel test")],
                  f"appareil GSConnect détecté en direct ({gsconnect.devices.capable()})")
            p.model.select_names(["photo.jpg"])
            yield pump(0.2)
            check(tr("Envoyer vers {0}").format("Pixel test") in labels(), "menu : « Envoyer vers Pixel test »")
            win.activate_action("win.send-to-device",
                                GLib.Variant.new_string(gsconnect.SERVICE_PATH + "/Device/pixeltest"))
            yield Wait(5, until=lambda: os.path.exists(journal))
            yield pump(0.3)
            got = open(journal).read().split() if os.path.exists(journal) else []
            check(got == [Gio.File.new_for_path(os.path.join(base, "photo.jpg")).get_uri()],
                  f"fichier envoyé au téléphone ({got})")
            features_mod = __import__("odysseus.features", fromlist=["x"])
            features_mod.set_enabled("gsconnect", False)
            check(tr("Envoyer vers {0}").format("Pixel test") not in labels(), "GSConnect désactivable à chaud")
            features_mod.set_enabled("gsconnect", True)
        finally:
            fake.terminate()
        yield Wait(5, until=lambda: not gsconnect.devices.capable())
        check(not gsconnect.devices.capable(), "téléphone parti : plus proposé")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def apercu_rapide(win):
    """Espace : aperçu rapide par Sushi (faux Sushi D-Bus), comme Nautilus : Espace ouvre / referme,
    l'aperçu suit la sélection, une flèche tapée dans Sushi déplace la sélection d'Odysseus."""
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        print("- pas de bus de session : test de l'aperçu rapide sauté")
        return
    from odysseus import features as feat
    from odysseus.ui import sushi
    base = os.path.join(D, "apercu")
    os.makedirs(base)
    for n in ("a.txt", "b.txt", "c.txt"):
        open(os.path.join(base, n), "w").close()
    marker = os.path.join(TMP, "org.gnome.NautilusPreviewer.service")
    open(marker, "w").close()
    saved = feat.LIBS["lib:sushi"]
    feat.LIBS["lib:sushi"] = marker                    # « Sushi installé »
    journal = os.path.join(TMP, "sushi.log")
    fake = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "fake_sushi.py"), journal])
    uri = lambda n: Gio.File.new_for_path(os.path.join(base, n)).get_uri()  # noqa: E731
    lines = lambda: [line for line in (open(journal).read().splitlines() if os.path.exists(journal) else [])  # noqa: E731
                     if not line.startswith("get ")]
    try:
        yield pump(0.8)
        p = win.pane
        p.open(base)
        yield Wait(5, until=lambda: not p.model.loading)
        p.model.select_names(["a.txt"])
        p.focus_view()
        yield pump(0.3)
        win.present()
        check(win._on_type_ahead(None, Gdk.KEY_space, 0, 0), "Espace pris par l'aperçu rapide")
        yield Wait(5, until=lambda: lines())
        check(lines()[:1] == [f"show {uri('a.txt')} x11 1"], f"Sushi ouvert sur le fichier sélectionné ({lines()})")
        yield pump(0.5)
        p.model.select_names(["b.txt"])
        yield Wait(3, until=lambda: len(lines()) >= 2)
        check(lines()[1:2] == [f"show {uri('b.txt')} x11 0"], f"l'aperçu suit la sélection ({lines()})")
        sushi.previewer.proxy.call_sync("Arrow", GLib.Variant("(u)", (int(Gtk.DirectionType.DOWN),)),
                                        Gio.DBusCallFlags.NONE, -1, None)
        yield Wait(3, until=lambda: len(lines()) >= 3)
        check([r.name for r in p.selected_recs()] == ["c.txt"] and lines()[2:3] == [f"show {uri('c.txt')} x11 0"],
              f"flèche dans Sushi : élément suivant, montré dans l'aperçu ({lines()[2:]})")
        win._on_type_ahead(None, Gdk.KEY_space, 0, 0)
        yield Wait(3, until=lambda: len(lines()) >= 4)
        check(lines()[3:4] == [f"show {uri('c.txt')} x11 1"], f"Espace referme l'aperçu ({lines()})")
        yield pump(0.3)
        n = len(lines())
        p.model.select_names(["a.txt"])
        yield pump(0.8)
        check(len(lines()) == n, f"aperçu fermé : ne suit plus la sélection ({lines()[n:]})")
        feat.set_enabled("quick_look", False)
        check(not win._on_type_ahead(None, Gdk.KEY_space, 0, 0), "aperçu rapide désactivable à chaud")
        feat.set_enabled("quick_look", True)
    finally:
        fake.terminate()
        feat.LIBS["lib:sushi"] = saved
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def icones_sans_chemin(win):
    """#117 : vérifier l'icône AVANT son affichage, qui arrêtait GTK si le fichier n'avait pas de chemin."""
    from odysseus.backend.scanner import Rec
    from odysseus.ui.icons import gicon_for

    uri = "odysseus-test:///logo.png"          # sans chemin local, même avec GVfs
    folder = Rec("Photos", tempfile.mkdtemp(dir=TMP), True)
    folder.set("meta", {"icon_uri": uri})
    check(gicon_for(folder).equal(Gio.ThemedIcon.new("folder")), "icône sans chemin : dossier ordinaire")
    folder.set("meta", {"icon_uri": "image%ZZ.png"})
    check(gicon_for(folder).equal(Gio.ThemedIcon.new("folder")), "icône relative mal encodée : dossier ordinaire")
    folder.set("meta", {"icon_uri": uri, "icon_name": "folder-pictures"})
    check(gicon_for(folder).equal(Gio.ThemedIcon.new("folder-pictures")), "icône sans chemin : nom du thème conservé")

    doc = Rec("note.txt", None, False)
    doc.set("gicon", Gio.FileIcon.new(Gio.File.new_for_uri(uri)))
    check(gicon_for(doc).equal(Gio.content_type_get_icon(doc.content_type)), "icône GIO sans chemin : type du fichier")

    img = os.path.join(folder.path, "été 1.png")
    shutil.copyfile(os.path.join(D, "image.png"), img)
    folder.set("meta", {"icon_uri": "./%C3%A9t%C3%A9%201.png"})
    icon = gicon_for(folder)
    check(isinstance(icon, Gio.FileIcon) and icon.get_file().equal(Gio.File.new_for_path(img)),
          "icône relative de Nautilus : image du dossier, espaces et accents compris")


@step
def icone_personnalisee(win):
    """Propriétés d'un dossier : icône personnalisée (crayon), retirée (croix) puis « Annuler »,
    enregistrée dans les métadonnées de Nautilus (metadata::custom-icon)."""
    from odysseus.backend import folder_colors
    from odysseus.ui.properties import PropertiesDialog
    base = os.path.join(D, "icone-perso")
    os.makedirs(os.path.join(base, "Boulot"))
    img = os.path.join(base, "logo.png")
    Gtk.IconTheme.get_for_display(win.get_display())          # (thème chargé)
    shutil.copyfile(os.path.join(D, "image.png"), img)  # PNG créé par Cairo au démarrage
    target = os.path.join(base, "Boulot")
    d = PropertiesDialog(win, [target])
    d.present(win)
    yield pump(0.3)
    check(d.icon_edit.get_visible() and not d.icon_reset.get_visible(), "propriétés d'un dossier : crayon, pas de croix")
    folder_colors.set_custom_icon(target, Gio.File.new_for_path(img).get_uri())
    d._changed(d.recs[0])
    yield pump(0.2)
    check(folder_colors.read(target).get("icon_uri", "").endswith("logo.png") and d.icon_reset.get_visible(),
          "icône personnalisée posée, croix affichée")
    icon = d.hero_img.get_gicon()
    try:
        readable = (isinstance(icon, Gio.FileIcon) and icon.get_file().equal(Gio.File.new_for_path(img))
                    and Gdk.Texture.new_from_file(icon.get_file()) is not None)
    except GLib.Error:
        readable = False
    check(readable, "propriétés : l’icône du dossier pointe vers le PNG choisi et GDK peut le lire")
    d._reset_icon(d.recs[0])
    yield pump(0.2)
    check(not folder_colors.read(target) and not d.icon_reset.get_visible(), "croix : icône personnalisée retirée")
    folder_colors.restore_icon(target, {"icon_uri": Gio.File.new_for_path(img).get_uri()})
    check(folder_colors.read(target).get("icon_uri", "").endswith("logo.png"), "« Annuler » remet l'image")
    d.close()
    yield pump(0.2)


@step
def chemin_depuis_le_disque(win):
    """Comme Nautilus : un disque monté commence la barre de chemin (son nom, son icône), au lieu de
    « Zorin OS / mnt / Stockage_Linux »."""
    from odysseus.ui import pathbar
    disk = os.path.join(D, "mnt", "Stockage_Linux")
    os.makedirs(os.path.join(disk, "Images"))
    real = pathbar.mount_roots
    pathbar.mount_roots = lambda: {disk: ("Stockage_Linux", "drive-harddisk-symbolic")}
    try:
        segs = win.pathbar._segments(os.path.join(disk, "Images"), "")
    finally:
        pathbar.mount_roots = real
    check([(lbl, tgt) for lbl, tgt, _i in segs] == [("Stockage_Linux", disk), ("Images", os.path.join(disk, "Images"))],
          f"chemin d'un disque monté : Stockage_Linux / Images ({[s[0] for s in segs]})")
    segs = win.pathbar._segments(os.path.join(D, "mnt"), "")
    check(segs[0][1] in ("/", os.path.expanduser("~")), "hors disque monté : chemin habituel")
    yield pump(0.1)


@step
def focus_une_seule_fois(win):
    """GLib.idle_add(champ.grab_focus) rappelait grab_focus sans fin (il renvoie True) : le texte du
    champ était resélectionné en boucle et chaque lettre remplaçait la précédente (annoter, texte)."""
    from odysseus.ui.common import focus_later
    e = Gtk.Entry()
    calls = []
    e.grab_focus = lambda: (calls.append(1), True)[1]
    focus_later(e)
    yield pump(0.5)
    check(len(calls) == 1, f"focus donné une seule fois ({len(calls)} appels)")


@step
def fichier_cache_choisi(win):
    """Ouvrir le dossier d'un fichier caché pour le sélectionner (ShowItems) : il est montré et choisi ;
    le dossier suivant reprend la préférence (cachés masqués)."""
    base = os.path.join(D, "caches-choisis")
    os.makedirs(base)
    open(os.path.join(base, ".secret"), "w").close()
    open(os.path.join(base, "visible"), "w").close()
    p = win.pane
    p.open(base, select=[".secret"])
    yield Wait(5, until=lambda: not p.model.loading)
    yield pump(0.3)
    check([r.name for r in p.model.selected_recs()] == [".secret"], "fichier caché demandé : montré et sélectionné")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    check(not any(r.name.startswith(".") for r in p.model.items), "dossier suivant : cachés masqués")


@step
def corbeille_retablir(win):
    """Annuler une mise à la corbeille alors qu'un nouveau fichier a pris le nom (l'original revient en
    « a (2).txt »), puis Rétablir : c'est l'original qui repart, jamais le nouveau."""
    from odysseus.backend import fileops
    base = os.path.join(D, "retablir")
    os.makedirs(base)
    a = os.path.join(base, "a.txt")
    with open(a, "w") as f:
        f.write("original")
    win._trash_paths([a])
    yield wait_jobs()
    if not any(i.get_attribute_byte_string("trash::orig-path") == a for i, _f in fileops.trash_items(None)):
        print("- trash:/// ne voit pas la corbeille de test (ODYSSEUS_UI_GVFS=1 sous dbus-run-session) : test sauté")
        return
    with open(a, "w") as f:
        f.write("nouveau")
    win.undo()
    yield wait_jobs()
    yield pump(0.5)
    _close_alerts()
    check(sorted(os.listdir(base)) == ["a (2).txt", "a.txt"], f"annuler : original à côté ({os.listdir(base)})")
    win.redo()
    yield wait_jobs()
    yield pump(0.5)
    check(os.listdir(base) == ["a.txt"] and open(a).read() == "nouveau",
          f"rétablir renvoie l'original à la corbeille, pas le nouveau ({os.listdir(base)})")


@step
def corbeille_colonnes(win):
    """Corbeille comme Nautilus : « Mis à la corbeille le » (les derniers d'abord) et l'emplacement
    d'origine rempli (il restait vide)."""
    from odysseus.backend import fileops
    from odysseus.ui import views
    sub = os.path.join(os.environ["HOME"], "Images", "Captures")
    os.makedirs(sub, exist_ok=True)
    old = os.path.join(sub, "ancienne.png")
    new = os.path.join(os.environ["HOME"], "recente.txt")
    for f in (old, new):
        open(f, "w").close()
    os.utime(old, (1_000_000_000, 1_000_000_000))       # modifié en 2001 : la date affichée doit être celle du jour
    win._trash_paths([old])
    yield wait_jobs()
    if not any(i.get_attribute_byte_string("trash::orig-path") == old for i, _f in fileops.trash_items(None)):
        print("- trash:/// ne voit pas la corbeille de test (ODYSSEUS_UI_GVFS=1 sous dbus-run-session) : test sauté")
        return
    yield pump(1.1)                                      # deux dates de corbeille différentes (à la seconde)
    win._trash_paths([new])
    yield wait_jobs()
    p = win.pane
    p.open("trash:///")
    yield Wait(5, until=lambda: not p.model.loading and len([r for r in p.model.items if r.name in
                                                               ("ancienne.png", "recente.txt")]) == 2)
    recs = {r.name: r for r in p.model.items}
    a, b = recs.get("ancienne.png"), recs.get("recente.txt")
    check(a is not None and views.cell_text("location", a, p) == os.path.join("Images", "Captures")
          and views.cell_text("location", b, p) == tr("Dossier personnel"),
          f"emplacement d'origine rempli ({a and views.cell_text('location', a, p)!r})")
    check(a is not None and "2001" not in views.cell_text("date", a, p) and a.get("trashed"),
          f"date de mise à la corbeille, pas de modification ({a and views.cell_text('date', a, p)})")
    col = p.list_view.columns.get("date")
    check(col is not None and col.get_title() == tr("Mis à la corbeille le"), "colonne « Mis à la corbeille le »")
    names = [r.name for r in p.model.items if r.name in ("ancienne.png", "recente.txt")]
    check(p.model.sort_key == "date" and p.model.sort_reverse and names == ["recente.txt", "ancienne.png"],
          f"les derniers mis à la corbeille d'abord ({names})")
    # relecture silencieuse sans changement (issue ToFpon/Odysseus#83) : mêmes objets, aucun signal
    before = list(p.model.all)
    signals = []
    hid = p.model.connect("items-changed", lambda _m, a, r, ad: signals.append((a, r, ad)))
    p.model._reload_quiet()
    yield pump(1.2)
    p.model.disconnect(hid)
    check(not signals and len(p.model.all) == len(before) and all(x is y for x, y in zip(p.model.all, before)),
          f"corbeille relue sans changement : lignes gardées, aucun signal ({signals})")
    # supprimer définitivement un dossier NON VIDE depuis la page Corbeille (GVfs refusait qu'on touche à son contenu)
    full = os.path.join(os.environ["HOME"], "dossier-plein")
    os.makedirs(os.path.join(full, "sous"))
    open(os.path.join(full, "sous", "f"), "w").close()
    win._trash_paths([full])
    yield wait_jobs()
    p.refresh()
    yield Wait(5, until=lambda: not p.model.loading and any(r.name == "dossier-plein" for r in p.model.items))
    p.model.select_names(["dossier-plein"])
    from odysseus.ui import actions_files as af
    real_alert, af.alert = af.alert, lambda *a, callback=None, **k: callback and callback("delete")
    try:
        win.delete()
        yield wait_jobs()
    finally:
        af.alert = real_alert
    yield Wait(5, until=lambda: not any(r.name == "dossier-plein" for r in p.model.items))
    check(not any(i.get_attribute_byte_string("trash::orig-path") == full for i, _f in fileops.trash_items(None)),
          "corbeille : dossier non vide supprimé définitivement")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    check(p.list_view.columns.get("date") is None or
          p.list_view.columns["date"].get_title() == tr("Dernière modification"), "hors corbeille : « Dernière modification »")


@step
def corbeille_relance_gvfs(win):
    """Si trash:/// montre moins d'éléments que les corbeilles n'en contiennent (gvfsd-trash a perdu
    un disque), Odysseus relance gvfsd-trash puis relit la corbeille ; sinon, rien."""
    from odysseus.backend import trashwatch
    calls = []
    real_count, real_restart = trashwatch.expected_count, trashwatch.restart_gvfs_trash
    trashwatch.restart_gvfs_trash = lambda: (calls.append(1), True)[1]
    p = win.pane
    try:
        trashwatch.expected_count = lambda: 0
        p.open("trash:///")
        yield Wait(5, until=lambda: not p.model.loading)
        if p.model.error:       # pas de GVfs (session sans gvfsd) : trash:/// illisible
            print("- corbeille illisible sans GVfs : test de relance sauté")
        else:
            yield pump(0.6)
            check(calls == [], "corbeille cohérente : aucune relance")
            trashwatch.expected_count = lambda: 10 ** 6
            p.refresh()
            yield Wait(5, until=lambda: not p.model.loading)
            yield pump(0.6)
            check(len(calls) == 1, f"éléments manquants : gvfsd-trash relancé ({len(calls)})")
    finally:
        trashwatch.expected_count, trashwatch.restart_gvfs_trash = real_count, real_restart
    yield pump(2.0)
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def vue_par_dossier(win):
    """Issue #50 : réglage « Retenir la vue de chaque dossier » (coupé par défaut). Une vue choisie
    vaut pour ce dossier seulement ; la vue par défaut des Préférences ne change pas."""
    from odysseus.backend import folder_view
    p = win.pane
    a, default = os.path.join(D, "dossier A"), settings["view_mode"]
    check(settings["folder_view"] is False, "vue par dossier coupée par défaut")
    if p.view_mode == "columns":
        p.set_view_mode("list", save=False)
    settings["folder_view"] = True
    try:
        p.open(D)
        yield Wait(5, until=lambda: not p.model.loading)
        base = p.view_mode
        p.open(a)
        yield Wait(5, until=lambda: not p.model.loading)
        other = "grid" if base == "list" else "list"
        win.activate_action("win.view-mode", GLib.Variant.new_string(other))
        yield pump(0.4)
        check(folder_view.get(a) == other and settings["view_mode"] == default,
              "vue choisie : retenue pour ce dossier, vue par défaut inchangée")
        p.open(D)
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.3)
        check(p.view_mode == (default if default in folder_view.MODES else base),
              "dossier sans choix : vue par défaut")
        win.activate_action("win.back", None)
        yield Wait(5, until=lambda: p.location == a and not p.model.loading)
        yield pump(0.4)
        check(p.view_mode == other and p.stack.get_visible_child_name() in (other, "empty"),
              "dossier rouvert : sa vue retrouvée")
        check(win.lookup_action("view-mode").get_state().get_string() == other, "bouton de vue à jour")
        folder_view.forget_cache()
        check(folder_view.get(a) == other, "vue relue depuis views.json")
        # passage d'une vue à l'autre : jamais l'ancien dossier montré dans la nouvelle vue (retour de Tof)
        p.open(D)
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.2)
        shown = p.stack.get_visible_child_name()
        p.open(a)
        check(not p.model.loading or p.stack.get_visible_child_name() != other,
              "nouvelle vue montrée seulement une fois le dossier lu")
        check(p.stack.get_visible_child_name() in (shown, "loading"), "ancienne vue gardée pendant la lecture")
        yield Wait(5, until=lambda: not p.model.loading)
        yield pump(0.2)
        check(p.stack.get_visible_child_name() in (other, "empty") and p.model.location == a,
              "dossier lu : sa vue affichée")
    finally:
        settings["folder_view"] = False
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    check(p.view_mode == other, "réglage coupé : la vue n'est plus changée à l'ouverture")
    p.set_view_mode(default if default in folder_view.MODES else "list", save=False)
    yield pump(0.3)


@step
def f9_vue_par_dossier(win):
    """F9 est un détour par les colonnes, même si on y change de dossier."""
    from odysseus.backend import folder_view
    p = win.pane
    default = settings["view_mode"]
    settings["view_mode"] = "list"
    settings["folder_view"] = True
    try:
        with tempfile.TemporaryDirectory(dir=D) as a:
            b = os.path.join(a, "sans choix")
            os.mkdir(b)
            p.open(a)
            yield Wait(5, until=lambda: not p.model.loading)
            p.set_view_mode("grid")
            for mode in ("columns", "grid"):
                win.activate_action("win.toggle-columns", None)
                yield pump(0.4)
                check(p.view_mode == mode and settings["view_mode"] == "list",
                      f"F9 vers {mode} : la vue par défaut reste Liste")
            p.open(b)
            yield Wait(5, until=lambda: not p.model.loading)
            check(p.view_mode == "list", "après deux F9 : Liste dans un dossier sans choix")
            p.set_view_mode("list", save=False)  # départ identique même si le contrôle précédent échoue
            win.activate_action("win.toggle-columns", None)
            yield pump(0.4)
            p.columns_location(a)
            win.activate_action("win.toggle-columns", None)
            yield Wait(5, until=lambda: not p.model.loading)
            check(p.view_mode == "grid" and folder_view.get(a) == "grid" and folder_view.get(b) is None,
                  "F9 après navigation : vue du dossier atteint, sans enregistrer de nouveau choix")
            p.open(D)
            yield Wait(5, until=lambda: not p.model.loading)
    finally:
        settings["folder_view"] = False
        settings["view_mode"] = default


@step
def fenetre_etroite(win):
    """Les boutons de fenêtre doivent rester à portée avec la barre latérale."""
    old_size = win.get_default_size()
    visible = win.split.get_show_sidebar()
    try:
        for shown in (True, False):
            win.split.set_show_sidebar(shown)
            yield pump(0.4)
            win.set_default_size(700, old_size[1])
            yield pump(0.6)
            check(win.toast_overlay.get_width() <= win.get_width(),
                  f"fenêtre étroite : contenu dans la fenêtre ({win.toast_overlay.get_width()} / {win.get_width()})")
            check(win.split.get_collapsed() and not win.split.get_show_sidebar(),
                  "fenêtre étroite : barre repliée")
            if not shown:
                win.activate_action("win.toggle-sidebar", None)
                yield pump(0.4)
                check(win.split.get_show_sidebar(), "fenêtre étroite : Ctrl+F9 ouvre la barre en superposition")
            win.set_default_size(*old_size)
            yield pump(0.6)
            check(not win.split.get_collapsed() and win.split.get_show_sidebar() == shown,
                  f"fenêtre agrandie : visibilité restaurée ({shown})")
    finally:
        win.set_default_size(*old_size)
        win.split.set_show_sidebar(visible)


@step
def favoris(win):
    """Favoris comme Nautilus 46 : étoile en fin de ligne, « Marquer comme favori » / « Démarquer »,
    page « Favoris » sous Récents, l'étoile suit un renommage ; désactivable sans redémarrer."""
    from odysseus import features
    from odysseus.backend import starred
    from odysseus.ui import menus
    if not starred.available():
        log.append("favoris : TinySPARQL absent, sauté")
        return
    rows = []
    row = win.sidebar.places_list.get_first_child()
    while row is not None:
        rows.append(getattr(row, "target", None))
        row = row.get_next_sibling()
    check(not features.enabled("starred") and starred.URI not in rows, "Favoris coupés par défaut")
    features.set_enabled("starred", True)
    yield pump(0.3)
    folder = tempfile.mkdtemp(dir=os.environ["HOME"], prefix="favoris ")
    for n in ("rapport.pdf", "notes.txt"):
        open(os.path.join(folder, n), "w").close()
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading and len(p.model.items) == 2)
    check("star" in p.list_view.columns, "colonne des étoiles dans le dossier personnel")
    yield pump(0.3)
    stars = []

    def walk(w):
        if w.has_css_class("star"):
            stars.append(w)
        c = w.get_first_child()
        while c is not None:
            walk(c)
            c = c.get_next_sibling()
    walk(p.list_view)
    check(stars and all(isinstance(w, Gtk.Image) and w.get_height() <= 20 for w in stars if w.get_mapped()),
          "étoile = image de 16 px, pas un bouton : la hauteur des lignes ne change pas")
    p.model.select_names(["rapport.pdf"])

    def labels(menu):
        out = []
        for i in range(menu.get_n_items()):
            lab = menu.get_item_attribute_value(i, "label", None)
            if lab is not None:
                out.append(lab.get_string())
            for link in ("section", "submenu"):
                sub = menu.get_item_link(i, link)
                if sub is not None:
                    out += labels(sub)
        return out
    check(tr("Marquer comme favori") in labels(menus.context_menu(win, p, True)), "menu : « Marquer comme favori »")
    win.activate_action("win.star", None)
    yield pump(0.3)
    target = os.path.join(folder, "rapport.pdf")
    check(starred.is_starred(target), "marqué comme favori")
    menu = labels(menus.context_menu(win, p, True))
    check(tr("Démarquer") in menu and tr("Marquer comme favori") not in menu, "menu : « Démarquer »")
    rows = []
    row = win.sidebar.places_list.get_first_child()
    while row is not None:
        rows.append(getattr(row, "target", None))
        row = row.get_next_sibling()
    check(starred.URI in rows, "« Favoris » dans la barre latérale")
    # renommé dans Odysseus : l'étoile suit (comme nautilus_tag_manager_update_moved_uris)
    new = os.path.join(folder, "rapport 2026.pdf")
    os.rename(target, new)
    win._follow_rename(target, new)
    check(starred.is_starred(new) and not starred.is_starred(target), "l'étoile suit le renommage")
    p.open(starred.URI)
    yield Wait(5, until=lambda: not p.model.loading and any(r.path == new for r in p.model.items))
    check(p.mode == "starred" and [r.path for r in p.model.items] == [new], "page « Favoris »")
    check("location" in p.list_view.columns and p.title() == tr("Favoris"), "Favoris : colonne Emplacement, titre")
    p.model.select_names(["rapport 2026.pdf"])
    win.activate_action("win.unstar", None)
    yield Wait(5, until=lambda: not p.model.items)
    check(not starred.is_starred(new), "démarqué")
    yield pump(0.3)
    check(p.stack.get_visible_child_name() == "empty" and p.empty.get_title() == tr("Aucun fichier favori"),
          "Favoris vide : « Aucun fichier favori »")
    starred.star([new])
    yield Wait(5, until=lambda: bool(p.model.items))
    check([r.path for r in p.model.items] == [new], "étoile posée ailleurs : la page se met à jour")
    # issue #50 : avec Emplacement (240 px) en plus des colonnes fixes, le nom n'avait que 56 px dans une
    # fenêtre de 900 px ; il garde maintenant de quoi se lire, les colonnes facultatives s'effacent
    old_size = win.get_default_size()
    old_cols = list(p.list_view.columns)

    def name_title_width():
        stack = [p.list_view.view]
        while stack:
            w = stack.pop(0)
            if type(w).__name__ == "GtkColumnViewTitle":
                return w.get_width()
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return 0
    for width in (900, 700):
        win.set_default_size(width, old_size[1])
        yield pump(1.0)
        check(p.list_view.get_width() > 0 and name_title_width() >= 200 and "location" in p.list_view.columns,
              f"Favoris dans une fenêtre de {width} px : colonne Nom lisible ({name_title_width()} px)")
    win.set_default_size(*old_size)
    yield pump(1.0)
    check(list(p.list_view.columns) == old_cols, "fenêtre rendue : colonnes revenues")
    features.set_enabled("starred", False)
    yield pump(0.4)
    rows = []
    row = win.sidebar.places_list.get_first_child()
    while row is not None:
        rows.append(getattr(row, "target", None))
        row = row.get_next_sibling()
    check(starred.URI not in rows and p.mode != "starred", "Favoris désactivés : entrée retirée, page quittée")
    starred.unstar([new])
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def nom_garde_sa_largeur(win):
    """Dossier ordinaire : Nom rétrécit jusqu'à un plancher, puis la liste défile sans masquer de colonne."""
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    p.set_view_mode("list", save=False)
    yield Wait(5, until=lambda: p.list_view.get_width() > 0)
    old_size = win.get_default_size()
    old_cols = list(p.list_view.columns)

    def name_title_width():
        stack = [p.list_view.view]
        while stack:
            w = stack.pop(0)
            if type(w).__name__ == "GtkColumnViewTitle":
                return w.get_width()
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return 0

    def settled(seen):
        # mise en page finie : la même mesure à deux relevés de suite
        seen.append((win.get_width(), p.list_view.get_width(), name_title_width()))
        return len(seen) > 1 and seen[-1] == seen[-2]

    widths, layouts = {}, []
    for width in (900, 700, 500):
        win.set_default_size(width, old_size[1])
        yield Wait(5, until=lambda w=width: win.get_width() <= w)
        yield Wait(5, until=lambda seen=[]: settled(seen))
        check(win.get_width() <= width,
              f"liste étroite : fenêtre de {width} px atteinte ({win.get_width()} px)")
        widths[width] = name_title_width()
        layouts.append(list(p.list_view.columns))
    check(min(widths.values()) >= 145,           # à 900 px, selon la police : 153 (Arch) à plus de 160 ; avant, 56
          f"Nom garde son plancher en rétrécissant ({widths})")
    check(all(cols == old_cols for cols in layouts), f"liste étroite : aucune colonne masquée ({layouts})")
    adj = p.list_view.get_hadjustment()
    check(adj.get_upper() > adj.get_page_size(),
          f"liste étroite défilable ({adj.get_upper():.0f} > {adj.get_page_size():.0f})")
    win.set_default_size(*old_size)
    yield Wait(5, until=lambda: win.get_width() >= old_size[0] - 2)
    yield Wait(5, until=lambda seen=[]: settled(seen))
    check(list(p.list_view.columns) == old_cols and name_title_width() > widths[500],
          f"fenêtre rendue : colonnes revenues, Nom plus large qu'au plancher "
          f"({name_title_width()} > {widths[500]})")


@step
def proprietes_cote_a_cote(win):
    """Propriétés pas modales, comme Nautilus 46 : celles d'un second élément s'ouvrent à côté
    (retour d'un utilisateur : comparer une archive et son original, comme dans Dolphin)."""
    from odysseus.ui.properties import PropertiesDialog
    folder = tempfile.mkdtemp(dir=D, prefix="props ")
    for n in ("original.txt", "archive.7z"):
        with open(os.path.join(folder, n), "w") as fh:
            fh.write(n)
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading and len(p.model.items) == 2)
    opened = []
    for name in ("archive.7z", "original.txt"):
        p.model.select_names([name])
        before = list(Gtk.Window.list_toplevels())
        win.activate_action("win.properties", None)
        yield pump(0.4)
        opened += [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, PropertiesDialog)]
    check(len(opened) == 2 and all(w.get_visible() and not w.get_modal() for w in opened),
          "propriétés de deux éléments ouvertes côte à côte (fenêtres non modales)")
    for w in opened:
        w.close()
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def compteur_corbeille(win):
    """Compteur à côté de « Corbeille » : compté par nous (pas par GVfs), suivi en direct quand un autre
    programme met à la corbeille ou la vide, icône pleine / vide, réglage pour le masquer."""
    sb = win.sidebar
    trash = os.path.join(os.environ["XDG_DATA_HOME"], "Trash")
    files, info = os.path.join(trash, "files"), os.path.join(trash, "info")
    os.makedirs(files, exist_ok=True)
    os.makedirs(info, exist_ok=True)
    sb._trash_n = None                   # celui d'avant peut dater d'une corbeille qui n'existait pas encore
    sb.refresh_trash_count()
    yield Wait(5, until=lambda: sb._trash_n is not None and sb._trash_monitors)
    base = sb._trash_n
    made = []
    for i in range(2):
        name = f"compteur-{i}.txt"
        open(os.path.join(files, name), "w").close()
        with open(os.path.join(info, name + ".trashinfo"), "w") as fh:
            fh.write(f"[Trash Info]\nPath=/tmp/{name}\nDeletionDate=2026-11-02T10:00:00\n")
        made.append(name)
    yield Wait(5, until=lambda: sb._trash_n == base + 2)
    row = sb.trash_row
    check(sb._trash_n == base + 2 and row.count.get_visible() and row.count.get_text() == str(base + 2),
          f"compteur de la corbeille suivi en direct ({row.count.get_text()!r}, attendu {base + 2})")
    check(row.icon.get_icon_name() == "user-trash-full-symbolic", "icône de corbeille pleine")
    settings["sidebar_trash_count"] = False
    yield pump(0.2)
    check(not row.count.get_visible(), "réglage : compteur masqué")
    settings["sidebar_trash_count"] = True
    yield pump(0.2)
    for name in made:
        os.remove(os.path.join(files, name))
        os.remove(os.path.join(info, name + ".trashinfo"))
    yield Wait(5, until=lambda: sb._trash_n == base)
    check(sb._trash_n == base and (row.count.get_visible() == bool(base)),
          f"corbeille vidée ailleurs : compteur à jour ({sb._trash_n})")
    # « Remplacer » sur un disque sans corbeille : elle est créée à l'instant, rien ne la surveillait encore
    shutil.rmtree(trash)
    yield Wait(5, until=lambda: sb._trash_n == 0 and not sb._trash_monitors)
    new, old = os.path.join(TMP, "compteur-neuf"), os.path.join(TMP, "compteur-ancien")
    for folder, text in ((new, "neuf"), (old, "ancien")):
        os.makedirs(folder)
        with open(os.path.join(folder, "lettre.txt"), "w") as fh:
            fh.write(text)
    ask, win._ask_conflict = win._ask_conflict, lambda _c, **_k: ("replace", True)
    win.run_transfer([os.path.join(new, "lettre.txt")], old, move=False)
    yield Wait(6, until=lambda: sb._trash_n == 1)
    win._ask_conflict = ask
    check(sb._trash_n == 1 and os.listdir(files) == ["lettre.txt"],
          f"« Remplacer » : l'ancien est compté dans la corbeille ({sb._trash_n})")
    # GVfs en annonce moins : relancé, mais à la fin de l'opération. Au milieu de « Vider la corbeille », où les comptes
    # bougent, un ou deux fichiers restaient, avec une erreur
    from odysseus.backend import trashwatch
    real, calls = (trashwatch.gvfs_count, trashwatch.restart_gvfs_trash), []
    trashwatch.gvfs_count, trashwatch.restart_gvfs_trash = (lambda: 0), (lambda: calls.append(1))
    win._run("", lambda _j: time.sleep(1.6))
    sb.refresh_trash_count()
    yield pump(1.4)
    during = len(calls)
    yield Wait(5, until=lambda: calls)
    trashwatch.gvfs_count, trashwatch.restart_gvfs_trash = real
    check((during, len(calls)) == (0, 1), f"GVfs relancé à la fin de l'opération, pas pendant ({during}, {len(calls)})")
    shutil.rmtree(trash)


@step
def selecteur_colonnes(win):
    """« Colonnes visibles… » comme Nautilus 46 : interrupteurs, ordre (menu et glisser des en-têtes),
    « N'appliquer qu'au dossier actuel » (métadonnées du dossier, le reste garde le réglage par défaut)."""
    from odysseus.backend import folder_columns
    from odysseus.ui.column_chooser import ColumnChooser
    p = win.pane
    saved = (list(settings["list_columns"]), list(settings["column_order"]))
    settings["column_order"] = ["size", "type", "date", "perms", "owner", "duration"]
    settings["list_columns"] = ["size", "type", "date"]
    sub = tempfile.mkdtemp(dir=D, prefix="cols ")
    other = tempfile.mkdtemp(dir=D, prefix="autre ")
    open(os.path.join(sub, "f.txt"), "w").close()
    p.set_view_mode("list")
    p.open(sub)
    yield Wait(5, until=lambda: not p.model.loading)
    dlg = ColumnChooser(win, p)
    dlg.present(win)
    yield pump(0.3)
    cols = lambda: [k for k in p.list_view.columns if k not in ("name", "star")]  # noqa: E731
    dlg._set_visible("perms", True)
    yield pump(0.2)
    check(cols() == ["size", "type", "date", "perms"], f"interrupteur : colonne Droits affichée ({cols()})")
    dlg._move("perms", -1)
    yield pump(0.2)
    check(cols() == ["size", "type", "perms", "date"], f"Déplacer vers le haut : ordre suivi ({cols()})")
    dlg.folder_switch.set_active(True)
    dlg._set_visible("type", False)
    yield pump(0.2)
    check(folder_columns.get(sub) is not None and "type" not in cols() and "type" in settings["list_columns"],
          f"N'appliquer qu'au dossier actuel : propre à ce dossier ({cols()})")
    dlg.close()
    p.open(other)
    yield Wait(5, until=lambda: not p.model.loading)
    check("type" in cols(), f"autre dossier : colonnes par défaut ({cols()})")
    p.open(sub)
    yield Wait(5, until=lambda: not p.model.loading)
    check("type" not in cols(), "retour au dossier : ses colonnes à lui")
    # en-tête glissé (comme Nautilus) : ordre gardé
    view = p.list_view.view
    col = p.list_view.columns["size"]
    view.remove_column(col)
    view.append_column(col)
    yield pump(0.3)
    own = folder_columns.get(sub)
    check(own and own[1].index("size") > own[1].index("date"), f"en-tête glissé : ordre enregistré ({own})")
    dlg = ColumnChooser(win, p)
    dlg.present(win)
    yield pump(0.2)
    dlg.folder_switch.set_active(False)
    yield pump(0.2)
    check(folder_columns.get(sub) is None and "type" in cols(), "option coupée : le dossier reprend le réglage par défaut")
    dlg.close()
    settings["list_columns"], settings["column_order"] = saved
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    shutil.rmtree(sub)
    shutil.rmtree(other)


@step
def google_drive(win):
    """Captures de Tof (2.9.13) : « L'autre panneau n'affiche pas un dossier » devant Google Drive ; « Déplacer
    vers… » y envoyait la copie sans jamais retirer l'original ; et la moitié du menu n'y faisait rien, sans un mot.
    ODYSSEUS_CLOUD=onedrive : la même chose devant OneDrive."""
    if DRIVE is None:
        print("- pas de faux Google Drive (ODYSSEUS_UI_GVFS=1 sous dbus-run-session, root) : test sauté")
        return
    from odysseus.ui import common, menus
    here = tempfile.mkdtemp(dir=TMP)
    os.mkdir(os.path.join(here, "Lot"))
    for name in ("seul.txt", "spotlight.timer", "encore.txt", "déposé.txt", "Lot/a.txt"):
        with open(os.path.join(here, name), "w") as f:
            f.write(name)
    folder = DRIVE.add("Boulot")
    DRIVE.add("Rapport.txt", folder, b"rapport")
    DRIVE.add("lot.zip", folder, b"PK", "application/zip")
    DRIVE.add("a.png", DRIVE.add("Photos", folder), b"image")
    DRIVE.add("Autre", folder)
    DRIVE.mount()
    ws, left = win.workspace, win.pane
    left.open(here)
    if not ws.dual:
        win.activate_action("win.dual", None)
        yield pump(0.6)
    right = ws.other()
    right.open(DRIVE.uri(folder))

    def settled():
        return not manager.running and not left.model.loading and not right.model.loading

    def shown_in(pane):
        return {r.name for r in pane.model.items}

    def act(pane, name, action):
        ws.set_active(pane)
        pane.select_names([name])
        win.activate_action("win." + action, None)

    def window(kind):
        return next((w for w in Gtk.Window.list_toplevels() if isinstance(w, kind) and w.get_visible()), None)

    def texts(widget):
        out = {widget.get_label()} if isinstance(widget, Gtk.Label) else set()
        c = widget.get_first_child()
        while c is not None:
            out |= texts(c)
            c = c.get_next_sibling()
        return out

    def answer_move():
        """La question « Déplacer ? » : son texte, puis oui."""
        dlg = window(Adw.MessageDialog)
        body = dlg.get_body() if dlg else ""
        if dlg:
            dlg.response("move")
            dlg.close()
        return body
    titles, submit = [], manager.submit
    manager.submit = lambda title, *a, **k: (titles.append(title), submit(title, *a, **k))[1]
    try:
        yield Wait(10, until=lambda: settled() and "Photos" in shown_in(right))
        check(right.title() == "Boulot", f"Google Drive à droite, sous son vrai nom ({right.title()!r})")
        # d'ici vers Drive : boutons du double panneau
        act(left, "seul.txt", "copy-to-other")
        yield Wait(10, until=lambda: settled() and "seul.txt" in shown_in(right))
        check(DRIVE.tree(folder).get("seul.txt") == b"seul.txt" and os.path.exists(os.path.join(here, "seul.txt"))
              and "seul.txt" in shown_in(right), "Copier → : arrivé sur Drive, et montré sans F5")
        act(left, "spotlight.timer", "move-to-other")
        yield Wait(5, until=lambda: window(Adw.MessageDialog))
        body = answer_move()
        want = ntr("Déplacer {name} vers {dst} ?", "Déplacer {n} éléments vers {dst} ?", 1)
        check(body == want.format(name="spotlight.timer", dst="Boulot"),
              f"Déplacer → : la question dit « Boulot », pas un identifiant ({body!r})")
        yield Wait(10, until=lambda: settled() and "spotlight.timer" in shown_in(right))
        check("spotlight.timer" in DRIVE.tree(folder) and not os.path.exists(os.path.join(here, "spotlight.timer")),
              "Déplacer → : arrivé sur Drive, et parti d'ici")
        # Ctrl+Z (avant : il défaisait l'opération d'avant, sans un mot), puis Ctrl+Maj+Z
        win.undo()
        yield Wait(10, until=lambda: settled() and "spotlight.timer" in shown_in(left))
        check("spotlight.timer" not in DRIVE.tree(folder) and os.path.exists(os.path.join(here, "spotlight.timer")),
              "Ctrl+Z : revenu de Drive")
        win.redo()
        yield Wait(10, until=lambda: settled() and "spotlight.timer" in shown_in(right))
        check("spotlight.timer" in DRIVE.tree(folder) and not os.path.exists(os.path.join(here, "spotlight.timer")),
              "Ctrl+Maj+Z : reparti sur Drive")
        # menu contextuel, « Déplacer vers… », dans la vraie boîte de choix : elle s'ouvre sur l'autre panneau
        act(left, "Lot", "move-to")
        yield Wait(5, until=lambda: window(Gtk.FileChooserDialog))
        dlg = window(Gtk.FileChooserDialog)
        yield pump(0.8)
        start = dlg.get_current_folder()
        check(start is not None and start.get_uri() == right.location, "Déplacer vers… : ouvert sur l'autre panneau")
        dlg.response(Gtk.ResponseType.ACCEPT)
        yield Wait(10, until=lambda: settled() and "Lot" in shown_in(right))
        check(DRIVE.tree(folder).get("Lot/a.txt") == b"Lot/a.txt" and not os.path.exists(os.path.join(here, "Lot")),
              "Déplacer vers… : dossier et contenu sur Drive, partis d'ici")
        titles = [t for t in titles if "→" in t]
        check(len(titles) == 3 and all(t.endswith(" → Boulot") for t in titles),
              f"opérations nommées d'après le vrai dossier ({titles})")
        # glisser d'ici vers une ligne de Drive
        row = next(r for r in right.model.items if r.name == "Autre")
        win.drop_files([os.path.join(here, "déposé.txt")], row.uri, "auto")
        yield Wait(10, until=settled)
        check("Autre/déposé.txt" in DRIVE.tree(folder), "glisser sur un dossier de Drive : copié")
        # couper ici, « Coller dans le dossier » là-bas
        act(left, "encore.txt", "cut")
        yield pump(0.2)
        act(right, "Autre", "paste-into")
        yield Wait(10, until=lambda: not os.path.exists(os.path.join(here, "encore.txt")))
        yield Wait(10, until=settled)
        check("Autre/encore.txt" in DRIVE.tree(folder) and not os.path.exists(os.path.join(here, "encore.txt")),
              "couper ici, « Coller dans le dossier » sur Drive")
        # de Drive vers ici
        act(right, "Photos", "copy-to-other")
        yield Wait(10, until=lambda: settled() and "Photos" in shown_in(left))
        check(os.path.exists(os.path.join(here, "Photos", "a.png")), "Drive → ici : copié sous les vrais noms")
        act(right, "Rapport.txt", "move-to-other")
        yield Wait(5, until=lambda: window(Adw.MessageDialog))
        answer_move()
        yield Wait(10, until=lambda: settled() and "Rapport.txt" in shown_in(left))
        check(os.path.exists(os.path.join(here, "Rapport.txt")) and "Rapport.txt" not in DRIVE.tree(folder),
              "Drive → ici : déplacé")
        # renommer et créer là-bas : sans figer la fenêtre, et Ctrl+Z les défait
        def field(widget):
            if isinstance(widget, Adw.EntryRow):
                return widget
            c, found = widget.get_first_child(), None
            while c is not None and found is None:
                c, found = c.get_next_sibling(), field(c)
            return found

        def answer(text, response):
            dlg = window(Adw.MessageDialog)
            if text:
                field(dlg).set_text(text)
            dlg.response(response)
            dlg.close()
        act(right, "seul.txt", "rename")
        yield Wait(5, until=lambda: window(Adw.MessageDialog))
        answer("unique.txt", "ok")
        yield Wait(10, until=lambda: settled() and "unique.txt" in shown_in(right))
        check("unique.txt" in DRIVE.tree(folder), "renommer sur Drive")
        win.undo()
        yield Wait(10, until=lambda: settled() and "seul.txt" in shown_in(right))
        check("seul.txt" in DRIVE.tree(folder) and "unique.txt" not in DRIVE.tree(folder), "Ctrl+Z : son nom rendu")
        win.activate_action("win.new-folder", None)
        yield Wait(5, until=lambda: window(Adw.MessageDialog))
        answer("Tiroir", "ok")
        yield Wait(10, until=lambda: settled() and "Tiroir" in shown_in(right))
        check("Tiroir" in DRIVE.tree(folder), "Nouveau dossier sur Drive")
        win.undo()
        yield Wait(5, until=lambda: window(Adw.MessageDialog))
        body = window(Adw.MessageDialog).get_body()
        answer("", "delete")
        yield Wait(10, until=lambda: settled() and "Tiroir" not in shown_in(right))
        check(body.startswith("Tiroir\n") and "Tiroir" not in DRIVE.tree(folder),
              f"Ctrl+Z : pas de corbeille là-bas, la suppression est proposée ({body!r})")
        names = sorted(r.name for r in right.model.items)
        check(names == sorted(n for n in DRIVE.tree(folder) if "/" not in n), f"chaque élément une seule fois ({names})")
        # le menu ne propose que ce qui marche là-bas
        ws.set_active(right)
        tools = ("compress", "extract-here", "browse-archive", "make-link", "terminal-selected", "trash", "checksums",
                 "image-convert", "content-search-selected")
        for name in ("lot.zip", "Photos", "seul.txt"):
            right.select_names([name])
            menu = menus.context_menu(win, right, True)
            check(not any(_menu_has(menu, "win." + t) for t in tools)
                  and all(_menu_has(menu, "win." + t) for t in ("copy-to", "move-to", "move-to-other", "properties")),
                  f"menu de {name} : pas d'outil sans effet, copier et déplacer présents")
        right.model.selection.unselect_all()
        menu = menus.context_menu(win, right, False)
        check(all(_menu_has(menu, "win." + t) for t in ("new-folder", "paste", "properties-folder")),
              "menu du fond : Nouveau dossier, Coller, Propriétés")
        # raccourci d'ici vers ce dossier de Drive : le déplacer n'emporte rien de là-bas, y déposer et y entrer, si
        link, away = os.path.join(here, "Raccourci"), os.path.join(here, "Photos", "Raccourci")
        os.symlink(Gio.File.new_for_uri(right.location).get_path(), link)
        before = DRIVE.tree(folder)
        win.drop_files([link], os.path.dirname(away), "move")
        yield Wait(10, until=lambda: settled() and os.path.islink(away))
        check(os.path.islink(away) and DRIVE.tree(folder) == before, "raccourci vers Drive déplacé : lui seul")
        win.drop_files([os.path.join(here, "déposé.txt")], away, "copy")
        yield Wait(10, until=lambda: settled() and "déposé.txt" in DRIVE.tree(folder))
        check(DRIVE.tree(folder) == {**before, "déposé.txt": "déposé.txt".encode()}, "déposer dessus : arrivé sur Drive")
        left.open(away)
        yield Wait(10, until=lambda: settled() and "déposé.txt" in shown_in(left))
        check(left.location == right.location, f"y entrer : le dossier de Drive ({left.location!r})")
        yield pump(0.2)
        check(win.lookup_action("properties").get_enabled(), "Alt+Entrée sans sélection : les propriétés du dossier")
        # propriétés sans chemin local (avant : rien)
        for name, want in (("seul.txt", {"seul.txt", "Boulot"}), ("", {"Boulot", DRIVE.home_ident or "Mon Drive"})):
            before = Gtk.Window.list_toplevels()
            if name:
                right.select_names([name])
            win.properties() if name else win.properties_folder()
            new = lambda: next((w for w in Gtk.Window.list_toplevels()  # noqa: E731
                                if w not in before and w.get_visible()), None)
            yield Wait(5, until=lambda: new() and want <= texts(new()))
            got = texts(new()) if new() else set()
            check(want <= got, f"propriétés de {name or 'ce dossier'} sur Drive ({got})")
            if new():
                new().close()
            yield pump(0.2)
        # ouvrir dans l'autre panneau
        act(right, "Autre", "open-other")
        yield Wait(10, until=lambda: settled() and "encore.txt" in shown_in(left))
        check(left.title() == "Autre", f"« Ouvrir dans l'autre panneau » ({left.title()!r})")
        # un outil (archive, PDF…) n'écrit jamais sur Drive : un refus de Google y passerait inaperçu
        path = Gio.File.new_for_uri(DRIVE.uri(folder))
        check(common.refuse_drive(win, [path]) and window(Adw.MessageDialog) is not None
              and not common.refuse_drive(win, [Gio.File.new_for_path(here)]),
              "dossier de Drive refusé aux outils, et dit")
    finally:
        manager.submit = submit
        _close_alerts()
        for p in (left, right):
            p.open(D)
        yield Wait(5, until=settled)
        if ws.dual:
            win.activate_action("win.dual", None)
        yield pump(0.4)
        DRIVE.close()


@step
def points_faibles_83(win):
    """Issue ToFpon/Odysseus#83 : archives sans 7-Zip traitées comme des fichiers ordinaires ; « Déplacer vers le
    bas » par le menu du sélecteur de colonnes sans avertissement critique ; tâche annulée pendant sa question
    « Remplacer ? » terminée tout de suite ; pas de toast vide après la compression d'un PDF."""
    from odysseus import features
    from odysseus.ui.archive_window import ArchiveWindow
    from odysseus.ui.column_chooser import ColumnChooser
    from odysseus.ui.pdf_dialogs import CompressDialog
    app = win.get_application()
    p = win.pane
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    archive_windows = lambda: [w for w in app.get_windows() if isinstance(w, ArchiveWindow)]  # noqa: E731
    for w in archive_windows():
        w.close()
    yield pump(0.3)
    # 1. 7-Zip absent : interrupteur « Archives » actif, mais l'archive reste un fichier ordinaire
    real_present = features.present
    opened = []
    features.present = lambda name: name not in ("7zz", "7z", "7za") and real_present(name)
    import odysseus.ui.actions_files as af
    real_default = af.open_with_default
    af.open_with_default = lambda _w, path: opened.append(path)
    try:
        rec = [r for r in p.model.items if r.name == "paquet.zip"][0]
        win._on_activated(p, rec)
        yield pump(0.4)
        check(not archive_windows() and opened == [os.path.join(D, "paquet.zip")],
              f"sans 7-Zip : double-clic sur l'archive = fichier ordinaire ({opened})")
        p.model.select_names(["paquet.zip"])
        win.open_selected()
        yield pump(0.4)
        check(not archive_windows(), "sans 7-Zip : « Ouvrir » sur la sélection n'ouvre pas de fenêtre d'archive")
        p.open(os.path.join(D, "paquet.zip"))
        yield pump(0.4)
        check(p.mode != "archive", f"sans 7-Zip : chemin d'archive saisi, pas de mode archive ({p.mode})")
    finally:
        features.present, af.open_with_default = real_present, real_default
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    # 3. « Déplacer vers le bas » choisi dans le menu « ⋯ » d'une ligne (pas d'appel direct)
    p.set_view_mode("list")
    dlg = ColumnChooser(win, p)
    dlg.present(win)
    yield pump(0.4)
    crit = len(CRITICALS)
    order = list(dlg.order)
    row = dlg.list.get_row_at_index(1)
    button = None
    stack = [row]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.MenuButton):
            button = w
            break
        c = w.get_first_child()
        while c is not None:
            stack.append(c)
            c = c.get_next_sibling()
    check(button is not None, "sélecteur de colonnes : bouton « ⋯ » de la ligne trouvé")
    if button is not None:
        button.popup()
        yield pump(0.4)
        entries = []
        stack = [button.get_popover()]
        while stack:
            w = stack.pop()
            if w.get_css_name() == "modelbutton":
                entries.append(w)
            c = w.get_last_child()
            while c is not None:
                stack.append(c)
                c = c.get_prev_sibling()
        down = [e for e in entries if e.get_sensitive()]
        if len(entries) >= 2:
            entries[1].activate()
        yield pump(0.6)
        check(len(entries) >= 2 and dlg.order[:2] == [order[1], order[0]],
              f"« Déplacer vers le bas » par le menu : ordre suivi ({dlg.order[:2]}, {len(down)} entrées actives)")
        check(len(CRITICALS) == crit, f"« Déplacer vers le bas » par le menu : aucun avertissement critique ({CRITICALS[crit:]})")
    dlg.close()
    yield pump(0.3)
    # 4. annulée pendant la question « Remplacer ? » : la tâche se termine sans attendre la réponse
    src_dir = tempfile.mkdtemp(dir=D, prefix="src83 ")
    dst_dir = tempfile.mkdtemp(dir=D, prefix="dst83 ")
    for d_ in (src_dir, dst_dir):
        with open(os.path.join(d_, "meme.txt"), "w") as fh:
            fh.write(d_)
    asked = []
    real_dialog = win._conflict_dialog

    def spy(c, reply, parent=None):
        d = real_dialog(c, reply, parent)
        asked.append(d)
        return d
    win._conflict_dialog = spy
    try:
        win.run_transfer([os.path.join(src_dir, "meme.txt")], dst_dir)
        yield Wait(5, until=lambda: asked)
        job = manager.running[0] if manager.running else None
        check(job is not None and asked, "question « Remplacer ? » posée")
        if job is not None:
            job.cancel()
            yield Wait(3, until=lambda: job.state != "running")
            check(job.state == "cancelled" and not (job._thread and job._thread.is_alive()),
                  f"annulée pendant la question : terminée sans attendre la réponse ({job.state})")
            yield pump(0.4)
            check(not any(d is not None and d.get_visible() for d in asked), "annulée pendant la question : la boîte se ferme")
        with open(os.path.join(dst_dir, "meme.txt")) as fh:
            check(fh.read() == dst_dir, "annulée : le fichier de destination est intact")
    finally:
        win._conflict_dialog = real_dialog
    yield wait_jobs()
    shutil.rmtree(src_dir)
    shutil.rmtree(dst_dir)
    # 5. compression d'un PDF : l'alerte « Compression terminée », jamais un toast au titre vide
    titles = []
    real_add = win.toast_overlay.add_toast
    win.toast_overlay.add_toast = lambda t: (titles.append(t.get_title()), real_add(t))
    import odysseus.ui.pdf_dialogs as pdd
    real_alert = pdd.alert
    alerts = []
    pdd.alert = lambda _w, heading, *_a, **_k: alerts.append(heading)
    work = tempfile.mkdtemp(dir=D, prefix="pdf83 ")
    shutil.copy(os.path.join(D, "doc.pdf"), work)
    try:
        dlg = CompressDialog(win, [os.path.join(work, "doc.pdf")])
        dlg.action.emit("clicked")
        yield pump(0.3)
        yield wait_jobs()
        yield pump(0.5)
        check("" not in titles, f"compression d'un PDF : aucun toast vide ({titles}, alertes {alerts})")
        dlg.dialog.close()
    finally:
        win.toast_overlay.add_toast = real_add
        pdd.alert = real_alert
    shutil.rmtree(work)


@step
def question_reposee(win):
    """Rapport de Codex sur la 2.9.16 : pendant que « Remplacer ? » ou « Supprimer définitivement ? » attend, un autre
    fichier prend la place de celui qu'elle montre. Vraies boîtes ; et le film sorti de son dossier du même nom."""
    top = tempfile.mkdtemp(dir=D, prefix="question ")
    p = win.pane

    def put(name, text):
        os.makedirs(os.path.dirname(f"{top}/{name}"), exist_ok=True)
        with open(f"{top}/{name}", "w") as fh:
            fh.write(text)

    def text(name):
        try:
            with open(f"{top}/{name}") as fh:
                return fh.read()
        except OSError:
            return None

    def boxes():
        return [w for w in Gtk.Window.list_toplevels() if isinstance(w, Adw.MessageDialog) and w.get_visible()]

    def ask(first="replace"):
        """Attend la prochaine boîte et y répond ; renvoie son texte."""
        yield Wait(5, until=boxes)
        yield pump(0.3)
        shown.append(boxes()[0].get_body() if boxes() else "")
        if boxes():
            meanwhile and meanwhile.pop()()
            boxes()[0].response(first)
        yield pump(0.3)
    shown, meanwhile = [], []
    changed = tr("L'un des deux a changé depuis la question précédente.")
    for name, data in (("A/doc.txt", "source"), ("B/doc.txt", "ancien, 9 o"), ("D/doc.txt", "précieux, plus long")):
        put(name, data)
    p.open(f"{top}/B")
    yield Wait(5, until=lambda: not p.model.loading)
    meanwhile.append(lambda: (os.rename(f"{top}/B/doc.txt", f"{top}/parti"),
                              os.rename(f"{top}/D/doc.txt", f"{top}/B/doc.txt")))
    win.run_transfer([f"{top}/A/doc.txt"], f"{top}/B", move=True)
    yield from ask()
    check(text("B/doc.txt") == "précieux, plus long" and text("parti") == "ancien, 9 o",
          "« Remplacer ? » : un autre fichier a pris la place, il n'est pas remplacé")
    yield from ask()
    yield wait_jobs()
    yield pump(0.6)
    check(len(shown) == 2 and changed not in shown[0] and changed in shown[1] and shown[0] != shown[1],
          f"la question est reposée, avec ce qui est là maintenant ({shown})")
    check(text("B/doc.txt") == "source" and [r.name for r in p.model.items] == ["doc.txt"],
          f"répondue en connaissance de cause : remplacé, un seul élément affiché ({[r.name for r in p.model.items]})")
    if os.environ.get("ODYSSEUS_UI_GVFS"):
        win.undo()
        yield wait_jobs()
        yield pump(0.4)
        check(text("A/doc.txt") == "source" and text("B/doc.txt") == "précieux, plus long", "Ctrl+Z : tout revient")
    # suppression définitive
    yield Wait(5, until=lambda: not p.model.loading and p.model.items)
    p.model.select_names(["doc.txt"])
    put("E/doc.txt", "un autre")
    here = text("B/doc.txt")
    meanwhile.append(lambda: (os.rename(f"{top}/B/doc.txt", f"{top}/parti2"),
                              os.rename(f"{top}/E/doc.txt", f"{top}/B/doc.txt")))
    win.delete()
    yield from ask("delete")
    yield wait_jobs()
    yield pump(0.4)
    check(text("B/doc.txt") == "un autre" and text("parti2") == here,
          "« Supprimer définitivement ? » : un autre fichier a pris ce nom, il reste")
    for w in boxes():                                   # l'alerte qui le dit
        w.close()
    # « Film.mkv/Film.mkv » et ses sous-titres, sortis d'un cran
    for name in ("Film.mkv", "Film.srt"):
        put(f"T/Film.mkv/{name}", name)
    p.open(f"{top}/T")
    yield Wait(5, until=lambda: not p.model.loading)
    win.run_transfer([f"{top}/T/Film.mkv/Film.mkv", f"{top}/T/Film.mkv/Film.srt"], f"{top}/T", move=True)
    yield from ask()
    yield wait_jobs()
    yield pump(0.6)
    names = sorted(r.name for r in p.model.items)
    check(tr("Le remplacement va effacer tous les fichiers dans ce dossier.") in shown[-1],
          f"un fichier sur un dossier : la question le dit ({shown[-1]})")
    check(names == ["Film.mkv", "Film.srt"] and text("T/Film.mkv") == "Film.mkv",
          f"« Film.mkv » prend la place du dossier dont il sort, avec ses sous-titres ({names})")
    if os.environ.get("ODYSSEUS_UI_GVFS"):
        win.undo()
        yield wait_jobs()
        yield pump(0.4)
        check(text("T/Film.mkv/Film.mkv") == "Film.mkv" and text("T/Film.mkv/Film.srt") == "Film.srt",
              "Ctrl+Z : le dossier revient, avec ce qui en était sorti")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    shutil.rmtree(top)


@step
def ctrl_z_impatient(win):
    """Un Ctrl+Z qui dure (gros fichier, autre disque), et l'on appuie encore : comme dans Nautilus, la touche attend.
    Avant, l'opération d'AVANT se défaisait en même temps, sans trouver ses fichiers ; son entrée était perdue."""
    from odysseus.backend import fileops
    top, before = tempfile.mkdtemp(dir=D, prefix="impatient "), list(win.undo_stack)
    for name in ("A/film", "A/note", "B/", "C/"):
        os.makedirs(os.path.dirname(f"{top}/{name}"), exist_ok=True)
        name.endswith("/") or open(f"{top}/{name}", "w").close()
    for a, b in ("AB", "BC"):
        win.run_transfer([f"{top}/{a}/film"], f"{top}/{b}", move=True)
        yield wait_jobs()
        yield pump(0.1)

    def where(name="film"):
        return "".join(f for f in "ABC" if os.path.exists(f"{top}/{f}/{name}"))
    real, gate = fileops.move_new, threading.Event()

    def slow(src, *args, **kw):
        src.endswith("film") and gate.wait(20)              # le temps qu'on ait fini d'appuyer
        return real(src, *args, **kw)
    fileops.move_new = slow
    try:
        for action, places in (("undo", "BA"), ("redo", "BC")):
            for place in places:
                gate.clear()
                for _n in range(3):
                    win.activate_action(f"win.{action}", None)
                    yield pump(0.15)
                gate.set()
                yield wait_jobs()
                yield pump(0.2)
                check(where() == place, f"{action} pressé trois fois : un seul pas ({where()})")
        # une opération faite entre-temps, elle, s'annule tout de suite
        gate.clear()
        win.activate_action("win.undo", None)
        yield pump(0.1)
        done = len(win.undo_stack)
        win.run_transfer([f"{top}/A/note"], f"{top}/C", move=True)
        yield Wait(10, until=lambda: len(win.undo_stack) > done)
        win.activate_action("win.undo", None)
        yield Wait(10, until=lambda: where("note") == "A")
        check(where("note") == "A" and where() == "C",
              f"faite pendant ce temps : annulée tout de suite ({where('note')})")
        yield pump(0.2)
        win.activate_action("win.undo", None)
        win._undo_entry(win.undo_stack[-1])                 # bouton « Annuler » de la notification d'avant
        gate.set()
        yield wait_jobs()
        yield pump(0.2)
        check(where() == "B" and len(win.undo_stack) == len(before) + 1, f"et le film est revenu d'un pas ({where()})")
    finally:
        fileops.move_new = real
    shutil.rmtree(top)


@step
def annuler_outils(win):
    """Compresser, éclater un PDF, réduire une photo… par leurs vraies fenêtres, puis Ctrl+Z. Avant, il défaisait sans un
    mot l'opération d'AVANT. Sans trash:/// (ODYSSEUS_UI_GVFS=1), ce qui est à la corbeille n'en revient pas."""
    from odysseus.ui.archive_dialogs import UPDATE_VALUES, CreateDialog, ExtractDialog
    from odysseus.ui.image_dialog import ImageToolsDialog
    from odysseus.ui.pdf_dialogs import OPERATIONS, CompressDialog, PagesDialog
    top, p = tempfile.mkdtemp(dir=D, prefix="outils "), win.pane

    def at(*names):
        return [os.path.join(top, n) for n in names]
    os.mkdir(at("P")[0])
    for n in ("note.txt", "P/doc.txt"):
        with open(at(n)[0], "w") as f:
            f.write(n)
    page = cairo.PDFSurface(at("bruit.pdf")[0], 200, 200)           # des images bruitées : Ghostscript l'allège
    c = cairo.Context(page)
    c.scale(0.2, 0.2)
    for _n in range(3):
        noise = cairo.ImageSurface.create_for_data(bytearray(os.urandom(4000000)), cairo.FORMAT_RGB24, 1000, 1000)
        c.set_source_surface(noise)
        c.paint()
        c.show_page()
    page.finish()
    shutil.copy(os.path.join(D, "image.png"), top)
    p.open(top)
    yield Wait(5, until=lambda: not p.model.loading)
    size = len(win.undo_stack)

    def tree():
        return {n: os.path.getsize(at(n)[0]) for n in os.listdir(top) if n != "P"}

    def said():
        return " ".join(w.get_body() for w in Gtk.Window.list_toplevels() if isinstance(w, Adw.MessageDialog))

    def compress(delete=False, update="new", names=("note.txt", "P")):
        d = CreateDialog(win, at(*names), win._run_create)
        d.fmt_row.set_selected([f.key for f in d.formats].index("zip"))
        d.out_row.set_text(at("lot.zip")[0])
        d.del_row.set_active(delete)
        d.update_row.set_selected(UPDATE_VALUES.index(update))
        return d

    def split():
        d = PagesDialog(win, at("bruit.pdf"))
        d.op.set_selected([k for k, _l in OPERATIONS].index("split"))
        return d

    def lighter():
        d = CompressDialog(win, at("bruit.pdf"))
        d.level.set_selected(0)
        d.replace.set_active(True)
        return d

    def photo(fmt=False):
        d = ImageToolsDialog(win, at("image.png"), "convert" if fmt else "resize")
        d.replace.set_active(True)
        d.scale.set_value(50)
        return d
    gs = shutil.which("gs") and shutil.which("qpdf")
    for name, dialog, label, new, back in (
            ("compresser", compress, tr("Annuler la compression"), ["lot.zip"], False),
            ("compresser et supprimer", lambda: compress(True), tr("Annuler la compression"), ["lot.zip"], True),
            ("éclater un PDF", split, tr("Annuler la création"), [f"bruit-{n}.pdf" for n in "123"], False),
            ("alléger un PDF sur place", lighter, tr("Annuler la compression"), [], True),
            ("réduire une photo", photo, tr("Annuler la modification"), [], True),
            ("convertir une photo", lambda: photo(True), tr("Annuler la modification"), ["image.jpg"], True)):
        if back and GVFSD is None or "PDF" in name and not gs or "photo" in name and not shutil.which("convert"):
            continue
        before = tree()
        d = dialog()
        d.present(win)
        yield pump(0.3)
        d.action.emit("clicked")
        yield wait_jobs(30)
        yield pump(0.4)
        after = tree()
        shown = said()
        _close_alerts()
        check(after != before and sorted(after.keys() - before.keys()) == new and len(win.undo_stack) == size + 1
              and win.undo_label(win.undo_stack[-1]) == label, f"{name} : « {label} » ({sorted(after)} {shown})")
        win.activate_action("win.undo", None)
        yield wait_jobs()
        yield pump(0.4)
        check(tree() == before and len(win.undo_stack) == size, f"{name} : Ctrl+Z défait ça, et rien d'autre ({tree()})")
        yield Wait(3, until=lambda: {r.name for r in p.model.items} == {*before, "P"})
        check({r.name for r in p.model.items} == {*before, "P"}, f"{name} : le dossier affiché suit")
        if not back and GVFSD is not None:
            win.activate_action("win.redo", None)
            yield wait_jobs()
            yield pump(0.4)
            check(tree() == after, f"{name} : Ctrl+Maj+Z le refait ({tree()})")
            win.activate_action("win.undo", None)
            yield wait_jobs()
            yield pump(0.3)
    # archive ouverte : sa version d'avant n'est pas gardée, Ctrl+Z le dit sans toucher à l'opération d'avant
    d = compress()
    d.present(win)
    yield pump(0.2)
    d.action.emit("clicked")
    yield wait_jobs()
    yield pump(0.3)
    p.open(at("lot.zip")[0])
    yield Wait(5, until=lambda: p.mode == "archive" and not p.model.loading)
    win.ask_name, asked = lambda _title, _name, _ok, make, *_a, **_k: make("neuf"), win.ask_name
    try:
        win.new_folder_in_archive(p)
    finally:
        del win.ask_name
    check(win.ask_name == asked, "question remise")
    yield wait_jobs()
    yield Wait(5, until=lambda: "neuf" in [r.name for r in p.model.items])
    check("neuf" in [r.name for r in p.model.items] and len(win.undo_stack) == size + 2, "dossier créé dans l'archive")
    win.activate_action("win.undo", None)
    yield wait_jobs()
    yield pump(0.4)
    check(tr("Sa version d'avant n'existe plus : laissé tel quel") in said() and "lot.zip" in tree()
          and len(win.undo_stack) == size + 1, f"archive modifiée : Ctrl+Z le dit ({said()})")
    _close_alerts()
    if GVFSD is not None:                           # l'archive revient quand ce qu'on en a extrait part
        p.open(top)
        yield Wait(5, until=lambda: p.mode == "fs" and not p.model.loading)
        os.rename(at("note.txt")[0], at("autre.txt")[0])
        before = tree()
        d = ExtractDialog(win, at("lot.zip"), win.run_extract)
        d.del_row.set_active(True)
        d.present(win)
        yield pump(0.2)
        d.action.emit("clicked")
        yield wait_jobs()
        yield pump(0.4)
        check("lot.zip" not in tree(), f"extraire, supprimer l'archive ({tree()})")
        win.activate_action("win.undo", None)
        yield wait_jobs()
        yield pump(0.4)
        check(tree() == before, f"Ctrl+Z : l'archive revient, le reste part ({tree()} {said()})")
        _close_alerts()
    del win.undo_stack[size:]
    win.redo_stack.clear()
    p.open(D)
    yield pump(0.4)
    shutil.rmtree(top)


@step
def remplacer_ctrl_z(win):
    """F8, « Remplacer les lignes cochées » : une opération comme les autres. Ctrl+Z et le bouton « Annuler » de la
    notification rendent les fichiers d'avant (avant, c'est l'opération d'AVANT qui était défaite) ; fermer la fenêtre
    de recherche n'arrête rien."""
    from odysseus.ui import search_dialog
    base = tempfile.mkdtemp(dir=D, prefix="remplacer ")
    texts = {f"{i}.txt": f"un chat {i}\nun chien\n" for i in range(3)}
    for name, text in texts.items():
        with open(os.path.join(base, name), "w") as f:
            f.write(text)

    def state():
        out = {}
        for name in os.listdir(base):
            with open(os.path.join(base, name)) as f:
                out[name] = f.read()
        return out
    changed = {n: t.replace("chat", "tigre") for n, t in texts.items()}
    size, told, saved = len(win.undo_stack), [], (search_dialog.alert, search_dialog.toast)
    search_dialog.alert = lambda _w, _t, _body="", callback=None, **_k: callback and callback("ok")
    search_dialog.toast = lambda where, msg, button="", call=None, **_k: told.append((where, msg, button, call))
    try:
        w = search_dialog.ContentSearchWindow(win, base)
        w.present()
        w.mode_replace.set_active(True)
        w.entry.set_text("chat")
        w.replace.set_text("tigre")

        def preview():
            w.start()
            yield Wait(5, until=lambda: not w._running and w.store.get_n_items() == 3)

        def over():
            yield wait_jobs()
            yield pump(0.2)
        yield from preview()
        w.confirm_replace()
        yield pump(0.2)
        yield from over()
        after = {**changed, **{n + ".bak": t for n, t in texts.items()}}
        check(state() == after and len(win.undo_stack) == size + 1
              and win.undo_label(win.undo_stack[-1]) == tr("Annuler la modification"), f"F8 : remplacé ({state()})")
        for key, action, want in (("Ctrl+Z", "undo", texts), ("Ctrl+Maj+Z", "redo", after), ("Ctrl+Z", "undo", texts)):
            win.activate_action("win." + action, None)
            yield from over()
            check(state() == want, f"F8 : {key} ({state()})")
        yield from preview()
        w.backup.set_active(False)
        w.confirm_replace()
        yield pump(0.2)
        yield from over()
        where, msg, button, call = (told or [(None, "", "", None)])[-1]
        check(state() == changed and where is w and button == tr("Annuler"), f"F8 : « {msg} » « {button} »")
        if call is not None:
            call()
        yield from over()
        yield Wait(5, until=lambda: not w._running and w.store.get_n_items() == 3)
        check(state() == texts and w.store.get_n_items() == 3, f"F8 : « Annuler », recherche refaite ({state()})")
        # deux remplacements : le bouton de la seconde notification ne défait que le second, une fois
        yield from preview()
        w.confirm_replace()
        yield pump(0.2)
        yield from over()
        w.entry.set_text("tigre")
        w.replace.set_text("lion")
        yield Wait(5, until=lambda: not w._running)
        yield from preview()
        w.confirm_replace()
        yield pump(0.2)
        yield from over()
        yield Wait(5, until=lambda: not w._running)
        call, lions = told[-1][3], state()
        for _twice in range(2):
            call()
            yield from over()
            yield Wait(5, until=lambda: not w._running)
        check(lions == {n: t.replace("chat", "lion") for n, t in texts.items()} and state() == changed
              and len(win.undo_stack) == size + 1, f"F8 : « Annuler » d'une notification = son opération ({state()})")
        check(w.undo() is True, "F8 : Ctrl+Z ici défait le premier")
        yield from over()
        check(state() == texts and w.undo() is False, f"F8 : puis plus rien d'ici ({state()})")
        yield Wait(5, until=lambda: not w._running)
        w.entry.set_text("chat")
        w.replace.set_text("tigre")
        yield from preview()
        w.confirm_replace()
        w.close()
        yield pump(0.2)
        yield from over()
        check(state() == changed and told[-1][0] is win and len(win.undo_stack) == size + 1,
              "F8 : fenêtre fermée en route, le remplacement finit et la fenêtre principale le dit")
        win.activate_action("win.undo", None)
        yield from over()
        check(state() == texts and len(win.undo_stack) == size, "F8 : et il s'annule")
    finally:
        search_dialog.alert, search_dialog.toast = saved
    win.redo_stack.clear()
    shutil.rmtree(base)


@step
def annoter_ctrl_z(win):
    """Annoter : Ctrl+Z, dans la fenêtre principale, rend l'image d'avant octet pour octet ; « Enregistrer sous » un nom
    libre s'annule comme une création. Fermer la fenêtre principale n'emporte plus un dessin pas encore enregistré."""
    from odysseus.ui import annotate
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=D, prefix="annoter ")
    path, copy = (os.path.join(base, n) for n in ("photo.png", "copie.png"))
    shutil.copy(os.path.join(D, "image.png"), path)

    def content(name):
        with open(name, "rb") as f:
            return f.read()
    before, size, refused = content(path), len(win.undo_stack), []

    def drawn(window):
        w = annotate.AnnotateWindow(window, path)
        w.present()
        shape = annotate.Shape("rect", (1, 0, 0), 1.0, 4)
        shape.points = [(2, 2), (20, 20)]
        w.shapes.append(shape)
        w.dirty = True
        return w
    w = drawn(win)
    yield pump(0.4)
    w.save(path)
    after = content(path)
    check(after != before and len(win.undo_stack) == size + 1
          and win.undo_label(win.undo_stack[-1]) == tr("Annuler la modification"), "annoter : enregistré")
    for key, action, want in (("Ctrl+Z", "undo", before), ("Ctrl+Maj+Z", "redo", after), ("Ctrl+Z", "undo", before)):
        win.activate_action("win." + action, None)
        yield wait_jobs()
        yield pump(0.2)
        check(content(path) == want, f"annoter : {key}")
    with mock.patch.object(annotate, "alert", lambda _w, title, body="", *_a, **_k: refused.append((title, body))):
        w.save(path)                            # « oups », Ctrl+Z, puis on réenregistre d'ici
        check(content(path) == after and not refused, f"annoter : réenregistré après un Ctrl+Z ({refused})")
        win.activate_action("win.undo", None)
        yield wait_jobs()
        yield pump(0.2)
        shutil.copy(os.path.join(D, "image.png"), path)
        with open(path, "ab") as f:
            f.write(b"un autre programme")
        w.save(path)
        check(refused and content(path).endswith(b"un autre programme") and len(win.undo_stack) == size,
              f"annoter : image changée par un autre programme, laissée ({refused})")
    with open(path, "wb") as f:
        f.write(before)
    w.save(copy)
    check(os.path.exists(copy) and win.undo_label(win.undo_stack[-1]) == tr("Annuler la création"),
          "annoter : « Enregistrer sous » un nom libre")
    win.activate_action("win.undo", None)
    yield wait_jobs()
    yield pump(0.2)
    check(sorted(os.listdir(base)) == ["photo.png"] and content(path) == before and len(win.undo_stack) == size,
          f"annoter : Ctrl+Z retire la copie, rien d'autre ({os.listdir(base)})")
    w.dirty = False
    w.close()
    main = MainWindow(app, base)
    main.present()
    yield pump(0.4)
    w = drawn(main)
    yield pump(0.2)
    main.close()
    yield pump(0.4)
    check(w in app.get_windows() and w.get_visible(), "annoter : la fenêtre reste quand la principale se ferme")
    w.save(path)
    check(content(path) == after and len(win.undo_stack) == size + 1, "annoter : l'annulation va à une fenêtre ouverte")
    win.activate_action("win.undo", None)
    yield wait_jobs()
    yield pump(0.2)
    check(content(path) == before, "annoter : Ctrl+Z depuis cette autre fenêtre")
    w.dirty = False
    w.close()
    win.redo_stack.clear()
    yield pump(0.2)
    shutil.rmtree(base)


@step
def permissions_ctrl_z(win):
    """Propriétés, permissions : Ctrl+Z rend les droits d'avant, comme dans Nautilus, et la page restée ouverte suit."""
    import stat
    from odysseus.ui.properties import PropertiesDialog
    base = tempfile.mkdtemp(dir=D, prefix="permissions ")
    script, size = os.path.join(base, "script.sh"), len(win.undo_stack)
    with open(script, "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod(script, 0o644)
    if os.getuid() == 0:
        os.chown(script, -1, 1)                     # un groupe dont on n'est pas : la liste en montre deux

    def state():
        s = os.stat(script)
        return oct(stat.S_IMODE(s.st_mode)), s.st_gid
    d = PropertiesDialog(win, [script])
    d.present(win)
    yield pump(0.6)

    def page():
        rows = d._access_rows + ([d.group_row] if d.group_row is not None else [])
        return [r.get_selected() for r in rows] + [d.exec_row.get_active()]
    acts = [("autres : aucun", lambda: d._access_rows[2].set_selected(0)),
            ("exécutable", lambda: d.exec_row.set_active(True))]
    if d.group_row is not None:
        acts.append(("groupe", lambda: d.group_row.set_selected(0)))
    seen = [(state(), page())]
    for name, act in acts:
        act()
        yield pump(0.2)
        seen.append((state(), page()))
        check(seen[-1] != seen[-2] and len(win.undo_stack) == size + len(seen) - 1
              and win.undo_label(win.undo_stack[-1]) == tr("Annuler les modifications de permissions"),
              f"permissions, {name} : {seen[-1]}")
    for action, wanted in (("undo", seen[-2::-1]), ("redo", seen[1:]), ("undo", seen[-2::-1])):
        for want in wanted:
            win.activate_action("win." + action, None)
            yield wait_jobs()
            yield Wait(3, until=lambda: (state(), page()) == want)
            check((state(), page()) == want, f"permissions, {action} : {state()} {page()}, voulu {want}")
    check(len(win.undo_stack) == size, "permissions : rien d'autre n'est défait")
    d.close()
    os.mkdir(os.path.join(base, "sous"), 0o700)
    before = {n: oct(stat.S_IMODE(os.stat(os.path.join(base, n)).st_mode)) for n in ("", "sous", "script.sh")}
    d = PropertiesDialog(win, [base])
    d.present(win)
    yield pump(0.4)
    d.enclosed_button.emit("clicked")
    yield pump(0.3)
    for (kind, _shift), (r, choices) in d._enclosed_rows.items():
        r.set_selected([b for _l, b in choices].index(6 if kind == "files" else 7))
    d._enclosed_go()
    yield wait_jobs()
    yield pump(0.3)

    def modes():
        return {n: oct(stat.S_IMODE(os.stat(os.path.join(base, n)).st_mode)) for n in ("", "sous", "script.sh")}
    check(modes() == {"": "0o777", "sous": "0o777", "script.sh": "0o666"}, f"permissions des fichiers inclus ({modes()})")
    win.activate_action("win.undo", None)
    yield wait_jobs()
    yield pump(0.3)
    check(modes() == before and len(win.undo_stack) == size, f"fichiers inclus : Ctrl+Z ({modes()}, voulu {before})")
    d.close()
    win.redo_stack.clear()
    yield pump(0.2)
    shutil.rmtree(base)


@step
def fermeture_sans_fuite(win):
    """Audit : un onglet ou une fenêtre fermés n'ont plus rien qui tourne derrière eux (recherche dans
    les sous-dossiers, moniteurs de volumes d'« Autres emplacements », relecture des disques toutes les
    3 s, écouteurs des réglages)."""
    from odysseus.ui.window import MainWindow
    from odysseus.ui.pane import OTHER_URI
    app = win.get_application()
    before = len(settings._listeners)
    w2 = MainWindow(app, D)
    w2.present()
    yield pump(0.5)
    p = w2.pane
    p.open(OTHER_URI)
    yield pump(0.4)
    page = p.pages[OTHER_URI]
    check(len(page._ids) == 6, "Autres emplacements : suivi des volumes branché à l'affichage")
    p.open(D)
    yield pump(0.3)
    check(page._ids == [], "Autres emplacements quitté : suivi des volumes retiré")
    p.start_search("txt", True)
    yield pump(0.2)
    cancel = p._search_cancel
    w2.close()
    yield pump(0.5)
    check(cancel is None or cancel.is_set(), "fenêtre fermée : recherche dans les sous-dossiers arrêtée")
    check(getattr(p, "_retired", False) and w2.sidebar._poll_id == 0 and not w2.sidebar._dev_ids,
          "fenêtre fermée : panneaux retirés, barre latérale arrêtée")
    check(len(settings._listeners) == before, f"fenêtre fermée : écouteurs des réglages retirés "
          f"({before} → {len(settings._listeners)})")
    # second audit : une opération finie après la fermeture ne ranime pas la barre latérale fermée
    sb2 = w2.sidebar
    sb2.refresh_trash_count()
    sb2._trash_counted(3, [D])
    check(not getattr(sb2, "_trash_pending", 0) and not sb2._trash_monitors,
          "fenêtre fermée : la corbeille n'est plus recomptée ni surveillée pour elle")
    # Propriétés restées ouvertes après la fermeture de leur fenêtre : « Ouvrir le dossier parent »
    # ouvre une fenêtre vivante, pas l'ancienne vidée
    from odysseus.ui.properties import PropertiesDialog
    dlg = PropertiesDialog(w2, [D])
    host = dlg._host()
    check(host is not w2 and not getattr(host, "_torn_down", False),
          "Propriétés d'une fenêtre fermée : elles agissent dans une fenêtre ouverte")
    dlg.close()


@step
def dock_fenetres_ouvertes(win):
    """org.freedesktop.FileManager1 publie OpenWindowsWithLocations comme Nautilus (dash-to-dock s'en sert :
    sans elle, la Corbeille du dock restait « en cours de lancement » et ne réagissait plus)."""
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        log.append("dock : pas de bus de session, sauté")
        return
    from odysseus import dbus
    app = win.get_application()
    settings["dbus_file_manager"] = True
    yield pump(0.5)
    fm1 = app._fm1
    p = win.pane
    p.open("trash:///")
    yield pump(0.5)
    path = f"{app.get_dbus_object_path()}/window/{win.get_id()}"
    locs = fm1.locations()
    check(path in locs and "trash:///" in locs[path], f"fenêtre → emplacements publiés ({locs})")
    v = fm1._get_property(None, None, dbus.PATH, dbus.NAME, "OpenWindowsWithLocations")
    check(v is not None and v.get_type_string() == "a{sas}" and "trash:///" in v.unpack().get(path, []),
          "propriété OpenWindowsWithLocations (a{sas})")
    p.open(D)
    yield pump(0.5)
    check("trash:///" not in fm1.locations().get(path, []) and fm1._last == fm1.locations(),
          "dossier changé : propriété republiée")
    settings["dbus_file_manager"] = False
    yield pump(0.3)


@step
def proprietes_depuis_le_bureau(win):
    """« Propriétés » du bureau (FileManager1.ShowItemProperties) : seule la fenêtre des propriétés
    apparaît, comme chez Nautilus ; Odysseus fermé, la fenêtre principale cachée disparaît avec elle."""
    from odysseus import dbus
    from odysseus.ui.properties import PropertiesDialog
    from odysseus.ui.window import MainWindow
    app = win.get_application()
    fm1 = dbus.FileManager1(app)
    target = tempfile.mkdtemp(dir=D, prefix="Zeug ")
    presented = []
    real_present = MainWindow.present
    MainWindow.present = lambda self, *a: (presented.append(self), real_present(self, *a))[1]
    try:
        fm1._handle("ShowItemProperties", [target])
        yield pump(0.4)
        dlgs = [w for w in app.get_windows() if isinstance(w, PropertiesDialog)]
        check(len(dlgs) == 1 and dlgs[0].get_visible() and dlgs[0].get_transient_for() is None and not presented,
              "bureau → Propriétés : la fenêtre principale ne vient pas au premier plan")
        check(app._window() is win, "Propriétés au premier plan : la fenêtre principale reste celle de l'appli")
        for d in dlgs:
            d.close()
        yield pump(0.3)
        # Odysseus « fermé » : aucune fenêtre principale connue
        real_window = app._window
        app._window = lambda: None
        try:
            before = [w for w in app.get_windows() if isinstance(w, MainWindow)]
            dlg = fm1.show_properties([target])
            yield pump(0.4)
            hidden = [w for w in app.get_windows() if isinstance(w, MainWindow) and w not in before]
            check(len(hidden) == 1 and not hidden[0].get_visible() and dlg.get_visible() and not presented,
                  "Odysseus fermé : seules les Propriétés s'affichent")
            dlg.close()
            yield pump(0.4)
            after = [w for w in app.get_windows() if isinstance(w, MainWindow) and w not in before]
            check(not after, "Propriétés fermées : la fenêtre cachée est partie aussi")
        finally:
            app._window = real_window
    finally:
        MainWindow.present = real_present


def _menu_labels(model, out=None):
    """Tous les libellés d'un Gio.MenuModel, sous-menus et sections compris."""
    out = [] if out is None else out
    for i in range(model.get_n_items()):
        v = model.get_item_attribute_value(i, "label", GLib.VariantType.new("s"))
        if v is not None:
            out.append(v.get_string())
        for link in ("submenu", "section"):
            sub = model.get_item_link(i, link)
            if sub is not None:
                _menu_labels(sub, out)
    return out


@step
def liste_de_lecture(win):
    """Listes de lecture (idée de Tof) : créer une liste depuis des morceaux, puis la compléter depuis un
    autre dossier (medley) ; menu seulement pour de la musique ou des dossiers."""
    from odysseus.ui import menus
    base = os.path.join(D, "musique")
    for rel in ("A/01 - Un.mp3", "A/02 - Deux.mp3", "B/01 - Trois.flac", "B/notes.txt"):
        os.makedirs(os.path.dirname(os.path.join(base, rel)), exist_ok=True)
        open(os.path.join(base, rel), "w").close()
    saved = settings["last_playlist"]
    p = win.pane
    p.open(os.path.join(base, "A"))
    yield Wait(3, until=lambda: not p.model.loading)
    p.model.select_names(["01 - Un.mp3", "02 - Deux.mp3"])
    yield pump(0.2)
    labels = _menu_labels(menus.context_menu(win, p, True))
    check(tr("Créer une liste de lecture…") in labels, "musique sélectionnée : « Créer une liste de lecture… »")
    win.activate_action("win.playlist-create", None)
    yield pump(0.4)
    dlg = next((w for w in Gtk.Window.list_toplevels() if isinstance(w, Adw.MessageDialog) and w.get_visible()), None)
    rows = []

    def walk(w):
        if isinstance(w, Adw.EntryRow):
            rows.append(w)
        c = w.get_first_child()
        while c is not None:
            walk(c)
            c = c.get_next_sibling()
    if dlg is not None:
        walk(dlg)
    check(dlg is not None and rows and rows[0].get_text() == "A", "nom proposé : celui du dossier")
    if dlg is None or not rows:
        return
    rows[0].set_text("Medley")
    dlg.response("ok")
    dlg.close()
    yield wait_jobs()
    yield pump(0.3)
    m3u = os.path.join(base, "A", "Medley.m3u")
    body = open(m3u, encoding="utf-8").read() if os.path.exists(m3u) else ""
    check("01 - Un.mp3" in body and "02 - Deux.mp3" in body and settings["last_playlist"] == m3u,
          "liste créée dans le dossier, retenue comme dernière liste")
    p.open(os.path.join(base, "B"))
    yield Wait(3, until=lambda: not p.model.loading)
    p.model.select_names(["01 - Trois.flac"])
    yield pump(0.2)
    labels = _menu_labels(menus.context_menu(win, p, True))
    check(tr("Ajouter à « {0} »").format("Medley.m3u") in labels, "autre dossier : « Ajouter à « Medley.m3u » »")
    win.activate_action("win.playlist-add", None)
    yield wait_jobs()
    yield pump(0.3)
    lines = [l for l in open(m3u, encoding="utf-8").read().splitlines() if l and not l.startswith("#")]
    check(lines == ["01 - Un.mp3", "02 - Deux.mp3", "../B/01 - Trois.flac"], f"medley complété depuis B ({lines})")
    full = open(m3u, encoding="utf-8").read()
    got = [win.undo_label(win.undo_stack[-1])]
    for key in (win.undo, win.redo, win.undo, win.undo):
        key()
        yield wait_jobs()
        yield pump(0.2)
        got.append(open(m3u, encoding="utf-8").read() if os.path.exists(m3u) else None)
    check(got == [tr("Annuler la modification"), body, full, body, None],
          "liste complétée : Ctrl+Z rend celle d'avant, Ctrl+Maj+Z la refait ; encore Ctrl+Z, la liste créée s'en va")
    p.model.select_names(["notes.txt"])
    yield pump(0.2)
    check(tr("Liste de lecture") not in _menu_labels(menus.context_menu(win, p, True)),
          "pas de menu « Liste de lecture » pour un fichier texte")
    settings["last_playlist"] = saved
    p.open(D)
    yield pump(0.3)


@step
def onglet_vers_autre_fenetre(win):
    """Onglet glissé vers une autre fenêtre (Adw.TabView.transfer_page, ce que fait le glisser) : la
    fenêtre qui le reçoit suit ses panneaux (titre de l'onglet, barre de chemin du double panneau,
    nouveaux onglets), l'ancienne n'en entend plus parler (avant : CRITICAL adw_tab_view_get_page)."""
    from odysseus.ui.window import MainWindow
    app = win.get_application()
    a, b = os.path.join(D, "dossier A"), os.path.join(D, "dossier B")
    crit = len(CRITICALS)
    saved_dual = settings["dual_panel"]           # la fenêtre fermée enregistre son double panneau
    w2 = MainWindow(app, D)
    w2.present()
    yield pump(0.4)
    ws = win.new_tab(a, dual=True)
    yield pump(0.4)
    tp = win.tab_view.get_page(ws)
    win.tab_view.transfer_page(tp, w2.tab_view, 0)
    w2.tab_view.set_selected_page(w2.tab_view.get_page(ws))
    yield pump(0.4)
    check(ws.window is w2 and w2.workspace is ws, "onglet glissé : il appartient à la nouvelle fenêtre")
    ws.active.open(b)
    yield pump(0.5)
    title = w2.tab_view.get_page(ws).get_title()
    check(title == "dossier B", f"nouvelle fenêtre : titre de l'onglet suivi ({title!r})")
    right = ws.other(ws.active)
    right.open(a)
    yield pump(0.5)
    bar = getattr(right, "pathbar", None)
    check(bar is not None and getattr(bar, "location", a) == a, "double panneau : barre de chemin suivie")
    n1, n2 = win.tab_view.get_n_pages(), w2.tab_view.get_n_pages()
    right.emit("open-in-tab", next(r for r in right.model.items if r.is_dir))      # « sous »
    yield pump(0.4)
    check(w2.tab_view.get_n_pages() == n2 + 1 and win.tab_view.get_n_pages() == n1,
          "« Ouvrir dans un nouvel onglet » : dans la fenêtre où se trouve l'onglet")
    check(len(CRITICALS) == crit, f"onglet glissé : aucun avertissement critique ({CRITICALS[crit:]})")
    w2.close()
    settings.data["dual_panel"] = saved_dual
    settings.save()
    yield pump(0.4)
    win.pane.open(D)
    yield pump(0.3)


@step
def ouverture_au_demarrage(win):
    """« Ouvrir Odysseus sur » : dossier personnel (défaut), dernier emplacement (double panneau et
    panneau actif compris), dossier choisi ; emplacement disparu → dossier personnel ; une fenêtre
    ouverte SUR un dossier y va quoi qu'il arrive ; la ligne des Préférences."""
    from odysseus.ui import startup
    from odysseus.ui.dialogs import PreferencesDialog
    app = win.get_application()
    home = os.path.expanduser("~")
    a, b = os.path.join(D, "dossier A"), os.path.join(D, "dossier B")
    saved = {k: settings[k] for k in ("startup_location", "startup_folder", "last_locations", "last_active",
                                      "dual_panel")}

    def opened(**kw):
        w = app._new_window(**kw)
        return w, [p.location for p in w.workspace.panes], w.workspace.panes.index(w.workspace.active)
    try:
        w, locs, _ = opened()
        check(locs == [home], f"par défaut : dossier personnel, comme Nautilus ({locs})")
        w.close()
        settings["startup_location"] = "last"
        win.pane.open(a)
        yield pump(0.3)
        startup.remember(win)
        check(settings["last_locations"] == [a], f"dernier emplacement retenu ({settings['last_locations']})")
        w, locs, _ = opened()
        check(locs == [a], f"dernier emplacement : rouvert ({locs})")
        w.close()
        # double panneau : les deux dossiers et le panneau actif
        win.activate_action("win.dual", None)
        yield pump(0.4)
        right = win.workspace.other(win.pane)
        right.open(b)
        win.workspace.set_active(right)
        yield pump(0.3)
        startup.remember(win)
        check(settings["last_locations"] == [a, b] and settings["last_active"] == 1,
              f"double panneau retenu ({settings['last_locations']}, actif {settings['last_active']})")
        settings.data["dual_panel"] = True
        w, locs, _ = opened()
        yield pump(0.5)               # le focus posé à l'ouverture ne doit pas reprendre le panneau de gauche
        act = w.workspace.panes.index(w.workspace.active)
        check(locs == [a, b] and act == 1, f"double panneau rouvert, panneau de droite actif ({locs}, {act})")
        w.close()
        win.activate_action("win.dual", None)
        yield pump(0.3)
        # une fenêtre demandée SUR un dossier y va (Afficher dans le dossier, clé USB, ligne de commande)
        w, locs, _ = opened(location=b)
        check(locs[0] == b, "dossier demandé : le réglage ne s'en mêle pas")
        w.close()
        # disparu / démonté : dossier personnel ; pages d'Odysseus gardées
        settings.data["dual_panel"] = False
        settings.data["last_locations"] = [os.path.join(D, "parti"), b]
        check(startup.locations() == (b, None, 0), "panneau de gauche disparu : celui de droite le remplace")
        settings.data["last_locations"] = [os.path.join(D, "parti")]
        check(startup.locations() == (None, None, 0), "emplacement disparu : dossier personnel")
        settings.data["last_locations"] = ["ftp://freebox.local/Disque"]
        check(startup.locations() == (None, None, 0), "partage distant plus monté : dossier personnel, sans le monter")
        settings.data["last_locations"] = ["trash:///"]
        check(startup.locations() == ("trash:///", None, 0), "Corbeille retenue telle quelle")
        # dossier choisi
        settings["startup_location"] = "folder"
        settings["startup_folder"] = b
        w, locs, _ = opened()
        check(locs == [b], f"dossier choisi ({locs})")
        w.close()
        settings["startup_folder"] = os.path.join(D, "parti")
        check(startup.locations() == (None, None, 0), "dossier choisi disparu : dossier personnel")
        # Préférences : la ligne du dossier n'est active qu'avec « Dossier choisi »
        settings["startup_folder"] = b
        prefs = PreferencesDialog()
        rows = []

        def walk(wd):
            if isinstance(wd, (Adw.ComboRow, Adw.ActionRow)):
                rows.append(wd)
            c = wd.get_first_child()
            while c is not None:
                walk(c)
                c = c.get_next_sibling()
        walk(prefs)
        combo = next((r for r in rows if isinstance(r, Adw.ComboRow) and r.get_title() == tr("Ouvrir Odysseus sur")), None)
        folder_row = next((r for r in rows if r.get_title() == tr("Dossier d'ouverture")), None)
        check(combo is not None and folder_row is not None and combo.get_selected() == 2
              and folder_row.get_sensitive() and folder_row.get_subtitle().endswith("dossier B"), "Préférences : choix et dossier affichés")
        if combo is not None and folder_row is not None:
            combo.set_selected(0)
            check(settings["startup_location"] == "home" and not folder_row.get_sensitive(),
                  "Préférences : dossier personnel, ligne du dossier grisée")
        prefs.close()
    finally:
        for k, v in saved.items():
            settings.data[k] = v
        settings.save()
        if win.is_dual():
            win.activate_action("win.dual", None)
        win.pane.open(D)
    yield pump(0.4)


@step
def volume_occupe(win):
    """« Le volume est occupé » de GVfs pendant un démontage : notre dialogue (boutons entiers, thème),
    pas celui de Gtk.MountOperation qui tronquait « Démonter tout d… » ; choix renvoyé à GIO."""
    from odysseus.ui.sidebar import own_questions
    _close_alerts()
    before = set(Gtk.Window.list_toplevels())
    op = Gtk.MountOperation.new(win)
    own_questions(op, win)
    replies = []
    op.connect("reply", lambda o, r: replies.append((r, o.get_choice())))
    # Pas de PID simulé. PyGObject traduit None en liste vide dans le rappel,
    # tandis que passer [] à emit déclenche un diagnostic critique à chaque envoi.
    for _ in range(2):            # GIO réémet pour mettre la liste à jour : un seul dialogue
        op.emit("show-processes", "Le volume est occupé\nUne ou plusieurs applications utilisent actuellement le volume.",
                None, ["Démonter tout de même", "Annuler"])
    yield pump(0.5)
    new = [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]
    ours = [w for w in new if isinstance(w, Adw.MessageDialog)]
    check(len(new) == 1 and len(ours) == 1, f"volume occupé : un seul dialogue, le nôtre ({[type(w).__name__ for w in new]})")
    if ours:
        d = ours[0]
        check(d.get_heading() == "Le volume est occupé" and d.has_response("0") and d.has_response("1")
              and d.get_response_label("0") == "Démonter tout de même", "volume occupé : titre, texte et choix de GVfs")
        d.response("0")
        d.close()                 # response() n'émet que la réponse ; le clic sur le bouton ferme aussi
        yield pump(0.3)
        check(replies == [(Gio.MountOperationResult.HANDLED, 0)], f"volume occupé : « Démonter tout de même » rendu à GIO ({replies})")
    op2 = Gtk.MountOperation.new(win)
    own_questions(op2, win)
    op2.emit("show-processes", "Occupé\n…", None, ["Démonter tout de même", "Annuler"])
    yield pump(0.3)
    op2.emit("aborted")
    yield pump(0.3)
    left = [w for w in Gtk.Window.list_toplevels() if w not in before and w.get_visible()]
    check(not left, "volume occupé : dialogue fermé quand GIO n'attend plus de réponse")
    _close_alerts()


@step
def notification_retrait(win):
    """Retrait d'une clé : vraie notification du bureau comme Nautilus (le toast passait inaperçu),
    « Écriture des données… » puis remplacée par « … peut être retiré en toute sécurité »."""
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        log.append("notification de retrait : pas de bus de session, sauté")
        return
    from odysseus.ui.sidebar import notify_unmount
    xml = """<node><interface name="org.freedesktop.Notifications">
      <method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/>
        <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/>
        <arg type="as" direction="in"/><arg type="a{sv}" direction="in"/><arg type="i" direction="in"/>
        <arg type="u" direction="out"/></method>
      <method name="CloseNotification"><arg type="u" direction="in"/></method>
      <method name="GetCapabilities"><arg type="as" direction="out"/></method>
      <method name="GetServerInformation"><arg type="s" direction="out"/><arg type="s" direction="out"/>
        <arg type="s" direction="out"/><arg type="s" direction="out"/></method>
      <signal name="NotificationClosed"><arg type="u"/><arg type="u"/></signal>
      <signal name="ActionInvoked"><arg type="u"/><arg type="s"/></signal>
    </interface></node>"""
    got = []

    def call(_conn, _sender, _path, _iface, method, params, inv):
        if method == "Notify":
            p = params.unpack()
            got.append((p[1], p[3], p[4]))
            inv.return_value(GLib.Variant("(u)", (len(got),)))
        elif method == "GetCapabilities":
            inv.return_value(GLib.Variant("(as)", (["body"],)))
        elif method == "GetServerInformation":
            inv.return_value(GLib.Variant("(ssss)", ("faux", "test", "1", "1.2")))
        else:
            inv.return_value(None)
    conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
    reg = conn.register_object("/org/freedesktop/Notifications", info, call, None, None)
    owner = Gio.bus_own_name_on_connection(conn, "org.freedesktop.Notifications",
                                           Gio.BusNameOwnerFlags.NONE, None, None)
    yield pump(0.5)
    try:
        notify_unmount(win.sidebar, "Écriture des données sur CLE", "Ne débranchez pas avant la fin")
        yield Wait(3, until=lambda: len(got) >= 1)
        notify_unmount(win.sidebar, "CLE peut être retiré en toute sécurité")
        yield Wait(3, until=lambda: len(got) >= 2)
        check(len(got) == 2 and got[0][1].startswith("Écriture") and "retiré" in got[1][1],
              f"retrait d'une clé : notifications du bureau ({[g[1] for g in got]})")
        check(len(got) == 2 and got[1][0] == 1,
              f"« Écriture… » remplacée par « … retiré » (même notification, replaces_id={got[1][0] if len(got) > 1 else None})")
    finally:
        Gio.bus_unown_name(owner)
        conn.unregister_object(reg)


@step
def ejecter_vider_corbeille(win):
    """Éjecter un support dont la corbeille n'est pas vide : la question de Nautilus, « Vider la
    corbeille » la vide puis éjecte ; « Ne pas vider » éjecte sans y toucher ; « Annuler » ne fait rien."""
    from odysseus.ui.sidebar import SidebarRow
    sb = win.sidebar
    root = tempfile.mkdtemp(dir=D, prefix="cle ")
    tr_dir = os.path.join(root, f".Trash-{os.getuid()}")
    ejected = []
    saved = sb._do_eject
    sb._do_eject = lambda row: ejected.append(row.target)

    def fill():
        os.makedirs(os.path.join(tr_dir, "files"), exist_ok=True)
        os.makedirs(os.path.join(tr_dir, "info"), exist_ok=True)
        open(os.path.join(tr_dir, "files", "vieux.txt"), "w").close()
        open(os.path.join(tr_dir, "info", "vieux.txt.trashinfo"), "w").close()
    try:
        for answer, want_ejected, want_empty in (("cancel", False, False), ("keep", True, False),
                                                 ("empty", True, True)):
            fill()
            ejected.clear()
            row = SidebarRow("drive-removable-media-symbolic", "Clé", root, kind="device")
            before = list(Gtk.Window.list_toplevels())
            sb.eject(row)
            yield Wait(3, until=lambda: any(isinstance(w, Adw.MessageDialog) for w in Gtk.Window.list_toplevels()
                                            if w not in before))
            dlg = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
            check(len(dlg) == 1 and dlg[0].get_heading() == tr("Souhaitez-vous vider la corbeille avant de démonter ?"),
                  f"éjection : question de Nautilus ({answer})")
            if dlg:
                dlg[0].response(answer)
                dlg[0].close()
            yield wait_jobs()
            yield pump(0.4)
            emptied = not os.listdir(os.path.join(tr_dir, "files"))
            check(bool(ejected) == want_ejected and emptied == want_empty,
                  f"« {answer} » : éjecté={bool(ejected)}, vidé={emptied}")
        ejected.clear()
        before = list(Gtk.Window.list_toplevels())
        sb.eject(SidebarRow("drive-removable-media-symbolic", "Clé", root, kind="device"))
        yield pump(0.5)
        check(ejected == [root] and not [w for w in Gtk.Window.list_toplevels()
                                         if w not in before and isinstance(w, Adw.MessageDialog)],
              "corbeille vide : éjecté sans question")
    finally:
        sb._do_eject = saved


@step
def gestionnaire_par_defaut(win):
    """Préférences : un seul interrupteur « Gestionnaire de fichiers par défaut » = xdg-mime (inode/directory)
    + « Afficher dans le dossier » ; coupé, Nautilus reprend la main."""
    import shutil
    from odysseus import defaultapp
    from odysseus.ui import dialogs
    apps = os.path.join(os.environ["XDG_DATA_HOME"], "applications")
    os.makedirs(apps, exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data",
                             defaultapp.DESKTOP), apps)
    yield Wait(5, until=defaultapp.installed)
    if not defaultapp.installed():
        log.append("gestionnaire par défaut : .desktop introuvable par GIO, sauté")
        return
    cls = next(c for c in vars(dialogs).values() if isinstance(c, type) and hasattr(c, "_default_fm_row"))
    row = cls._default_fm_row()
    check(not row.get_active() and defaultapp.COMMAND in row.get_subtitle(), "interrupteur : coupé, commande indiquée")
    row.set_active(True)
    yield pump(0.3)
    mimeapps = os.path.join(os.environ["XDG_CONFIG_HOME"], "mimeapps.list")
    text = open(mimeapps).read() if os.path.exists(mimeapps) else ""
    check(defaultapp.is_default() and f"inode/directory={defaultapp.DESKTOP}" in text and settings["dbus_file_manager"],
          "activé : gestionnaire par défaut (mimeapps.list) et « Afficher dans le dossier »")
    settings["dbus_file_manager"] = False           # vieux settings.json remis en place
    defaultapp.reconcile()
    yield pump(0.3)
    check(settings["dbus_file_manager"], "démarrage : « Afficher dans le dossier » remis d'accord avec l'interrupteur")
    row.set_active(False)
    yield pump(0.3)
    check(not defaultapp.is_default() and not settings["dbus_file_manager"], "coupé : la main est rendue")
    defaultapp.reconcile()
    check(not settings["dbus_file_manager"], "démarrage : coupé, rien n'est réactivé")
    check(cls._default_fm_row().get_active() is False, "état relu depuis le système")


@step
def grille_garde_sa_place(win):
    """Photo cliquée (focus) dans une grande grille, puis supprimée : la grille de GTK 4.14 retombait en haut
    (retour d'un utilisateur : 300 photos à trier, redescendre après chaque suppression ; Nautilus garde sa place)."""
    folder = os.path.join(TMP, "tri-photos")
    os.makedirs(folder)
    for i in range(300):
        open(os.path.join(folder, f"IMG_{i:04d}.jpg"), "wb").close()
    p = win.pane
    p.open(folder)
    yield Wait(5, until=lambda: not p.model.loading and len(p.model.items) == 300)
    win.activate_action("win.view-mode", GLib.Variant.new_string("grid"))
    yield pump(0.8)
    view = p.active_view
    adj = view.get_vadjustment()
    adj.set_value(adj.get_upper() - adj.get_page_size())
    yield pump(0.6)
    names = [r.name for r in p.model.items]
    victim = names.index("IMG_0290.jpg")
    view.view.scroll_to(victim, Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT, None)
    yield pump(0.5)
    before = adj.get_value()
    check(before > 1000, f"grille défilée vers le bas ({before:.0f})")
    os.remove(os.path.join(folder, "IMG_0290.jpg"))
    yield Wait(3, until=lambda: len(p.model.items) == 299)
    yield pump(0.8)
    check(abs(adj.get_value() - before) < 300, f"photo supprimée : la grille garde sa place ({before:.0f} → {adj.get_value():.0f})")
    focus = win.get_focus()
    check(focus is not None and focus.is_ancestor(view.view), "le focus reste dans la grille (clavier)")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield pump(0.3)


@step
def selection_disparue(win):
    """Éléments choisis, puis supprimés (Suppr, autre programme) : « … sélectionné » restait en bas de la vue, et
    l'aperçu montrait toujours le fichier parti."""
    folder, p = os.path.join(TMP, "choisis"), win.pane
    os.makedirs(folder)
    p.open(folder)
    heard = []
    watch = p.connect("selection-changed", lambda *_: heard.append(len(p.selected_recs())))
    for mode in ("list", "grid"):
        for name in "abc":
            with open(os.path.join(folder, name), "w") as f:
                f.write(name)
        yield Wait(4, until=lambda: len(p.model.items) == 3)
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
        yield pump(0.4)
        p.select_soon(["a", "b"])
        yield Wait(3, until=lambda: len(p.selected_recs()) == 2)
        seen = []
        for name in "ab":
            os.remove(os.path.join(folder, name))
            yield Wait(4, until=lambda: not any(r.name == name for r in p.model.items))
            yield pump(0.3)
            seen.append((heard[-1], p.floating.get_visible(), p.floating.get_text() == p.status_text()))
        check(seen == [(1, True, True), (0, False, True)],
              f"éléments choisis supprimés : l'encart du bas suit ({mode}, {seen})")
    p.disconnect(watch)
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield pump(0.3)


@step
def fonctionnalites(win):
    from odysseus import features
    features.set_enabled("dual_panel", False)
    yield pump(0.3)
    check(not win.dual_btn.get_visible(), "désactiver le double panneau masque le bouton")
    features.set_enabled("dual_panel", True)
    features.set_enabled("column_view", False)
    win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
    yield pump(0.3)
    check(win.pane.view_mode != "columns", "vue en colonnes désactivable")
    features.set_enabled("column_view", True)


@step
def audit_decembre(win):
    """Audit de décembre 2026 (agents) : chaque correctif vérifié dans la vraie interface."""
    import time as _time
    from odysseus.ui import common
    # 1. rafale dans le dossier affiché : UNE plage signalée à GTK (250 retraits en tête : 21 s figées avant)
    rafale = os.path.join(TMP, "rafale")
    os.makedirs(rafale, exist_ok=True)
    for i in range(600):
        open(os.path.join(rafale, f"f{i:04d}.txt"), "w").close()
    p = win.pane
    p.open(rafale)
    yield Wait(5, until=lambda: not p.model.loading and len(p.model.items) == 600)
    yield pump(0.5)
    signals = []
    hid = p.model.connect("items-changed", lambda *a: signals.append(a[1:]))
    t0 = _time.time()
    for i in range(250):
        os.remove(os.path.join(rafale, f"f{i:04d}.txt"))
    yield Wait(10, until=lambda: len(p.model.items) == 350)
    p.model.disconnect(hid)
    check(len(p.model.items) == 350 and _time.time() - t0 < 5,
          f"250 fichiers supprimés dehors : appliqués en {_time.time() - t0:.1f} s")
    check(len(signals) <= 6, f"rafale : {len(signals)} signal(aux) à GTK, pas un par fichier")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)
    # 2. menu principal : MÊME popover d'une ouverture à l'autre (set_menu_model le recréait)
    btn = win.main_menu_btn
    pop = btn.get_popover()
    for _ in range(2):
        btn.popup()
        yield pump(0.3)
        btn.popdown()
        yield pump(0.2)
    check(btn.get_popover() is pop, "menu principal : le même popover, jamais recréé")
    check(pop.get_child() is not None, "menu principal : rempli à l'ouverture")
    # 3. mot de passe validé par Entrée : un seul rappel (avant : None puis le mot de passe)
    calls = []
    common.ask_password(win, "/tmp/a.7z", calls.append)
    yield pump(0.4)
    dlg = [w for w in Gtk.Window.list_toplevels() if isinstance(w, Adw.MessageDialog) and w.get_visible()]
    row = None
    if dlg:
        stack = [dlg[-1]]
        while stack and row is None:
            w = stack.pop()
            if isinstance(w, Adw.PasswordEntryRow):
                row = w
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
    if row is not None:
        row.set_text("secret")
        row.emit("entry-activated")
        yield pump(0.4)
    check(calls == ["secret"], f"Entrée dans « Archive protégée » : un seul rappel ({calls})")
    # 4. fenêtre de progression détruite avec sa fenêtre principale
    app = win.get_application()
    w2 = app._new_window(D)
    yield pump(0.5)
    from odysseus.ui.jobs import ProgressWindow
    w2.progress_window = ProgressWindow(w2)
    pw = w2.progress_window
    pw.present()
    yield pump(0.3)
    w2.close()
    yield pump(0.5)
    check(pw._dead and not pw.get_visible() and pw not in Gtk.Window.list_toplevels(),
          "fenêtre fermée : sa fenêtre de progression part avec elle")


@step
def actualisation_selection(win):
    """F5 suit la sélection courante par identité, même avec deux noms affichés identiques."""
    from unittest.mock import patch
    from odysseus.backend import scanner
    from odysseus.ui.window import MainWindow

    def scan(parent, cancel):
        lignes = []
        for ident in ("id-1", "id-2", "id-3"):
            info = Gio.FileInfo()
            info.set_name(ident)
            info.set_display_name("Photo.jpg" if ident != "id-3" else "Autre.jpg")
            info.set_file_type(Gio.FileType.REGULAR)
            info.set_icon(Gio.ThemedIcon.new("text-x-generic"))
            lignes.append(scanner.rec_from_info(info, parent))
        return lignes

    base = tempfile.mkdtemp(dir=TMP)
    for name in ("a.jpg", "b.jpg"):
        open(os.path.join(base, name), "w").close()
    w = MainWindow(win.get_application(), base)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        for mode in ("list", "grid"):
            p.set_view_mode(mode, save=False)
            p.model.select_names(["a.jpg"])
            w.activate_action("win.refresh", None)
            p.model.select_names(["b.jpg"])
            yield Wait(5, until=lambda: not p.model.loading)
            check([r.name for r in p.selected_recs()] == ["b.jpg"], f"{mode} : F5 respecte le dernier choix")
            w.activate_action("win.refresh", None)
            p.unselect_all()
            yield Wait(5, until=lambda: not p.model.loading)
            check(not p.selected_recs(), f"{mode} : F5 respecte la désélection")

        with patch.object(scanner, "scan_gio", scan):
            p.open("google-drive://test/")
            yield Wait(5, until=lambda: not p.model.loading)
            cible = [r for r in p.model.items if r.uri.endswith("/id-2")]
            check(len(cible) == 1, "GIO : cible présente parmi les homonymes")
            p.model.select_recs(cible)
            check([r.uri for r in p.selected_recs()] == ["google-drive://test/id-2"],
                  "GIO : seule la deuxième photo est sélectionnée avant F5")
            w.activate_action("win.refresh", None)
            yield Wait(5, until=lambda: not p.model.loading)
            check([r.uri for r in p.selected_recs()] == ["google-drive://test/id-2"],
                  "GIO : F5 ne sélectionne pas l’autre Photo.jpg")
    finally:
        w.close()
        yield pump(0.3)


@step
def relecture_gio(win):
    """Même URI, autres informations fournies par GIO, sans serveur ni démon de corbeille."""
    from odysseus.backend.scanner import rec_from_info
    from odysseus.ui.model import DirModel

    def ligne(nom, origine=None):
        info = Gio.FileInfo()
        info.set_name("id-42")
        info.set_display_name(nom)
        info.set_file_type(Gio.FileType.REGULAR)
        info.set_icon(Gio.ThemedIcon.new("text-x-generic"))
        if origine:
            info.set_attribute_byte_string("trash::orig-path", origine)
        parent = Gio.File.new_for_uri("trash:///" if origine else "google-drive://test/")
        return rec_from_info(info, parent)

    m = DirModel()
    m.selection = Gtk.MultiSelection.new(m)
    m._reloaded(m._gen, [ligne("Ancien")])
    m.selection.select_item(0, True)
    m.set_filter("ancien")
    m._reloaded(m._gen, [ligne("Nouveau")])
    check(not m.items, "GIO : le filtre oublie l’ancien nom à URI constante")
    m.set_filter("nouveau")
    check([r.name for r in m.items] == ["Nouveau"], "GIO : le nouveau nom est trouvable sans F5")
    m.set_filter("")
    m._reloaded(m._gen, [ligne("note", "/a/note")])
    m.selection.select_item(0, True)
    m._reloaded(m._gen, [ligne("note", "/b/note")])
    check([r.get("orig_path") for r in m.selected_recs()] == ["/b/note"],
          "corbeille : même URI et même nom, origine à jour dans la sélection")
    avant = m.items[0]
    m._reloaded(m._gen, [ligne("note", "/b/note")])
    check(m.items[0] is avant, "GIO : icône équivalente, ligne inchangée conservée")
    yield pump(0.01)


@step
def relecture_codex(win):
    """Relecture de Codex (décembre 2026) : demande de relecture pendant une autre, « .hidden » modifié par un
    autre programme, propriétaire changé seul."""
    import copy
    d = os.path.join(TMP, "codex")
    os.makedirs(d, exist_ok=True)
    for n in ("photo.jpg", "document.pdf", "musique.mp3"):
        open(os.path.join(d, n), "w").close()
    p = win.pane
    p.open(d)
    yield Wait(5, until=lambda: not p.model.loading and len(p.model.all) == 3)
    yield pump(0.3)
    m = p.model
    if m._monitor is not None:                  # aveugle, comme un téléphone ou un NAS
        m._monitor.cancel()
        m._monitor = None
    # nom non UTF-8 dans l'avancement : Gtk refusait le texte, la ligne ET la barre restaient figées
    from odysseus.backend.engine import Job
    from odysseus.ui.jobs import JobRow
    job = Job("Copie", lambda j: None)
    row = JobRow(job)
    job.progress(0.5, "Copie de caf\udce9.txt")
    try:
        row.update()
    except UnicodeEncodeError:
        pass
    check(row.bar.get_fraction() == 0.5 and "caf\ufffd.txt" in row.status.get_text(),
          "avancement d'un fichier au nom non UTF-8 : la ligne et la barre suivent")
    # ODY-01 : relecture demandée pendant qu'une autre tourne (et a déjà passé le fichier) → refaite à la fin
    gen = m._gen
    m._quiet_scan = True
    stale = list(m.all)
    open(os.path.join(d, "arrive.txt"), "w").close()
    m.refresh_quiet()
    m._rescanned(gen, stale)
    yield Wait(5, until=lambda: any(r.name == "arrive.txt" for r in m.all))
    check(any(r.name == "arrive.txt" for r in m.all),
          "relecture demandée pendant une autre : faite à sa fin (fichier visible sans F5)")
    # ODY-02 : .hidden écrit par un autre programme → la photo disparaît, puis revient
    m.show_hidden = False
    with open(os.path.join(d, ".hidden"), "w") as fh:
        fh.write("photo.jpg\n")
    m._pending[os.path.join(d, ".hidden")] = True
    m._flush_changes()
    yield Wait(5, until=lambda: not any(r.name == "photo.jpg" for r in m.items))
    check(not any(r.name == "photo.jpg" for r in m.items), "« .hidden » modifié : la photo se masque")
    os.remove(os.path.join(d, ".hidden"))
    m._pending[os.path.join(d, ".hidden")] = True
    m._flush_changes()
    yield Wait(5, until=lambda: any(r.name == "photo.jpg" for r in m.items))
    check(any(r.name == "photo.jpg" for r in m.items), "« .hidden » retiré : la photo revient")
    # ODY-04 : propriétaire changé SEUL (taille, date, droits, type identiques)
    news = [copy.copy(r) for r in m.all]
    target = next(r for r in news if r.name == "document.pdf")
    target.uid = 4242
    m._merge(news)
    kept = next(r for r in m.all if r.name == "document.pdf")
    check(kept.uid == 4242, "propriétaire changé seul : repris par la relecture")
    p.open(D)
    yield Wait(5, until=lambda: not p.model.loading)


@step
def recherche_fleches_colonnes(win):
    """Les flèches doivent suivre le contenu filtré de la colonne, même après une liste vide."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    empty = os.path.join(base, "vide")
    os.mkdir(empty)
    open(os.path.join(base, "note.txt"), "w").close()
    w = MainWindow(win.get_application(), empty)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        p.open(base)
        col = p.miller.focused
        yield Wait(5, until=lambda: not col.model.loading)
        w.recursive_btn.set_active(False)
        w.search_bar.set_search_mode(True)
        w.search_entry.grab_focus()
        w.search_entry.set_text("note")
        yield Wait(5, until=lambda: [r.name for r in col.model.items] == ["note.txt"])
        handled = w._on_search_key(None, Gdk.KEY_Down, 0, 0)
        yield pump(0.1)
        focus = w.get_focus()
        check(handled and focus is not None and (focus is col.list or focus.is_ancestor(col.list)),
              "recherche : ↓ rejoint le résultat dans la colonne après une liste vide")
        w.search_bar.set_search_mode(False)
        p.set_view_mode("list", save=False)
        yield Wait(5, until=lambda: bool(p.model.items))
        p.set_view_mode("columns", save=False)
        col = p.miller.focused
        yield Wait(5, until=lambda: bool(col.model.items))
        w.search_bar.set_search_mode(True)
        w.search_entry.grab_focus()
        w.search_entry.set_text("introuvable")
        yield Wait(5, until=lambda: not col.model.items)
        handled = w._on_search_key(None, Gdk.KEY_Up, 0, 0)
        yield pump(0.1)
        focus = w.get_focus()
        check(handled and focus is not None and focus.is_ancestor(w.search_entry),
              "recherche : ↑ reste dans le champ quand la colonne filtrée est vide")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_clic_milieu(win):
    """Vue en colonnes : le clic du milieu sur un dossier (colonne active ou colonne parente, lien vers un
    dossier compris) l'ouvre dans un nouvel onglet en arrière-plan sans modifier la chaîne ni la sélection
    courantes ; un fichier ou un lien cassé est ignoré, et l'onglet ouvert en arrière-plan défile bien jusqu'à
    sa dernière colonne quand on l'affiche."""
    from odysseus.ui.window import MainWindow
    base = os.path.join(TMP, "col-milieu")
    here = os.path.join(base, "a", "b", "c")
    cible = os.path.join(here, "cible")
    voisin = os.path.join(base, "a", "voisin")
    os.makedirs(cible, exist_ok=True)
    os.makedirs(voisin, exist_ok=True)
    open(os.path.join(here, "note.txt"), "w").close()
    lien_dir = os.path.join(here, "lien-dossier")
    lien_casse = os.path.join(here, "lien-casse")
    os.symlink("cible", lien_dir)
    os.symlink("absent", lien_casse)

    def cell_gesture(col, name):
        stack = [col.list]
        while stack:
            w = stack.pop()
            rec = getattr(w, "_rec", None)
            if rec is not None and rec.name == name and w.get_mapped():
                ctls = w.observe_controllers()
                for i in range(ctls.get_n_items()):
                    ctl = ctls.get_item(i)
                    if isinstance(ctl, Gtk.GestureClick) and ctl.get_button() == 2:
                        return ctl
                return None
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return None

    app = win.get_application()
    w2 = MainWindow(app, here)
    w2.set_default_size(860, 600)
    w2.present()
    yield pump(0.4)
    try:
        p = w2.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: (p.miller is not None and len(p.miller.columns) == 4
                                     and all(not c.model.loading for c in p.miller.columns)
                                     and len(p.miller.columns[-1].model.items) == 4))
        yield pump(0.3)
        last_col = p.miller.columns[-1]
        anc_col = next(c for c in p.miller.columns if c.path == os.path.join(base, "a"))
        last_col.select_name("note.txt")
        yield pump(0.1)

        g_file = cell_gesture(last_col, "note.txt")
        check(g_file is not None, "colonnes : geste de clic du milieu présent sur les lignes")
        if g_file is not None:
            g_file.emit("pressed", 1, 4.0, 4.0)
            g_broken = cell_gesture(last_col, "lien-casse")
            if g_broken is not None:
                g_broken.emit("pressed", 1, 4.0, 4.0)
            yield pump(0.2)
            check(w2.tab_view.get_n_pages() == 1,
                  f"colonnes : clic du milieu sur un fichier ou lien cassé ignoré ({w2.tab_view.get_n_pages()})")

            g_cible = cell_gesture(last_col, "cible")
            g_link = cell_gesture(last_col, "lien-dossier")
            g_anc = cell_gesture(anc_col, "voisin")
            for g in (g_cible, g_link, g_anc):
                if g is not None:
                    g.emit("pressed", 1, 4.0, 4.0)
            yield pump(0.3)
            check(w2.tab_view.get_n_pages() == 4,
                  f"colonnes : trois dossiers ouverts en onglets ({w2.tab_view.get_n_pages()})")
            check(w2.pane is p and p.location == here and len(p.miller.columns) == 4
                  and [r.name for r in p.selected_recs()] == ["note.txt"],
                  "colonnes : l'onglet actif garde son dossier, sa chaîne et sa sélection")
            locs = [w2.tab_view.get_nth_page(i).get_child().active.location for i in range(1, w2.tab_view.get_n_pages())]
            modes = [w2.tab_view.get_nth_page(i).get_child().active.view_mode for i in range(1, w2.tab_view.get_n_pages())]
            check(locs == [cible, lien_dir, voisin] and all(m == "columns" for m in modes),
                  f"colonnes : onglets d'arrière-plan sur les bons dossiers en colonnes ({locs}, {modes})")

            # En passant sur l'onglet créé en arrière-plan (4 colonnes > largeur), la dernière colonne est visible.
            tp1 = w2.tab_view.get_nth_page(1)
            w2.tab_view.set_selected_page(tp1)
            yield pump(0.4)
            m1 = tp1.get_child().active.miller
            adj = m1.get_hadjustment()
            check(adj.get_upper() > adj.get_page_size()
                  and adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1,
                  f"colonnes : onglet d'arrière-plan défilé jusqu'à la dernière colonne "
                  f"({adj.get_value():.0f} / {adj.get_upper() - adj.get_page_size():.0f})")
    finally:
        w2.close()
        yield pump(0.3)
        shutil.rmtree(base, ignore_errors=True)


@step
def colonnes_fichiers_caches(win):
    """Ctrl+H ne doit pas interpréter la restauration des sélections parentes comme une navigation."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    dossier = os.path.join(base, "Photos", "Vacances")
    os.makedirs(dossier)
    for name in ("a.jpg", "b.jpg", ".cache"):
        open(os.path.join(dossier, name), "w").close()
    w = MainWindow(win.get_application(), dossier)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        col = p.miller.active_column
        w.activate_action("win.select-all", None)
        check(len(p.selected_recs()) == 2, "colonnes : deux photos sélectionnées")
        for visible in (True, False):
            w.activate_action("win.show-hidden", None)
            yield pump(0.3)
            check(p.location == dossier and p.miller.active_column is col
                  and [r.name for r in p.selected_recs()] == ["a.jpg", "b.jpg"]
                  and (".cache" in [r.name for r in col.model.items]) == visible,
                  f"Ctrl+H conserve le dossier, la colonne active et les deux photos (cachés={visible})")
            if visible:
                w.activate_action("win.select-all", None)
                check({r.name for r in p.selected_recs()} == {"a.jpg", "b.jpg", ".cache"},
                      "colonnes : Ctrl+A inclut le fichier caché visible")
        check(all(c.selected_rec() is not None for c in p.miller.columns[:-1]),
              "colonnes : les dossiers parents restent sélectionnés")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_filtre_selection(win):
    """Filtrer une sélection multiple ne doit pas ouvrir le seul dossier restant."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    for name in ("Photos", "Musique"):
        os.mkdir(os.path.join(base, name))
    w = MainWindow(win.get_application(), base)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        col = p.miller.active_column
        w.activate_action("win.select-all", None)
        check(len(p.selected_recs()) == 2, "colonnes : deux dossiers sélectionnés")
        w.recursive_btn.set_active(False)
        w.search_bar.set_search_mode(True)
        w.search_entry.set_text("phot")
        yield pump(0.5)
        check(w.search_bar.get_search_mode() and p.location == base
              and [r.name for r in col.model.items] == ["Photos"],
              "colonnes : le filtre reste actif sans entrer dans Photos")
        col.select_name("Photos")
        yield pump(0.3)
        check(p.location == os.path.join(base, "Photos") and not w.search_bar.get_search_mode(),
              "colonnes : choisir Photos ouvre le dossier et termine la recherche")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_surveillance_parent(win):
    """Un lot de changements dans un parent ne doit pas rouvrir le dossier déjà affiché."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    dossier = os.path.join(base, "Photos", "Vacances")
    os.makedirs(dossier)
    for name in ("a.jpg", "b.jpg"):
        open(os.path.join(dossier, name), "w").close()
    w = MainWindow(win.get_application(), dossier)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        col = p.miller.active_column
        parent = p.miller.columns[-3]
        w.activate_action("win.select-all", None)
        check(len(p.selected_recs()) == 2, "colonnes : deux photos sélectionnées avant le lot")
        # Encadrer Photos dans le tri pour inclure sa ligne dans la plage republiée.
        for name in ("Albums", "Musique", "Vidéos"):
            os.mkdir(os.path.join(base, name))
        yield Wait(5, until=lambda: len(parent.model.items) == 4)
        check(len(parent.model.items) == 4, "colonnes : les trois dossiers voisins apparaissent")
        check(p.location == dossier and p.miller.active_column is col
              and [r.name for r in p.selected_recs()] == ["a.jpg", "b.jpg"],
              "colonnes : la surveillance du parent conserve Vacances et la sélection")
        parent.select_name("Musique")
        check(p.location == os.path.join(base, "Musique") and p.miller.active_column is parent,
              "colonnes : choisir un autre dossier du parent ouvre bien Musique")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_deplacement_selection(win):
    """Un déplacement externe peut ne laisser qu'un dossier dans la sélection multiple."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    dest = tempfile.mkdtemp(dir=TMP)
    for name in ("Albums", "Musique", "Photos", "Vidéos"):
        os.mkdir(os.path.join(base, name))
    w = MainWindow(win.get_application(), base)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        col = p.miller.active_column
        w.activate_action("win.select-all", None)
        check(len(p.selected_recs()) == 4, "colonnes : quatre dossiers sélectionnés")
        for name in ("Albums", "Musique", "Vidéos"):
            os.rename(os.path.join(base, name), os.path.join(dest, name))
        yield Wait(5, until=lambda: len(col.model.items) == 1)
        check([r.name for r in col.model.items] == ["Photos"] and p.location == base
              and p.miller.columns[-1] is col and not p.selected_recs(),
              "colonnes : le déplacement groupé ne doit pas ouvrir Photos")
        os.rename(os.path.join(dest, "Albums"), os.path.join(base, "Albums"))
        yield Wait(5, until=lambda: len(col.model.items) == 2)
        w.activate_action("win.select-all", None)
        check(len(p.selected_recs()) == 2, "colonnes : deux dossiers sélectionnés après le retour d’Albums")
        os.rename(os.path.join(base, "Albums"), os.path.join(dest, "Albums"))
        yield Wait(5, until=lambda: len(col.model.items) == 1)
        check(p.location == base and not p.selected_recs() and not p.floating.get_visible(),
              "colonnes : un départ isolé libère aussi la sélection et son indicateur")
        for name in ("a.jpg", "b.jpg"):
            open(os.path.join(base, name), "w").close()
        yield Wait(5, until=lambda: len(col.model.items) == 3)
        col.model.select_names(["a.jpg", "b.jpg"])
        os.rename(os.path.join(base, "a.jpg"), os.path.join(dest, "a.jpg"))
        yield Wait(5, until=lambda: len(col.model.items) == 2)
        check([r.name for r in p.selected_recs()] == ["b.jpg"] and "b.jpg" in p.floating.get_text(),
              "colonnes : la photo restante garde sa sélection et son indicateur")
        col.select_name("Photos")
        check(p.location == os.path.join(base, "Photos"), "colonnes : Photos reste accessible au clic")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_actualisation(win):
    """F5 garde la sélection courante de la colonne, y compris si elle change pendant la lecture."""
    from odysseus.ui.window import MainWindow
    base = tempfile.mkdtemp(dir=TMP)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        open(os.path.join(base, name), "w").close()
    w = MainWindow(win.get_application(), base)
    w.present()
    yield pump(0.4)
    try:
        p = w.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        col = p.miller.active_column
        col.model.select_names(["a.jpg", "c.jpg"])
        w.activate_action("win.refresh", None)
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        check([r.name for r in p.selected_recs()] == ["a.jpg", "c.jpg"],
              "colonnes : F5 conserve les deux photos sélectionnées")
        check(p.miller.active_column is col and all(c.selected_rec() for c in p.miller.columns[:-1]),
              "colonnes : F5 conserve la colonne active et le chemin")
        w.activate_action("win.refresh", None)
        col.select_name("b.jpg")
        yield Wait(5, until=lambda: not col.model.loading)
        check([r.name for r in p.selected_recs()] == ["b.jpg"] and "b.jpg" in p.floating.get_text(),
              "colonnes : le choix effectué pendant la lecture reste prioritaire")
        os.rename(os.path.join(base, "b.jpg"), os.path.join(base, "autre.jpg"))
        w.activate_action("win.refresh", None)
        yield Wait(5, until=lambda: not col.model.loading)
        check(not p.selected_recs() and not p.floating.get_visible(),
              "colonnes : après F5 la photo disparue ne reste pas dans l’indicateur")
        for name in ("Photos", "Musique"):
            os.mkdir(os.path.join(base, name))
        w.activate_action("win.refresh", None)
        yield Wait(5, until=lambda: not col.model.loading)
        col.select_name("Photos")
        w.activate_action("win.refresh", None)
        col.select_name("Musique")
        yield Wait(5, until=lambda: all(not c.model.loading for c in p.miller.columns))
        check([r.name for r in col.selected_recs()] == ["Musique"]
              and p.miller.columns[-1].path == os.path.join(base, "Musique"),
              "colonnes : F5 ne rétablit pas Photos après avoir choisi Musique")
    finally:
        w.close()
        yield pump(0.3)


@step
def colonnes_selection_multiple(win):
    """Vue en colonnes : sélection multiple dans la colonne active (Ctrl+A, tout désélectionner, inverser,
    clic droit sur une sélection multiple conservée vs sur un autre élément réduit à lui seul, la colonne
    enfant ne s'ouvre que pour un seul dossier choisi, et ← / → mettent à jour la sélection du panneau)."""
    from odysseus.ui.window import MainWindow
    base = os.path.join(TMP, "col-multi")
    sub_a = os.path.join(base, "alpha")
    sub_b = os.path.join(base, "bravo")
    os.makedirs(sub_a, exist_ok=True)
    os.makedirs(sub_b, exist_ok=True)
    open(os.path.join(sub_a, "dedans.txt"), "w").close()
    for n in ("f1.txt", "f2.txt", "f3.txt"):
        open(os.path.join(base, n), "w").close()

    def cell_gesture(col, name, button):
        stack = [col.list]
        while stack:
            w = stack.pop()
            rec = getattr(w, "_rec", None)
            if rec is not None and rec.name == name and w.get_mapped():
                ctls = w.observe_controllers()
                for i in range(ctls.get_n_items()):
                    ctl = ctls.get_item(i)
                    if isinstance(ctl, Gtk.GestureClick) and ctl.get_button() == button:
                        return ctl
                return None
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return None

    w2 = MainWindow(win.get_application(), base)
    w2.present()
    yield pump(0.4)
    try:
        p = w2.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: (p.miller is not None and p.miller.columns
                                     and all(not c.model.loading for c in p.miller.columns)
                                     and len(p.miller.columns[-1].model.items) == 5))
        yield pump(0.2)
        col = p.miller.columns[-1]
        base_cols = len(p.miller.columns)

        # Un seul dossier choisi → sa colonne s'ouvre à droite ; Ctrl+A → toute la colonne active,
        # la colonne enfant se referme et les colonnes parentes gardent leur propre choix.
        col.select_name("alpha")
        yield Wait(5, until=lambda: len(p.miller.columns) == base_cols + 1 and not p.miller.columns[-1].model.loading)
        check(p.location == sub_a and len(p.miller.columns) == base_cols + 1,
              "colonnes : un seul dossier choisi ouvre sa colonne à droite")

        w2.activate_action("win.select-all", None)
        yield pump(0.2)
        names = [r.name for r in p.selected_recs()]
        anc_ok = all(c.selected_rec() is not None for c in p.miller.columns[:-1])
        check(names == ["alpha", "bravo", "f1.txt", "f2.txt", "f3.txt"]
              and len(p.miller.columns) == base_cols and p.location == base and anc_ok,
              f"colonnes : Ctrl+A sélectionne toute la colonne active et referme la colonne enfant ({names})")

        # Inverser et tout désélectionner agissent sur la colonne active.
        col.model.select_names(["alpha", "f2.txt"])
        yield pump(0.1)
        w2.activate_action("win.invert-selection", None)
        yield pump(0.1)
        inv = [r.name for r in p.selected_recs()]
        check(inv == ["bravo", "f1.txt", "f3.txt"], f"colonnes : inverser la sélection ({inv})")

        w2.activate_action("win.unselect-all", None)
        yield pump(0.1)
        check(not p.selected_recs(), f"colonnes : tout désélectionner ({p.selected_recs()})")

        # Clic droit sur un élément déjà dans la sélection multiple : toute la sélection est gardée ;
        # clic droit sur un élément hors sélection : réduit à lui seul.
        col.model.select_names(["f1.txt", "f2.txt"])
        yield pump(0.2)
        g2 = cell_gesture(col, "f2.txt", 3)
        if g2 is not None:
            g2.emit("pressed", 1, 4.0, 4.0)
        yield pump(0.2)
        grp_act = w2.lookup_action("new-folder-with-selection")
        check([r.name for r in p.selected_recs()] == ["f1.txt", "f2.txt"]
              and grp_act is not None and grp_act.get_enabled(),
              f"colonnes : clic droit dans la sélection multiple la conserve ({[r.name for r in p.selected_recs()]})")
        if getattr(p, "_ctx_popover", None) is not None:
            p._ctx_popover.popdown()
        g3 = cell_gesture(col, "f3.txt", 3)
        if g3 is not None:
            g3.emit("pressed", 1, 4.0, 4.0)
        yield pump(0.2)
        check([r.name for r in p.selected_recs()] == ["f3.txt"],
              f"colonnes : clic droit hors sélection réduit à l'élément cliqué ({[r.name for r in p.selected_recs()]})")
        if getattr(p, "_ctx_popover", None) is not None:
            p._ctx_popover.popdown()

        # ← / → entre colonnes met à jour la sélection du panneau et la barre d'état.
        col.select_name("alpha")
        yield Wait(5, until=lambda: len(p.miller.columns) == base_cols + 1 and not p.miller.columns[-1].model.loading)
        p.miller.focus_next(col)
        yield pump(0.2)
        in_child = [r.name for r in p.selected_recs()]
        p.miller.focus_previous(p.miller.columns[-1])
        yield pump(0.2)
        in_parent = [r.name for r in p.selected_recs()]
        check(in_child == ["dedans.txt"] and in_parent == ["alpha"] and "alpha" in p.floating.get_text(),
              f"colonnes : → puis ← mettent à jour la sélection active ({in_child} → {in_parent})")
    finally:
        w2.close()
        yield pump(0.3)
        shutil.rmtree(base, ignore_errors=True)


@step
def colonnes_glisser_deposer(win):
    """Vue en colonnes : source de glisser sur chaque ligne (sélection multiple conservée, glisser depuis
    une colonne parente sans refermer les colonnes à droite, dossier non sélectionné de la dernière colonne
    laissé non sélectionné), refus des dépôts dans le même dossier ou un sous-dossier du dossier glissé, et
    dépôt effectif sur une colonne ou une ligne de dossier avec annulation Ctrl+Z."""
    from odysseus.ui.views import DRAG_PATHS
    from odysseus.ui.window import MainWindow
    base = os.path.join(TMP, "col-dnd-smoke")
    sub_a = os.path.join(base, "alpha")
    sub_b = os.path.join(base, "bravo")
    sub_in = os.path.join(sub_a, "interne")
    os.makedirs(sub_in, exist_ok=True)
    os.makedirs(sub_b, exist_ok=True)
    open(os.path.join(base, "amont.txt"), "w").close()
    for n in ("f1.txt", "f2.txt"):
        open(os.path.join(sub_a, n), "w").close()

    def cell_controller(col, name, cls):
        stack = [col.list]
        while stack:
            w = stack.pop()
            rec = getattr(w, "_rec", None)
            if rec is not None and rec.name == name and w.get_mapped():
                ctls = w.observe_controllers()
                for i in range(ctls.get_n_items()):
                    ctl = ctls.get_item(i)
                    if isinstance(ctl, cls):
                        return ctl
                return None
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return None

    def col_drop_target(col):
        ctls = col.observe_controllers()
        for i in range(ctls.get_n_items()):
            ctl = ctls.get_item(i)
            if isinstance(ctl, Gtk.DropTarget):
                return ctl
        return None

    w2 = MainWindow(win.get_application(), sub_a)
    w2.present()
    yield pump(0.4)
    try:
        p = w2.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: (p.miller is not None and len(p.miller.columns) >= 2
                                     and all(not c.model.loading for c in p.miller.columns)
                                     and len(p.miller.columns[-1].model.items) == 3))
        yield pump(0.2)
        col_parent = p.miller.columns[-2]
        col_sub = p.miller.columns[-1]
        cols_before = len(p.miller.columns)

        # 1. Glisser un élément d'une sélection multiple garde toute la sélection.
        col_sub.model.select_names(["f1.txt", "f2.txt"])
        col_sub.selection.clicking = True
        ds_f2 = cell_controller(col_sub, "f2.txt", Gtk.DragSource)
        prov = col_sub._on_drag_prepare(ds_f2, 4.0, 4.0) if ds_f2 is not None else None
        check(prov is not None and sorted(DRAG_PATHS) == [os.path.join(sub_a, "f1.txt"), os.path.join(sub_a, "f2.txt")]
              and [r.name for r in col_sub.selected_recs()] == ["f1.txt", "f2.txt"],
              f"colonnes : glisser dans une sélection multiple emporte tout ({DRAG_PATHS})")
        if ds_f2 is not None:
            col_sub._on_drag_end(ds_f2)

        # 2. Glisser un dossier non sélectionné dans la dernière colonne n'ouvre pas sa sous-colonne et ne le
        # laisse pas sélectionné seul sans colonne enfant.
        ds_in = cell_controller(col_sub, "interne", Gtk.DragSource)
        prov = col_sub._on_drag_prepare(ds_in, 4.0, 4.0) if ds_in is not None else None
        check(prov is not None and DRAG_PATHS == [sub_in] and len(p.miller.columns) == cols_before
              and not col_sub.selected_recs(),
              f"colonnes : glisser un dossier non sélectionné n'ouvre pas de sous-colonne ({DRAG_PATHS})")
        if ds_in is not None:
            col_sub._on_drag_end(ds_in)

        # 3. Glisser un fichier non sélectionné depuis une colonne parente garde la chaîne ouverte à droite.
        ds_up = cell_controller(col_parent, "amont.txt", Gtk.DragSource)
        prov = col_parent._on_drag_prepare(ds_up, 4.0, 4.0) if ds_up is not None else None
        check(prov is not None and DRAG_PATHS == [os.path.join(base, "amont.txt")]
              and len(p.miller.columns) == cols_before and p.miller.columns[-1] is col_sub
              and [r.name for r in col_parent.selected_recs()] == ["alpha"],
              "colonnes : glisser depuis une colonne parente garde les colonnes enfants ouvertes")
        if ds_up is not None:
            col_parent._on_drag_end(ds_up)

        # 4. Refus de déposer un dossier dans lui-même ou dans sa propre sous-colonne, et refus du même dossier.
        dt_sub = col_drop_target(col_sub)
        dt_in = cell_controller(col_sub, "interne", Gtk.DropTarget)
        dt_alpha = cell_controller(col_parent, "alpha", Gtk.DropTarget)
        dt_bravo = cell_controller(col_parent, "bravo", Gtk.DropTarget)
        dt_parent = col_drop_target(col_parent)
        fl_alpha = Gdk.FileList.new_from_list([Gio.File.new_for_path(sub_a)])
        fl_f1 = Gdk.FileList.new_from_list([Gio.File.new_for_path(os.path.join(sub_a, "f1.txt"))])
        check(dt_sub is not None and dt_in is not None and dt_alpha is not None
              and not dt_sub.emit("drop", fl_alpha, 4.0, 4.0)
              and not col_sub._on_row_drop(dt_in, fl_alpha, 4.0, 4.0)
              and not dt_sub.emit("drop", fl_f1, 4.0, 4.0)
              and not col_parent._on_row_drop(dt_alpha, fl_f1, 4.0, 4.0),
              "colonnes : dépôt refusé sur le même dossier, sur lui-même ou sur un sous-dossier")

        # 5. Dépôt effectif sur une colonne parente et sur une ligne de dossier, puis annulation Ctrl+Z.
        fl_both = Gdk.FileList.new_from_list([Gio.File.new_for_path(os.path.join(sub_a, "f1.txt")),
                                              Gio.File.new_for_path(os.path.join(sub_a, "f2.txt"))])
        ok1 = dt_parent.emit("drop", fl_both, 10.0, 10.0) if dt_parent is not None else False
        yield wait_jobs()
        yield Wait(5, until=lambda: os.path.exists(os.path.join(base, "f2.txt")))
        fl_up = Gdk.FileList.new_from_list([Gio.File.new_for_path(os.path.join(base, "amont.txt"))])
        ok2 = col_parent._on_row_drop(dt_bravo, fl_up, 4.0, 4.0) if dt_bravo is not None else False
        yield wait_jobs()
        yield Wait(5, until=lambda: os.path.exists(os.path.join(sub_b, "amont.txt")))
        no_hover = (not p.has_css_class("drop-hover")
                    and not any(c.has_css_class("drop-hover") for c in p.miller.columns))
        check(ok1 and ok2 and os.path.exists(os.path.join(base, "f1.txt"))
              and os.path.exists(os.path.join(sub_b, "amont.txt")) and no_hover,
              "colonnes : dépôt vers une colonne parente et sur une ligne de dossier effectué sans cadre résiduel")
        w2.undo()
        yield wait_jobs()
        w2.undo()
        yield wait_jobs()
        yield Wait(5, until=lambda: (os.path.exists(os.path.join(sub_a, "f1.txt"))
                                     and os.path.exists(os.path.join(base, "amont.txt"))))
        check(os.path.exists(os.path.join(sub_a, "f2.txt")) and os.path.exists(os.path.join(base, "amont.txt")),
              "colonnes : double Ctrl+Z annule les deux dépôts")
    finally:
        DRAG_PATHS.clear()
        w2.close()
        yield pump(0.3)
        shutil.rmtree(base, ignore_errors=True)


@step
def originaux_a_la_corbeille(win):
    """Déplacer vers un NAS de la barre latérale : il garde un moment en mémoire ce qu'il reçoit. Les originaux attendent à la
    corbeille ; ses copies toujours là, même rangées ailleurs par nous, ils en sortent seuls ; sinon ils y restent, et c'est
    dit. Ctrl+Q entre-temps : Odysseus finit d'abord."""
    from odysseus.backend import fileops, fsinfo
    from odysseus.backend.engine import Job
    from odysseus.ui import actions_files
    from odysseus.ui.jobs import JobRow
    if GVFSD is None or not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(D).st_dev:
        print("- pas de trash:/// (ODYSSEUS_UI_GVFS=1) ou pas de second disque : étape sautée")
        return
    real, delay = fsinfo.unsure, fileops.ASIDE_S
    nas = tempfile.mkdtemp(dir="/dev/shm")
    fsinfo.unsure, fileops.ASIDE_S = lambda path: path.startswith(nas), 2
    thrown, toasts, toast = os.path.join(GLib.get_user_data_dir(), "Trash", "files"), [], actions_files.toast
    actions_files.toast = lambda _w, text, *a_, **k: toasts.append(text)
    job = Job("", None)
    job.state, job.started = "running", time.time() - 4
    job.progress(0.9, "ça écrit", 115)
    check("1 min 55 s" in (text := JobRow(job).status.get_text()), f"pas de corbeille, l'opération attend : le vrai temps restant ({text})")

    def pack(name):
        base = tempfile.mkdtemp(dir=D, prefix="serveur ")
        os.mkdir(os.path.join(base, name))
        for n in ("a.txt", "b.txt"):
            with open(os.path.join(base, name, n), "w", encoding="utf-8") as f:
                f.write(n * 100)
        return base
    try:
        for copy in ("là", "rangée ailleurs", "disparue"):
            lost, base, before = copy == "disparue", pack("Rapports"), Gtk.Window.list_toplevels()
            win.run_transfer([os.path.join(base, "Rapports")], nas, move=True)
            yield wait_jobs()
            check(os.listdir(base) == [] and sorted(os.listdir(nas + "/Rapports")) == ["a.txt", "b.txt"], "déplacé sur le NAS")
            check("Rapports" in os.listdir(thrown) and toasts == [ntr(
                "{0} élément déplacé ; son original attend deux minutes à la corbeille",
                "{0} éléments déplacés ; leurs originaux attendent deux minutes à la corbeille", 1).format(1)],
                  f"l'original attend à la corbeille, et c'est dit ({toasts})")
            if lost:
                shutil.rmtree(nas + "/Rapports")
            elif copy != "là":
                os.mkdir(nas + "/Archives")
                win.run_transfer([nas + "/Rapports"], nas + "/Archives", move=True)
                yield wait_jobs()
            yield Wait(8, until=lambda: "Rapports" not in os.listdir(thrown) or [
                w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)])
            alerts = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
            told = [(w.get_heading(), w.get_body()) for w in alerts]
            check(("Rapports" in os.listdir(thrown)) == lost and [h for h, _b in told] == [
                ntr("Votre original est resté à la corbeille", "Vos originaux sont restés à la corbeille", 1)] * lost
                  and all("Rapports" in b for _h, b in told), f"copie {copy} : l'original "
                  + ("reste à la corbeille, et c'est dit" if lost else "en est sorti tout seul") + f" ({told})")
            for w in alerts:
                w.close()
            toasts.clear()
            shutil.rmtree(nas + "/Rapports", ignore_errors=True)
        child = """if 1:
            import os, sys, time
            sys.path.insert(0, sys.argv[1])
            import gi
            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from gi.repository import Gio, GLib
            from odysseus.app import OdysseusApp
            from odysseus.backend import fileops, fsinfo
            here, nas, thrown = sys.argv[2:]
            fsinfo.unsure, fileops.ASIDE_S = lambda path: path.startswith(nas), 3
            app, said = OdysseusApp(), []
            app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)

            def start():
                app._window().run_transfer([here + "/Comptes"], nas, move=True)
                GLib.timeout_add(50, leave)

            def leave():
                if os.path.exists(here + "/Comptes") or app._held:
                    return True
                said.extend(["Comptes" in os.listdir(thrown), time.monotonic()])
                app._quit()
                said.append(len(app.get_windows()))
            app.connect("window-added", lambda _a, _w: GLib.timeout_add(300, start) if not said else None)
            app.run(["odysseus", here])
            waiting, since, windows = said
            print(waiting, windows, time.monotonic() - since > 2, "Comptes" in os.listdir(thrown))
        """
        got = []
        threading.Thread(target=lambda: got.append(subprocess.run(
            [sys.executable, "-c", child, ROOT, pack("Comptes"), nas, thrown], capture_output=True, text=True, timeout=40)),
            daemon=True).start()
        yield Wait(45, until=lambda: got)
        out = got[0].stdout.strip().splitlines()[-1:] if got else []
        said = [line for r in got for line in r.stderr.splitlines() if "CRITICAL" in line and "accessibility bus" not in line]
        check(out == ["True 0 True False"] and not said,
              f"Ctrl+Q : plus de fenêtre, il reste le temps qu'il faut, puis s'arrête ({out}, {said})")
    finally:
        fsinfo.unsure, fileops.ASIDE_S = real, delay
        actions_files.toast = toast
        shutil.rmtree(nas, True)


@step
def support_menteur(win):
    """Déplacer vers une fausse clé USB : relue, elle n'a pas tout gardé. Aucun original ne part, la fenêtre de progression
    disait ce qu'elle faisait, une seule alerte explique tout, et Ctrl+Z retire les copies. Une bonne clé : rien de tout ça."""
    from odysseus.backend import archive, fsinfo
    if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(D).st_dev:
        print("- pas de second disque : étape sautée")
        return
    base, key = tempfile.mkdtemp(dir=D, prefix="menteur "), tempfile.mkdtemp(dir="/dev/shm")
    names, real, run, jobs = ["a.jpg", "b.jpg", "c.jpg"], (fsinfo.may_lie, fsinfo.straight), win._run, []
    for n in names:
        with open(os.path.join(base, n), "wb") as f:
            f.write(os.urandom(9 << 20))

    def zeros(path):
        with tempfile.TemporaryFile() as f:
            f.truncate(os.path.getsize(path))
            return os.dup(f.fileno())
    fsinfo.may_lie = lambda path: path.startswith(key)
    win._run = lambda *a_, **k: jobs.append(run(*a_, **k))
    try:
        for liar in (True, False):
            fsinfo.straight = lambda path: zeros(path) if liar and path.endswith("/b.jpg") else real[1](path)
            before, size, said = Gtk.Window.list_toplevels(), len(win.undo_stack), []
            win.run_transfer([os.path.join(base, n) for n in names], key, move=True)
            jobs[-1].subscribe(lambda j: said.append(j.status))
            yield wait_jobs()
            yield pump(0.5)
            alerts = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
            told = [(w.get_heading(), w.get_body()) for w in alerts]
            check(any(x.endswith(tr("Tout est relu sur le support avant de retirer les originaux")) for x in said),
                  f"support relu, et la fenêtre de progression le dit ({said[-3:]})")
            check(sorted(os.listdir(base)) == (names if liar else []) and sorted(os.listdir(key)) == names,
                  f"{'fausse' if liar else 'bonne'} clé : originaux {'gardés' if liar else 'partis'} ({os.listdir(base)})")
            check(len(win.undo_stack) == size + 1, "une entrée d'annulation")
            if liar:
                check(len(told) == 1 and told[0][0] == tr("« {0} » ne garde pas ce qu'on lui confie").format(
                    os.path.basename(fsinfo.mount_point(key))) and told[0][1].count("b.jpg") == 1,
                    f"fausse clé : une alerte claire ({told})")
                for w in alerts:
                    w.close()
                win.activate_action("win.undo", None)
                yield wait_jobs()
                yield Wait(5, until=lambda: [w for w in Gtk.Window.list_toplevels()        # pas de corbeille là-bas
                                             if w not in before and isinstance(w, Adw.MessageDialog) and not w.response("delete")])
                yield Wait(5, until=lambda: not os.listdir(key))
                check(sorted(os.listdir(base)) == names and not os.listdir(key),
                      f"fausse clé : Ctrl+Z retire les copies ({os.listdir(key)})")
            else:
                check(not told, f"bonne clé : aucune alerte ({told})")
        # un outil, sans rien à supprimer après : elle est démasquée quand même
        fsinfo.straight = zeros
        before = Gtk.Window.list_toplevels()
        win.run_tool("compress", "Archive", lambda j: archive.create(j, [os.path.join(key, n) for n in names], key + "/x.7z",
                                                                     archive.CreateOptions(fmt="7z", level=1)), lambda j: None)
        yield wait_jobs()
        yield pump(0.5)
        alerts = [w for w in Gtk.Window.list_toplevels() if w not in before and isinstance(w, Adw.MessageDialog)]
        check([w.get_heading() for w in alerts] == [tr("« {0} » ne garde pas ce qu'on lui confie").format(
            os.path.basename(fsinfo.mount_point(key)))], f"fausse clé : une archive la démasque aussi ({len(alerts)})")
        for w in alerts:
            w.close()
    finally:
        fsinfo.may_lie, fsinfo.straight = real
        del win._run
        shutil.rmtree(key, ignore_errors=True)
    yield pump(0.3)


@step
def operation_interrompue(win):
    """Odysseus tué net au milieu d'une copie, puis d'un renommage : au démarrage suivant, le morceau inachevé est à la
    corbeille, le fichier a retrouvé son nom, et c'est dit. Une opération qui dure : ni veille, ni fermeture de session."""
    from odysseus.backend import unfinished
    d = os.path.join(TMP, "home", "Interrompu")
    os.makedirs(os.path.join(d, "arrivée"))
    for name in ("film.mkv", "Photo.JPG"):
        with open(os.path.join(d, name), "wb") as f:
            f.write(os.urandom(20 << 20))
    die = ("import os, signal, sys\n"
           f"sys.path.insert(0, {ROOT!r})\n"
           "from odysseus.backend import fileops\n"
           "from odysseus.backend.engine import Job\n"
           "def die(*a, **k):\n    os.kill(os.getpid(), signal.SIGKILL)\n")
    copy = ("fileops._Copier.tick = lambda self, force=False: self.done > (8 << 20) and die()\n"
            f"Job('t', lambda j: fileops.transfer(j, [{d + '/film.mkv'!r}], {d + '/arrivée'!r}, None)).run_sync()\n")
    rename = ("real = fileops._rename_new\n"
              "fileops._rename_new = lambda a, b: die() if 'casse' in a else real(a, b)\n"
              f"fileops.rename({d + '/Photo.JPG'!r}, 'photo.jpg')\n")
    for what in (copy, rename):
        subprocess.run([sys.executable, "-c", die + what], capture_output=True, timeout=60)
    left = [n for root, _dirs, names in os.walk(d) for n in names if "odysseus-" in n]
    check(len(left) == 2 and not os.path.exists(os.path.join(d, "Photo.JPG")),
          f"interrompu : un morceau et un fichier de l'utilisateur sous un nom caché ({left})")
    titles, real_add = [], win.toast_overlay.add_toast
    win.toast_overlay.add_toast = lambda t: (titles.append(t.get_title()), t.set_timeout(1), real_add(t))
    held, real = [], (app.inhibit, app.uninhibit)
    app.inhibit = lambda _w, flags, why: held.append((flags, why)) or 7
    app.uninhibit = held.append
    gate = threading.Event()
    try:
        win.pane.open(d)
        app._tidy()
        yield Wait(10, until=lambda: len(titles) == 2)
        check(titles == [tr("Opération interrompue au milieu : vérifiez « {0} »").format("Photo.JPG"),
                         tr("Opération interrompue : le morceau inachevé de « {0} » est à la corbeille").format("film.mkv")],
              f"interrompu : rangé, et dit ({titles})")
        check(sorted(os.listdir(d)) == ["Photo.JPG", "arrivée", "film.mkv"] and not os.listdir(d + "/arrivée"),
              f"interrompu : plus rien de caché, le fichier a retrouvé son nom ({os.listdir(d)})")
        piece = os.path.join(os.environ["XDG_DATA_HOME"], "Trash", "files", tr("{0} (inachevé)").format("film") + ".mkv")
        check(os.path.isfile(piece) and 0 < os.path.getsize(piece) < 20 << 20, "interrompu : son morceau est à la corbeille")
        books = os.listdir(unfinished.FOLDER) if os.path.isdir(unfinished.FOLDER) else []
        check(not books, f"interrompu : carnet vide ({books}, {[n.line for n in unfinished._notes.values()]})")
        manager.submit("courte", lambda j: None)
        yield Wait(1.4)
        check(not held, "une opération courte ne retient pas la session")
        manager.submit("longue", lambda j: gate.wait(20))
        yield Wait(5, until=lambda: held)
        flags = Gtk.ApplicationInhibitFlags
        check(held == [(flags.LOGOUT | flags.SUSPEND, tr("Des opérations sont en cours"))],
              f"une opération qui dure retient la veille et la session ({held})")
        gate.set()
        yield wait_jobs()
        yield Wait(3, until=lambda: len(held) == 2)
        check(held[1:] == [7], "opération finie : la session n'est plus retenue")
    finally:
        gate.set()
        win.toast_overlay.add_toast = real_add
        app.inhibit, app.uninhibit = real
        win.pane.open(D)
        yield Wait(5, until=lambda: not win.pane.model.loading)
        shutil.rmtree(d, ignore_errors=True)


@step
def colonnes_tri(win):
    """Vue en colonnes : chaque colonne suit le tri de son propre dossier (folder_sort) puis le défaut
    des Préférences (« duration » retombant sur « name »), le menu « Trier » agit sur la colonne active
    et reflète son état, et changer le tri conserve la sélection de chaque colonne sans fermer les
    colonnes à droite."""
    from odysseus.backend import folder_sort
    from odysseus.ui.window import MainWindow
    base = os.path.join(TMP, "col-tri")
    sub_a = os.path.join(base, "alpha")
    sub_z = os.path.join(base, "zoulou")
    sub_in = os.path.join(sub_a, "dedans")
    os.makedirs(sub_in, exist_ok=True)
    os.makedirs(sub_z, exist_ok=True)
    petit = os.path.join(base, "petit.txt")
    grand = os.path.join(base, "grand.txt")
    with open(petit, "wb") as f:
        f.write(b"x" * 10)
    with open(grand, "wb") as f:
        f.write(b"x" * 5000)
    os.utime(petit, (1_700_000_100, 1_700_000_100))
    os.utime(grand, (1_700_000_900, 1_700_000_900))
    lourd = os.path.join(sub_a, "a_lourd.bin")
    leger = os.path.join(sub_a, "b_leger.txt")
    with open(lourd, "wb") as f:
        f.write(b"x" * 8000)
    with open(leger, "wb") as f:
        f.write(b"x" * 20)
    for idx, n in enumerate(("un.ogg", "deux.ogg")):
        p_z = os.path.join(sub_z, n)
        open(p_z, "w").close()
        os.utime(p_z, (1_700_000_300 + idx, 1_700_000_300 + idx))
    os.utime(sub_z, (1_700_000_200, 1_700_000_200))
    os.utime(sub_a, (1_700_000_800, 1_700_000_800))

    folder_sort.save(base, "size", True)
    folder_sort.save(sub_z, "duration", True)
    w2 = MainWindow(win.get_application(), sub_a)
    w2.present()
    yield pump(0.4)
    try:
        p = w2.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: (p.miller is not None and len(p.miller.columns) >= 2
                                     and all(not c.model.loading for c in p.miller.columns)
                                     and len(p.miller.columns[-1].model.items) == 3))
        yield pump(0.2)
        col_base = p.miller.columns[-2]
        col_alpha = p.miller.columns[-1]
        cols_n = len(p.miller.columns)
        act_by = w2.lookup_action("sort-by")
        act_rev = w2.lookup_action("sort-reverse")
        menu_state = lambda: (act_by.get_state().get_string(), act_rev.get_state().get_boolean())

        # 1. Chaque colonne suit le tri de son dossier, sinon le défaut ; le menu montre la colonne active.
        check([r.name for r in col_base.model.items] == ["zoulou", "alpha", "grand.txt", "petit.txt"]
              and [r.name for r in col_alpha.model.items] == ["dedans", "a_lourd.bin", "b_leger.txt"]
              and menu_state() == ("name", False),
              f"colonnes : tri propre à chaque colonne dès l'ouverture ({[r.name for r in col_base.model.items]})")

        # 2. Changer de colonne active met à jour l'état du menu « Trier ».
        col_alpha.model.select_names(["a_lourd.bin", "b_leger.txt"])
        p.miller.focus_previous(col_alpha)
        yield pump(0.2)
        check(p.miller.active_column is col_base and menu_state() == ("size", True),
              f"colonnes : ← met le menu « Trier » à l'état de la colonne active ({menu_state()})")

        # 3. Trier la colonne parente active ne ferme pas les colonnes à droite et garde toutes les sélections.
        w2.activate_action("win.sort-by", GLib.Variant.new_string("date"))
        w2.activate_action("win.sort-reverse", None)
        yield pump(0.2)
        check(folder_sort.get(base) == ("date", False) and folder_sort.get(sub_a) is None
              and menu_state() == ("date", False)
              and [r.name for r in col_base.model.items] == ["zoulou", "alpha", "petit.txt", "grand.txt"]
              and [r.name for r in col_base.selected_recs()] == ["alpha"]
              and len(p.miller.columns) == cols_n and p.miller.columns[-1] is col_alpha
              and [r.name for r in col_alpha.selected_recs()] == ["a_lourd.bin", "b_leger.txt"],
              f"colonnes : trier un parent garde sa sélection et les colonnes à droite ({[r.name for r in col_base.model.items]})")

        # 4. Réglages par défaut (sort_key, folders_first) suivis en direct par les colonnes sans tri propre.
        p.miller.set_focused(col_alpha)
        settings["sort_key"] = "size"
        yield pump(0.2)
        by_size_ok = ([r.name for r in col_alpha.model.items] == ["dedans", "b_leger.txt", "a_lourd.bin"]
                      and [r.name for r in col_alpha.selected_recs()] == ["b_leger.txt", "a_lourd.bin"]
                      and col_base.model.sort_key == "date" and menu_state() == ("size", False))
        settings["sort_key"] = "name"
        settings["folders_first"] = False
        yield pump(0.2)
        check(by_size_ok
              and [r.name for r in col_alpha.model.items] == ["a_lourd.bin", "b_leger.txt", "dedans"]
              and [r.name for r in col_base.model.items] == ["petit.txt", "zoulou", "alpha", "grand.txt"]
              and len(p.miller.columns) == cols_n and p.miller.columns[-1] is col_alpha
              and [r.name for r in col_base.selected_recs()] == ["alpha"],
              f"colonnes : tri par défaut et dossiers en premier suivis en direct ({[r.name for r in col_alpha.model.items]})")
        settings["folders_first"] = True
        yield pump(0.2)

        # 5. Surveillance (date modifiée dans le parent trié par date) : pas de fermeture des colonnes enfants.
        os.utime(sub_z, (1_700_001_500, 1_700_001_500))
        yield Wait(5, until=lambda: [r.name for r in col_base.model.items[:2]] == ["alpha", "zoulou"])
        check(len(p.miller.columns) == cols_n and p.miller.active_column is col_alpha
              and [r.name for r in col_alpha.selected_recs()] == ["a_lourd.bin", "b_leger.txt"],
              "colonnes : mise à jour de date dans un parent trié par date sans fermer l'enfant")

        # 6. « duration » retombe sur « name » en colonnes sans écraser le choix enregistré pour la vue liste.
        col_base.select_name("zoulou")
        yield Wait(5, until=lambda: p.miller.columns[-1].path == sub_z and not p.miller.columns[-1].model.loading)
        col_z = p.miller.columns[-1]
        p.miller.set_focused(col_z)
        yield pump(0.2)
        check(col_z.model.sort_key == "name" and col_z.model.sort_reverse and menu_state() == ("name", True)
              and [r.name for r in col_z.model.items] == ["un.ogg", "deux.ogg"]
              and folder_sort.get(sub_z) == ("duration", True),
              f"colonnes : « duration » retombe sur le nom en gardant l'ordre inverse ({menu_state()})")
        p.set_view_mode("list", save=False)
        yield Wait(5, until=lambda: not p.model.loading)
        check(p.model.sort_key == "duration" and p.model.sort_reverse,
              f"colonnes → liste : le tri « duration » du dossier est retrouvé ({p.current_sort()})")
    finally:
        settings["folders_first"] = True
        settings["sort_key"] = "name"
        settings["sort_reverse"] = False
        w2.close()
        yield pump(0.3)
        shutil.rmtree(base, ignore_errors=True)


@step
def colonnes_frappe_apercu(win):
    """Vue en colonnes : réglage « taper pour aller au fichier » (type_ahead) et défilement dans
    l'aperçu rapide Sushi (↑ / ↓ dans la colonne active, sans descendre d'un niveau sur un dossier)."""
    from odysseus import features as feat
    from odysseus.ui import sushi
    from odysseus.ui.window import MainWindow
    base = os.path.join(TMP, "col-frappe-apercu")
    sub_a = os.path.join(base, "alpha")
    sub_z = os.path.join(base, "zoulou")
    os.makedirs(sub_a, exist_ok=True)
    os.makedirs(sub_z, exist_ok=True)
    open(os.path.join(sub_a, "dedans.txt"), "w").close()
    open(os.path.join(sub_z, "autre.txt"), "w").close()
    for n in ("b_un.txt", "c_deux.txt"):
        open(os.path.join(base, n), "w").close()

    w2 = MainWindow(win.get_application(), base)
    w2.present()
    yield pump(0.4)
    try:
        p = w2.pane
        p.set_view_mode("columns", save=False)
        yield Wait(5, until=lambda: (p.miller is not None and p.miller.columns
                                     and all(not c.model.loading for c in p.miller.columns)
                                     and len(p.miller.columns[-1].model.items) == 4))
        yield pump(0.2)
        col = p.miller.columns[-1]
        cols_n = len(p.miller.columns)

        # 1. type_ahead dans la colonne active : sélection, erreur sans correspondance, Retour arrière, Échap,
        # puis changement de colonne active qui remet la frappe à zéro.
        settings["type_ahead"] = True
        p.focus_view()
        yield pump(0.1)
        check(w2._on_type_ahead(None, ord("c"), 0, 0) and w2._on_type_ahead(None, ord("_"), 0, 0),
              "colonnes : frappe prise par type_ahead")
        yield pump(0.1)
        check([r.name for r in p.selected_recs()] == ["c_deux.txt"]
              and p.type_ahead_label.get_visible() and p.type_ahead_label.get_label() == "c_"
              and not p.type_ahead_label.has_css_class("error") and len(col.model.items) == 4,
              f"colonnes : taper « c_ » sélectionne c_deux.txt dans la colonne active ({[r.name for r in p.selected_recs()]})")
        w2._on_type_ahead(None, ord("x"), 0, 0)
        check(p.type_ahead_label.has_css_class("error") and [r.name for r in p.selected_recs()] == ["c_deux.txt"],
              "colonnes : aucune correspondance signalée sans perdre la sélection")
        w2._on_type_ahead(None, Gdk.KEY_BackSpace, 0, 0)
        check(not p.type_ahead_label.has_css_class("error") and p.type_ahead_label.get_label() == "c_",
              "colonnes : Retour arrière corrige la frappe")
        w2._on_type_ahead(None, Gdk.KEY_Escape, 0, 0)
        check(not p.type_ahead_active and not p.type_ahead_label.get_visible(),
              "colonnes : Échap annule la frappe")

        w2._on_type_ahead(None, ord("a"), 0, 0)
        w2._on_type_ahead(None, ord("l"), 0, 0)
        yield Wait(5, until=lambda: len(p.miller.columns) == cols_n + 1 and not p.miller.columns[-1].model.loading)
        check([r.name for r in p.selected_recs()] == ["alpha"] and p.miller.active_column is col,
              "colonnes : taper le nom d'un dossier ouvre sa sous-colonne sans changer de colonne active")
        p.miller.focus_next(col)
        yield pump(0.1)
        check(not p.type_ahead_active and p.miller.active_column is p.miller.columns[-1],
              "colonnes : passer à la colonne suivante remet la frappe à zéro")
        w2._on_type_ahead(None, ord("d"), 0, 0)
        yield pump(0.1)
        check([r.name for r in p.selected_recs()] == ["dedans.txt"],
              f"colonnes : frappe fraîche dans la nouvelle colonne active ({[r.name for r in p.selected_recs()]})")
        w2._on_type_ahead(None, Gdk.KEY_Escape, 0, 0)
        p.miller.focus_previous(p.miller.columns[-1])
        yield pump(0.1)
        settings["type_ahead"] = False

        # Coller dans une sous-colonne un fichier du dossier de départ : le modèle caché du panneau le connaît, à un
        # rang qui n'est pas le sien ici. La colonne active ne doit ni défiler ni changer de ligne au clavier.
        sub = p.miller.columns[-1]
        p.miller.focus_next(col)
        yield pump(0.2)
        moved = []
        sub.scroll_to = lambda i: moved.append(i)
        check(p.model.find_name("b_un.txt") >= 0 and p.miller.active_column is sub, "colonnes : modèle caché ailleurs")
        p.select_names(["b_un.txt"])
        yield pump(0.2)
        check(not moved, f"colonnes : un rang du modèle caché ne déplace pas la colonne active ({moved})")
        del sub.scroll_to
        p.miller.focus_previous(sub)
        yield pump(0.1)

        # 2. Aperçu rapide (Espace → Sushi) : ↑ / ↓ parcourent la colonne active ; tomber sur un dossier ouvre
        # sa colonne à droite mais garde la colonne active pour que le pas suivant continue au même niveau.
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            print("- pas de bus de session : étape Sushi en colonnes sautée")
            return
        marker = os.path.join(TMP, "org.gnome.NautilusPreviewer.columns.service")
        open(marker, "w").close()
        saved_lib = feat.LIBS["lib:sushi"]
        feat.LIBS["lib:sushi"] = marker
        journal = os.path.join(TMP, "sushi-columns.log")
        fake = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "fake_sushi.py"), journal])
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        has_owner = lambda: bus.call_sync(  # noqa: E731
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
            GLib.Variant("(s)", ("org.gnome.NautilusPreviewer",)), GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE, -1, None).unpack()[0]
        uri = lambda n: Gio.File.new_for_path(os.path.join(base, n)).get_uri()  # noqa: E731
        lines = lambda: [line for line in (open(journal).read().splitlines() if os.path.exists(journal) else [])  # noqa: E731
                         if not line.startswith("get ")]
        try:
            yield Wait(5, until=has_owner)
            sushi.previewer._visible = False
            col.select_name("b_un.txt")
            p.focus_view()
            yield pump(0.2)
            w2.present()
            check(w2._on_type_ahead(None, Gdk.KEY_space, 0, 0), "colonnes : Espace ouvre l'aperçu rapide")
            yield Wait(5, until=lambda: len(lines()) >= 1)
            check(lines()[:1] == [f"show {uri('b_un.txt')} x11 1"],
                  f"colonnes : Sushi ouvert sur b_un.txt ({lines()})")

            # ↑ depuis b_un.txt → tombe sur le dossier « zoulou » (ordre : alpha, zoulou, b_un.txt, c_deux.txt).
            sushi.previewer.proxy.call_sync("Arrow", GLib.Variant("(u)", (int(Gtk.DirectionType.UP),)),
                                            Gio.DBusCallFlags.NONE, -1, None)
            yield Wait(5, until=lambda: len(lines()) >= 2 and len(p.miller.columns) == cols_n + 1
                       and not p.miller.columns[-1].model.loading)
            check([r.name for r in p.selected_recs()] == ["zoulou"]
                  and p.miller.active_column is col
                  and p.miller.columns[-1].path == sub_z
                  and lines()[1:2] == [f"show {uri('zoulou')} x11 0"],
                  f"colonnes : ↑ dans Sushi sur un dossier ouvre sa sous-colonne sans changer de colonne active ({lines()})")

            # ↑ encore → remonte à « alpha » dans la même colonne (au lieu de sauter dans « zoulou »), puis ↓ deux fois → b_un.txt.
            sushi.previewer.proxy.call_sync("Arrow", GLib.Variant("(u)", (int(Gtk.DirectionType.UP),)),
                                            Gio.DBusCallFlags.NONE, -1, None)
            yield Wait(5, until=lambda: len(lines()) >= 3 and p.miller.columns[-1].path == sub_a)
            check([r.name for r in p.selected_recs()] == ["alpha"] and p.miller.active_column is col
                  and lines()[2:3] == [f"show {uri('alpha')} x11 0"],
                  f"colonnes : pas suivant dans Sushi reste dans la même colonne ({[r.name for r in p.selected_recs()]})")

            for _ in range(2):
                sushi.previewer.proxy.call_sync("Arrow", GLib.Variant("(u)", (int(Gtk.DirectionType.DOWN),)),
                                                Gio.DBusCallFlags.NONE, -1, None)
                yield pump(0.2)
            yield Wait(5, until=lambda: len(lines()) >= 5)
            check([r.name for r in p.selected_recs()] == ["b_un.txt"]
                  and len(p.miller.columns) == cols_n and p.miller.active_column is col
                  and lines()[4:5] == [f"show {uri('b_un.txt')} x11 0"],
                  f"colonnes : ↓ dans Sushi referme la sous-colonne et continue sur les fichiers ({lines()[3:]})")

            w2._on_type_ahead(None, Gdk.KEY_space, 0, 0)
            yield Wait(3, until=lambda: len(lines()) >= 6)
        finally:
            fake.terminate()
            feat.LIBS["lib:sushi"] = saved_lib
    finally:
        settings["type_ahead"] = False
        w2.close()
        yield pump(0.3)
        shutil.rmtree(base, ignore_errors=True)


def on_window(_a, w):
    if not log:
        log.append("start")
        GLib.timeout_add(500, run_all, w)


app.connect("window-added", on_window)
app.run([sys.argv[0], D])
for program in filter(None, (DOCK, GVFSD)):
    program.terminate()
shutil.rmtree(TMP, ignore_errors=True)
sys.stderr.flush()
time.sleep(0.2)                 # le fil de relecture finit de lire la sortie d'erreur
for line in CRITICALS:
    errors.append("ÉCHEC : avertissement critique de GTK / GLib : " + line)
print("\n".join(errors) if errors else "\nAucune erreur.")
sys.exit(1 if errors else 0)
