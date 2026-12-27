"""Point d'entrée de l'application Odysseus."""

from __future__ import annotations

import os
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION  # noqa: E402
from .i18n import tr  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _cwd() -> str:
    """Dossier courant, ou le dossier personnel si celui du terminal a été supprimé entre-temps."""
    try:
        return os.getcwd()
    except OSError:
        return os.path.expanduser("~")


def _inside_archive(path: str) -> bool:
    """« /chemin/archive.7z/dossier » : chemin dans une archive, ouvert par le panneau."""
    probe = os.path.dirname(path)
    while probe and probe not in ("/", "//"):      # dirname("//") reste "//" : boucle sans fin
        if os.path.isfile(probe):
            return True
        probe = os.path.dirname(probe)
    return False



def _sweep_deb_copies():
    from .backend import debpkg
    debpkg.sweep_copies()

class OdysseusApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN)
        GLib.set_application_name(APP_NAME)
        self.add_main_option("new-window", ord("w"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Ouvrir une nouvelle fenêtre"), None)
        self.add_main_option("dual", ord("d"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Ouvrir en double panneau"), None)
        self.add_main_option("search-content", ord("s"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Rechercher dans le contenu du dossier donné"), None)
        self.add_main_option("version", ord("v"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Afficher la version"), None)

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        # Mise en page seulement : les couleurs viennent du thème GTK actif.
        css = Gtk.CssProvider()
        css.load_from_path(os.path.join(DATA_DIR, "base.css"))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # verdicts colorés (comparaison d'empreinte) : au-dessus du thème de l'utilisateur
        verdict = Gtk.CssProvider()
        verdict.load_from_path(os.path.join(DATA_DIR, "verdict.css"))
        Gtk.StyleContext.add_provider_for_display(display, verdict, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        icons = os.path.join(DATA_DIR, "icons")
        if os.path.isdir(icons):
            Gtk.IconTheme.get_for_display(display).add_search_path(icons)
        from .ui.dialogs import apply_theme
        apply_theme()
        # une opération en cours garde l'application en vie, même sans fenêtre : fermer la fenêtre
        # principale puis celle d'une archive, ou des Propriétés ouvertes depuis le bureau pendant
        # « Changer les permissions des fichiers inclus », tuait l'opération sans question
        from .ui.jobs import manager
        self._held, self._awake, self._awake_soon = False, 0, 0
        manager.connect("changed", self._sync_hold)
        # une clé revient, un partage est remonté : ce qu'une copie coupée au milieu y avait laissé
        self._tidied, self._volumes = False, Gio.VolumeMonitor.get()
        self._volumes.connect("mount-added", self._on_mount_added)
        from .backend import gsconnect
        gsconnect.devices.start()           # appareils GSConnect suivis dès le départ, pour le menu
        from .backend import archive
        threading.Thread(target=archive.sweep_drag_caches, daemon=True).start()   # anciens caches du glisser
        threading.Thread(target=_sweep_deb_copies, daemon=True).start()           # copies .deb oubliées
        from .backend import keep
        threading.Thread(target=keep.sweep, daemon=True).start()   # versions gardées pour Ctrl+Z (> 1 jour)
        # new-window / dual : actions du .desktop, activées par leur nom (DBusActivatable)
        for name, cb, accels in (("new-window", self._new_window, []),
                                 ("dual", lambda: self._new_window(dual=True), []),
                                 ("preferences", self._prefs, ["<Ctrl>comma"]),
                                 ("features", lambda *_: self._prefs(page="features"), []),
                                 ("about", self._about, []),
                                 ("quit", self._quit, ["<Ctrl>q"])):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, cb=cb: cb())
            self.add_action(a)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

        from .settings import settings
        from . import defaultapp
        defaultapp.reconcile()          # avant de lire dbus_file_manager
        self._fm1 = None
        self._file_manager1(settings["dbus_file_manager"])
        settings.connect(lambda key, value: key == "dbus_file_manager" and self._file_manager1(value))

    def _file_manager1(self, enabled: bool):
        """« Afficher dans le dossier » : nom D-Bus pris ou rendu tout de suite, fichier de service
        (lancement d'Odysseus fermé) écrit ou retiré."""
        from . import dbus
        dbus.sync_service(enabled)
        if enabled and self._fm1 is None:
            self._fm1 = dbus.FileManager1(self)
            self._fm1.start()
        elif not enabled and self._fm1 is not None:
            self._fm1.stop()
            self._fm1 = None

    def _sync_hold(self, manager):
        # finie, il reste à la traiter (alerte, originaux à la corbeille…) : sans fenêtre, Odysseus s'arrêtait avant
        busy = not all(j.closed for j in manager.jobs)
        if busy == self._held:
            return
        self._held = busy
        if busy:
            self.hold()
            self._awake_soon = GLib.timeout_add(1000, self._stay_awake)
            return
        self.release()
        if self._awake_soon:
            GLib.source_remove(self._awake_soon)
        elif self._awake:
            self.uninhibit(self._awake)
        self._awake = self._awake_soon = 0

    def _stay_awake(self) -> bool:
        """Une opération qui dure : pas de mise en veille, et la session ne se ferme pas sans question. Comme Nautilus."""
        self._awake_soon = 0
        self._awake = self.inhibit(self._window(), Gtk.ApplicationInhibitFlags.LOGOUT
                                   | Gtk.ApplicationInhibitFlags.SUSPEND, tr("Des opérations sont en cours"))
        return False

    def _on_mount_added(self, *_):
        from .backend import unfinished
        if unfinished.waiting():
            GLib.timeout_add_seconds(2, self._tidy)          # le temps que son chemin soit là

    def _tidy(self) -> bool:
        """Range ce qu'une opération arrêtée net a laissé sous un nom caché (`unfinished`), et le dit."""
        from .backend import unfinished

        def work():
            if done := unfinished.tidy():
                GLib.idle_add(tell, done)

        def tell(done) -> bool:
            from .ui.common import toast
            # Traducteurs : opération arrêtée net (courant coupé…) ; « vérifiez » : il est entier, est-ce la bonne version ?
            said = {"corbeille": tr("Opération interrompue : le morceau inachevé de « {0} » est à la corbeille"),
                    "supprimé": tr("Opération interrompue : le morceau inachevé de « {0} » a été supprimé"),
                    "là": tr("Opération interrompue au milieu : vérifiez « {0} »")}
            for what, name in sorted(dict.fromkeys(done), key=lambda d: d[0] != "là")[:3]:
                toast(self._window(visible_only=True), said[what].format(name), timeout=0 if what == "là" else 10)
            return False
        threading.Thread(target=work, daemon=True).start()
        return False

    def _quit(self):
        win = self._window(visible_only=True)
        from .ui.jobs import manager
        if manager.running and not getattr(self, "_quit_confirmed", False) and win is not None:
            # opérations en cours : UNE question, avant de fermer quoi que ce soit (audit 2026 : les fenêtres se
            # fermaient sans rien demander, l'opération continuait sans fenêtre)
            from .ui.common import alert

            def resp(r):
                if r == "quit":
                    for j in manager.running:
                        j.cancel()
                    self._quit_confirmed = True
                    self._quit()
            alert(win, tr("Des opérations sont en cours"), tr("Quitter maintenant les annulera."),
                  responses=(("cancel", tr("Continuer")), ("quit", tr("Quitter"))), destructive="quit",
                  default="cancel", callback=resp)
            return
        self._quit_confirmed = False
        if win is not None:                 # Ctrl+Q : le dernier emplacement est celui de la fenêtre active
            from .ui import startup
            startup.remember(win)
        self._quitting = True
        for w in list(self.get_windows()):
            w.close()
        if self.get_windows():              # fermeture refusée (opérations en cours, « Continuer »)
            self._quitting = False

    def _new_window(self, location=None, dual=None, startup=True):
        """Nouvelle fenêtre ; sans dossier demandé (dock, menu, « odysseus » seul) : celui du réglage
        « Ouvrir Odysseus sur » (ui/startup.py)."""
        from .ui.window import MainWindow
        self._quitting = False              # après Ctrl+Q, Odysseus a pu rester un moment (FileActions._let_go_later)
        second, active = None, 0
        if location is None and startup:
            from .ui import startup as st
            location, second, active = st.locations()
        win = MainWindow(self, location, dual=dual, second=second, active=active)
        win.present()
        if not self._tidied:
            self._tidied = True
            self._tidy()
        return win

    def _window(self, visible_only: bool = False):
        """Fenêtre principale à utiliser. visible_only : jamais l'hôte CACHÉ des Propriétés ouvertes depuis
        le bureau (Ctrl+Q y mémorisait son dossier personnel comme « dernier emplacement », le dock le
        montrait au lieu d'appliquer « Ouvrir Odysseus sur »)."""
        from .ui.window import MainWindow
        win = self.get_active_window()
        if not isinstance(win, MainWindow) or (visible_only and not win.get_visible()):
            wins = [w for w in self.get_windows() if isinstance(w, MainWindow)
                    and (w.get_visible() or not visible_only)]
            win = wins[0] if wins else None
        return win

    def do_activate(self):
        win = self._window(visible_only=True)
        if win is None:
            win = self._new_window()
        win.present()

    def do_open(self, files, n, hint):
        # dossier ouvert depuis une autre application (dock, clé USB, « gio open ») : un NOUVEL onglet,
        # comme la ligne de commande — avant, il remplaçait l'onglet en cours (dossier et sélection perdus)
        win = self._window(visible_only=True)
        locs = [f.get_path() or f.get_uri() for f in files]
        if win is None:
            win = self._new_window(locs[0])
            locs = locs[1:]
        for loc in locs:
            win.new_tab(loc)
        win.present()

    def do_command_line(self, cmd):
        opts = cmd.get_options_dict().end().unpack()
        if opts.get("version"):
            cmd.print_literal(f"{APP_NAME} {VERSION}\n")
            return 0
        cwd = cmd.get_cwd() or _cwd()
        args = cmd.get_arguments()[1:]
        if "--" in args:                 # « odysseus -- -dossier » : GApplication garde le « -- »
            i = args.index("--")
            args = args[:i] + args[i + 1:]
        locs, missing = [], []
        for a in args:
            if "://" in a and not a.startswith("file://"):
                locs.append(a)
            else:
                f = Gio.File.new_for_commandline_arg_and_cwd(a, cwd)
                path = f.get_path()
                if path and not os.path.lexists(path) and not _inside_archive(path):
                    # comme Nautilus : on le dit, au lieu d'un onglet muet sur le dossier personnel
                    missing.append(path)
                    cmd.printerr_literal(tr("Emplacement introuvable : {0}").format(path) + "\n")
                    continue
                locs.append(path or f.get_uri())
        dual = True if opts.get("dual") else None
        win = self._window(visible_only=True)    # jamais l'hôte caché des Propriétés venues du bureau
        pair = locs[1] if dual and len(locs) >= 2 else None    # --dual A B : un seul onglet A | B
        if win is None or opts.get("new-window"):
            win = self._new_window(locs[0] if locs else None, dual=dual)
            rest = locs[2:] if pair else locs[1:]
        else:
            if dual and locs:
                win.new_tab(locs[0])
                rest = locs[2:] if pair else locs[1:]
            else:
                rest = locs
            if dual and not win.is_dual():
                # pas l'action « dual » : elle bascule un état commun à la fenêtre et pouvait ÉTEINDRE le
                # double panneau du nouvel onglet ; _set_dual l'active sur l'onglet courant et resynchronise
                win._set_dual(True)
        if pair and win.is_dual():
            other = win.other_pane()
            if other:
                other.open(pair)
        for loc in rest:
            win.new_tab(loc)
        win.present()
        if missing:
            from .ui.common import toast
            msg = tr("Emplacement introuvable : {0}").format(", ".join(missing))
            GLib.timeout_add(300, lambda: (toast(win, msg), False)[1])
        if opts.get("search-content"):
            win.content_search(locs[0] if locs else "")
        return 0

    def _prefs(self, page: str = ""):
        from .ui.dialogs import PreferencesDialog
        d = PreferencesDialog()
        if page:
            d.set_visible_page_name(page)
        d.set_transient_for(self._window(visible_only=True))
        d.present()

    def _about(self):
        about = Adw.AboutWindow(transient_for=self._window(visible_only=True), modal=True,
            application_name=APP_NAME, application_icon=APP_ID, version=VERSION,
            developer_name="Tof",
            comments=tr("Gestionnaire de fichiers pour GNOME, inspiré de Nautilus.\n"
                        "Double panneau, colonnes, aperçu, archives, outils PDF et bien plus, intégrés."),
            website="https://github.com/ToFpon/Odysseus",
            license_type=Gtk.License.GPL_3_0,
        )
        # Notre lien plutôt que issue_url : libadwaita le traduit lui-même (sans pt_PT : « Reportar um problema »).
        about.add_link(tr("Signaler un problème"), "https://github.com/ToFpon/Odysseus/issues")
        about.add_credit_section(tr("Basé sur"), [tr("Les extensions Nautilus de Tof https://github.com/ToFpon/Nautilus-Extensions")])
        about.add_credit_section(tr("Traductions"), [
            "Marcos Gabriel de Araújo (português do Brasil) https://github.com/m4rcosg4briel",
            "Laurentino Martins (português de Portugal) https://github.com/lauren7ino"])
        about.add_acknowledgement_section(tr("Remerciements"), [
            "Ponce De Leon https://forum.zorin.com/u/Ponce-De-Leon",
            "Forpli https://forum.zorin.com/u/Forpli",
            "Zorin Forum Users https://forum.zorin.com/"])
        about.add_acknowledgement_section(tr("Moteurs"), ["7-Zip", "Ghostscript", "qpdf", "FFmpeg", "ripgrep",
                                                          "Poppler"])
        about.present()


def _process_name(name: str):
    """Nom du processus pour le noyau (/proc/PID/comm) : le Moniteur système, top, killall…
    affichaient « python3 ». Linux seulement ; ailleurs, rien ne change."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(15, ctypes.c_char_p(name.encode()[:15]), 0, 0, 0)     # 15 = PR_SET_NAME
    except (OSError, AttributeError):
        pass


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    if argv[1:] in (["--version"], ["-v"]):        # sans écran aussi (ssh) : GTK n'y démarre pas
        print(f"{APP_NAME} {VERSION}")
        return 0
    _process_name("odysseus")
    # En cas de plantage natif (GTK, GLib, Poppler…), afficher la pile Python de chaque fil
    import faulthandler
    faulthandler.enable(all_threads=True)
    # Fenêtre figée (« ne répond pas »), rien dans le terminal : « pkill -USR1 -x odysseus » écrit la
    # pile de chaque fil sur la sortie d'erreur, sans arrêter Odysseus (diagnostic d'un utilisateur à
    # distance : on voit l'appel qui bloque le fil principal)
    import signal
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    # lanceur installé : « python3 -c … », le nom du programme valait « -c » (WM_CLASS sous X11,
    # préfixe des messages GTK) ; comme Nautilus (org.gnome.Nautilus), l'identifiant de l'application
    GLib.set_prgname(APP_ID)
    app = OdysseusApp()
    return app.run(argv)
