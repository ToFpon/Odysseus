"""Le tour d'Odysseus là où rien de facultatif n'est installé (`tests/arch.sh paquet`) : chaque vue, chaque fichier choisi et
montré dans l'aperçu, les pages spéciales, les fenêtres. Rien ne doit lever, et ce qui manque doit être dit, avec la commande
qui l'installe.

    xvfb-run -a python3 tests/tour.py /usr/share/odysseus        le code à essayer (dossier qui contient « odysseus »)
"""
import os
import sys
import traceback

sys.path.insert(0, sys.argv[1])

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from odysseus import features  # noqa: E402
from odysseus.app import OdysseusApp  # noqa: E402

HOME = os.path.expanduser("~")
raised = []


def hook(*exc):
    raised.append(exc)
    traceback.print_exception(*exc)


sys.excepthook = hook
app = OdysseusApp()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)


def do(win, name, value=None):
    action = win.lookup_action(name) or app.lookup_action(name)
    action.activate(GLib.Variant.new_string(value) if value else None)


def steps(win):
    missing = {f.id: features.missing_tools(f.id) for f in features.FEATURES}
    print("manque :", ", ".join(k for k, v in missing.items() if v) or "rien")
    print("commande :", features.install_line(*(p for f in features.FEATURES for _tool, p in features._missing(f.id))))
    for name, value in (("dual", None), ("dual", None), ("view-mode", "grid"), ("view-mode", "columns"),
                        ("view-mode", "list"), ("preview", None)):
        do(win, name, value)
        yield 400
    pane, shown = win.pane, 0
    for name in sorted(os.listdir(HOME)):
        folder = os.path.join(HOME, name)
        if name.startswith(".") or not os.path.isdir(folder):
            continue
        pane.open(folder)
        yield 700
        for i in range(pane.model.get_n_items()):
            pane.selection.select_item(i, True)
            shown += 1
            yield 300
    print(shown, "éléments choisis et montrés dans l'aperçu")
    for place in ("trash:///", "recent:///", "computer:///", "other-locations:///", HOME):
        pane.open(place)
        yield 600
    do(win, "select-all")
    yield 300
    for name in ("properties", "content-search", "rename", "shortcuts", "preferences"):
        do(win, name)
        yield 900
        opened = [w for w in Gtk.Window.list_toplevels() if w is not win and w.get_visible()]
        print(f"{name} :", ", ".join(f"{type(w).__name__} « {w.get_title()} »" for w in opened) or "RIEN NE S'EST OUVERT")
        for w in opened:
            w.close()
        yield 300


def start():
    win = app.get_active_window()
    if not win:
        return True
    todo = steps(win)

    def step():
        try:
            GLib.timeout_add(next(todo), step)
        except StopIteration:
            print("Aucune erreur." if not raised else f"{len(raised)} ERREURS")
            app.quit()
        except Exception:  # noqa: BLE001
            hook(*sys.exc_info())
            app.quit()
        return False

    GLib.timeout_add(1200, step)
    return False


GLib.timeout_add(300, start)
app.run(["odysseus", HOME])
sys.exit(1 if raised else 0)
