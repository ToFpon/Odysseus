"""Panneau de fichiers : un emplacement affiché (dossier, archive, corbeille, résultats de recherche).

Un onglet contient un panneau, ou deux en mode double panneau. Chaque panneau a son historique,
son mode d'affichage (liste, grille, colonnes) et son modèle virtuel.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Optional

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk

from .. import features
from ..backend import archive, folder_columns, folder_sort, folder_view, formats, fsinfo, scanner, starred, trashwatch
from ..backend.engine import PasswordRequired, human_size
from ..backend.scanner import Rec
from ..i18n import ntr, tr
from ..settings import session_passwords, settings
from . import clipboard
from .archive_drag import DragCache
from .common import drop_locations, focus_later, markup_safe, same_or_descendant, shown
from .columns import MillerView
from .model import DirModel, Selection, fold, matches, query_words
from .other_locations import OTHER_URI, OtherLocations
from .this_pc import COMPUTER_URI, ThisPC
from .views import DRAG_PATHS, GRID_ZOOM, ZOOM, GridView, ListView

TRASH_URI = "trash:///"
SPECIAL_URIS = {"trash:///": tr("Corbeille"), "recent:///": tr("Récents"), starred.URI: tr("Favoris"),
                "network:///": tr("Réseau"),
                OTHER_URI: tr("Autres emplacements"), COMPUTER_URI: tr("Ce PC")}
# pages qui ne sont pas des dossiers : adresse → (classe, nom dans la pile)
PAGES = {OTHER_URI: (OtherLocations, "other"), COMPUTER_URI: (ThisPC, "computer")}
SEARCH_LIMIT = 20000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".cache", ".venv", "venv", ".tox"}


def is_uri(loc: str) -> bool:
    return "://" in loc and not loc.startswith("/")


def display_location(loc: str) -> str:
    if loc.startswith("file://"):
        return Gio.File.new_for_uri(loc).get_path() or loc
    return loc



def _path_kind(path: str) -> Optional[str]:
    if os.path.isdir(path):
        return "dir"
    if os.path.isfile(path):
        return "file"
    return None


def _same_fs(src: str, dest: str) -> bool:
    """Même disque (déplacer plutôt que copier, comme Nautilus) ? Sur un disque réseau : d'après les
    points de montage, sans stat (appelé à chaque mouvement du pointeur pendant un glisser)."""
    if "://" in src or "://" in dest:
        return src.split("/", 3)[:3] == dest.split("/", 3)[:3]     # même compte Google Drive
    if fsinfo.is_network(src) or fsinfo.is_network(dest):
        return fsinfo.volume_key(src) == fsinfo.volume_key(dest + "/")
    return os.lstat(src).st_dev == os.stat(dest).st_dev

class Pane(Gtk.Box):
    __gtype_name__ = "OdysseusPane"
    __gsignals__ = {
        "location-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "selection-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "activated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "context-menu": (GObject.SignalFlags.RUN_FIRST, None, (float, float, bool)),
        "open-in-tab": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "focused": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "files-dropped": (GObject.SignalFlags.RUN_FIRST, None, (object, str, str)),
        "message": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "sort-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, location: Optional[str] = None, view_mode: Optional[str] = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, css_classes=["file-pane"])
        # glisser hors d'une archive : éléments extraits d'avance (archive_drag.py)
        self.drag = DragCache(lambda: (self.archive_path, self.password, self.listing),
                              lambda msg: self.emit("message", msg))
        self.mode = "fs"              # fs, archive, search, trash, remote, other, starred
        self.location = os.path.expanduser("~")
        self.view_mode = view_mode or settings["view_mode"]
        if self.view_mode == "columns" and not features.enabled("column_view"):
            self.view_mode = "list"
        self.back_stack: list[tuple] = []
        self.forward_stack: list[tuple] = []
        # vue laissée par emplacement (sélection, défilement) : rendue par Précédent / Suivant, comme Nautilus
        self._left_views: dict = {}
        self._scroll_after: Optional[float] = None
        self._gone: list[tuple] = []        # dossiers affichés qui viennent de disparaître, et quand : `place_since`
        # archive ouverte
        self.archive_path = ""
        self.inner = ""
        self.password = ""
        self.listing: Optional[archive.ArchiveListing] = None
        # recherche
        self.search_root = ""
        self.search_query = ""
        self._search_cancel: Optional[threading.Event] = None
        self._select_after: Optional[list] = None
        self._load_token = 0
        self._refresh_gen = None

        self.model = DirModel()
        self.selection = Selection(self.model)
        self.model.selection = self.selection
        self.selection.connect("selection-changed", lambda *_: self._on_selection())
        self.model.connect("state", self._on_state)
        self.model.connect("reset", lambda *_: self._on_reset())
        self._empty_check_id = self._chosen = 0          # _chosen : nombre d'éléments choisis, annoncé
        self.model.connect("items-changed", self._on_items_changed)
        self.model.connect("gone", lambda m: self._climb_soon(m.location))

        self.top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)     # barre de chemin du double panneau
        self.append(self.top)
        self._build_strip()
        self._build_trash_bar()
        self._build_body()
        self._setup_drop()
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_: self.emit("focused"))
        self.add_controller(focus)
        click = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_capture_pressed)
        click.connect("released", self._on_capture_released)
        click.connect("cancel", lambda *_: self._on_capture_released(None))
        self.add_controller(click)
        self._settings_cb = self._on_setting
        settings.connect(self._settings_cb)
        folder_sort.listeners.append(self._on_folder_sort)
        folder_columns.listeners.append(self._on_folder_columns)
        starred.listeners.append(self._on_starred)
        self._clip_id = clipboard.state.connect("changed", lambda *_: self.refresh_rows())
        self.connect("destroy", lambda *_: self._cleanup())
        self.open(location or os.path.expanduser("~"), push=False)

    def _on_capture_pressed(self, gesture, n_press, _x, _y):
        self.emit("focused")
        self._check_location()
        # clic gauche sans Ctrl / Maj : voir Selection.do_select_item (double-clic sur une sélection)
        mods = gesture.get_current_event_state() & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        self.selection.clicking = gesture.get_current_button() == 1 and not mods
        if n_press == 1:
            self.selection.activated = False

    def _on_capture_released(self, *_):
        # la cellule sélectionne APRÈS nous (au relâchement) : on conclut une fois qu'elle l'a fait
        def done():
            self.selection.clicking = False
            delay = Gtk.Settings.get_default().get_property("gtk-double-click-time")
            self.selection.finish_click(delay)
            return False
        GLib.idle_add(done)

    def _cleanup(self):
        if getattr(self, "_retired", False):
            return
        self._retired = True
        try:
            settings.disconnect(self._settings_cb)
        except (TypeError, ValueError):
            pass
        try:
            clipboard.state.disconnect(self._clip_id)
        except TypeError:
            pass
        if self._on_folder_sort in folder_sort.listeners:
            folder_sort.listeners.remove(self._on_folder_sort)
        if self._on_folder_columns in folder_columns.listeners:
            folder_columns.listeners.remove(self._on_folder_columns)
        if self._on_starred in starred.listeners:
            starred.listeners.remove(self._on_starred)
        self.drag.forget()
        self.model.cancel()
        if self.miller is not None:
            self.miller.stop()
        # recherche dans les sous-dossiers et pages spéciales : continuaient en fond après la fermeture
        # de l'onglet (os.walk de /usr, moniteurs de volumes, réseau)
        self._stop_search()
        for page in self.pages.values():
            page.stop()

    def retire(self):
        """Panneau retiré de l'écran (sortie du double panneau, onglet fermé). En GTK 4, « destroy »
        n'arrive pas tant que Python garde une référence : sans ce ménage, réglages, presse-papiers
        et modèle continuaient d'agir sur des vues hors de toute fenêtre (lignes créées, colonnes
        montrées / cachées), ce qui corrompait GTK (segfault à la sortie du double panneau)."""
        self._cleanup()
        for view in (self.list_view.view, self.grid_view.view):
            if view.get_model() is not None:
                view.set_model(None)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_strip(self):
        """Bandeau d'archive, sur deux lignes pour tenir dans un demi-écran."""
        self.strip = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        box = Gtk.Box(spacing=14, css_classes=["archive-strip"])
        box.append(Gtk.Image(icon_name="package-x-generic", pixel_size=40, valign=Gtk.Align.CENTER))
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
        top = Gtk.Box(spacing=8)
        self.strip_title = Gtk.Label(xalign=0, css_classes=["title-4"], ellipsize=3, hexpand=True)
        self.strip_type = Gtk.Label(css_classes=["badge"], valign=Gtk.Align.CENTER)
        self.strip_lock = Gtk.Label(label=tr("🔒 chiffrée"), css_classes=["badge", "badge-lock"], visible=False,
                                    valign=Gtk.Align.CENTER)
        for w in (self.strip_title, self.strip_type, self.strip_lock):
            top.append(w)
        top.append(Gtk.Button(icon_name="window-close-symbolic", tooltip_text=tr("Fermer l'archive"),
                              action_name="win.close-archive", css_classes=["circular", "flat"]))
        col.append(top)
        bottom = Gtk.Box(spacing=6)
        self.strip_details = Gtk.Label(xalign=0, css_classes=["dim-label"], ellipsize=3, hexpand=True)
        bottom.append(self.strip_details)
        for icon, tip, action in (("dialog-information-symbolic", tr("Propriétés de l'archive"), "win.archive-info"),
                                  ("emblem-ok-symbolic", tr("Tester l'intégrité"), "win.archive-test"),
                                  ("list-add-symbolic", tr("Ajouter des fichiers…"), "win.archive-add")):
            bottom.append(Gtk.Button(icon_name=icon, tooltip_text=tip, action_name=action,
                                     css_classes=["circular", "flat"]))
        extract = Gtk.Button(css_classes=["pill", "suggested-action", "small-pill"], action_name="win.extract-all")
        extract.set_child(Adw.ButtonContent(icon_name="folder-download-symbolic", label=tr("Tout extraire")))
        bottom.append(extract)
        col.append(bottom)
        box.append(col)
        self.strip.set_child(box)
        self.append(self.strip)

    def _build_trash_bar(self):
        self.trash_bar = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        box = Gtk.Box(spacing=8, css_classes=["trash-bar"])
        box.append(Gtk.Label(label=tr("Corbeille"), xalign=0, hexpand=True, css_classes=["heading"]))
        self.restore_btn = Gtk.Button(label=tr("Restaurer"), action_name="win.restore")
        box.append(self.restore_btn)
        box.append(Gtk.Button(label=tr("Vider la corbeille…"), action_name="win.empty-trash",
                              css_classes=["destructive-action"]))
        self.trash_bar.set_child(box)
        self.append(self.trash_bar)

    def _build_body(self):
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120,
                               vexpand=True, hexpand=True)
        self.list_view = ListView(self)
        self.grid_view = GridView(self)
        for v in (self.list_view, self.grid_view):
            # Ctrl + molette : zoom, comme Nautilus. En capture, avant le défilement de la vue.
            zc = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL,
                                           propagation_phase=Gtk.PropagationPhase.CAPTURE)
            zc.connect("scroll", self._on_zoom_scroll)
            v.add_controller(zc)
        self._zoom_acc = 0.0
        self.miller: Optional[MillerView] = None
        self.pages: dict = {}             # pages spéciales créées à la demande (PAGES)
        self.stack.add_named(self.list_view, "list")
        self.stack.add_named(self.grid_view, "grid")
        self.empty = Adw.StatusPage(icon_name="folder-symbolic", title=tr("Dossier vide"), css_classes=["compact"])
        self.stack.add_named(self.empty, "empty")
        # dossier vide : la page remplace la vue, elle doit aussi ouvrir le menu du fond (Coller, Nouveau
        # dossier…), comme Nautilus ; à l'appui, comme dans la vue
        bg = Gtk.GestureClick(button=3)
        bg.connect("pressed", self._on_empty_click)
        self.empty.add_controller(bg)
        spin = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER,
                       halign=Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner(width_request=32, height_request=32)
        spin.append(self.spinner)
        self.loading_label = Gtk.Label(label=tr("Chargement…"), css_classes=["dim-label"])
        spin.append(self.loading_label)
        self.stack.add_named(spin, "loading")
        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic", title=tr("Impossible d'ouvrir"))
        self.stack.add_named(self.error_page, "error")
        # archive protégée : déverrouillage intégré
        self.lock_page = Adw.StatusPage(icon_name="channel-secure-symbolic", title=tr("Archive protégée"),
                                        description=tr("Les noms de fichiers sont chiffrés. Saisissez le mot de passe."))
        lock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER,
                           width_request=320)
        lb = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self.lock_entry = Adw.PasswordEntryRow(title=tr("Mot de passe"))
        self.lock_entry.connect("entry-activated", lambda *_: self._unlock())
        lb.append(self.lock_entry)
        lock_box.append(lb)
        ub = Gtk.Button(label=tr("Déverrouiller"), css_classes=["pill", "suggested-action"], halign=Gtk.Align.CENTER)
        ub.connect("clicked", lambda *_: self._unlock())
        lock_box.append(ub)
        self.lock_page.set_child(lock_box)
        self.stack.add_named(self.lock_page, "locked")

        self.overlay = Gtk.Overlay(vexpand=True)
        self.overlay.set_child(self.stack)
        self.floating = Gtk.Label(css_classes=["floating-bar"], halign=Gtk.Align.END, valign=Gtk.Align.END,
                                  visible=False, ellipsize=3, max_width_chars=90)
        self.floating.set_can_target(False)
        self.overlay.add_overlay(self.floating)
        # « aller au fichier » en tapant (réglage type_ahead) : ce qui a été tapé, en bas au centre
        self.type_ahead_label = Gtk.Label(css_classes=["osd", "type-ahead"], halign=Gtk.Align.CENTER,
                                          valign=Gtk.Align.END, visible=False)
        self.type_ahead_label.set_can_target(False)
        self.overlay.add_overlay(self.type_ahead_label)
        self._ta_text = ""
        self._ta_timer = 0
        # comme Nautilus : la barre s'efface tant que le pointeur est sur sa zone, pour ne pas cacher
        # la ligne du dessous (opacité seulement : elle garde sa place, on sait quand le pointeur sort)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._dodge_floating)
        motion.connect("leave", lambda *_: self.floating.remove_css_class("hidden"))
        self.overlay.add_controller(motion)
        self.append(self.overlay)

    def _setup_drop(self):
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)

        def over_miller_column(x: float, y: float) -> bool:
            if self.view_mode != "columns" or self.mode != "fs":
                return False
            w = self.overlay.pick(x, y, Gtk.PickFlags.DEFAULT)
            while w is not None and w is not self.overlay:
                if w.has_css_class("miller-column"):
                    return True
                w = w.get_parent()
            return False

        def hover(t, x, y):
            if over_miller_column(x, y):
                self.remove_css_class("drop-hover")
                return Gdk.DragAction(0)
            act = self.preferred_action(t.get_current_drop(), None)
            if act:
                self.add_css_class("drop-hover")
            else:
                self.remove_css_class("drop-hover")
            return act
        drop.connect("enter", hover)
        drop.connect("motion", hover)
        drop.connect("leave", lambda *_: self.remove_css_class("drop-hover"))

        def on_drop(t, value, x, y):
            self.remove_css_class("drop-hover")
            paths = drop_locations(value)
            if not paths:
                return False
            if self.mode == "archive":
                paths = [p for p in paths if "://" not in p]
                if paths:
                    self.emit("files-dropped", paths, "", "archive")
                return bool(paths)
            dest = self.drop_dir()             # smb://… ouvert par son URI : son chemin FUSE
            cur = t.get_current_drop()
            acts = int(cur.get_actions()) if cur is not None else 0
            if not dest or (acts != int(Gdk.DragAction.LINK) and any(same_or_descendant(p, dest) for p in paths)):
                return False
            self.handle_drop(paths, dest, cur)
            return True
        drop.connect("drop", on_drop)
        self.overlay.add_controller(drop)

    # ------------------------------------------------------------------
    # Glisser-déposer
    # ------------------------------------------------------------------
    def drag_paths(self) -> list[str]:
        if self.mode == "archive":
            return self._extract_for_drag()
        # Google Drive : par l'URI (le chemin FUSE n'a que des identifiants)
        return [r.path or r.uri for r in self.selected_recs()
                if r.path or (r.uri and fsinfo.is_gio_only_uri(r.uri))]

    def _drag_items(self) -> list:
        if self.mode != "archive":
            return []
        return [(r.get("inner", r.name), r.is_dir, r.size or 0) for r in self.selected_recs()]

    def _extract_for_drag(self) -> list[str]:
        """Glisser hors d'une archive : les fichiers extraits d'avance (voir archive_drag.DragCache)."""
        return self.drag.files_for(self._drag_items())

    def _decide_action(self, drop: Optional[Gdk.Drop], dest: str, paths: Optional[list] = None) -> str:
        """Comme Nautilus : déplacer sur le même disque, copier ailleurs ; Ctrl copie, Maj déplace."""
        acts = drop.get_actions() if drop is not None else Gdk.DragAction.COPY | Gdk.DragAction.MOVE
        if acts == Gdk.DragAction.COPY:
            return "copy"
        if acts == Gdk.DragAction.MOVE:
            return "move"
        if acts == Gdk.DragAction.LINK:
            return "link"
        if paths:
            try:
                if all(_same_fs(p, dest) for p in paths[:20]):
                    return "move"
            except OSError:
                pass
            return "copy"
        return "move"

    def drop_dir(self) -> Optional[str]:
        """Où va un dépôt dans le vide du panneau : le dossier affiché ; smb://… ouvert par son URI : son chemin
        FUSE ; Google Drive : l'URI (copie par GIO) ; ailleurs (recherche, corbeille…) : nulle part."""
        if self._gio_drop_dest():
            return self.location
        if self.mode == "remote" and self.current_dir():
            return self.current_dir()
        return self.location if self.mode == "fs" else None

    def preferred_action(self, drop: Optional[Gdk.Drop], rec: Optional[Rec]) -> Gdk.DragAction:
        if self.mode == "archive":
            return Gdk.DragAction.COPY
        # smb://… ouvert par son URI (NAS de la barre latérale) : le survol répondait « aucune action » et GTK
        # n'envoyait jamais le dépôt — rien ne se passait, alors que Ctrl+V marchait (retour d'un utilisateur)
        dest = (rec.path or rec.uri) if rec is not None else self.drop_dir()
        if not dest:
            return 0
        # Les drapeaux GTK ne supportent pas l'arithmétique en Python (acts - 1 vaut None) : en entier.
        acts = int(drop.get_actions()) if drop is not None else 0
        # comme Nautilus : déplacer sur le même disque, copier ailleurs ; glisser des éléments dans
        # leur propre dossier ou un dossier dans lui-même / un de ses sous-dossiers n'a pas de sens
        src = DRAG_PATHS if drop is not None and drop.get_drag() is not None else []
        if src and acts != int(Gdk.DragAction.LINK):
            if any(same_or_descendant(p, dest) for p in src):
                return 0
            if all(os.path.dirname(p.rstrip("/")) == dest.rstrip("/") for p in src):
                return 0
        if acts and not (acts & (acts - 1)):     # une seule action possible (touche enfoncée)
            return Gdk.DragAction(acts)
        try:
            same = _same_fs(src[0], dest) if src else True
        except OSError:
            same = True
        return Gdk.DragAction.MOVE if same else Gdk.DragAction.COPY

    def clear_drop_highlight(self):
        """Retire le cadre de dépôt de tous les panneaux : déposé sur une ligne, le panneau ne reçoit
        pas toujours « leave » et le cadre restait affiché."""
        root = self.get_root()
        for p in (root.all_panes() if hasattr(root, "all_panes") else [self]):
            p.remove_css_class("drop-hover")
            if p.miller is not None:
                p.miller.clear_drop_highlight()

    def _gio_drop_dest(self) -> bool:
        """Dossier Google Drive affiché : on peut y déposer (copie par GIO)."""
        return self.mode == "remote" and fsinfo.is_gio_only_uri(self.location)

    def handle_drop(self, paths: list[str], dest: str, drop: Optional[Gdk.Drop]):
        self.clear_drop_highlight()
        self.emit("files-dropped", paths, dest, self._decide_action(drop, dest, paths))

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def _current_entry(self) -> tuple:
        if self.mode == "archive":
            return ("archive", self.archive_path, self.inner)
        if self.mode == "search":
            return ("search", self.search_root, self.search_query)
        return ("loc", self.location)

    def _remember_view(self):
        """Sélection et défilement de l'emplacement qu'on quitte (rendus par Précédent / Suivant)."""
        if self.mode in ("other",) or (self.view_mode == "columns" and self.mode == "fs"):
            return
        v = self.active_view
        adj = v.get_vadjustment() if isinstance(v, Gtk.ScrolledWindow) else None
        names = [r.name for r in self.selected_recs()[:50]]
        key = self._current_entry()
        self._left_views.pop(key, None)
        self._left_views[key] = (names, adj.get_value() if adj is not None else None)
        while len(self._left_views) > 200:
            self._left_views.pop(next(iter(self._left_views)))

    def _came_from(self, before: tuple, target: tuple) -> Optional[str]:
        """Dossier d'où l'on remonte : « Précédent » de /a/b/c vers /a → « b » sélectionné (comme Nautilus)."""
        if before[0] != "loc" or target[0] != "loc" or is_uri(before[1]) or is_uri(target[1]):
            return None
        top = target[1].rstrip("/") or "/"
        inside = before[1].rstrip("/")
        prefix = top if top == "/" else top + "/"
        if not inside.startswith(prefix) or inside == top:
            return None
        return inside[len(prefix):].split("/", 1)[0] or None

    def _push(self):
        self._remember_view()
        cur = self._current_entry()
        if not self.back_stack or self.back_stack[-1] != cur:
            self.back_stack.append(cur)
            del self.back_stack[:-100]
        self.forward_stack.clear()

    def _go(self, e: tuple, before: Optional[tuple] = None):
        names, scroll = self._left_views.get(e, ([], None))
        child = self._came_from(before, e) if before else None
        if child:
            names = [child] + [n for n in names if n != child]
        if e[0] == "loc":
            self.open(e[1], push=False, select=names or None)
            self._scroll_after = scroll
            return
        if e[0] == "archive":
            if self.mode == "archive" and self.archive_path == e[1] and self.listing:
                self.open_inner(e[2], push=False)
            else:
                self.open_archive(e[1], e[2], push=False)
        elif e[0] == "search":
            # revenir à une recherche la relance (avant : dossier racine non filtré, alors que le champ
            # affichait encore la recherche)
            self.open(e[1], push=False)
            if e[2]:
                self.start_search(e[2], recursive=True, push=False)
        else:
            self.open(e[1], push=False)

    def go_back(self):
        if self.back_stack:
            self._remember_view()
            before = self._current_entry()
            self.forward_stack.append(before)
            self._go(self.back_stack.pop(), before)

    def go_forward(self):
        if self.forward_stack:
            self._remember_view()
            before = self._current_entry()
            self.back_stack.append(before)
            self._go(self.forward_stack.pop(), before)

    def parent_location(self) -> Optional[str]:
        if self.mode == "archive":
            return None
        if is_uri(self.location):
            parent = Gio.File.new_for_uri(self.location).get_parent()
            return parent.get_uri() if parent else None
        p = os.path.dirname(self.location.rstrip("/")) or "/"
        return None if p == self.location else p

    def can_go_up(self) -> bool:
        return self.mode == "archive" or self.parent_location() is not None

    def go_up(self):
        if self.mode == "archive":
            if self.inner:
                child = self.inner.rsplit("/", 1)[-1]
                self.open_inner(self.inner.rsplit("/", 1)[0] if "/" in self.inner else "")
                self.select_names([child])
            else:
                name = os.path.basename(self.archive_path)
                self.open(os.path.dirname(self.archive_path), select=[name])
            return
        if self.mode == "search":
            self.open(self.search_root)
            return
        parent = self.parent_location()
        if parent:
            child = os.path.basename(self.location.rstrip("/")) if not is_uri(self.location) else None
            self.open(parent, select=[child] if child else None)

    def refresh(self):
        if self.mode == "other":
            self.pages[self.location].refresh()
        elif self.mode == "archive":
            self.open_archive(self.archive_path, self.inner, push=False, password=self.password)
        elif self.mode == "search":
            self.start_search(self.search_query, recursive=True)
        elif self.mode == "starred":
            self._load_starred(keep=[r.path for r in self.selected_recs() if r.path])
        elif self.miller is not None and self.view_mode == "columns" and self.mode == "fs":
            self.miller.refresh()
        else:
            # F5 : suivre les chemins ou URI encore sélectionnés à la fin de la lecture.
            # Deux lignes GIO peuvent avoir le même nom affiché.
            self._select_after = None
            self.model.load(self.location, keep_selection=True)
            self._refresh_gen = self.model._gen

    def open(self, location: str, push: bool = True, select: Optional[list] = None) -> bool:
        """Ouvre un emplacement : dossier, URI GIO, archive, ou fichier (son dossier, fichier sélectionné)."""
        if self.type_ahead_active:
            self.type_ahead_cancel()
        loc = os.path.expanduser(location.strip())
        self._scroll_after = None           # posé par _go APRÈS l'ouverture (Précédent / Suivant seulement)
        self._gone = []                     # pareil, par _on_gone
        for v in (self.list_view, self.grid_view):
            v._set_rubberband(True)
        if loc.startswith("file://"):
            loc = Gio.File.new_for_uri(loc).get_path() or loc
        if loc in PAGES:
            self._open_other(loc, push)
            return True
        if loc == starred.URI:
            self._open_starred(push, select)
            return True
        if is_uri(loc):
            self._open_uri(loc, push, select)
            return True
        loc = os.path.abspath(loc)
        if loc.startswith("//"):
            loc = loc[1:]                   # abspath garde « // » (« //serveur/partage ») : dirname y tournait sans fin
        if fsinfo.is_gio_only(loc + "/"):
            # Google Drive / OneDrive : parcourus par GIO (vrais noms), jamais par le chemin FUSE
            uri = fsinfo.by_uri(loc + "/")
            if fsinfo.is_gio_only_uri(uri):
                self._open_uri(uri, push, select)
                return True
        # serveur peut-être injoignable : réponse attendue 0,3 s au plus, sinon on ouvre comme un
        # dossier — le panneau affiche le chargement, puis « Accès impossible » (lecture en fond)
        kind = fsinfo.bounded(_path_kind, loc, default="dir")
        if kind == "dir":
            self._open_dir(loc, push, select)
            return True
        if kind == "file":
            if features.available("archives") and formats.looks_like_archive(os.path.basename(loc)):
                self.open_archive(loc, push=push)
            else:
                self._open_dir(os.path.dirname(loc), push, [os.path.basename(loc)])
            return True
        # chemin à l'intérieur d'une archive : /chemin/archive.7z/dossier
        probe = loc
        while probe and probe != "/":
            if os.path.isfile(probe) and formats.is_archive(probe) and features.available("archives"):
                self.open_archive(probe, loc[len(probe):].strip("/"), push=push)
                return True
            probe = os.path.dirname(probe)
        self.emit("message", tr("Emplacement introuvable : {0}").format(loc))
        return False

    def _leave_special(self):
        self.drag.forget()
        for page in self.pages.values():
            page.stop()
        self._stop_search()
        self.strip.set_reveal_child(False)
        self.trash_bar.set_reveal_child(False)
        self.listing = None
        self.archive_path = ""
        self.password = ""

    def _open_dir(self, path: str, push: bool, select: Optional[list]):
        if push and (self.mode != "fs" or self.location != path):
            self._push()
        self._leave_special()
        if self.mode == "search":
            # Pendant la lecture du dossier, aucun résultat imbriqué ne doit rester activable.
            self.model.clear()
        self.mode = "fs"
        self.location = path
        self._select_after = select
        self._to_top = True              # nouvel emplacement : affiché depuis le début
        self.model.show_hidden = settings["show_hidden"]     # cachés montrés pour un fichier choisi : pas ailleurs
        before = self.view_mode
        self._take_place_view(path)
        self._take_place_sort()
        self.list_view.update_columns()
        self._load_token += 1
        if self.view_mode == "columns":
            # la vue en colonnes a ses propres modèles : ne pas relire le même dossier deux fois
            self.model.cancel()
            self.model.location = path
            self._ensure_miller().open(path)
        else:
            self.model.load(path)
        if features.enabled("samba_share"):
            from .share_dialog import refresh_soon       # emblème « partagé » à jour (nautilus-share)
            refresh_soon(self.refresh_rows)
        if self.view_mode == before or not self.model.loading:
            self._show_content()
        # vue propre au dossier (liste ↔ grille) : le modèle garde l'ancien dossier jusqu'à la fin de la
        # lecture ; montrée tout de suite, la nouvelle vue affichait un instant l'ANCIEN dossier dans la
        # nouvelle présentation (retour de Tof). L'ancienne vue reste jusqu'à « ready » (ou au sablier).
        self.emit("location-changed")

    def _open_other(self, uri: str, push: bool):
        """Page spéciale : « Autres emplacements » (disques, réseau, connexion à un serveur) ou
        « Ce PC » (dossiers et disques, comme sous Windows)."""
        if push and self.location != uri:
            self._push()
        self._leave_special()
        self.mode = "other"
        self.location = uri
        page = self.pages.get(uri)
        if page is None:                  # avant set_static, qui affiche déjà la page
            cls, name = PAGES[uri]
            page = self.pages[uri] = cls(self)
            self.stack.add_named(page, name)
        self.model.set_static(uri, [])
        page.refresh()
        self._show_content()
        self._update_floating()
        self.emit("location-changed")

    def _open_starred(self, push: bool, select: Optional[list] = None):
        """Page « Favoris » de Nautilus : les éléments marqués d'une étoile, d'où qu'ils viennent,
        avec la colonne Emplacement (comme une recherche)."""
        if push and self.location != starred.URI:
            self._push()
        self._leave_special()
        self.mode = "starred"
        self.location = starred.URI
        self._select_after = select
        self._to_top = True
        self._take_place_sort()
        self.list_view.update_columns()
        if self.view_mode == "columns":
            self.set_view_mode("list", save=False)
        self.model.set_static(starred.URI, [])
        self.model.loading = True                 # pas de page « Aucun fichier favori » avant la lecture
        self.model.emit("state", "loading")
        self._load_starred()
        self.emit("location-changed")

    def _load_starred(self, keep: Optional[list] = None):
        self._load_token += 1
        token = self._load_token
        home = os.path.expanduser("~")

        def work():
            recs = []
            for path in starred.starred_paths():
                r = scanner.rec_for_path(path)
                if r is None:
                    continue
                parent = os.path.dirname(path)
                r.set("location", tr("Dossier personnel") if parent == home else os.path.relpath(parent, home))
                recs.append(r)
            GLib.idle_add(done, recs)

        def done(recs):
            if token != self._load_token or self.mode != "starred":
                return False
            self.model.set_static(starred.URI, recs)
            names = keep if keep is not None else self._select_after
            self._select_after = None
            if names:
                self.select_paths(names)
            self._update_state()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _on_starred(self):
        """Étoiles changées (ici, dans une autre fenêtre ou par Nautilus) : page relue, étoiles redessinées."""
        if self.mode == "starred":
            self._load_starred(keep=[r.path for r in self.selected_recs() if r.path])
        else:
            self.refresh_rows()

    def select_paths(self, paths: list[str]):
        """Sélection par chemin (Favoris : deux éléments de même nom peuvent venir de dossiers différents)."""
        want = set(paths)
        self.model.select_recs([r for r in self.model.items if r.path in want])

    def _open_uri(self, uri: str, push: bool, select: Optional[list]):
        if push and self.location != uri:
            self._push()
        self._leave_special()
        self.mode = "trash" if uri.startswith("trash:") else "remote"
        self.location = uri
        self._select_after = select
        self._to_top = True              # nouvel emplacement : affiché depuis le début
        self.trash_bar.set_reveal_child(False)     # affichée une fois la corbeille lue, si non vide
        self._take_place_sort()
        self.list_view.update_columns()
        if self.view_mode == "columns":
            self.set_view_mode("list", save=False)
        self.model.load(uri)
        self.emit("location-changed")

    def mount_and_retry(self, window: Gtk.Window):
        """Emplacement réseau pas encore monté : le monter (mot de passe demandé), puis recharger."""
        f = Gio.File.new_for_uri(self.location)
        op = Gtk.MountOperation.new(window)

        def done(src, res):
            try:
                src.mount_enclosing_volume_finish(res)
            except GLib.Error as e:
                self.model.set_error(e.message)
                return
            self.model.load(self.location)
        f.mount_enclosing_volume(Gio.MountMountFlags.NONE, op, None, done)

    # ------------------------------------------------------------------
    # Archives
    # ------------------------------------------------------------------
    def open_archive(self, path: str, inner: str = "", push: bool = True, password: Optional[str] = None):
        path = os.path.abspath(path)
        if push:
            self._push()
        self._leave_special()
        if password is None:
            password = session_passwords.get(path, "")
        self.mode = "archive"
        self.archive_path = path
        self.location = os.path.dirname(path)
        self.inner = inner.strip("/")
        self.password = password or ""
        self.model.clear()
        self.list_view.update_columns()
        if self.view_mode == "columns":
            self.set_view_mode("list", save=False)
        self.strip_title.set_text(os.path.basename(path))
        _b, ext = formats.split_archive_name(os.path.basename(path))
        self.strip_type.set_text((ext or "?").upper())
        self.strip_details.set_text(tr("Lecture…"))
        self.strip_lock.set_visible(False)
        self.strip.set_reveal_child(True)
        self.loading_label.set_text(tr("Lecture de l'archive…"))
        self.stack.set_visible_child_name("loading")
        self.spinner.start()
        self.emit("location-changed")
        self._load_token += 1
        token = self._load_token
        pw = self.password

        def work():
            try:
                res, err = archive.list_archive(path, pw), None
            except Exception as e:  # noqa: BLE001
                res, err = None, e
            GLib.idle_add(self._archive_loaded, token, res, err)
        threading.Thread(target=work, daemon=True).start()

    def _archive_loaded(self, token, listing, err):
        if token != self._load_token or self.mode != "archive":
            return False
        self.spinner.stop()
        if isinstance(err, PasswordRequired):
            self.lock_page.set_description(tr("Les noms de fichiers sont chiffrés. Saisissez le mot de passe.")
                                           if not self.password else tr("Mot de passe incorrect, réessayez."))
            self.lock_entry.set_text("")
            self.strip_details.set_text(tr("Contenu verrouillé"))
            self.strip_lock.set_visible(True)
            self.stack.set_visible_child_name("locked")
            focus_later(self.lock_entry)
            self.emit("location-changed")
            return False
        if err is not None:
            self.strip_details.set_text(tr("Illisible"))
            self.error_page.set_title(tr("Archive illisible"))
            self.error_page.set_description(GLib.markup_escape_text(str(err)))
            self.stack.set_visible_child_name("error")
            self.emit("location-changed")
            return False
        self.listing = listing
        if self.password and settings["remember_passwords"]:
            session_passwords[self.archive_path] = self.password
        if self.inner and not listing.get(self.inner):
            self.inner = ""
        self._update_strip()
        self.open_inner(self.inner, push=False)
        return False

    def _unlock(self):
        pw = self.lock_entry.get_text()
        if pw:
            self.open_archive(self.archive_path, self.inner, push=False, password=pw)

    def open_inner(self, inner: str, push: bool = True):
        if not self.listing:
            return
        if push:
            self._push()
        self.inner = inner.strip("/")
        recs = []
        for e in self.listing.children(self.inner):
            r = Rec(e.name, None, e.is_dir)
            r.hidden = False
            r.key = scanner.sort_name(e.name)
            r.size = e.size or 0
            r.mtime = e.modified.timestamp() if e.modified else 0
            r.stat_ok = True
            r.set("inner", e.path)
            if e.packed is not None:
                r.set("packed", e.packed)
            if e.encrypted:
                r.set("encrypted", True)
                r.set("meta", {"emblems": ["channel-secure-symbolic"]})
            if e.is_dir:
                r.set("children", len(self.listing.children(e.path)))
            recs.append(r)
        self._take_place_sort()
        self.model.set_static(f"{self.archive_path}/{self.inner}", recs)
        self._show_content()
        self.emit("location-changed")

    def _update_strip(self):
        lst = self.listing
        phys = os.path.getsize(self.archive_path) if os.path.exists(self.archive_path) else 0
        total = lst.total_size
        typ = lst.info.get("Type", "")
        if typ:
            self.strip_type.set_text(typ.upper())
        parts = [ntr("{0} fichier", "{0} fichiers", lst.file_count).format(lst.file_count),
                 ntr("{0} dossier", "{0} dossiers", lst.dir_count).format(lst.dir_count), human_size(phys)]
        if total:
            parts.append(tr("{0} décompressés").format(human_size(total)))
            parts.append(tr("ratio {0} %").format(f"{100 * phys / total:.0f}"))
        self.strip_details.set_text("  ·  ".join(parts))
        self.strip_details.set_tooltip_text("\n".join(parts))
        self.strip_lock.set_visible(lst.encrypted)

    # ------------------------------------------------------------------
    # Recherche
    # ------------------------------------------------------------------
    def set_filter(self, text: str):
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            # La liste et la grille seront rechargées à la sortie des colonnes.
            # Garder leur filtre à jour sans reparcourir les lignes de l’ancien dossier.
            self.model.set_filter(text, publish=False)
            self.miller.set_filter(text)
            return
        self.model.set_filter(text)
        self._update_state()

    def start_search(self, query: str, recursive: bool, push: bool = True):
        """Filtre instantané du dossier, ou recherche récursive des noms dans les sous-dossiers."""
        query = query.strip()
        if not recursive or self.mode not in ("fs", "search") or is_uri(self.location if self.mode == "fs"
                                                                         else self.search_root):
            if self.mode == "search":
                self.open(self.search_root, push=False)
            self.set_filter(query)
            return
        if not query:
            if self.mode == "search":
                self.open(self.search_root, push=False)
            return
        root = self.search_root if self.mode == "search" else self.location
        if self.mode != "search" and push:
            self._push()
        self._stop_search()
        self.mode = "search"
        self.search_root = root
        self.search_query = query
        self.model.filter_text = ""
        self.model.set_static(root, [])
        self.list_view.update_columns()
        if self.view_mode == "columns":
            self.set_view_mode("list", save=False)
        cancel = threading.Event()
        self._search_cancel = cancel
        words = query_words(query)
        show_hidden = settings["show_hidden"]
        batch: list = []
        lock = threading.Lock()
        state = {"done": False, "count": 0}

        def work():
            try:
                walk()
            finally:
                # une exception (nom étrange, disque retiré…) laissait « done » faux : le pompage
                # tournait toutes les 120 ms à vie et la roue ne s'arrêtait jamais
                with lock:
                    state["done"] = True

        def walk():
            for dirpath, dirnames, filenames in fsinfo.walk(root):
                if cancel.is_set():
                    return
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and (show_hidden or not d.startswith("."))]
                rel = os.path.relpath(dirpath, root)
                rel = "" if rel == "." else rel
                for name, is_dir in [(d, True) for d in dirnames] + [(f, False) for f in filenames]:
                    if not show_hidden and name.startswith("."):
                        continue
                    if matches(words, fold(name)):
                        r = scanner.rec_for_path(os.path.join(dirpath, name))
                        if r is None:
                            continue
                        r.set("location", rel or os.path.basename(root) or root)
                        with lock:
                            batch.append(r)
                            state["count"] += 1
                            if state["count"] >= SEARCH_LIMIT:
                                return

        def pump():
            if cancel.is_set():
                return False
            with lock:
                # « fini » lu AVEC le lot : lu après, les derniers résultats ajoutés entre-temps étaient perdus
                # (audit 2026)
                done = state["done"]
                items = batch[:]
                batch.clear()
            self.model.append_static(items)
            if items:
                self._keep_best(query)
            self._update_state()
            if done:
                self.model.finish_static()
                self.spinner.stop()
                self._update_state(final=True)
                return False
            return True
        threading.Thread(target=work, daemon=True).start()
        GLib.timeout_add(120, pump)
        self._show_content()
        self.emit("location-changed")

    def _stop_search(self):
        if self._search_cancel is not None:
            self._search_cancel.set()
            self._search_cancel = None

    # ------------------------------------------------------------------
    # Vues
    # ------------------------------------------------------------------
    def _ensure_miller(self) -> MillerView:
        if self.miller is None:
            self.miller = MillerView(self)
            self.stack.add_named(self.miller, "columns")
        return self.miller

    def _take_place_view(self, path: str):
        """Réglage « Retenir la vue de chaque dossier » : liste ou grille du dossier, sinon la vue par
        défaut. Jamais en vue en colonnes (une façon de naviguer, elle reste telle quelle)."""
        if not settings["folder_view"] or self.view_mode == "columns":
            return
        self.view_mode = self.place_view(path, self.view_mode)

    def place_view(self, path: str, fallback: str) -> str:
        """Liste ou grille du dossier. Si le défaut est Colonnes, garder la vue précédente."""
        want = folder_view.get(path) or settings["view_mode"]
        return want if want in folder_view.MODES else fallback

    def set_view_mode(self, mode: str, save: bool = True):
        if mode == "columns" and (not features.enabled("column_view") or self.mode != "fs"):
            mode = "list" if mode == "columns" and self.mode != "fs" else mode
            if not features.enabled("column_view"):
                mode = "list"
        leaving_columns = self.view_mode == "columns" and mode != "columns"
        if mode != self.view_mode and self.type_ahead_active:
            self.type_ahead_cancel()
        self.view_mode = mode
        if save and settings["folder_view"] and self.mode == "fs":
            if mode in folder_view.MODES:
                folder_view.save(self.location, mode)   # Colonnes ne change pas le défaut non plus
        elif save:
            settings["view_mode"] = mode
        if leaving_columns and self.miller is not None:
            self.miller.stop()                     # plus de surveillance des dossiers des colonnes
        if mode == "columns":
            self._ensure_miller().open(self.location)
            if self.model.filter_text:
                self.set_filter(self.model.filter_text)
        elif self.mode == "fs" and (leaving_columns or self.model.location != self.location or self.model.static
                                    or (not self.model.all and not self.model.loading)):
            # en quittant les colonnes : le modèle n'a pas suivi leurs dossiers (seul son nom changeait),
            # la liste montrait l'ancien dossier sous le nom du nouveau
            self._take_place_sort()
            self.model.load(self.location)
        self._show_content()
        GLib.idle_add(self.focus_view)
        self.emit("location-changed")

    @property
    def active_view(self):
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            return self.miller
        return self.grid_view if self.view_mode == "grid" else self.list_view

    @property
    def list_zoom(self) -> tuple:
        return ZOOM.get(settings["list_zoom"], ZOOM["small"])

    @property
    def grid_icon_size(self) -> int:
        return GRID_ZOOM.get(settings["grid_zoom"], GRID_ZOOM["medium"])

    def columns_location(self, path: str):
        """La vue en colonnes a changé de dossier courant (sans reconstruire la chaîne)."""
        if path != self.location:
            self._push()
            self.location = path
            self.model.location = path
            self.emit("location-changed")

    def _attach_views(self):
        """Seule la vue affichée reçoit le modèle : une vue cachée construirait sinon des milliers
        de cellules pour rien (mesuré : 2 000 cases de grille et 200 000 objets demandés)."""
        if getattr(self, "_retired", False):
            return
        want = None if (self.view_mode == "columns" and self.mode == "fs") else self.view_mode
        target = self.selection if want == "list" else None
        if self.list_view.view.get_model() is not target:
            self.list_view.view.set_model(target)
        self.grid_view.attach(self.selection if want == "grid" else None)

    def _show_content(self):
        if self.mode == "other":
            self.stack.set_visible_child_name(PAGES[self.location][1])
            return
        self._attach_views()
        if self.stack.get_visible_child_name() == "locked" and self.mode == "archive" and not self.listing:
            return
        name = "grid" if self.view_mode == "grid" else "list"
        if self.view_mode == "columns" and self.mode == "fs":
            self.stack.set_visible_child_name("columns")
            return
        if self.model.error:
            self.stack.set_visible_child_name("error")
        elif not self.model.items and not self.model.loading and self.mode != "search":
            self._fill_empty()
            self.stack.set_visible_child_name("empty")
        else:
            left_page = self.stack.get_visible_child_name() in {n for _c, n in PAGES.values()}
            self.stack.set_visible_child_name(name)
            if left_page:
                self._focus_from_page()

    def _focus_from_page(self):
        """Dossier ouvert depuis Autres emplacements / Ce PC : le focus restait sur la ligne cliquée de
        la page, devenue invisible (ou GTK le remontait sur un conteneur) ; taper « u » ne faisait
        rien ou Entrée rouvrait « / ». La vue des fichiers prend le focus, comme dans Nautilus."""
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if self.lost_focus(focus):
            GLib.idle_add(self.focus_view)

    def lost_focus(self, focus) -> bool:
        """Focus nulle part d'utile : sur une page cachée (Autres emplacements, Ce PC), sur personne,
        ou sur un conteneur du panneau (GTK y remonte le focus quand la ligne cliquée disparaît)."""
        return (focus is None or self.is_ancestor(focus)
                or any(focus is pg or focus.is_ancestor(pg) for pg in self.pages.values()))

    def _on_empty_click(self, _gesture, _n, x, y):
        ok, pt = self.empty.compute_point(self, Graphene.Point().init(x, y))
        self.emit("context-menu", pt.x if ok else x, pt.y if ok else y, False)

    def _fill_empty(self):
        if self.model.filter_text:
            self.empty.set_icon_name("edit-find-symbolic")
            self.empty.set_title(tr("Aucun résultat"))
            self.empty.set_description(tr("Rien ne correspond à « {0} »").format(markup_safe(self.model.filter_text)))
        elif self.mode == "starred":
            self.empty.set_icon_name("starred-symbolic")         # comme Nautilus
            self.empty.set_title(tr("Aucun fichier favori"))
            self.empty.set_description("")
        elif self.mode == "trash":
            self.empty.set_icon_name("user-trash-symbolic")
            self.empty.set_title(tr("La corbeille est vide"))
            self.empty.set_description("")
        elif self.mode == "archive":
            self.empty.set_icon_name("package-x-generic-symbolic")
            self.empty.set_title(tr("Dossier vide"))
            self.empty.set_description(tr("Déposez des fichiers ici pour les ajouter à l'archive."))
        else:
            self.empty.set_icon_name("folder-symbolic")
            self.empty.set_title(tr("Dossier vide"))
            self.empty.set_description("")

    def _on_state(self, _m, state):
        if state == "loading":
            if self.view_mode != "columns" or self.mode != "fs":
                self.loading_label.set_text(tr("Chargement…"))
                self.stack.set_visible_child_name("loading")
                self.spinner.start()
            return
        self.spinner.stop()
        refreshed = self._refresh_gen == self.model._gen
        self._refresh_gen = None
        if state == "error":
            if self.model.error_code == Gio.IOErrorEnum.NOT_MOUNTED and self.mode == "remote":
                win = self.get_root()
                if isinstance(win, Gtk.Window):
                    self.mount_and_retry(win)
                    return
            self.error_page.set_title(tr("Accès impossible"))
            self.error_page.set_description(GLib.markup_escape_text(self.model.error or ""))
            self.stack.set_visible_child_name("error")
            return
        self._show_content()
        if self._select_after:
            names, self._select_after = self._select_after, None
            self.select_names(names)
            if self._scroll_after is not None:
                self._restore_scroll(self._scroll_after)
                self._scroll_after = None
        elif self._scroll_after is not None:
            self._restore_scroll(self._scroll_after)
            self._scroll_after = None
        elif refreshed and not self.selection.bits.is_empty():
            self.scroll_to(self.selection.bits.get_minimum())
        elif getattr(self, "_to_top", False) and state == "ready":
            if self.mode == "fs" and self.view_mode != "columns" and self.model.filter_text:
                # Retour de recherche récursive : le filtre a précédé la lecture du dossier.
                self.select_best(self.model.filter_text)
            else:
                self._scroll_top()
        if state == "ready":
            self._to_top = False
            if self.mode == "remote" and fsinfo.is_gio_only_uri(self.location):
                self.emit("location-changed")   # Google Drive : noms du chemin appris par la lecture
        self._update_state()
        if self.mode == "trash" and state == "ready":
            self._check_trash()

    def _check_trash(self):
        """Bug de GVfs : gvfsd-trash finit par ne plus voir les corbeilles des autres disques. On compte
        nous-mêmes (dans un fil : un disque peut être lent) ; s'il en manque, relance et relecture."""
        def work():
            if trashwatch.wake():
                GLib.idle_add(lambda: (self.mode == "trash" and not getattr(self, "_retired", False)
                                       and self.refresh(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _on_items_changed(self, _m, pos, removed, added):
        """Fichier arrivé dans un dossier vide (copie, surveillance) ou dernier fichier supprimé :
        passer de la page « Dossier vide » à la liste, et inversement. Jamais PENDANT le signal :
        _show_content rebranche la vue sur le modèle, et GTK (GtkListItemManager) est alors au milieu
        de son propre traitement de items-changed — l'état devient incohérent et GTK plante plus
        tard (segfault vu après un glisser vers un panneau vide)."""
        if removed and self.view_mode == "grid":
            self._keep_grid_place(pos)
        if not (removed or added) or self._empty_check_id:
            return
        self._empty_check_id = GLib.idle_add(self._check_empty_page)

    def _keep_grid_place(self, pos: int):
        """Bug de Gtk.GridView (GTK 4.14) : la case qui a le FOCUS clavier retirée (photo cliquée puis Suppr), la
        grille retombe en haut à la mise en page suivante — dans un dossier de 300 photos, il fallait redescendre
        après chaque suppression (retour d'un utilisateur ; Nautilus garde sa place). La position est notée ici
        (encore juste pendant le signal), remise si la grille a sauté, et le focus va à la voisine."""
        view = self.active_view
        grid = getattr(view, "view", None)
        win = self.get_root()
        focus = win.get_focus() if isinstance(win, Gtk.Window) else None
        # seulement si la case retirée AVAIT le focus — GTK l'a déjà DÉTACHÉE quand ce signal nous arrive (plus
        # dans la fenêtre : get_root() vide). Une autre case retirée (relecture d'un NAS, fichier supprimé par un
        # autre programme) ne fait pas sauter la grille : scroll_to l'y aurait ramenée (audit 2026)
        if not isinstance(grid, Gtk.GridView) or focus is None or focus.get_root() is not None:
            return
        adj = view.get_vadjustment()
        value = adj.get_value()

        def restore():
            if self.get_root() is None or self.view_mode != "grid":
                return False
            if adj.get_value() < value - 1:
                adj.set_value(min(value, max(0.0, adj.get_upper() - adj.get_page_size())))
            n = self.model.get_n_items()
            if n:
                grid.scroll_to(min(pos, n - 1), Gtk.ListScrollFlags.FOCUS, None)    # visible : pas de défilement
            return False
        GLib.idle_add(restore)

    def _climb_soon(self, place: str):
        """Le dossier affiché n'est plus là. Un instant après : « rm -rf » emporte aussi ses parents, un par un, et un
        dossier vidé puis recréé (compilation, git) est déjà revenu."""
        GLib.timeout_add(100, self._on_gone, place)

    def _on_gone(self, place: str):
        """Dossier affiché supprimé, jeté ou déplacé : remonter au plus proche parent existant."""
        if getattr(self, "_retired", False) or self.mode != "fs" or not place or self.location != place:
            return False
        if fsinfo.is_folder(self.location):
            self.refresh()
            return False
        child, up = self.location, os.path.dirname(self.location.rstrip("/"))
        while up and up != "/" and not fsinfo.is_folder(up):
            child, up = up, os.path.dirname(up)
        there = fsinfo.bounded(os.path.lexists, child, default=False)
        gone = [*self._gone, (self.location, time.time())]
        self.open(up or "/", push=False, select=[os.path.basename(child)] if there else None)
        self._gone = gone
        if not fsinfo.is_folder(self.location):     # parti à son tour, avant d'être surveillé : nul autre ne le dira
            self._climb_soon(self.location)
        return False

    def place_since(self, since: float) -> str:
        """Le dossier affiché, ou celui qui l'était et a disparu depuis since (`Job.started`) : l'opération qui se
        termine l'a peut-être déplacé. Vers un autre disque, les originaux partent un par un ; le panneau remonte
        au dossier parent sans attendre la fin."""
        return next((place for place, when in self._gone if when >= since), self.location)

    def _check_location(self):
        """Au clic dans le panneau : un parent renommé ou supprimé par un autre programme n'est pas vu
        par la surveillance du dossier affiché ; un seul stat, disques locaux seulement."""
        if (self.mode == "fs" and self.location and not is_uri(self.location)
                and not fsinfo.is_network(self.location)        # serveur mort : stat bloquerait
                and not os.path.isdir(self.location)):
            self._climb_soon(self.location)

    def follow_move(self, old: str, new: str, place: str = ""):
        """Un dossier affiché (ou un de ses parents) a été renommé / déplacé dans Odysseus : suivre. place : voir
        `place_since`."""
        if getattr(self, "_retired", False) or self.mode != "fs" or not self.location:
            return
        old, place = old.rstrip("/"), place or self.location
        if place == old or place.startswith(old + "/"):
            self.open(new.rstrip("/") + place[len(old):], push=False)

    def _check_empty_page(self):
        self._empty_check_id = 0
        if self.model.loading or self.get_root() is None:
            return False
        if self._chosen != self.selection.bits.get_size():      # supprimé : l'encart et l'aperçu le gardaient
            self._on_selection()
        if self.mode == "search":
            return False
        empty_shown = self.stack.get_visible_child_name() == "empty"
        if empty_shown == bool(self.model.items):
            self._show_content()
            self._update_floating()
        return False

    def _on_reset(self):
        if not self.model.loading:
            self._show_content()
        self.emit("selection-changed")

    def _update_state(self, final: bool = False):
        if self.mode == "search":
            n = len(self.model.items)
            if not final and self._search_cancel is not None:
                self.floating.set_text(ntr("Recherche… {0} résultat", "Recherche… {0} résultats", n).format(n))
                self.floating.set_visible(True)
                self.stack.set_visible_child_name(self.view_mode if self.view_mode != "columns" else "list")
                return
            if n == 0:
                self.empty.set_icon_name("edit-find-symbolic")
                self.empty.set_title(tr("Aucun résultat"))
                self.empty.set_description(tr("Rien ne correspond à « {0} »").format(markup_safe(self.search_query)))
                self.stack.set_visible_child_name("empty")
            if final:
                self._search_cancel = None
            self._update_floating()
            return
        # comme Nautilus : pas de barre « Restaurer / Vider » quand la corbeille est vide
        self.trash_bar.set_reveal_child(self.mode == "trash" and not self.model.loading and bool(self.model.all))
        self._show_content()
        self._update_floating()

    def refresh_rows(self):
        self.model.refresh_rows()
        if self.miller is not None:
            self.miller.refresh_rows()

    # -- tri propre à chaque dossier, comme Nautilus (backend/folder_sort.py) --------------------
    def sort_place(self) -> Optional[str]:
        """Clé sous laquelle le tri de l'emplacement affiché est enregistré (None : pas enregistré)."""
        if self.mode == "fs":
            if self.view_mode == "columns" and self.miller is not None:
                return self.miller.current_dir() or self.location
            return self.location
        if self.mode in ("trash", "remote", "starred"):
            return self.location
        if self.mode == "archive":
            return f"archive:{self.archive_path}/{self.inner}"
        return None                      # recherche : tri du dossier de départ, non enregistré

    def place_sort(self, place: Optional[str] = None) -> tuple[str, bool]:
        if place is None:
            place = self.sort_place()
        saved = folder_sort.get(place) if place else None
        if saved is None and self.mode == "trash":
            return ("date", True)          # comme Nautilus : les derniers mis à la corbeille d'abord
        return saved or (settings["sort_key"], settings["sort_reverse"])

    def current_sort(self) -> tuple[str, bool]:
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            col = self.miller.active_column
            if col is not None:
                return col.model.sort_key, col.model.sort_reverse
        return self.model.sort_key, self.model.sort_reverse

    def _take_place_sort(self):
        """Avant de charger un emplacement : son tri, sans retrier l'ancien contenu."""
        place = self.location if self.mode == "fs" else self.sort_place()
        self.model.sort_key, self.model.sort_reverse = self.place_sort(place)
        self.list_view.sync_sort()
        self.emit("sort-changed")

    def set_sort(self, key: str, reverse: bool):
        """Tri choisi (menu, en-tête de colonne) : pour ce dossier seulement, comme dans Nautilus."""
        place = self.sort_place()
        if (key, reverse) == self.current_sort() and (not place or (key, reverse) == self.place_sort(place)):
            return
        if place:
            folder_sort.save(place, key, reverse)       # chaque panneau qui l'affiche suit (_on_folder_sort)
        else:
            self._resort(key, reverse)

    def _resort(self, key: str, reverse: bool):
        if key != self.model.sort_key or reverse != self.model.sort_reverse:
            self.model.set_sort(key, reverse)
        self.list_view.sync_sort()
        self.emit("sort-changed")

    def _on_folder_sort(self, place: str, key: str, reverse: bool):
        in_columns = self.miller is not None and self.view_mode == "columns" and self.mode == "fs"
        matched_col = self.miller.sync_sort(place) if in_columns else False
        target = self.location if self.mode == "fs" else self.sort_place()
        if place == target:
            if in_columns:
                self.model.sort_key, self.model.sort_reverse = key, reverse
                self.list_view.sync_sort()
            else:
                self._resort(key, reverse)
                return
        if matched_col:
            self.emit("sort-changed")

    # -- colonnes de la vue en liste (sélecteur « Colonnes visibles », comme Nautilus 46) ----------
    def column_place(self) -> Optional[str]:
        """Dossier dont les colonnes peuvent être propres (dossier local affiché), sinon None."""
        return self.location if self.mode == "fs" and self.location and self.location.startswith("/") else None

    def column_prefs(self) -> tuple[list, list, bool]:
        """(colonnes visibles, ordre, propres au dossier ?) pour ce qui est affiché."""
        own = folder_columns.get(self.column_place())
        if own is not None:
            return own[0], own[1], True
        return list(settings["list_columns"]), list(settings["column_order"]), False

    def set_column_prefs(self, visible: list, order: list, folder_only: Optional[bool] = None):
        """Enregistre les colonnes : pour ce dossier s'il a les siennes (ou folder_only), sinon par défaut."""
        if folder_only is None:
            folder_only = self.column_prefs()[2]
        place = self.column_place()
        if folder_only and place:
            folder_columns.save(place, list(visible), list(order))
        else:
            settings["column_order"] = list(order)
            settings["list_columns"] = list(visible)

    def _on_folder_columns(self, place: str):
        if place == self.column_place():
            self.list_view.update_columns()
            self.refresh_rows()

    def _on_setting(self, key, value):
        if key == "show_hidden":
            self.model.set_show_hidden(value)
            if self.miller is not None:
                self.miller.set_show_hidden(value)
            self._update_state()
        elif key == "folders_first":
            self.model.folders_first = value
            if self.miller is not None and self.view_mode == "columns" and self.mode == "fs":
                self.miller.sync_sort()
            else:
                self.model.set_sort(self.model.sort_key, self.model.sort_reverse, value)
        elif key in ("sort_key", "sort_reverse") and self.mode != "search":
            if self.miller is not None and self.view_mode == "columns" and self.mode == "fs":
                self.miller.sync_sort()
                self.model.sort_key, self.model.sort_reverse = self.place_sort(self.location)
                self.list_view.sync_sort()
                self.emit("sort-changed")
            else:
                self._resort(*self.place_sort())         # tri par défaut changé : dossiers sans tri à eux
        elif key in ("list_zoom", "grid_zoom"):
            self.list_view.apply_zoom()
            self.refresh_rows()
        elif key in ("list_columns", "column_order", "features"):
            self.list_view.update_columns()
            self.refresh_rows()
            if key == "features" and self.view_mode == "columns" and not features.enabled("column_view"):
                self.set_view_mode("list", save=False)
        elif key in ("hidden_dim_mode", "thumbnails"):
            self.refresh_rows()
        elif key == "single_click":
            self.list_view.view.set_single_click_activate(value)
            self.grid_view.view.set_single_click_activate(value)

    # ------------------------------------------------------------------
    # Sélection
    # ------------------------------------------------------------------
    def _on_selection(self):
        self._chosen = self.selection.bits.get_size()
        self._update_floating()
        if self.mode == "archive":
            self.drag.queue(self._drag_items)
        self.emit("selection-changed")

    def selected_recs(self) -> list[Rec]:
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            return self.miller.selected_recs()
        return self.model.selected_recs()

    def selected_paths(self) -> list[str]:
        return [r.path for r in self.selected_recs() if r.path]

    def current_dir(self) -> str:
        """Dossier local où créer ou coller des éléments (vide si impossible)."""
        if self.mode == "fs":
            if self.view_mode == "columns" and self.miller is not None:
                return self.miller.current_dir() or self.location
            return self.location
        if self.mode == "archive":
            return os.path.dirname(self.archive_path)
        if self.mode == "search":
            return self.search_root
        if self.mode == "starred":
            return ""
        if fsinfo.is_gio_only_uri(self.location):
            return ""            # Google Drive : opérations par GIO (_gio_dir), pas par le chemin FUSE
        f = Gio.File.new_for_uri(self.location) if is_uri(self.location) else None
        return f.get_path() if f is not None and f.get_path() else ""

    def work_dir(self) -> str:
        """Où copier, déplacer, créer dans ce panneau : dossier local, chemin FUSE d'un smb://…, sinon l'URI (Google
        Drive, admin://). Vide : recherche, corbeille, archive, Réseau, Récents…"""
        if self.mode == "fs" or self.mode == "remote" and not self.location.startswith(("network:", "recent:")):
            return self.current_dir() or self.location
        return ""

    # -- taper pour aller au fichier (réglage type_ahead) -----------------------
    TYPE_AHEAD_RESET = 1000     # ms sans frappe : on repart de zéro

    @property
    def type_ahead_active(self) -> bool:
        return bool(self._ta_text)

    def type_ahead(self, ch: str):
        """Lettre tapée : le premier élément dont le nom commence par le texte tapé est sélectionné,
        la liste reste entière (comme Nemo, Thunar, l'ancien Nautilus)."""
        self._ta_text += ch
        self._ta_restart()
        self._ta_select()

    def type_ahead_back(self):
        self._ta_text = self._ta_text[:-1]
        if not self._ta_text:
            self.type_ahead_cancel()
            return
        self._ta_restart()
        self._ta_select()

    def type_ahead_cancel(self):
        self._ta_text = ""
        if self._ta_timer:
            GLib.source_remove(self._ta_timer)
            self._ta_timer = 0
        self.type_ahead_label.set_visible(False)

    def _ta_restart(self):
        if self._ta_timer:
            GLib.source_remove(self._ta_timer)
        self._ta_timer = GLib.timeout_add(self.TYPE_AHEAD_RESET, self._ta_expire)

    def _ta_expire(self):
        self._ta_timer = 0
        self.type_ahead_cancel()
        return False

    def _active_model(self) -> Optional[DirModel]:
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            col = self.miller.active_column
            return col.model if col is not None else None
        return self.model

    def _ta_select(self):
        model = self._active_model()
        if model is None:
            return
        needle = fold(self._ta_text)
        items = model.items
        folded = model.folded
        found = next((i for i, r in enumerate(items) if folded(r).startswith(needle)), -1)
        self.type_ahead_label.set_label(self._ta_text)
        self.type_ahead_label.set_visible(True)
        # rien ne commence ainsi : l'encart le signale, la sélection ne bouge pas
        (self.type_ahead_label.remove_css_class if found >= 0 else self.type_ahead_label.add_css_class)("error")
        if found >= 0 and model.selection:
            model.selection.set_selection(Gtk.Bitset.new_range(found, 1), Gtk.Bitset.new_range(0, len(items)))
            self.scroll_to(found, model)

    def move_selection(self, direction: str):
        """Sélection d'un cran (aperçu rapide : flèches tapées dans Sushi). En grille, haut / bas
        sautent d'une rangée ; en colonnes, on reste dans la colonne active."""
        model = self._active_model()
        items = model.items if model is not None else []
        if not items or not model.selection:
            return
        sel = model.selection.get_selection()
        if sel.get_size():
            pos = sel.get_nth(0)
            step = 1
            if direction in ("up", "down") and self.view_mode == "grid":
                step = max(1, self.grid_view.view.get_max_columns())
            pos += step if direction in ("down", "right") else -step
            pos = max(0, min(len(items) - 1, pos))
        else:
            pos = 0 if direction in ("down", "right") else len(items) - 1
        model.selection.set_selection(Gtk.Bitset.new_range(pos, 1), Gtk.Bitset.new_range(0, len(items)))
        self.scroll_to(pos, model)

    def select_best(self, query: str):
        """Recherche : comme Nautilus, le meilleur résultat est sélectionné, Entrée l'ouvre. Nom
        identique, puis qui commence par le texte, puis le plus court ; à égalité, l'ordre affiché."""
        words = query_words(query)
        needle = " ".join(words)
        items = self.model.items
        if not needle or not items or not self.model.selection or self.view_mode == "columns":
            return
        best, key = -1, None
        folded = self.model.folded
        for i, r in enumerate(items):
            f = folded(r)
            k = (0 if f == needle else 1 if f.startswith(words[0]) else 2, len(f), i)
            if key is None or k < key:
                best, key = i, k
        if items[best] is getattr(self, "_auto_pick", None) and self.model.selection.is_selected(best):
            return          # inchangé : ne pas ramener la vue sur lui à chaque lot de résultats
        self._auto_pick = items[best]
        self.model.selection.set_selection(Gtk.Bitset.new_range(best, 1), Gtk.Bitset.new_range(0, len(items)))
        self.scroll_to(best)

    def _keep_best(self, query: str):
        """Résultats qui arrivent au fil de la recherche : le meilleur reste sélectionné, tant que
        l'utilisateur n'a pas choisi lui-même."""
        sel = self.selected_recs()
        if not sel or (len(sel) == 1 and sel[0] is getattr(self, "_auto_pick", None)):
            self.select_best(query)

    def select_names(self, names: list[str]):
        if not names:
            return
        if not self.model.show_hidden and any(r.hidden and r.name in names for r in self.model.all):
            # ShowItems / « ouvrir le dossier » d'un fichier caché : comme Nautilus, on montre les
            # fichiers cachés de ce panneau (sans changer la préférence)
            self.model.set_show_hidden(True)
        self.model.select_names(names)
        first = self.model.find_name(names[0])
        if first >= 0:
            self.scroll_to(first)

    def select_soon(self, names: list[str], delay: int = 300):
        """Sélectionne ce qui vient d'être créé, copié ou renommé. La liste l'apprend un peu après (surveillance) ; pour
        un téléphone ou un partage, à la fin d'une relecture qui peut durer : attendue 5 s environ."""
        if self.model.loading:
            self.model.connect_once_ready(lambda: self.select_names(names))
            return
        place, left = self.location, 16

        def attempt():
            nonlocal left
            left -= 1
            if left and names and self.model.rereading and self.model.find_name(names[0]) < 0:
                return True
            if self.location == place:
                self.select_names(names)
            return False
        GLib.timeout_add(delay, attempt)

    def _on_zoom_scroll(self, ctrl, _dx, dy):
        if not ctrl.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            return False
        # pavé tactile : petits pas cumulés ; molette : un cran = un niveau
        self._zoom_acc += dy
        steps = int(self._zoom_acc)
        if steps:
            self._zoom_acc -= steps
            win = self.get_root()
            for _ in range(abs(steps)):
                win.activate_action("win.zoom-out" if steps > 0 else "win.zoom-in", None)
        return True

    def _scroll_top(self):
        """Dossier ouvert : la vue repart du début. Gtk.ListView / GridView gardent sinon la position
        de défilement du dossier précédent (le modèle est le même, seul son contenu change)."""
        v = self.active_view
        adj = v.get_vadjustment() if isinstance(v, Gtk.ScrolledWindow) else None
        if adj is not None:
            adj.set_value(0)
            GLib.idle_add(lambda: (adj.set_value(0), False)[1])     # après la mise en page des lignes

    def _restore_scroll(self, value: float):
        """Défilement laissé à cet emplacement, remis APRÈS le scroll_to de la sélection (idle suivant) et
        une seconde fois une fois les lignes mises en page (la hauteur totale n'est connue qu'alors)."""
        v = self.active_view
        adj = v.get_vadjustment() if isinstance(v, Gtk.ScrolledWindow) else None
        if adj is None:
            return

        where = self.location

        def put():
            # Alt+← tenu enfoncé : le second essai (120 ms) arrivait sur le dossier SUIVANT
            if v.get_root() is not None and self.location == where:
                adj.set_value(min(value, max(0.0, adj.get_upper() - adj.get_page_size())))
            return False
        GLib.idle_add(put)
        GLib.timeout_add(120, put)

    def scroll_to(self, pos: int, model: Optional[DirModel] = None):
        """`pos` est un rang dans `model` (self.model par défaut). En colonnes, self.model est caché et garde
        souvent un autre dossier : son rang mènerait à un autre fichier dans la colonne active."""
        model = self.model if model is None else model      # un modèle vide est « faux »
        if model is not self._active_model():
            return
        columns = self.view_mode == "columns" and self.miller is not None and self.mode == "fs"
        target = self.miller.active_column if columns else self.active_view
        # position résolue AU MOMENT de l'idle : un lot de recherche ou une ligne insérée entre-temps
        # faisait défiler vers un autre élément
        items = model.items
        rec = items[pos] if 0 <= pos < len(items) else None

        def go():
            if target.get_root() is not None:
                i = model.index_of(rec) if rec is not None else -1
                target.scroll_to(i if i >= 0 else pos)
            return False
        GLib.idle_add(go)

    def _active_selection(self):
        if self.view_mode == "columns" and self.miller is not None and self.mode == "fs":
            col = self.miller.active_column
            return (col.selection, len(col.model.items)) if col is not None else (None, 0)
        return self.selection, len(self.model.items)

    def select_all(self):
        sel, _n = self._active_selection()
        if sel is not None:
            sel.select_all()

    def unselect_all(self):
        sel, _n = self._active_selection()
        if sel is not None:
            sel.unselect_all()

    def invert_selection(self):
        sel, n = self._active_selection()
        if sel is None:
            return
        bits = sel.get_selection()
        inv = Gtk.Bitset.new_range(0, n) if n else Gtk.Bitset.new_empty()
        inv.difference(bits)
        sel.set_selection(inv, Gtk.Bitset.new_range(0, n) if n else Gtk.Bitset.new_empty())

    def focus_view(self):
        if self.get_root() is not None:      # panneau peut-être fermé depuis
            self.active_view.focus()
        return False

    def activate_position(self, pos: int):
        self.selection.cancel_pending()         # double-clic : toute la sélection reste (et s'ouvre)
        self.selection.activated = True
        rec = self.model.rec_at(pos)
        if rec is None:
            return
        if rec.get("mountable"):
            self._mount_and_open(rec)
            return
        if rec.is_dir:
            if self.mode == "archive":
                self.open_inner(rec.get("inner", rec.name))
            elif self.mode == "remote" and rec.uri and not rec.get("target_uri"):
                self.open(rec.uri)        # rester dans admin://, smb://… plutôt que le chemin GVfs local
            elif rec.path:
                self.open(rec.path)
            elif rec.uri:
                self.open(rec.get("target_uri") or rec.uri)
            return
        self.emit("activated", rec)

    def _mount_and_open(self, rec: Rec):
        """Partage réseau (emplacement « Réseau ») : le monter puis l'ouvrir."""
        f = Gio.File.new_for_uri(rec.uri)
        op = Gtk.MountOperation.new(self.get_root())

        def done(src, res):
            try:
                target = src.mount_mountable_finish(res)
            except GLib.Error as e:
                if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                    target = None
                else:
                    self.emit("message", e.message)
                    return
            uri = rec.get("target_uri") or (target.get_uri() if target else rec.uri)
            self.open(uri)
        f.mount_mountable(Gio.MountMountFlags.NONE, op, None, done)

    # ------------------------------------------------------------------
    # Textes pour la fenêtre
    # ------------------------------------------------------------------
    def title(self) -> str:
        if self.mode == "archive":
            name = os.path.basename(self.archive_path)
            return f"{name}/{self.inner}" if self.inner else name
        if self.mode == "search":
            return tr("Recherche « {0} »").format(self.search_query)
        if self.mode == "trash":
            return tr("Corbeille")
        if is_uri(self.location):
            if self.location in SPECIAL_URIS:
                return SPECIAL_URIS[self.location]
            known = scanner.display_name(self.location)
            if known:
                return known
            f = Gio.File.new_for_uri(self.location)
            name = f.get_basename()
            return name if name and name != "/" else GLib.uri_unescape_string(self.location, None) or self.location
        if self.location == os.path.expanduser("~"):
            return tr("Dossier personnel")
        return os.path.basename(self.location) or "/"

    def location_text(self) -> str:
        if self.mode == "archive":
            return self.archive_path + ("/" + self.inner if self.inner else "")
        if self.mode == "search":
            return self.search_root
        return display_location(self.location)

    def bookmark_target(self) -> str:
        if self.mode == "archive":
            return self.archive_path
        if self.mode == "search":
            return self.search_root
        return self.location

    def _dodge_floating(self, _ctl, x, y):
        bar = self.floating
        if not bar.get_visible():
            return
        ok, bounds = bar.compute_bounds(self.overlay)
        over = ok and (bounds.get_x() <= x <= bounds.get_x() + bounds.get_width()
                       and bounds.get_y() <= y <= bounds.get_y() + bounds.get_height())
        (bar.add_css_class if over else bar.remove_css_class)("hidden")

    def _update_floating(self):
        text = self.status_text()
        self.floating.set_text(shown(text))
        self.floating.set_visible(bool(text))

    def status_text(self) -> str:
        """Texte de la barre d'info, repris de Nautilus (nautilus-files-view.c)."""
        sel = self.selected_recs()
        if not sel:
            if self.model.loading:
                return tr("Chargement…")
            return ""
        dirs = [r for r in sel if r.is_dir]
        files = [r for r in sel if not r.is_dir]
        counts = [r.get("count", r.get("children")) for r in dirs]
        known = all(n is not None and n >= 0 for n in counts)
        inside = sum(counts) if dirs and known else 0
        size = human_size(sum(r.size for r in files)) if files else ""
        parts = []
        if len(dirs) == 1:
            text = tr("« {0} » sélectionné").format(dirs[0].name)
            if known:
                text += " " + ntr("(contenant {0} élément)", "(contenant {0} éléments)", inside).format(inside)
            parts.append(text)
        elif dirs:
            text = ntr("{0} dossier sélectionné", "{0} dossiers sélectionnés", len(dirs)).format(len(dirs))
            if known:
                text += " " + ntr("(contenant {0} élément au total)", "(contenant {0} éléments au total)",
                                  inside).format(inside)
            parts.append(text)
        if files:
            if dirs:
                text = ntr("{0} autre élément sélectionné", "{0} autres éléments sélectionnés",
                           len(files)).format(len(files))
            elif len(files) == 1:
                text = tr("« {0} » sélectionné").format(files[0].name)
            else:
                text = ntr("{0} élément sélectionné", "{0} éléments sélectionnés", len(files)).format(len(files))
            parts.append(f"{text} ({size})")
        return ", ".join(parts)
