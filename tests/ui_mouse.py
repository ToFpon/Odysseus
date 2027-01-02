"""Boutons latéraux de la souris avec de vrais clics X11 (xdotool), sous xvfb :

    xvfb-run -a -s "-screen 0 1600x1000x24" python3 tests/ui_mouse.py

Vérifie la navigation (8 = précédent, 9 = suivant), l'absence d'avertissement GTK
« Broken accounting of active state » et que les clics gauche et le clavier marchent ensuite.
"""
import os
import shutil
import subprocess
import sys
import tempfile

if not shutil.which("xdotool"):
    print("xdotool absent : test ignoré.")
    sys.exit(0)

PLAYER_LOG = ""
if os.environ.get("ODYSSEUS_UI_MOUSE_CHILD") != "1":     # le sous-processus hérite de tout
    TMP = tempfile.mkdtemp()
    os.environ["HOME"] = os.path.join(TMP, "home")
    os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "home", ".config")
    os.environ["XDG_CACHE_HOME"] = os.path.join(TMP, "home", ".cache")
    os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "home", ".local", "share")
    os.makedirs(os.environ["HOME"])
    # faux lecteur vidéo : une ligne par lancement, les noms reçus dans l'ordre
    PLAYER_LOG = os.path.join(TMP, "lecteur.log")
    _apps = os.path.join(os.environ["XDG_DATA_HOME"], "applications")
    os.makedirs(_apps)
    os.makedirs(os.environ["XDG_CONFIG_HOME"])
    with open(os.path.join(TMP, "lecteur.sh"), "w") as _f:
        _f.write(f'#!/bin/sh\nfor a; do printf "%s|" "$(basename "$a")"; done >> {PLAYER_LOG}\necho >> {PLAYER_LOG}\n')
    os.chmod(os.path.join(TMP, "lecteur.sh"), 0o755)
    with open(os.path.join(_apps, "lecteur-test.desktop"), "w") as _f:
        _f.write(f"[Desktop Entry]\nType=Application\nName=Lecteur\nExec={TMP}/lecteur.sh %U\nMimeType=video/mp4;\n")
    with open(os.path.join(os.environ["XDG_CONFIG_HOME"], "mimeapps.list"), "w") as _f:
        _f.write("[Default Applications]\nvideo/mp4=lecteur-test.desktop\n")
    D = os.path.join(TMP, "data")
    for d in ("un", "deux", "vide", os.path.join("un", "cible"), "dst"):
        os.makedirs(os.path.join(D, d))
    for i in range(6):
        open(os.path.join(D, "un", f"f{i}"), "w").close()
        open(os.path.join(D, "deux", f"g{i}"), "w").close()
    os.makedirs(os.path.join(D, "taper", "Projets"))
    for n in ("Factures.ods", "fabrication.txt", "photo.jpg", "zèbre.txt", "Prix.txt"):
        open(os.path.join(D, "taper", n), "w").close()
    os.makedirs(os.path.join(D, "videos"))
    for i in range(1, 5):
        with open(os.path.join(D, "videos", f"Clip ({i}).mp4"), "wb") as _f:
            _f.write(b"\0" * (1000 * (5 - i)))

if os.environ.get("ODYSSEUS_UI_MOUSE_CHILD") != "1":
    # relancé dans un sous-processus pour lire les avertissements GTK sur stderr
    env = dict(os.environ, ODYSSEUS_UI_MOUSE_CHILD="1", ODYSSEUS_UI_MOUSE_TMP=TMP)
    r = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    broken = [line for line in r.stderr.splitlines() if "Broken accounting" in line]
    for line in broken:
        print("ÉCHEC :", line)
    if r.returncode or broken or "ÉCHEC" in r.stdout:
        if r.returncode:
            print("\n".join(r.stderr.splitlines()[-40:]))
        sys.exit(1)
    print("Aucune erreur.")
    sys.exit(0)

import faulthandler  # noqa: E402

faulthandler.enable()          # plantage natif (GTK) : la pile Python s'affiche quand même
TMP = os.environ["ODYSSEUS_UI_MOUSE_TMP"]
D = os.path.join(TMP, "data")
PLAYER_LOG = os.path.join(TMP, "lecteur.log")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
import threading  # noqa: E402
import time  # noqa: E402

from gi.repository import Graphene, GLib, Gtk  # noqa: E402

from odysseus.app import OdysseusApp  # noqa: E402

app = OdysseusApp()
failed = []


def xdo(*args):
    subprocess.run(["xdotool", *map(str, args)], check=True)


def check(cond, msg):
    print(("✓ " if cond else "ÉCHEC : ") + msg, flush=True)
    if not cond:
        failed.append(msg)


def screen_point(win, widget, x, y):
    ok, p = widget.compute_point(win, Graphene.Point().init(x, y))
    sx, sy = win.get_native().get_surface_transform()
    return int(p.x + sx), int(p.y + sy)


def label_point(win, root, name):
    def walk(w):
        if isinstance(w, Gtk.Label) and w.get_label() == name and w.get_mapped():
            return w
        c = w.get_first_child()
        while c is not None:
            r = walk(c)
            if r is not None:
                return r
            c = c.get_next_sibling()
    return screen_point(win, walk(root), 10, 8)


def drag(a, b):
    """Glisser réel, dans un fil : la boucle GTK doit traiter les mouvements au fil de l'eau."""
    def run():
        xdo("mousemove", *a)
        time.sleep(0.2)
        xdo("mousedown", 1)
        time.sleep(0.2)
        for k in range(1, 11):
            xdo("mousemove", a[0] + (b[0] - a[0]) * k // 10, a[1] + (b[1] - a[1]) * k // 10)
            time.sleep(0.05)
        time.sleep(0.3)
        xdo("mouseup", 1)
    threading.Thread(target=run, daemon=True).start()


def drag_hold(a, b, hold, c_point):
    """Glisser de a jusqu'à b, rester immobile « hold » secondes au-dessus de b, puis déposer en
    c_point() (calculé à ce moment-là : la vue a pu changer de dossier entre-temps)."""
    def run():
        xdo("mousemove", *a)
        time.sleep(0.2)
        xdo("mousedown", 1)
        time.sleep(0.2)
        for k in range(1, 11):
            xdo("mousemove", a[0] + (b[0] - a[0]) * k // 10, a[1] + (b[1] - a[1]) * k // 10)
            time.sleep(0.05)
        xdo("mousemove", b[0] + 12, b[1])         # bien entré dans la cible, puis immobile
        time.sleep(hold)
        c = c_point()
        for k in range(1, 6):
            xdo("mousemove", b[0] + (c[0] - b[0]) * k // 5, b[1] + (c[1] - b[1]) * k // 5)
            time.sleep(0.05)
        time.sleep(0.3)
        xdo("mouseup", 1)
    threading.Thread(target=run, daemon=True).start()


def _all_popovers(win):
    out = []

    def walk(w):
        if isinstance(w, Gtk.Popover):
            out.append(w)
        c = w.get_first_child()
        while c is not None:
            walk(c)
            c = c.get_next_sibling()
    walk(win)
    return out


def steps(win):
    p = win.pane
    for d in ("un", "vide", "deux"):
        p.open(os.path.join(D, d))
        yield
    for button, expected in ((8, "vide"), (8, "un"), (9, "vide"), (9, "deux"), (8, "vide"), (9, "deux")):
        xdo("mousemove", 700, 160, "click", button)
        yield
        check(os.path.basename(p.location) == expected, f"bouton {button} → {expected}")
    xdo("mousemove", 700, 160, "click", 1)
    yield
    check(len(p.selected_recs()) == 1, "clic gauche après les boutons latéraux")
    before = [r.name for r in p.selected_recs()]
    xdo("key", "Down")
    yield
    check([r.name for r in p.selected_recs()] != before, "clavier après les boutons latéraux")
    # glisser-déposer : sur un dossier, puis vers l'autre panneau
    p.open(os.path.join(D, "un"))
    yield
    drag(label_point(win, p, "f1"), label_point(win, p, "cible"))
    for _ in range(5):
        yield
    check(os.path.exists(os.path.join(D, "un", "cible", "f1")), "glisser un fichier sur un dossier")
    check(p.location == os.path.join(D, "un"), f"déposé sans s'attarder : le dossier ne s'ouvre pas ({p.location})")
    # comme Nautilus : tenir le fichier au-dessus d'un dossier l'ouvre au bout d'une demi-seconde,
    # et on dépose à l'intérieur (au milieu : la notification « déplacé — Annuler » du dépôt
    # précédent occupe encore le bas de la fenêtre et n'accepte pas de fichiers)
    cible = os.path.join(D, "un", "cible")
    drag_hold(label_point(win, p, "f3"), label_point(win, p, "cible"), 1.2,
              lambda: screen_point(win, p, p.get_width() / 2, p.get_height() / 2))
    for _ in range(6):
        yield
    check(p.location == cible and os.path.exists(os.path.join(cible, "f3")),
          f"glisser en s'attardant sur un dossier : il s'ouvre, on dépose dedans ({p.location})")
    p.open(os.path.join(D, "un"))
    yield
    check(not any(x.has_css_class("drop-hover") for x in win.all_panes()), "pas de cadre de dépôt resté affiché")
    # barre latérale : s'attarder sur « Dossier personnel » l'ouvre, on dépose dedans
    from odysseus.i18n import tr as _tr
    drag_hold(label_point(win, p, "f4"), label_point(win, win.sidebar, _tr("Dossier personnel")), 1.2,
              lambda: screen_point(win, p, p.get_width() / 2, p.get_height() / 2))
    for _ in range(6):
        yield
    home = os.environ["HOME"]
    check(p.location == home and os.path.exists(os.path.join(home, "f4")),
          f"barre latérale : s'attarder sur un emplacement l'ouvre ({p.location})")
    # réglage coupé : le dossier survolé ne s'ouvre plus, le dépôt se fait dessus
    from odysseus.settings import settings as _settings
    _settings["dnd_hover_open"] = False
    p.open(os.path.join(D, "un"))
    yield
    drag_hold(label_point(win, p, "f5"), label_point(win, p, "cible"), 1.2, lambda: label_point(win, p, "cible"))
    for _ in range(6):
        yield
    check(p.location == os.path.join(D, "un") and os.path.exists(os.path.join(cible, "f5")),
          f"réglage coupé : le dossier survolé ne s'ouvre pas ({p.location})")
    _settings["dnd_hover_open"] = True
    win.activate_action("win.dual", None)
    yield
    other = win.workspace.other(p)
    other.open(os.path.join(D, "dst"))
    yield
    drag(label_point(win, p, "f2"), screen_point(win, other, other.get_width() / 2, other.get_height() - 60))
    for _ in range(5):
        yield
    check(os.path.exists(os.path.join(D, "dst", "f2")), "glisser vers l'autre panneau")
    check(not any(x.has_css_class("drop-hover") for x in win.all_panes()), "pas de cadre resté en double panneau")

    # Touches tapées dans un champ de saisie : elles vont au texte, pas aux fichiers (GTK 4 traite les
    # raccourcis de l'application avant le widget qui a le focus)
    win.activate_action("win.dual", None)
    yield
    p = win.pane
    with open(os.path.join(D, "important.txt"), "w") as f:
        f.write("x")
    p.open(D)
    yield
    yield
    p.model.select_names(["important.txt"])
    xdo("key", "ctrl+f")
    yield
    xdo("type", "--delay", "60", "imp")
    yield
    xdo("key", "Home", "Delete")
    yield
    yield
    check(os.path.exists(os.path.join(D, "important.txt")) and win.search_entry.get_text() == "mp",
          f"Suppr dans la recherche efface un caractère, ne jette pas le fichier ({win.search_entry.get_text()!r})")
    xdo("key", "End", "BackSpace")
    yield
    check(p.location == D and win.search_entry.get_text() == "m", "Retour arrière dans la recherche efface, ne navigue pas")
    xdo("key", "Escape")
    yield
    xdo("key", "ctrl+l")
    yield
    xdo("type", "--delay", "60", "/usr/share")
    yield
    xdo("key", "Return")
    yield
    yield
    check(p.location == "/usr/share", f"Ctrl+L puis « /usr/share » au clavier ({p.location})")
    # clic gauche dans une zone vide : plus rien de sélectionné (comme Nautilus), en liste et en grille
    p.open(os.path.join(D, "taper"))
    yield
    yield
    for mode in ("list", "grid"):
        win.activate_action("win.view-mode", GLib.Variant.new_string(mode))
        yield
        yield
        x, y = label_point(win, p, "photo.jpg")
        xdo("mousemove", x, y, "click", 1)
        yield
        had = [r.name for r in p.selected_recs()]
        ex, ey = screen_point(win, p, p.get_width() / 2, p.get_height() - 80)
        xdo("mousemove", ex, ey, "click", 1)
        yield
        check(had == ["photo.jpg"] and not p.selected_recs(),
              f"{mode} : clic dans le vide, plus rien de sélectionné ({had} → {[r.name for r in p.selected_recs()]})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield

    # taper pour aller au fichier (réglage) : la liste reste entière, l'élément est sélectionné
    from odysseus.settings import settings as _st
    p.open(os.path.join(D, "taper"))
    yield
    yield
    x, y = label_point(win, p, "photo.jpg")
    xdo("mousemove", x, y, "click", 1)
    yield
    xdo("type", "--delay", "80", "p")
    yield
    check(win.search_bar.get_search_mode(), "réglage coupé : taper ouvre la recherche (comme Nautilus)")
    # comme Nautilus : flèche bas dans le champ → la liste prend le focus, puis les flèches y naviguent
    xdo("key", "Down")
    yield
    first = [r.name for r in p.selected_recs()]
    xdo("key", "Down")
    yield
    after = [r.name for r in p.selected_recs()]
    focus = win.get_focus()
    order = [r.name for r in p.model.items]
    check(first == ["Projets"] and after == [order[order.index("Projets") + 1]] and focus is not None
          and not isinstance(focus, Gtk.Editable) and focus.is_ancestor(p),
          f"recherche : flèche bas passe dans la liste, puis navigue ({first} → {after})")
    xdo("key", "Escape")
    yield
    win.search_bar.set_search_mode(False)
    yield
    _st["type_ahead"] = True
    xdo("mousemove", x, y, "click", 1)
    yield
    sel = lambda: [r.name for r in p.selected_recs()]
    xdo("type", "--delay", "80", "pro")
    yield
    check(sel() == ["Projets"] and not win.search_bar.get_search_mode() and len(p.model.items) == 6
          and p.type_ahead_label.get_visible() and p.type_ahead_label.get_label() == "pro",
          f"taper « pro » : Projets sélectionné, liste entière, pas de recherche ({sel()}, {len(p.model.items)})")
    xdo("key", "BackSpace", "BackSpace")
    yield
    check(p.type_ahead_label.get_label() == "p" and sel() == ["Projets"] and p.location == os.path.join(D, "taper"),
          f"Retour arrière corrige la frappe, sans revenir en arrière ({p.type_ahead_label.get_label()!r}, {p.location})")
    yield                                   # plus d'une seconde sans frappe (deux pas de 0,7 s)
    yield
    check(not p.type_ahead_active and not p.type_ahead_label.get_visible(), "une pause : la frappe repart de zéro")
    xdo("type", "--delay", "80", "ze")
    yield
    check(sel() == ["zèbre.txt"], f"« ze » trouve « zèbre » (accents ignorés) ({sel()})")
    xdo("key", "Escape")
    yield
    check(not p.type_ahead_active and not p.type_ahead_label.get_visible(), "Échap annule la frappe")
    xdo("type", "--delay", "80", "pr")
    yield
    xdo("key", "Return")
    yield
    yield
    check(p.location == os.path.join(D, "taper", "Projets"), f"Entrée ouvre l'élément trouvé ({p.location})")
    # puis les flèches partent de l'élément trouvé (comme l'Explorateur Windows, Nemo)
    p.open(os.path.join(D, "taper"))
    yield
    yield
    x, y = label_point(win, p, "photo.jpg")
    xdo("mousemove", x, y, "click", 1)
    yield
    xdo("type", "--delay", "80", "fa")
    yield
    names = [r.name for r in p.model.items]
    found = sel()
    xdo("key", "Down")
    yield
    want = names[names.index(found[0]) + 1] if found else None
    check(found and sel() == [want] and not win.search_bar.get_search_mode(),
          f"« fa » puis flèche bas : l'élément suivant ({found} → {sel()}), sans champ de recherche")
    # « / » ouvert par un clic dans Autres emplacements : le focus restait sur la ligne cliquée
    # (invisible), Entrée la réactivait au lieu d'ouvrir l'élément trouvé
    from odysseus.ui.pane import OTHER_URI
    p.open(OTHER_URI)
    yield
    yield
    x, y = label_point(win, p, GLib.get_os_info("NAME") or "/")
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    xdo("type", "--delay", "80", "u")
    yield
    xdo("key", "Return")
    yield
    yield
    check(p.location == "/usr", f"« / » depuis Autres emplacements, « u » puis Entrée : /usr ({p.location})")
    # même chose quand la vue n'a pas pu prendre le focus à l'ouverture (dossier lent à lire) :
    # la frappe le lui donne
    saved_focus = type(p)._focus_from_page
    type(p)._focus_from_page = lambda self: None
    p.open(OTHER_URI)
    yield
    yield
    x, y = label_point(win, p, GLib.get_os_info("NAME") or "/")
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    xdo("type", "--delay", "80", "u")
    yield
    xdo("key", "Return")
    yield
    yield
    type(p)._focus_from_page = saved_focus
    check(p.location == "/usr", f"idem sans focus donné à l'ouverture : /usr ({p.location})")
    p.open(os.path.join(D, "taper"))
    yield
    yield
    x, y = label_point(win, p, "photo.jpg")
    xdo("mousemove", x, y, "click", 1)
    yield
    xdo("type", "--delay", "80", "/")
    yield
    check(win.pathbar.stack.get_visible_child_name() == "entry" and not p.type_ahead_active,
          "« / » ouvre toujours la saisie d'un emplacement")
    xdo("key", "Escape")
    yield
    _st["type_ahead"] = False

    # renommage multiple au clavier : F2, Retour arrière efface la balise d'un bloc, Entrée renomme
    multi = os.path.join(D, "multi-clavier")
    os.makedirs(multi)
    for n in ("b.txt", "a.txt", "c.txt"):
        open(os.path.join(multi, n), "w").close()
    p.open(multi)
    yield
    yield
    x, y = label_point(win, p, "a.txt")
    xdo("mousemove", x, y, "click", 1)
    yield
    xdo("key", "ctrl+a")
    yield
    xdo("key", "F2")
    yield
    yield
    xdo("key", "End", "BackSpace")
    yield
    xdo("type", "--delay", "60", "Note ")
    yield
    dlg = [w for w in Gtk.Window.list_toplevels() if type(w).__name__ == "BatchRenameDialog" and w.get_visible()]
    text = dlg[0].name_entry.get_text() if dlg else None
    check(text == "Note ", f"F2 sur plusieurs fichiers, Retour arrière efface la balise d'un bloc ({text!r})")
    if dlg:
        dlg[0].activate_action("rename.tag-num1", None)
        yield
        xdo("key", "Return")
        yield
        yield
        yield
    names = sorted(os.listdir(multi))
    check(names == ["Note 1.txt", "Note 2.txt", "Note 3.txt"], f"Entrée renomme ({names})")

    # suggestions sous le champ, comme Nautilus : sous-dossiers qui commencent par le texte tapé
    bar = win.pathbar
    xdo("key", "ctrl+l")
    yield
    xdo("type", "--delay", "60", "/usr/share/a")
    yield
    rows = []
    r = bar.suggest_list.get_first_child()
    while r is not None:
        rows.append(r.path)
        r = r.get_next_sibling()
    want = sorted((e.name for e in os.scandir("/usr/share") if e.name.startswith("a") and e.is_dir()),
                  key=lambda n: GLib.utf8_collate_key_for_filename(n, -1))[:bar.MAX_SUGGESTIONS]
    check(bar.suggest.get_visible() and rows == ["/usr/share/" + n + "/" for n in want],
          f"barre de chemin : suggestions des sous-dossiers ({[os.path.basename(x[:-1]) for x in rows]})")
    xdo("key", "Escape")
    yield
    check(not bar.suggest.get_visible() and bar.stack.get_visible_child_name() == "entry",
          "Échap ferme d'abord la liste, la saisie continue")
    xdo("type", "--delay", "60", "l")
    yield
    xdo("key", "Down", "Return")
    yield
    yield
    first = sorted((e.name for e in os.scandir("/usr/share") if e.name.startswith("al") and e.is_dir()),
                   key=lambda n: GLib.utf8_collate_key_for_filename(n, -1))[0]
    check(p.location == "/usr/share/" + first and not bar.suggest.get_visible(),
          f"flèche bas puis Entrée : on va dans la suggestion ({p.location})")
    # AZERTY (Tof) et QWERTZ : « / » et « ~ » se tapent avec Maj / AltGr, le raccourci se déclenchait
    for layout in ("fr", "de"):
        if subprocess.run(["setxkbmap", layout], capture_output=True).returncode != 0:
            print(f"- disposition {layout} indisponible : sautée")
            continue
        p.open(D)
        yield
        xdo("key", "ctrl+l")
        yield
        xdo("type", "--delay", "60", "/usr/share/doc")
        yield
        xdo("key", "Return")
        yield
        yield
        check(p.location == "/usr/share/doc", f"[{layout}] Ctrl+L puis « /usr/share/doc » ({p.location})")
        p.open(D)
        yield
        xdo("key", "ctrl+f")
        yield
        xdo("type", "--delay", "60", "i/m~p")
        yield
        yield
        check(win.search_entry.get_text() == "i/m~p" and p.location == D,
              f"[{layout}] « / » et « ~ » tapés dans la recherche ({win.search_entry.get_text()!r})")
        xdo("key", "Escape")
        yield
        # Ctrl+1 / 2 / 3 (vues) : sur AZERTY, la touche « 1 » sans Maj donne « & »
        digits = ("ampersand", "eacute", "quotedbl") if layout == "fr" else ("1", "2", "3")
        p.view.grab_focus() if hasattr(p, "view") else p.active_view.grab_focus()
        for key, mode in zip(digits[::-1], ("columns", "grid", "list")):
            xdo("key", "ctrl+" + key)
            yield
            yield
            check(p.view_mode == mode, f"[{layout}] Ctrl+{key} : vue {mode} ({p.view_mode})")
        xdo("key", "F9")
        yield
        yield
        check(p.view_mode == "columns", f"[{layout}] F9 : vue en colonnes ({p.view_mode})")
        xdo("key", "F9")
        yield
        yield
        check(p.view_mode == "list", f"[{layout}] F9 encore : retour à la liste ({p.view_mode})")
    # tchèque : « é » est la touche 0 → Ctrl+é remet le zoom, il ne passe PAS en grille
    if subprocess.run(["setxkbmap", "cz"], capture_output=True).returncode == 0:
        p.open(D)
        yield
        p.active_view.grab_focus()
        xdo("key", "ctrl+eacute")
        yield
        yield
        check(p.view_mode == "list", f"[cz] Ctrl+é (touche 0) : vue inchangée ({p.view_mode})")
    subprocess.run(["setxkbmap", "us"], capture_output=True)
    # Ctrl + molette : zoom de la liste puis de la grille, comme Nautilus ; sans Ctrl, ça défile
    from odysseus.settings import settings
    p.open(D)
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield
    x, y = screen_point(win, p.list_view, 200, 120)
    before = settings["list_zoom"]
    xdo("mousemove", x, y, "keydown", "ctrl", "click", 4, "keyup", "ctrl")
    yield
    check(settings["list_zoom"] != before, f"Ctrl+molette agrandit la liste ({before} → {settings['list_zoom']})")
    xdo("keydown", "ctrl", "click", 5, "keyup", "ctrl")
    yield
    check(settings["list_zoom"] == before, f"Ctrl+molette réduit la liste ({settings['list_zoom']})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("grid"))
    yield
    yield
    before = settings["grid_zoom"]
    x, y = screen_point(win, p.grid_view, 200, 120)
    xdo("mousemove", x, y, "keydown", "ctrl", "click", 5, "keyup", "ctrl")
    yield
    check(settings["grid_zoom"] != before, f"Ctrl+molette réduit la grille ({before} → {settings['grid_zoom']})")
    xdo("keydown", "ctrl", "click", 4, "keyup", "ctrl")
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield
    # Menu contextuel au clic droit (liste, autre panneau, barre latérale), fermé par Échap la souris
    # dessus, puis la fenêtre remise en page : le menu détruit à la fermeture restait le widget « sous
    # le pointeur » pour GTK 4.14, qui plantait (gtk_window_native_layout, surface nulle). Les menus
    # sont gardés et réutilisés (common.popup_menu). Clic droit maintenu puis relâché sur une entrée :
    # avertissement bénin de GTK (« Broken accounting of active state »), pas testé ici.
    p.open(D)
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield

    def menu_open():
        return any(isinstance(w, Gtk.PopoverMenu) and w.get_visible() for w in _all_popovers(win))
    x, y = screen_point(win, p.list_view, 200, 60)
    xdo("mousemove", x, y, "click", 3)
    yield
    check(menu_open(), "clic droit : menu contextuel ouvert")
    xdo("key", "Escape")
    yield
    # dossier vide : la page « Dossier vide » remplace la liste, le clic droit y ouvre aussi le menu
    vide = os.path.join(D, "tout-vide")
    os.makedirs(vide)
    p.open(vide)
    yield
    yield
    check(p.stack.get_visible_child_name() == "empty", "dossier vide : page « Dossier vide »")
    x, y = screen_point(win, p.empty, p.empty.get_width() / 2, p.empty.get_height() / 2)
    xdo("mousemove", x, y, "click", 3)
    yield
    check(menu_open(), "clic droit dans un dossier vide : menu contextuel ouvert")
    xdo("key", "Escape")
    yield
    p.open(D)
    yield
    # double panneau : menu de l'autre panneau, puis panneau retiré (menu détaché avec lui)
    win.activate_action("win.dual", None)
    yield
    other = win.workspace.other(p)
    ox, oy = screen_point(win, other, other.get_width() / 2, 80)
    xdo("mousemove", ox, oy, "click", 3)
    yield
    check(menu_open(), "clic droit dans l'autre panneau : menu ouvert")
    xdo("key", "Escape")
    yield
    win.activate_action("win.dual", None)
    yield
    p = win.pane
    win.activate_action("win.view-mode", GLib.Variant.new_string("grid"))
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield
    row = win.sidebar.places_list.get_first_child()
    sx, sy = screen_point(win, row, 30, 10)
    xdo("mousemove", sx, sy, "click", 3)
    yield
    check(menu_open(), "barre latérale : menu au clic droit")
    xdo("key", "Escape")
    yield
    # Annoter une image, outil texte : un vrai clic sur l'image, puis plusieurs lettres tapées.
    # Le dialogue s'ouvrait à l'appui du bouton ; le relâchement rendait le clavier à la fenêtre
    # d'annotation et seule la première lettre arrivait dans le champ.
    import cairo
    img = os.path.join(D, "photo.png")
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, 400, 300)
    surf.write_to_png(img)
    from odysseus.ui.annotate import AnnotateWindow
    aw = AnnotateWindow(win, img)
    aw.present()
    yield
    yield
    aw.tool = "text"
    x, y = screen_point(aw, aw.canvas, aw.canvas.get_width() // 2, aw.canvas.get_height() // 2)
    xdo("mousemove", x, y, "mousedown", 1)     # bouton tenu comme une vraie main…
    yield
    xdo("mouseup", 1)                          # … relâché une fois le dialogue apparu
    yield
    xdo("type", "--delay", "60", "Bonjour")
    yield
    xdo("key", "Return")
    yield
    texts = [sh.text for sh in aw.shapes]
    check(texts == ["Bonjour"], f"annotation : texte de plusieurs lettres ({texts})")
    aw.dirty = False
    aw.destroy()
    yield
    # Barre d'info du bas : s'efface sous le pointeur, revient quand il s'en va (comme Nautilus)
    bar = p.floating
    bar.set_text("« fichier.txt » sélectionné (206 octets)")
    bar.set_visible(True)
    yield
    x, y = screen_point(win, bar, bar.get_width() // 2, bar.get_height() // 2)
    xdo("mousemove", x, y)
    yield
    yield
    check(bar.has_css_class("hidden"), "barre d'info : effacée sous le pointeur")
    xdo("mousemove", x, y - 200)
    yield
    yield
    check(not bar.has_css_class("hidden"), "barre d'info : revenue quand le pointeur s'en va")
    # « Ce PC » : comme les fichiers, un clic sélectionne (sans ouvrir), un double-clic ouvre
    p.open("computer:///")
    yield
    yield
    tile = p.pages["computer:///"].sections["drives"][1].get_first_child()
    x, y = screen_point(win, tile, 40, 30)
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    check(tile.is_selected() and p.location == "computer:///", "Ce PC : un clic sélectionne sans ouvrir")
    xdo("click", "--repeat", "2", "--delay", "80", 1)
    yield
    yield
    check(p.location == "/", f"Ce PC : double-clic ouvre ({p.location})")

    # double-clic sur un fichier d'une sélection multiple : TOUTE la sélection s'ouvre, en un seul
    # lancement, dans l'ordre des noms (GTK 4.14 réduisait la sélection au premier clic) ; un
    # simple clic, lui, réduit la sélection au fichier cliqué
    p.open(os.path.join(D, "videos"))
    yield
    yield
    x, y = label_point(win, win, "Clip (3).mp4")
    xdo("mousemove", x, y, "click", 1)
    yield
    xdo("key", "ctrl+a")
    yield
    open(PLAYER_LOG, "w").close()
    xdo("mousemove", x, y, "click", "--repeat", "2", "--delay", "80", 1)
    yield
    yield
    yield
    runs = open(PLAYER_LOG).read().splitlines()
    check(runs == ["Clip (1).mp4|Clip (2).mp4|Clip (3).mp4|Clip (4).mp4|"] and len(p.selected_recs()) == 4,
          f"double-clic dans une sélection : toute la sélection, un seul lecteur ({runs})")
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    check(len(p.selected_recs()) == 1 and p.selected_recs()[0].name == "Clip (3).mp4",
          f"simple clic dans une sélection : lui seul ({[r.name for r in p.selected_recs()]})")
    yield from star_steps(win)
    yield from properties_steps(win)
    yield from replace_steps(win)
    yield from archive_window_steps(win)
    yield from columns_middle_click_steps(win)
    yield from columns_multi_select_steps(win)
    yield from columns_dnd_steps(win)
    yield from columns_sort_steps(win)
    yield from columns_type_ahead_steps(win)


def properties_steps(win):
    """Propriétés ouvertes : la fenêtre principale répond encore aux clics (pas modale, comme
    Nautilus 46) ; on peut ouvrir celles d'un autre fichier à côté."""
    from odysseus.ui.properties import PropertiesDialog
    p = win.pane
    folder = os.path.join(os.environ["HOME"], "etoiles")       # a.txt, b.txt (star_steps)
    p.open(folder)
    yield
    yield
    x, y = label_point(win, p, "a.txt")
    xdo("mousemove", x, y, "click", 1)
    yield
    win.activate_action("win.properties", None)
    yield
    yield
    props = [w for w in Gtk.Window.list_toplevels() if isinstance(w, PropertiesDialog) and w.get_visible()]
    win.present()
    yield
    x, y = label_point(win, p, "b.txt")
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    check([r.name for r in p.selected_recs()] == ["b.txt"],
          f"Propriétés ouvertes : un clic dans la fenêtre principale sélectionne ({[r.name for r in p.selected_recs()]})")
    for w in props:
        w.close()
    yield


def replace_steps(win):
    """F8 : Ctrl+Z annule d'abord la frappe du champ qui a le clavier ; après un remplacement, il le défait."""
    from odysseus.i18n import tr
    from odysseus.ui.common import AlertDialog
    from odysseus.ui.search_dialog import ContentSearchWindow
    folder = os.path.join(TMP, "chats")
    os.makedirs(folder)
    path = os.path.join(folder, "a.txt")

    def write(text):
        with open(path, "w") as f:
            f.write(text)

    def state():
        return {n: open(os.path.join(folder, n)).read() for n in sorted(os.listdir(folder))}
    write("un chat\n")
    win.pane.open(folder)
    yield
    xdo("key", "F8")
    yield
    yield
    w = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, ContentSearchWindow))
    xdo("mousemove", *label_point(w, w, tr("Rechercher et remplacer")), "click", 1)
    yield
    for field, typed in ((w.entry, "chat"), (w.replace, "tigre")):
        xdo("mousemove", *screen_point(w, field, field.get_width() // 2, field.get_height() // 2), "click", 1)
        yield
        xdo("type", typed)
        yield
    xdo("key", "ctrl+z")
    yield
    check((w.entry.get_text(), w.replace.get_text(), state()) == ("chat", "", {"a.txt": "un chat\n"}),
          f"F8 : Ctrl+Z dans un champ annule la frappe ({w.entry.get_text()!r}, {w.replace.get_text()!r})")
    xdo("type", "tigre")
    yield
    xdo("key", "Return")
    yield
    yield
    xdo("mousemove", *screen_point(w, w.apply_btn, 20, 12), "click", 1)
    yield
    yield
    question = next(d for d in Gtk.Window.list_toplevels() if isinstance(d, AlertDialog) and d.get_visible())
    xdo("mousemove", *label_point(question, question, tr("Remplacer")), "click", 1)
    yield
    yield
    check(state() == {"a.txt": "un tigre\n", "a.txt.bak": "un chat\n"}, f"F8 : vrais clics, remplacé ({state()})")
    xdo("key", "ctrl+z")
    yield
    yield
    check(state() == {"a.txt": "un chat\n"} and (w.entry.get_text(), w.replace.get_text()) == ("chat", "tigre"),
          f"F8 : Ctrl+Z défait le remplacement qu'on vient de faire ({state()})")
    xdo("key", "Escape")
    yield
    check(not w.get_visible(), "F8 : Échap ferme la fenêtre")
    win.present()
    yield


def star_steps(win):
    """Favoris : un vrai clic sur l'étoile en fin de ligne marque le fichier, un second le démarque
    (le clic ne doit pas être pris par la sélection de la ligne)."""
    from odysseus.backend import starred
    if not starred.available():
        print("favoris : TinySPARQL absent, sauté")
        return
    from odysseus import features
    features.set_enabled("starred", True)          # coupé par défaut
    p = win.pane
    folder = os.path.join(os.environ["HOME"], "etoiles")
    os.makedirs(folder, exist_ok=True)
    for n in ("a.txt", "b.txt"):
        open(os.path.join(folder, n), "w").close()
    p.open(folder)
    yield
    yield

    def star_button(name):
        def walk(w):
            if isinstance(w, Gtk.Image) and w.has_css_class("star") and w.get_mapped() and \
                    getattr(getattr(w, "_rec", None), "name", None) == name:
                return w
            c = w.get_first_child()
            while c is not None:
                r = walk(c)
                if r is not None:
                    return r
                c = c.get_next_sibling()
        return walk(p)
    btn = star_button("a.txt")
    check(btn is not None, "étoile affichée en fin de ligne")
    if btn is None:
        return
    target = os.path.join(folder, "a.txt")
    x, y = screen_point(win, btn, btn.get_width() / 2, btn.get_height() / 2)
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    check(starred.is_starred(target) and btn.get_icon_name() == "starred-symbolic",
          "clic sur l'étoile : marqué comme favori (étoile pleine)")
    xdo("mousemove", x, y, "click", 1)
    yield
    yield
    check(not starred.is_starred(target) and btn.get_icon_name() == "non-starred-symbolic",
          "second clic : démarqué (étoile creuse)")


def archive_window_steps(win):
    """Double-clic sur une archive : sa propre fenêtre ; vrai glisser d'un fichier de l'archive vers la
    fenêtre principale (comme Archive Browser vers Nautilus)."""
    from odysseus.ui.archive_window import ArchiveWindow
    src = os.path.join(TMP, "arch-src")
    os.makedirs(os.path.join(src, "rep"))
    open(os.path.join(src, "rep", "dedans.txt"), "w").close()
    with open(os.path.join(src, "lisezmoi.txt"), "w") as fh:
        fh.write("bonjour")
    subprocess.run(["7z", "a", "-bd", os.path.join(D, "dst", "paquet.zip"), os.path.join(src, "lisezmoi.txt"),
                    os.path.join(src, "rep")], capture_output=True)
    dest = os.path.join(D, "dst", "ici")
    os.makedirs(dest)
    os.makedirs(os.path.join(D, "dst", "autre"))
    p = win.pane
    p.open(os.path.join(D, "dst"))
    yield
    yield
    x, y = label_point(win, win, "paquet.zip")
    xdo("mousemove", x, y, "click", "--repeat", "2", "--delay", "80", 1)
    for _ in range(6):
        yield
    aws = [w for w in app.get_windows() if isinstance(w, ArchiveWindow)]
    check(len(aws) == 1 and p.location == os.path.join(D, "dst"),
          "double-clic sur une archive : sa propre fenêtre, le dossier reste")
    if not aws:
        return
    aw = aws[0]
    # pas de gestionnaire de fenêtres sous xvfb : la fenêtre d'archive est poussée à droite
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11
    xdo("windowmove", aw.get_surface().get_xid() if isinstance(aw.get_surface(), GdkX11.X11Surface) else 0, 900, 0)
    for _ in range(3):
        yield
    p.open(dest)
    # dossier « rep » déplié au-dessus de lisezmoi.txt : le glisser doit prendre la bonne ligne
    for _ in range(4):
        yield
        if aw.listing is not None:
            break
    aw._on_activate(aw.view, 0)
    yield
    yield
    target = screen_point(win, p, p.get_width() / 3, p.get_height() / 2)
    lx, ly = label_point(aw, aw, "lisezmoi.txt")        # dans la fenêtre d'archive, posée à x = 900
    drag((lx + 900, ly), target)
    for _ in range(8):
        yield
        if os.path.exists(os.path.join(dest, "lisezmoi.txt")):
            break
    out = os.path.join(dest, "lisezmoi.txt")
    check(os.path.exists(out) and open(out).read() == "bonjour",
          f"vrai glisser de la fenêtre d'archive vers un dossier ({os.listdir(dest)})")
    # vers un sous-dossier du panneau de droite de la fenêtre d'archive
    other = os.path.join(D, "dst", "autre")
    lx, ly = label_point(aw, aw, "lisezmoi.txt")
    fx, fy = label_point(aw, aw.folder, "autre")
    drag((lx + 900, ly), (fx + 900, fy))
    for _ in range(8):
        yield
        if os.path.exists(os.path.join(other, "lisezmoi.txt")):
            break
    check(os.path.exists(os.path.join(other, "lisezmoi.txt")),
          f"vrai glisser vers un dossier du panneau de droite ({os.listdir(other)})")
    aw.close()
    yield


def columns_middle_click_steps(win):
    """Vue en colonnes : vrais clics du milieu (bouton 2) sur un fichier, un dossier de la colonne active
    et un dossier non sélectionné d'une colonne parente."""
    p = win.pane
    base = os.path.join(D, "col-souris", "alpha", "beta")
    cible = os.path.join(base, "cible")
    voisin = os.path.join(D, "col-souris", "voisin")
    os.makedirs(cible, exist_ok=True)
    os.makedirs(voisin, exist_ok=True)
    open(os.path.join(base, "note.txt"), "w").close()
    p.open(base)
    yield
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
    yield
    yield
    nx, ny = label_point(win, p, "note.txt")
    xdo("mousemove", nx, ny, "click", 1)
    yield
    before = win.tab_view.get_n_pages()
    xdo("mousemove", nx, ny, "click", 2)
    yield
    check(win.tab_view.get_n_pages() == before,
          f"colonnes : clic du milieu sur un fichier ignoré ({win.tab_view.get_n_pages()})")
    cx, cy = label_point(win, p, "cible")
    xdo("mousemove", cx, cy, "click", 2)
    yield
    check(win.tab_view.get_n_pages() == before + 1 and win.pane is p and p.location == base
          and [r.name for r in p.selected_recs()] == ["note.txt"],
          "colonnes : clic du milieu sur un dossier → nouvel onglet sans quitter la sélection courante")
    vx, vy = label_point(win, p, "voisin")
    xdo("mousemove", vx, vy, "click", 2)
    yield
    check(win.tab_view.get_n_pages() == before + 2 and win.pane is p and p.location == base
          and [r.name for r in p.selected_recs()] == ["note.txt"],
          "colonnes : clic du milieu dans une colonne parente → nouvel onglet sans tronquer la chaîne")
    locs = [win.tab_view.get_nth_page(i).get_child().active.location
            for i in range(before, win.tab_view.get_n_pages())]
    check(locs == [cible, voisin], f"colonnes : emplacements des onglets ouverts au clic du milieu ({locs})")
    while win.tab_view.get_n_pages() > before:
        win.tab_view.close_page(win.tab_view.get_nth_page(win.tab_view.get_n_pages() - 1))
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield


def columns_multi_select_steps(win):
    """Vue en colonnes : vrais clics Ctrl / Maj, Ctrl+A, double-clic ouvrant toute la sélection en un
    seul lecteur, clic simple réduisant à l'élément cliqué, et clic dans le vide désélectionnant."""
    p = win.pane
    p.open(os.path.join(D, "videos"))
    yield
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
    yield
    yield
    x1, y1 = label_point(win, p, "Clip (1).mp4")
    x3, y3 = label_point(win, p, "Clip (3).mp4")
    xdo("mousemove", x1, y1, "click", 1)
    yield
    xdo("mousemove", x3, y3, "keydown", "ctrl", "click", 1, "keyup", "ctrl")
    yield
    ctrl_sel = [r.name for r in p.selected_recs()]
    check(ctrl_sel == ["Clip (1).mp4", "Clip (3).mp4"],
          f"colonnes : Ctrl+clic sélectionne plusieurs éléments ({ctrl_sel})")
    xdo("mousemove", x1, y1, "click", 1)
    yield
    yield
    xdo("mousemove", x3, y3, "keydown", "shift", "click", 1, "keyup", "shift")
    yield
    shift_sel = [r.name for r in p.selected_recs()]
    check(shift_sel == ["Clip (1).mp4", "Clip (2).mp4", "Clip (3).mp4"],
          f"colonnes : Maj+clic sélectionne la plage ({shift_sel})")
    xdo("key", "ctrl+a")
    yield
    check(len(p.selected_recs()) == 4,
          f"colonnes : Ctrl+A au clavier sélectionne toute la colonne ({[r.name for r in p.selected_recs()]})")
    open(PLAYER_LOG, "w").close()
    xdo("mousemove", x3, y3, "click", "--repeat", "2", "--delay", "80", 1)
    yield
    yield
    yield
    runs = open(PLAYER_LOG).read().splitlines()
    check(runs == ["Clip (1).mp4|Clip (2).mp4|Clip (3).mp4|Clip (4).mp4|"] and len(p.selected_recs()) == 4,
          f"colonnes : double-clic dans une sélection multiple ouvre tout en un seul lecteur ({runs})")
    xdo("mousemove", x3, y3, "click", 1)
    yield
    yield
    check([r.name for r in p.selected_recs()] == ["Clip (3).mp4"],
          f"colonnes : simple clic dans une sélection multiple réduit à lui seul ({[r.name for r in p.selected_recs()]})")
    col = p.miller.active_column
    ex, ey = screen_point(win, col.list, col.list.get_width() // 2, col.list.get_height() - 30)
    xdo("mousemove", ex, ey, "click", 1)
    yield
    check(not p.selected_recs(),
          f"colonnes : clic dans le vide, plus rien de sélectionné ({[r.name for r in p.selected_recs()]})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield


def columns_dnd_steps(win):
    """Vue en colonnes : vrais glisser-déposer (xdotool) sur un dossier, d'une colonne à l'autre dans les
    deux sens, et ouverture automatique au survol (SpringLoad, réglage dnd_hover_open)."""
    from odysseus.settings import settings as _settings
    p = win.pane
    root = os.path.join(D, "col-dnd")
    alpha = os.path.join(root, "alpha")
    cible = os.path.join(alpha, "cible")
    voisin = os.path.join(root, "voisin")
    os.makedirs(cible, exist_ok=True)
    os.makedirs(voisin, exist_ok=True)
    open(os.path.join(root, "amont.txt"), "w").close()
    for i in range(1, 6):
        open(os.path.join(alpha, f"a{i}.txt"), "w").close()
    p.open(alpha)
    yield
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
    yield
    yield

    # 1. Glisser un fichier sur un dossier de la colonne active sans s'attarder : déplacé sans l'ouvrir.
    drag(label_point(win, p, "a1.txt"), label_point(win, p, "cible"))
    for _ in range(5):
        yield
    check(os.path.exists(os.path.join(cible, "a1.txt")) and p.location == alpha,
          f"colonnes : glisser sur un dossier sans s'attarder ({p.location})")

    # 2. Glisser de la colonne enfant vers le fond de la colonne parente.
    col_parent = p.miller.columns[-2]
    drag(label_point(win, p, "a2.txt"),
         screen_point(win, col_parent.list, col_parent.list.get_width() // 2, col_parent.list.get_height() // 2))
    for _ in range(5):
        yield
    check(os.path.exists(os.path.join(root, "a2.txt")),
          f"colonnes : glisser vers la colonne parente ({os.listdir(root)})")

    # 3. Glisser un fichier non sélectionné de la colonne parente vers la colonne enfant déjà ouverte.
    col_alpha = p.miller.columns[-1]
    drag(label_point(win, col_parent, "amont.txt"),
         screen_point(win, col_alpha.list, col_alpha.list.get_width() // 2, col_alpha.list.get_height() // 2))
    for _ in range(5):
        yield
    check(os.path.exists(os.path.join(alpha, "amont.txt")) and p.miller.columns[-1] is col_alpha,
          f"colonnes : glisser depuis une colonne parente vers la colonne enfant ({os.listdir(alpha)})")

    # 4. S'attarder au-dessus d'un dossier (SpringLoad) : sa colonne s'ouvre à droite et reçoit le dépôt.
    drag_hold(label_point(win, p, "a3.txt"), label_point(win, p, "cible"), 1.2,
              lambda: screen_point(win, p.miller.columns[-1].list,
                                   p.miller.columns[-1].list.get_width() // 2,
                                   p.miller.columns[-1].list.get_height() // 2))
    for _ in range(6):
        yield
    check(p.location == cible and os.path.exists(os.path.join(cible, "a3.txt")),
          f"colonnes : s'attarder sur un dossier ouvre sa colonne à droite et dépose dedans ({p.location})")

    # 5. S'attarder sur un autre dossier d'une colonne parente : il remplace la chaîne à droite et reçoit le dépôt.
    p.open(alpha)
    yield
    yield
    col_parent = p.miller.columns[-2]
    drag_hold(label_point(win, p, "a4.txt"), label_point(win, col_parent, "voisin"), 1.2,
              lambda: screen_point(win, p.miller.columns[-1].list,
                                   p.miller.columns[-1].list.get_width() // 2,
                                   p.miller.columns[-1].list.get_height() // 2))
    for _ in range(6):
        yield
    check(p.location == voisin and os.path.exists(os.path.join(voisin, "a4.txt")),
          f"colonnes : s'attarder dans une colonne parente ouvre le dossier voisin ({p.location})")

    # 6. Réglage dnd_hover_open coupé : le dossier survolé ne s'ouvre pas, le dépôt se fait dessus.
    _settings["dnd_hover_open"] = False
    p.open(alpha)
    yield
    yield
    drag_hold(label_point(win, p, "a5.txt"), label_point(win, p, "cible"), 1.2,
              lambda: label_point(win, p, "cible"))
    for _ in range(6):
        yield
    _settings["dnd_hover_open"] = True
    no_hover = (not any(x.has_css_class("drop-hover") for x in win.all_panes())
                and not any(c.has_css_class("drop-hover") for c in p.miller.columns))
    check(p.location == alpha and os.path.exists(os.path.join(cible, "a5.txt")) and no_hover,
          f"colonnes : réglage coupé, pas d'ouverture au survol ni de cadre résiduel ({p.location})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield


def columns_sort_steps(win):
    """Vue en colonnes : vrais clics (xdotool) dans le menu « Trier » sur une colonne parente puis enfant,
    sans refermer la chaîne à droite."""
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11
    from odysseus.i18n import tr as _tr
    p = win.pane
    root = os.path.join(D, "col-tri-souris")
    enfant = os.path.join(root, "enfant")
    os.makedirs(enfant, exist_ok=True)
    with open(os.path.join(root, "a_petit.txt"), "wb") as f:
        f.write(b"x" * 10)
    with open(os.path.join(root, "z_grand.txt"), "wb") as f:
        f.write(b"x" * 4000)
    open(os.path.join(enfant, "dedans.txt"), "w").close()
    p.open(enfant)
    yield
    yield
    win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
    yield
    yield
    col_root = p.miller.columns[-2]
    col_child = p.miller.columns[-1]
    cols_n = len(p.miller.columns)

    def find_menu_btn(w):
        if isinstance(w, Gtk.MenuButton):
            return w
        c = w.get_first_child()
        while c is not None:
            r = find_menu_btn(c)
            if r is not None:
                return r
            c = c.get_next_sibling()

    def popover_label_point(pop, name):
        def walk(w):
            if isinstance(w, Gtk.Label) and w.get_label() == name and w.get_mapped():
                return w
            c = w.get_first_child()
            while c is not None:
                r = walk(c)
                if r is not None:
                    return r
                c = c.get_next_sibling()
        lbl = walk(pop)
        assert lbl is not None, f"entrée {name!r} introuvable dans le menu"
        ok, pt = lbl.compute_point(pop, Graphene.Point().init(10, 8))
        sx, sy = pop.get_surface_transform()
        surf = pop.get_surface()
        ox = oy = 0
        if isinstance(surf, GdkX11.X11Surface):
            out = subprocess.run(["xdotool", "getwindowgeometry", "--shell", str(surf.get_xid())],
                                 capture_output=True, text=True, check=True).stdout
            geo = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
            ox, oy = int(geo.get("X", 0)), int(geo.get("Y", 0))
        return int(ox + pt.x + sx), int(oy + pt.y + sy)

    # Clic droit sur le dossier « enfant » déjà ouvert dans col_root : la chaîne reste ouverte et col_root
    # devient la colonne active, puis on clique sur « Taille » et « Ordre inverse » dans le menu de vue.
    ex, ey = label_point(win, col_root, "enfant")
    xdo("mousemove", ex, ey, "click", 3)
    yield
    xdo("key", "Escape")
    yield
    mbtn = find_menu_btn(win.view_btn)
    vx, vy = screen_point(win, mbtn, mbtn.get_width() // 2, mbtn.get_height() // 2)
    pop = win.view_btn.get_popover()
    for item in (_tr("Taille"), _tr("Ordre inverse")):
        if not pop.get_visible():
            xdo("mousemove", vx, vy, "click", 1)
            yield
        ix, iy = popover_label_point(pop, item)
        xdo("mousemove", ix, iy, "click", 1)
        yield
    if pop.get_visible():
        xdo("key", "Escape")
        yield
    y_grand = label_point(win, col_root, "z_grand.txt")[1]
    y_petit = label_point(win, col_root, "a_petit.txt")[1]
    check(y_grand < y_petit and len(p.miller.columns) == cols_n and p.miller.columns[-1] is col_child,
          f"colonnes : tri par taille décroissante dans le parent sans fermer l'enfant ({y_grand} < {y_petit})")
    dx, dy = label_point(win, col_child, "dedans.txt")
    xdo("mousemove", dx, dy, "click", 1)
    yield
    act_by = win.lookup_action("sort-by")
    check(act_by.get_state().get_string() == "name",
          f"colonnes : cliquer dans la colonne enfant met le menu « Trier » sur son tri ({act_by.get_state().get_string()})")
    win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
    yield


def columns_type_ahead_steps(win):
    """Vue en colonnes : vraie frappe clavier (xdotool) avec le réglage type_ahead dans la colonne active,
    flèche bas à partir de l'élément trouvé, et Entrée qui ouvre le fichier trouvé."""
    from odysseus.settings import settings as _st
    p = win.pane
    _st["type_ahead"] = True
    try:
        p.open(os.path.join(D, "taper"))
        yield
        yield
        win.activate_action("win.view-mode", GLib.Variant.new_string("columns"))
        yield
        yield
        col = p.miller.active_column
        cols_n = len(p.miller.columns)
        px, py = label_point(win, col, "photo.jpg")
        xdo("mousemove", px, py, "click", 1)
        yield

        sel = lambda: [r.name for r in p.selected_recs()]
        xdo("type", "--delay", "80", "ze")
        yield
        check(sel() == ["zèbre.txt"] and not win.search_bar.get_search_mode()
              and p.type_ahead_label.get_visible() and p.type_ahead_label.get_label() == "ze",
              f"colonnes : taper « ze » sélectionne zèbre.txt sans filtrer ({sel()})")
        yield
        yield

        # Dossier trouvé (« Projets ») : sa sous-colonne s'ouvre à droite, mais la colonne active reste ici ;
        # Retour arrière + suite de la frappe permet d'aller sur « Prix.txt » au même niveau.
        xdo("type", "--delay", "80", "pro")
        yield
        check(sel() == ["Projets"] and len(p.miller.columns) == cols_n + 1 and p.miller.active_column is col,
              f"colonnes : taper « pro » ouvre la sous-colonne sans déplacer la colonne active ({sel()})")
        xdo("key", "BackSpace", "BackSpace")
        yield
        xdo("type", "--delay", "80", "ri")
        yield
        check(sel() == ["Prix.txt"] and len(p.miller.columns) == cols_n,
              f"colonnes : corriger vers « pri » sélectionne Prix.txt et referme la sous-colonne ({sel()})")
        yield
        yield

        # Les flèches partent bien de la ligne trouvée (Gtk.ListScrollFlags.FOCUS).
        xdo("type", "--delay", "80", "fa")
        yield
        names = [r.name for r in col.model.items]
        found = sel()
        xdo("key", "Down")
        yield
        want = names[names.index(found[0]) + 1] if found else None
        check(found and sel() == [want],
              f"colonnes : « fa » puis flèche bas part de l'élément trouvé ({found} → {sel()})")
        yield
        yield

        # Entrée ouvre le fichier sélectionné par la frappe.
        p.open(os.path.join(D, "videos"))
        yield
        yield
        col_v = p.miller.active_column
        vx, vy = label_point(win, col_v, "Clip (1).mp4")
        xdo("mousemove", vx, vy, "click", 1)
        yield
        open(PLAYER_LOG, "w").close()
        xdo("type", "--delay", "80", "clip (3)")
        yield
        xdo("key", "Return")
        yield
        yield
        runs = open(PLAYER_LOG).read().splitlines()
        check(runs == ["Clip (3).mp4|"], f"colonnes : taper puis Entrée ouvre le fichier trouvé ({runs})")
    finally:
        _st["type_ahead"] = False
        win.activate_action("win.view-mode", GLib.Variant.new_string("list"))
        yield


def on_window(_a, win):
    if getattr(app, "_started", False):     # fenêtres ouvertes par les étapes (annotation…)
        return
    app._started = True
    it = steps(win)

    def tick():
        try:
            next(it)
        except StopIteration:
            app.quit()
            return False
        return True
    GLib.timeout_add(1500, lambda: GLib.timeout_add(700, tick) and False)


app.connect("window-added", on_window)
app.run([sys.argv[0]])
sys.exit(1 if failed else 0)
