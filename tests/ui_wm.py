"""Fenêtre de progression montrée puis retirée très vite, sous un VRAI gestionnaire de fenêtres : Mutter, celui de GNOME.

    xvfb-run -a -s "-screen 0 1600x1000x24" dbus-run-session -- python3.12 tests/ui_wm.py

Xvfb seul (ui_smoke) et openbox ne montrent pas ce défaut : Mutter affiche la fenêtre APRÈS le retrait demandé par GTK,
et elle reste à l'écran, jamais dessinée. Mutter : `apt install mutter` ; sans lui, rien n'est testé."""
import os
import shutil
import subprocess
import sys
import tempfile
import time

if not shutil.which("mutter"):
    print("mutter absent : rien n'est testé")
    sys.exit(0)
HOME = tempfile.mkdtemp(prefix="odysseus-wm-")
os.environ.update(HOME=HOME, XDG_CONFIG_HOME=HOME + "/.config", XDG_CACHE_HOME=HOME + "/.cache",
                  XDG_DATA_HOME=HOME + "/.local/share", GDK_BACKEND="x11", LIBGL_ALWAYS_SOFTWARE="1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
wm = subprocess.Popen(["mutter", "--x11", "--sm-disable"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkX11", "4.0")
from gi.repository import Adw, GdkX11, GLib, Gtk  # noqa: E402
from odysseus.ui import jobs  # noqa: E402

context = GLib.MainContext.default()
failures = []


def wait(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until and until()):
        while context.pending():
            context.iteration(False)
        time.sleep(0.002)


def x(*command) -> str:
    return subprocess.run(command, capture_output=True, text=True).stdout


def on_screen(xid) -> bool:
    return "IsViewable" in x("xwininfo", "-id", str(xid))


def check(ok, text):
    print("✓" if ok else "✗", text, flush=True)
    if not ok:
        failures.append(text)


Adw.init()
wait(20, until=lambda: "window id" in x("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"))
main = Adw.Window(default_width=1000, default_height=700, title="Principale", content=Gtk.Box())
main.present()
wait(1)
window = jobs.ProgressWindow(main)
seen = {}
window.connect("map", lambda *_: seen.update(xid=GdkX11.X11Surface.get_xid(window.get_surface())))
for question in (False, True):
    left = shown = 0
    for ms in range(1, 13):                  # la course se joue en quelques millisecondes
        seen.clear()
        last = 0.1 + ms / 1000
        job = jobs.manager.submit("Copie", lambda _j, t=last + (0.4 if question else 0): time.sleep(t))
        job.file_operation = True
        window.watch(job, 0.1)
        if question:                         # « Remplacer ? » s'ouvre à cet instant : la fenêtre s'efface devant elle
            GLib.timeout_add(int(last * 1000), lambda: (window.question_opened(), False)[1])
        wait(5, until=lambda: job.state == "done" and not window.get_visible())
        wait(0.4)
        if "xid" in seen:
            shown += 1
            left += on_screen(seen["xid"])
    check(shown > 5 and not left, f"{'question ouverte' if question else 'opération finie'} juste après l'apparition de la "
          f"fenêtre : restée {left} fois sur {shown} à l'écran")
main.destroy()
wm.terminate()
wm.wait()
shutil.rmtree(HOME, ignore_errors=True)
print("ÉCHEC" if failures else "Aucune erreur.")
sys.exit(bool(failures))
