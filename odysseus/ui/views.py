"""Vues de fichiers : liste (comme la vue liste de Nautilus) et grille.

Les deux vues partagent le modèle virtuel et la sélection du panneau. Les cellules affichent
d'abord ce qui est connu tout de suite (nom, icône du type), puis se complètent quand les
données paresseuses arrivent (miniature, couleur de dossier, nombre d'éléments, durée).
"""

from __future__ import annotations

import contextlib
import os
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk, Pango

from .. import features
from ..backend import fsinfo, media, scanner, starred
from ..backend.engine import human_size
from ..backend.scanner import Rec
from ..backend.workers import pool_for
from ..i18n import ntr, tr
from ..settings import settings
from . import clipboard, icons
from .common import SpringLoad, date_label, drop_locations, perms_label, shown

if TYPE_CHECKING:
    from .pane import Pane

# Niveaux de zoom repris de Nautilus.
ZOOM_LEVELS = ["small", "medium", "large"]
ZOOM = {"small": (16, True), "medium": (32, False), "large": (48, False)}
GRID_ZOOM_LEVELS = ["small", "medium", "large", "larger"]
GRID_ZOOM = {"small": 64, "medium": 96, "large": 128, "larger": 256}
# grille de Nautilus 46 (style.css) : 18 px autour, 6 px entre les cases ; une case = icône + 18 + 2 + 16
# (colonne des emblèmes) + 2 × 6 de marge intérieure. Mêmes valeurs dans data/base.css.
GRID_PADDING, GRID_SPACING, GRID_CELL_EXTRA = 18, 6, 48

# clé, titre, largeur, alignement, clé de tri
COLUMNS = [
    ("name", tr("Nom"), 0, 0.0, "name"),
    ("size", tr("Taille"), 125, 0.0, "size"),
    ("packed", tr("Compressé"), 100, 1.0, "packed"),
    ("ratio", tr("Ratio"), 70, 1.0, None),
    ("type", tr("Type"), 170, 0.0, "type"),
    ("date", tr("Dernière modification"), 175, 1.0, "date"),
    ("perms", tr("Droits"), 110, 0.0, "perms"),
    ("owner", tr("Propriétaire"), 110, 0.0, "owner"),
    ("duration", tr("Durée"), 90, 1.0, "duration"),
    ("location", tr("Emplacement"), 240, 0.0, "location"),
    ("star", "", 44, 0.5, None),          # étoile des favoris, en fin de ligne, sans titre (Nautilus 46)
]
OPTIONAL_COLUMNS = [("size", tr("Taille")), ("type", tr("Type")), ("date", tr("Dernière modification")),
                    ("perms", tr("Droits")), ("owner", tr("Propriétaire")), ("duration", tr("Durée"))]
OPTIONAL_KEYS = [k for k, _t in OPTIONAL_COLUMNS]
COLUMN_INFO = {c[0]: c for c in COLUMNS}


def full_order(order: list) -> list:
    """Ordre de toutes les colonnes facultatives : celui enregistré, puis celles qu'il ne cite pas."""
    seen = [k for k in order if k in OPTIONAL_KEYS]
    return list(dict.fromkeys(seen + OPTIONAL_KEYS))


def column_sequence(order: list) -> list:
    """Toutes les colonnes dans l'ordre d'affichage : Nom, les facultatives dans l'ordre choisi (Compressé
    et Ratio des archives à la suite de Taille), puis Emplacement et l'étoile."""
    seq = ["name"]
    for k in full_order(order):
        seq.append(k)
        if k == "size":
            seq += ["packed", "ratio"]
    return seq + ["location", "star"]
SORT_TO_COLUMN = {c[4]: c[0] for c in COLUMNS if c[4]}

# Pages avec la colonne « Emplacement » (Favoris, Recherche, Corbeille) : ses 240 px s'ajoutaient aux
# colonnes fixes, le nom ne recevait que le reste (56 px dans une fenêtre de 900 px, issue #50).
# Le nom garde au moins NAME_TEXT_MIN de texte ; d'abord Emplacement rétrécit, puis les colonnes
# facultatives s'effacent dans cet ordre. Les autres dossiers gardent seulement NAME_TEXT_FLOOR (_fill_name).
LOCATION_MODES = ("search", "trash", "starred")
NAME_TEXT_MIN = 200
NAME_TEXT_FLOOR = 90
LOCATION_MIN = 140
FIT_DROP_ORDER = ["perms", "owner", "type", "duration", "date", "size"]

# Chemins en cours de glisser depuis Odysseus (pour choisir copier ou déplacer à l'arrivée)
DRAG_PATHS: list[str] = []


def star_column_wanted(pane: "Pane") -> bool:
    """Comme Nautilus : colonne des étoiles dans le dossier personnel et ses sous-dossiers, et dans
    Favoris."""
    if not features.enabled("starred") or not starred.available():
        return False
    if pane.mode == "starred":
        return True
    loc = pane.search_root if pane.mode == "search" else pane.location if pane.mode == "fs" else ""
    home = os.path.expanduser("~")
    return bool(loc) and (loc == home or starred.can_star(loc))


def cell_text(key: str, rec: Rec, pane: "Pane") -> str:
    if key == "size":
        if rec.is_dir:
            n = rec.get("count")
            if n is None:
                if rec.path and pane.mode != "archive" and fsinfo.is_gvfs_device(rec.path + "/"):
                    # téléphone : pas de comptage (l'appareil ne traite qu'une demande à la fois ; compter
                    # DCIM/Camera faisait attendre tout le reste, jusqu'à l'ouverture de Camera elle-même)
                    rec.set("count", -1)
                elif rec.path and pane.mode != "archive":
                    request_count(rec, pane)
                n = rec.get("children")
            return "" if n is None or n < 0 else ntr("{0} élément", "{0} éléments", n).format(n)
        return human_size(rec.size) if rec.stat_ok else ""
    if key == "packed":
        p = rec.get("packed")
        return human_size(p) if p is not None and not rec.is_dir else ""
    if key == "ratio":
        p = rec.get("packed")
        if rec.is_dir or p is None or not rec.size:
            return ""
        return f"{100 * p / rec.size:.0f} %"
    if key == "type":
        return tr("Dossier") if rec.is_dir else scanner.type_description(rec.content_type)
    if key == "date":
        if pane.mode == "trash" and rec.get("trashed"):
            return date_label(rec.get("trashed"))          # « Mis à la corbeille le », comme Nautilus
        return date_label(rec.mtime) if rec.stat_ok else ""
    if key == "perms":
        return perms_label(rec.mode)
    if key == "owner":
        return scanner.owner_name(rec.uid)
    if key == "duration":
        if rec.is_dir or not media.is_media(rec.name):
            return ""
        d = rec.get("duration", None)
        if d is None and rec.path:
            request_duration(rec, pane)
            return ""
        return media.fmt_duration(d)
    if key == "location":
        return rec.get("location", "")
    return ""


def request_count(rec: Rec, pane: "Pane"):
    if rec.get("count_pending"):
        return
    ticket = object()
    rec.set("count_pending", ticket)
    model = pane.model
    path, hidden = rec.path, model.show_hidden

    def dropped():
        if rec.get("count_pending") is ticket:
            rec.set("count_pending", False)

    def done(n):
        if rec.get("count_pending") is not ticket:  # Ctrl+H ou ligne modifiée entre-temps
            return
        rec.set("count_pending", False)
        rec.set("count", n if n is not None else -1)
        model.value_arrived(rec, "size")
    network = fsinfo.is_network(path)

    def work():
        # pas de lecture disque concurrente (voir scanner.scan_slot) ; sauf sur le réseau : un
        # serveur mort garderait le tour et chaque lecture locale attendrait 0,3 s
        with (contextlib.nullcontext() if network else scanner.scan_slot()):
            return scanner.count_children(path, hidden)

    # Après une relecture, ne pas rattacher la nouvelle ligne à un ancien comptage en vol.
    key = ("count", path, hidden, rec.mtime, rec.size)
    pool_for(path).submit(key, work, done, dropped=dropped)


def request_duration(rec: Rec, pane: "Pane"):
    # Dans un gros dossier, attendre la seconde passe (date et taille).
    if not rec.stat_ok or not features.available("duration_column") or rec.get("duration_pending"):
        return
    ticket = object()
    rec.set("duration_pending", ticket)
    path, mtime, size, model = rec.path, rec.mtime, rec.size, pane.model

    def dropped():
        if rec.get("duration_pending") is ticket:
            rec.set("duration_pending", False)

    def done(d):
        if rec.get("duration_pending") is not ticket:
            return
        rec.set("duration_pending", False)
        rec.set("duration", d if d is not None else -1.0)
        model.value_arrived(rec, "duration")

    key = ("dur", path, mtime, size)
    pool_for(path).submit(key, lambda: media.durations.duration(path, mtime, size), done, dropped=dropped)


class _CellMixin:
    """Liaison commune des cellules nom (liste) et des cases de la grille."""
    pane: "Pane"

    def _attach_empty_click(self, view):
        """Clic gauche dans une zone vide de la vue : plus rien de sélectionné, comme Nautilus
        (Ctrl / Maj gardent la sélection, pour commencer un lasso qui s'y ajoute)."""
        click = Gtk.GestureClick(button=1)

        def pressed(gesture, _n, x, y):
            if gesture.get_current_event_state() & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
                return
            w = view.pick(x, y, Gtk.PickFlags.DEFAULT)
            while w is not None and w is not view:
                # un élément (case ou ligne), ou l'en-tête des colonnes : pas une zone vide
                if getattr(w, "_rec", None) is not None or w.get_css_name() in ("header", "row", "child"):
                    return
                w = w.get_parent()
            self.pane.selection.unselect_all()
        click.connect("pressed", pressed)
        view.add_controller(click)

    def _track(self, widget, entry, refill):
        old = getattr(widget, "_entry", None)
        if old is not None and getattr(widget, "_hid", 0):
            try:
                old.disconnect(widget._hid)
            except TypeError:
                pass
        widget._entry = entry
        widget._hid = entry.connect("changed", lambda *_: refill()) if entry is not None else 0

    def _untrack(self, widget):
        self._track(widget, None, None)
        widget._rec = None

    def _fill_icon(self, image: Gtk.Image, emblems: Gtk.Box, rec: Rec, size: int, allow_thumb: bool,
                   emblem_size: int = 0):
        image.set_pixel_size(size)
        tex = (icons.request_thumbnail(rec, size * max(1, image.get_scale_factor()), self.pane.model)
               if (allow_thumb and icons.thumbnails_wanted(rec)) else None)
        if tex is not None:
            image.set_from_paintable(tex)
            image.add_css_class("thumbnail")
        else:
            image.set_from_gicon(icons.gicon_for(rec))
            image.remove_css_class("thumbnail")
        icons.request_meta(rec, self.pane.model)
        self._fill_emblems(emblems, icons.emblems_for(rec), emblem_size or max(10, min(24, size // 3)))

    @staticmethod
    def _fill_emblems(box: Gtk.Box, names: list[str], size: int):
        """Emblèmes à la suite (lien, cadenas, croix…), comme Nautilus ; images réutilisées."""
        child = box.get_first_child()
        for name in names:
            if child is None:
                child = Gtk.Image(css_classes=["emblem"])
                box.append(child)
            child.set_from_icon_name(name)
            child.set_pixel_size(size)
            child.set_visible(True)
            child = child.get_next_sibling()
        while child is not None:
            child.set_visible(False)
            child = child.get_next_sibling()
        box.set_visible(bool(names))

    @staticmethod
    def _apply_copy_mark(mark: Gtk.Widget, rec: Rec):
        """Barre colorée devant un élément copié ; l'emplacement n'existe que si la fonctionnalité
        est activée, pour ne pas décaler les noms sinon."""
        on = features.enabled("copy_mark")
        mark.set_visible(on)
        if on and clipboard.state.is_copied(rec.path or rec.uri):
            mark.add_css_class("copied")
        else:
            mark.remove_css_class("copied")

    def _apply_dim(self, box: Gtk.Widget, image: Gtk.Image, rec: Rec):
        dim_icon = dim_all = 1.0
        if rec.hidden and features.enabled("hidden_dim"):
            if settings["hidden_dim_mode"] == "all":
                dim_all = 0.55
            else:
                dim_icon = 0.35
        if features.enabled("cut_dim") and clipboard.state.is_cut(rec.path or rec.uri):
            dim_all = min(dim_all, 0.5)
        image.set_opacity(dim_icon)
        box.set_opacity(dim_all)

    # Les gestionnaires des cellules ne capturent ni la cellule ni son Gtk.ListItem : ils les
    # retrouvent par controller.get_widget() et l'élément affiché (widget._rec). Capturés dans des
    # fermetures Python, ils formaient des cycles (cellule → contrôleur → fermeture → cellule) et
    # GTK les libérait dans le désordre en recréant les cellules : segfault en changeant la
    # visibilité des colonnes après deux glisser-déposer (sortie du double panneau).
    def _cell_pos(self, widget) -> int:
        rec = getattr(widget, "_rec", None)
        i = self.pane.model.index_of(rec) if rec is not None else -1
        return i if i >= 0 else Gtk.INVALID_LIST_POSITION

    def _on_long_press(self, gesture, x, y):
        """Appui long tactile = clic droit : l'élément sous le doigt est choisi (comme au clic droit),
        coordonnées ramenées au panneau (celles de la vue décalaient le menu de la barre de chemin)."""
        view = gesture.get_widget()
        w = view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and w is not view and getattr(w, "_rec", None) is None:
            w = w.get_parent()
        on_item = w is not None and w is not view
        if on_item:
            pos = self._cell_pos(w)
            sel = self.pane.selection
            if pos != Gtk.INVALID_LIST_POSITION and not sel.is_selected(pos):
                sel.select_item(pos, True)
        ok, pt = view.compute_point(self.pane, Graphene.Point().init(x, y))
        self.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, on_item)

    def _attach_menu_gesture(self, widget, list_item=None):
        g = Gtk.GestureClick(button=3)

        def pressed(gesture, n, x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            widget = gesture.get_widget()
            pos = self._cell_pos(widget)
            sel = self.pane.selection
            if pos != Gtk.INVALID_LIST_POSITION and not sel.is_selected(pos):
                sel.select_item(pos, True)
            ok, pt = widget.compute_point(self.pane, Graphene.Point().init(x, y))
            self.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, True)
        g.connect("pressed", pressed)
        widget.add_controller(g)

        # clic du milieu : ouvrir un dossier dans un nouvel onglet, comme Nautilus
        m = Gtk.GestureClick(button=2)

        def middle(gesture, n, x, y):
            rec = getattr(gesture.get_widget(), "_rec", None)
            if rec is not None and rec.is_dir:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.pane.emit("open-in-tab", rec)
        m.connect("pressed", middle)
        widget.add_controller(m)

    def _attach_drag(self, widget, list_item=None):
        """Glisser des fichiers. La source est posée sur chaque cellule, comme dans Nautilus : sur la
        vue entière, la sélection par rectangle (rubberband) prend le geste et rien ne se glisse."""
        pane = self.pane
        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK,
                              propagation_phase=Gtk.PropagationPhase.CAPTURE)

        def prepare(source, x, y):
            pane.selection.cancel_pending()         # glisser toute la sélection, pas le seul élément
            pos = self._cell_pos(source.get_widget())
            if pos != Gtk.INVALID_LIST_POSITION and not pane.selection.is_selected(pos):
                pane.selection.select_item(pos, True)     # glisser un élément non sélectionné : lui seul
            paths = pane.drag_paths()
            if not paths:
                return None
            # hors d'une archive : toujours une copie (déplacer viderait le cache du glisser)
            source.set_actions(Gdk.DragAction.COPY if pane.mode == "archive"
                               else Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
            source._paths = paths
            DRAG_PATHS[:] = paths
            return Gdk.ContentProvider.new_for_value(
                Gdk.FileList.new_from_list([Gio.File.new_for_uri(p) if "://" in p else Gio.File.new_for_path(p)
                                            for p in paths]))

        def begin(source, drag_obj):
            paths = getattr(source, "_paths", [])
            icon = Gtk.DragIcon.get_for_drag(drag_obj)
            box = Gtk.Box(spacing=6, css_classes=["drag-icon"])
            img = Gtk.Image(pixel_size=32)
            recs = pane.selected_recs()
            img.set_from_gicon(icons.gicon_for(recs[0]) if recs else Gio.ThemedIcon.new("text-x-generic"))
            box.append(img)
            if len(paths) > 1:
                box.append(Gtk.Label(label=str(len(paths)), css_classes=["drag-count"]))
            icon.set_child(box)
        drag.connect("prepare", prepare)
        drag.connect("drag-begin", begin)
        drag.connect("drag-end", lambda *_: (DRAG_PATHS.clear(), pane.clear_drop_highlight(),
                                             self._set_rubberband(True)))
        widget.add_controller(drag)
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        click.connect("pressed", lambda *_: self._set_rubberband(False))
        click.connect("released", lambda *_: self._set_rubberband(True))
        click.connect("stopped", lambda *_: self._set_rubberband(True))
        widget.add_controller(click)

    def _set_rubberband(self, enabled: bool):
        view = getattr(self, "view", None)
        if view is not None and view.get_enable_rubberband() != enabled:
            view.set_enable_rubberband(enabled)

    def _attach_drop(self, widget):
        """Déposer sur un dossier : copie ou déplacement dans ce dossier."""
        t = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)

        def target_of(rec):
            """Où déposer sur cette ligne : son chemin (aussi le chemin FUSE d'un dossier de smb://… ouvert par
            son URI), ou son URI dans Google Drive. Avant (audit 2026), les lignes des panneaux « remote »
            refusaient : le dépôt tombait dans le dossier affiché au lieu du sous-dossier visé."""
            if rec is None or not rec.is_dir:
                return None
            if self.pane.mode == "fs":
                return rec.path
            if self.pane.mode == "remote":
                return rec.path or (rec.uri if self.pane._gio_drop_dest() else None)
            return None

        def accept(_t, drop):
            return bool(target_of(getattr(_t.get_widget(), "_rec", None)))

        def spring():
            # au moment d'ouvrir : la cellule montre-t-elle toujours ce dossier, et y déposer
            # a-t-il un sens (pas un des dossiers qu'on fait glisser, ni leur propre dossier) ?
            rec = getattr(t.get_widget(), "_rec", None)
            dest = target_of(rec)
            if not dest or dest != t._spring_path:
                return
            if dest in DRAG_PATHS or not self.pane.preferred_action(t.get_current_drop(), rec):
                return
            # la cellule va être recyclée pour le nouveau dossier sans recevoir « leave » : sans ça,
            # la surbrillance de dépôt restait sur une ligne du nouveau dossier
            t.get_widget().remove_css_class("drop-row")
            t._spring_path = None
            self.pane.open(rec.uri if self.pane.mode == "remote" and rec.uri else rec.path)
        t._spring = SpringLoad(t, spring)        # le contrôleur, jamais la cellule (voir plus haut)
        t._spring_path = None

        def enter(_t, x, y):
            w = _t.get_widget()
            w.add_css_class("drop-row")
            rec = getattr(w, "_rec", None)
            dest = target_of(rec)
            if dest and dest != _t._spring_path:
                _t._spring_path = dest
                _t._spring.enter(x, y)
            return self.pane.preferred_action(_t.get_current_drop(), rec)

        def motion(_t, x, y):
            _t._spring.motion(x, y)
            return enter(_t, x, y)

        def leave(_t):
            _t.get_widget().remove_css_class("drop-row")
            _t._spring.leave()
            _t._spring_path = None

        def drop(_t, value, x, y):
            w = _t.get_widget()
            w.remove_css_class("drop-row")
            dest = target_of(getattr(w, "_rec", None))
            # drop_locations : un élément Google Drive reste une URI (son chemin FUSE n'a que des identifiants :
            # copie sous les ID, et Maj supprimait les originaux du Drive — audit 2026)
            paths = drop_locations(value)
            if not dest or not paths or dest in paths:
                return False
            self.pane.handle_drop(paths, dest, _t.get_current_drop())
            return True
        t.connect("accept", accept)
        t.connect("enter", enter)
        t.connect("motion", motion)
        t.connect("leave", leave)
        t.connect("drop", lambda *a: (t._spring.leave(), drop(*a))[1])
        widget.add_controller(t)


class ListView(Gtk.ScrolledWindow, _CellMixin):
    """Vue liste (Gtk.ColumnView) ; même classe CSS que Nautilus pour hériter des règles des thèmes."""
    __gtype_name__ = "OdysseusListView"

    def __init__(self, pane: "Pane"):
        super().__init__(vexpand=True, hexpand=True)
        self.pane = pane
        self.add_css_class("nautilus-list-view")
        self.view = None
        self.columns: dict[str, Gtk.ColumnViewColumn] = {}
        self._widths: dict[str, int] = {}
        self._syncing = False
        self._rebuilding = False
        self._order_pending = 0
        self._narrow = 0
        self._width = 0
        self._fit = (frozenset(), None)      # (colonnes retirées, largeur d'Emplacement) : pages à Emplacement
        self._loc_auto = None                # largeur d'Emplacement posée par nous (pas par l'utilisateur)
        self.apply_zoom()
        self.update_columns()
        self.sync_sort()

    # -- colonnes ----------------------------------------------------------
    def do_size_allocate(self, width, height, baseline):
        Gtk.ScrolledWindow.do_size_allocate(self, width, height, baseline)
        # Panneau étroit (double panneau) : les colonnes facultatives s'effacent pour laisser
        # la place au nom, comme Nautilus.
        # Seulement en double panneau : en simple, une fenêtre étroite (écran HiDPI ×2 : 960 px logiques)
        # masquait sans rien dire une colonne que l'on venait de cocher dans « Colonnes visibles ».
        level = 0 if width >= 900 or not self._in_dual() else (1 if width >= 520 else (2 if width >= 400 else 3))
        self._width = width
        fit = self._compute_fit(width)
        if level != self._narrow or fit != self._fit:
            self._narrow = level
            GLib.idle_add(self._idle_columns)

    def _name_min(self, text: int = NAME_TEXT_MIN) -> int:
        """Largeur minimale de la colonne Nom : marque « copié » (3 + 10), icône (+ 10), texte, marges."""
        size, _compact = self.pane.list_zoom
        mark = 13 if features.enabled("copy_mark") else 0
        return mark + size + 10 + text + 24

    def _compute_fit(self, width: int) -> tuple:
        """Sur une page à Emplacement : ce qu'il faut rétrécir ou retirer pour que le nom reste lisible."""
        if self.pane.mode not in LOCATION_MODES or width <= 0:
            return (frozenset(), None)
        vis = self._wanted_columns(fit=False)
        if not vis.get("location"):
            return (frozenset(), None)
        loc_pref = self._widths.get("location") or COLUMN_INFO["location"][2]
        avail = width - 16 - self._name_min()           # 16 : barre de défilement
        others = {k: (self._widths.get(k) or COLUMN_INFO[k][2]) for k, on in vis.items()
                  if on and k not in ("name", "location")}
        room = avail - sum(others.values())
        if room >= loc_pref:
            return (frozenset(), None)
        dropped = set()
        for key in FIT_DROP_ORDER:
            if room >= LOCATION_MIN:
                break
            if key in others:
                room += others.pop(key)
                dropped.add(key)
        return (frozenset(dropped), max(LOCATION_MIN, min(room, loc_pref)))

    def _in_dual(self) -> bool:
        w = self.get_parent()
        while w is not None:
            if hasattr(w, "dual") and hasattr(w, "paned"):
                return bool(w.dual)
            w = w.get_parent()
        return False

    def _idle_columns(self):
        # panneau fermé entre-temps (sortie du double panneau, onglet fermé) : ses colonnes sont
        # détruites, y toucher fait planter GTK (segfault vu dans tests/ui_mouse.py)
        if self.get_root() is not None:
            self.update_columns()
        return False

    def update_columns(self):
        """Colonnes affichées selon le mode et la largeur. GTK 4.14 tient mal la liste des cellules
        d'une colonne qu'on montre ou cache dans une vue déjà remplie : une cellule libérée y reste
        et la suppression suivante d'une ligne plante (gtk_column_view_column_queue_resize, vu avec
        les symboles de libgtk-4 en sortant du double panneau après des glisser-déposer ; 0 plantage
        sur 5 sans ces changements, 2 à 4 sur 5 avec). On ne touche donc JAMAIS à la visibilité
        d'une colonne : quand l'ensemble change, la vue est reconstruite avec les bonnes colonnes,
        modèle débranché (pas de lignes, pas de cellules). C'est rare : passage étroit ↔ large,
        corbeille, archive, recherche, réglage des colonnes."""
        self._fit = self._compute_fit(self._width)
        vis = self._wanted_columns()
        wanted = [key for key in column_sequence(self.pane.column_prefs()[1]) if vis[key]]
        if self.view is None or wanted != list(self.columns):
            self._rebuild(wanted)
        loc = self.columns.get("location")
        if loc is not None:
            # largeur d'Emplacement : celle de l'utilisateur, rétrécie si le nom manque de place
            # (sans rétrécissement en cours, on n'y touche pas : réglage à la main gardé)
            if self._fit[1] or self._loc_auto is not None:
                w = self._fit[1] or self._widths.get("location") or COLUMN_INFO["location"][2]
                if loc.get_fixed_width() != w:
                    loc.set_fixed_width(w)
            self._loc_auto = self._fit[1]
            loc.set_title(tr("Emplacement d'origine") if self.pane.mode == "trash" else tr("Emplacement"))
        else:
            self._loc_auto = None
        date = self.columns.get("date")
        if date is not None:
            date.set_title(tr("Mis à la corbeille le") if self.pane.mode == "trash" else tr("Dernière modification"))

    def _rebuild(self, keys: list):
        old = self.view
        model = old.get_model() if old is not None else None
        adj = self.get_vadjustment()
        top = adj.get_value() if (old is not None and adj is not None) else 0
        for key, col in self.columns.items():       # largeurs réglées à la main : gardées
            w = col.get_fixed_width()
            if key == "location" and self._loc_auto is not None and w == self._loc_auto:
                continue                            # rétrécie par nous : pas un choix de l'utilisateur
            self._widths[key] = w
        if old is not None:
            old.set_model(None)
        pane = self.pane
        view = Gtk.ColumnView(model=None, show_row_separators=False, show_column_separators=False,
                              reorderable=True, enable_rubberband=True, css_classes=["file-view"])
        if hasattr(view, "set_tab_behavior"):
            view.set_tab_behavior(Gtk.ListTabBehavior.ITEM)
        view.connect("activate", lambda _v, pos: pane.activate_position(pos))
        view.set_single_click_activate(settings["single_click"])
        self.columns = {}
        self._rebuilding = True
        for key in keys:
            key, title, width, xalign, sort_key = COLUMN_INFO[key]
            f = Gtk.SignalListItemFactory()
            if key == "name":
                f.connect("setup", self._setup_name)
                f.connect("bind", self._bind_name)
            elif key == "star":
                f.connect("setup", self._setup_star)
                f.connect("bind", self._bind_star)
            else:
                f.connect("setup", self._setup_text, xalign)
                f.connect("bind", self._bind_text, key)
            f.connect("unbind", lambda _f, li: self._untrack(li.get_child()))
            col = Gtk.ColumnViewColumn(title=title, factory=f, resizable=(key != "star"), expand=(key == "name"))
            w = self._widths.get(key, width or -1)
            if w and w > 0:
                col.set_fixed_width(w)
            if sort_key:
                col.set_sorter(Gtk.CustomSorter.new(lambda *_: 0))
                col._sort_key = sort_key
            view.append_column(col)
            self.columns[key] = col
        self._rebuilding = False
        view.get_sorter().connect("changed", self._on_header_sort)
        # en-tête glissé ailleurs (comme Nautilus) : l'ordre est gardé
        view.get_columns().connect("items-changed", self._on_columns_moved)
        bg = Gtk.GestureClick(button=3)
        bg.connect("pressed", self._on_bg_click)
        view.add_controller(bg)
        self._attach_empty_click(view)
        lp = Gtk.GestureLongPress(touch_only=True)
        lp.connect("pressed", self._on_long_press)
        view.add_controller(lp)
        self.view = view
        self.set_child(view)
        self.apply_zoom()
        self.sync_sort()
        if model is not None:
            view.set_model(model)
            if top:
                GLib.idle_add(lambda: (self.get_root() is not None and adj.set_value(top), False)[1])

    def _on_columns_moved(self, cols, _pos, _removed, _added):
        if self._rebuilding or self._order_pending:
            return
        self._order_pending = GLib.idle_add(self._save_column_order)

    def _save_column_order(self):
        """Ordre des en-têtes après un glisser : les colonnes affichées prennent leur nouvel ordre, les
        cachées gardent leur place relative."""
        self._order_pending = 0
        if self.view is None or self._rebuilding:
            return False
        cols = self.view.get_columns()
        by_col = {id(c): k for k, c in self.columns.items()}
        now = [by_col.get(id(cols.get_item(i))) for i in range(cols.get_n_items())]
        if None in now:
            return False
        # la vue a déjà le nouvel ordre : pas besoin de la reconstruire ensuite
        self.columns = {k: self.columns[k] for k in now}
        shown = [k for k in now if k in OPTIONAL_KEYS]
        visible, order, _own = self.pane.column_prefs()
        order = full_order(order)
        slots = iter(shown)
        new = [next(slots) if k in shown else k for k in order]
        if new != order:
            self.pane.set_column_prefs(visible, new)
        return False

    def _wanted_columns(self, fit: bool = True) -> dict:
        mode = self.pane.mode
        wanted = set(self.pane.column_prefs()[0])
        drop = {0: set(), 1: {"perms", "owner", "type"}, 2: {"perms", "owner", "type", "packed", "ratio", "date"},
                3: {"perms", "owner", "type", "date", "duration", "packed", "ratio", "location"}}[self._narrow]
        if fit and mode in LOCATION_MODES:
            drop = drop | self._fit[0]
        wanted -= drop
        out = {}
        for key, *_ in COLUMNS:
            if key == "name":
                vis = True
            elif key in ("packed", "ratio"):
                vis = mode == "archive"
            elif key == "location":
                vis = mode in ("search", "trash", "starred")
            elif key == "star":
                vis = star_column_wanted(self.pane)
            elif key == "duration":
                vis = key in wanted and features.available("duration_column") and mode != "archive"
            elif key in ("perms", "owner"):
                vis = key in wanted and mode != "archive"
            else:
                vis = key in wanted
            out[key] = vis and key not in drop
        return out

    def sync_sort(self):
        if self.view is None:
            return
        key = SORT_TO_COLUMN.get(self.pane.model.sort_key, "name")
        col = self.columns.get(key)
        self._syncing = True
        self.view.sort_by_column(col, Gtk.SortType.DESCENDING if self.pane.model.sort_reverse
                                 else Gtk.SortType.ASCENDING)
        self._syncing = False

    def _on_header_sort(self, sorter, *_):
        if self._syncing:
            return
        col = sorter.get_primary_sort_column()
        if col is None:
            return
        key = getattr(col, "_sort_key", "name")
        reverse = sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING
        self.pane.set_sort(key, reverse)

    def apply_zoom(self):
        if self.view is None:
            return
        _size, compact = self.pane.list_zoom
        if compact:
            self.view.add_css_class("compact")
        else:
            self.view.remove_css_class("compact")

    # -- cellules ----------------------------------------------------------
    def _setup_name(self, _f, li):
        box = Gtk.Box(spacing=10, css_classes=["name-cell"])
        box.append(Gtk.Box(css_classes=["copy-mark"], visible=False))
        box.append(Gtk.Image())
        box.append(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE))
        # emblèmes juste après le nom, comme Nautilus
        box.append(Gtk.Box(spacing=4, hexpand=True, halign=Gtk.Align.START, visible=False,
                           css_classes=["emblems"]))
        li.set_child(box)
        self._attach_menu_gesture(box, li)
        self._attach_drag(box, li)
        self._attach_drop(box)

    def _bind_name(self, _f, li):
        entry = li.get_item()
        box = li.get_child()
        box._rec = entry.rec
        self._track(box, entry, lambda: self._fill_name(box, entry.rec))
        self._fill_name(box, entry.rec)

    def _fill_name(self, box, rec: Rec):
        # La cellule impose le plancher de la colonne ; sinon Nom est seul à rétrécir jusqu'à disparaître.
        box.set_size_request(self._name_min(NAME_TEXT_FLOOR), -1)
        mark = box.get_first_child()
        img = mark.get_next_sibling()
        label = img.get_next_sibling()
        emb = box.get_last_child()
        size, _compact = self.pane.list_zoom
        self._fill_icon(img, emb, rec, size, size >= 32, emblem_size=16)
        label.set_text(shown(rec.name))
        label.set_tooltip_text(shown(rec.name) if len(rec.name) > 50 else None)
        self._apply_copy_mark(mark, rec)
        self._apply_dim(box, img, rec)

    def _setup_star(self, _f, li):
        """Étoile de Nautilus 46 (nautilus-star-cell.c) : une IMAGE avec un geste de clic, pas un bouton
        (un bouton prend la hauteur minimale des boutons du thème : lignes plus hautes dès que les
        favoris sont activés). « starred-symbolic » / « non-starred-symbolic », bulle « Marquer comme
        favori » / « Démarquer », un clic marque ou démarque."""
        img = Gtk.Image(halign=Gtk.Align.END, valign=Gtk.Align.CENTER, pixel_size=16,
                        css_classes=["dim-label", "star"])
        img.set_cursor_from_name("pointer")
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        click.connect("pressed", self._on_star_pressed)
        img.add_controller(click)
        li.set_child(img)

    def _bind_star(self, _f, li):
        entry = li.get_item()
        btn = li.get_child()
        btn._rec = entry.rec

        def fill():
            rec = getattr(btn, "_rec", None)
            ok = rec is not None and starred.can_star(rec.path)
            on = ok and starred.cached_starred(rec.path)
            btn.set_visible(ok)
            btn.set_from_icon_name("starred-symbolic" if on else "non-starred-symbolic")
            btn.set_tooltip_text(tr("Démarquer") if on else tr("Marquer comme favori"))
            (btn.add_css_class if on else btn.remove_css_class)("starred")
        self._track(btn, entry, fill)
        fill()

    @staticmethod
    def _on_star_pressed(gesture, _n, _x, _y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)     # ni sélection ni ouverture de la ligne
        rec = getattr(gesture.get_widget(), "_rec", None)
        if rec is None or not rec.path:
            return
        if starred.cached_starred(rec.path):
            starred.unstar([rec.path])
        else:
            starred.star([rec.path])

    def _setup_text(self, _f, li, xalign):
        lbl = Gtk.Label(xalign=xalign, ellipsize=Pango.EllipsizeMode.END, css_classes=["dim-label", "numeric"])
        li.set_child(lbl)
        self._attach_menu_gesture(lbl, li)
        self._attach_drag(lbl, li)

    def _bind_text(self, _f, li, key):
        entry = li.get_item()
        lbl = li.get_child()
        lbl._rec = entry.rec

        def fill():
            lbl.set_text(shown(cell_text(key, entry.rec, self.pane)))
            lbl.set_opacity(0.5 if (features.enabled("cut_dim") and clipboard.state.is_cut(entry.rec.path or entry.rec.uri)) else 1.0)
        self._track(lbl, entry, fill)
        fill()

    def _on_bg_click(self, gesture, n, x, y):
        self.pane.selection.unselect_all()
        ok, pt = self.view.compute_point(self.pane, Graphene.Point().init(x, y))
        self.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, False)

    def scroll_to(self, pos: int):
        m = self.view.get_model()
        if m is None or not 0 <= pos < m.get_n_items():   # vue débranchée entre-temps (panneau fermé)
            return
        self.view.scroll_to(pos, None, Gtk.ListScrollFlags.FOCUS, None)

    def focus(self):
        self.view.grab_focus()


class GridView(Gtk.ScrolledWindow, _CellMixin):
    __gtype_name__ = "OdysseusGridView"

    def __init__(self, pane: "Pane"):
        super().__init__(vexpand=True, hexpand=True)
        self.pane = pane
        self.add_css_class("nautilus-grid-view")
        f = Gtk.SignalListItemFactory()
        f.connect("setup", self._setup)
        f.connect("bind", self._bind)
        f.connect("unbind", lambda _f, li: self._untrack(li.get_child()))
        self.view = Gtk.GridView(model=None, factory=f, max_columns=8, min_columns=1,
                                 enable_rubberband=True, css_classes=["file-grid"])
        self.view.connect("activate", lambda _v, pos: pane.activate_position(pos))
        self.view.set_single_click_activate(settings["single_click"])
        self.set_child(self.view)
        bg = Gtk.GestureClick(button=3)
        bg.connect("pressed", self._on_bg_click)
        self.view.add_controller(bg)
        self._attach_empty_click(self.view)
        self._pending = None
        self._pending_id = 0
        self._cols_id = 0

    def do_size_allocate(self, width, height, baseline):
        Gtk.ScrolledWindow.do_size_allocate(self, width, height, baseline)
        # Gtk.GridView remplit d'abord « max_columns » colonnes, sans connaître la largeur des cases :
        # avec 64, il créait ~2 000 cases (32 rangées × 64). On lui donne le vrai nombre de colonnes.
        cols = max(1, min(64, (width - 2 * GRID_PADDING + GRID_SPACING)
                          // (self.pane.grid_icon_size + GRID_CELL_EXTRA + GRID_SPACING)))
        if cols != self.view.get_max_columns() and not self._cols_id:
            self._cols_id = GLib.idle_add(self._apply_cols, cols)

    def _apply_cols(self, cols):
        self._cols_id = 0
        if self.get_root() is not None:
            self.view.set_max_columns(cols)
        return False

    def attach(self, model):
        """Brancher le modèle seulement quand la grille a une taille : branchée encore invisible (avant
        le changement de page), Gtk.GridView, sans hauteur connue, créait ~2 000 cases d'un coup
        (1,3 à 2,6 s figées sur 20 000 fichiers, contre une quarantaine visibles)."""
        if model is None or (self.get_mapped() and self.get_width() > 0 and self.get_height() > 0):
            self._pending = None
            if self.view.get_model() is not model:
                self.view.set_model(model)
            return
        self._pending = model
        if not self._pending_id:
            self._pending_id = GLib.timeout_add(30, self._attach_pending)

    def _attach_pending(self):
        if self._pending is None or self.get_root() is None:
            self._pending_id = 0
            return False
        if not self.get_mapped():
            # pas affichée (onglet en arrière-plan, page d'erreur) : on attend qu'elle le soit, au lieu
            # de réessayer 33 fois par seconde tant que l'onglet reste caché
            self._pending_id = 0
            if not getattr(self, "_map_id", 0):
                self._map_id = self.connect("map", self._on_map_retry)
            return False
        if not (self.get_width() > 0 and self.get_height() > 0):
            return True                     # affichée, pas encore dimensionnée : on réessaie
        self._pending_id = 0
        model, self._pending = self._pending, None
        if self.view.get_model() is not model:
            self.view.set_model(model)
        return False

    def _on_map_retry(self, *_):
        self.disconnect(self._map_id)
        self._map_id = 0
        if self._pending is not None and not self._pending_id:
            self._pending_id = GLib.timeout_add(30, self._attach_pending)

    def _setup(self, _f, li):
        # case de Nautilus 46 (nautilus-grid-cell.ui) : icône centrée dans une boîte de sa taille, une
        # colonne de 16 px à droite pour les emblèmes, équilibrée par 18 px à gauche ; Adw.Clamp à 0 :
        # la case prend la largeur de l'icône et le nom passe à la ligne dessous (il ne l'élargit pas)
        box = Gtk.Box(css_classes=["grid-cell"], valign=Gtk.Align.START)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        icon_box = Gtk.Box(halign=Gtk.Align.CENTER, margin_start=18)
        ov = Gtk.Overlay(halign=Gtk.Align.CENTER, hexpand=True)
        img = Gtk.Image()
        ov.set_child(img)
        ov.add_overlay(Gtk.Box(halign=Gtk.Align.START, css_classes=["copy-mark"], visible=False))
        icon_box.append(ov)
        side = Gtk.Box(width_request=16, margin_start=2)
        side.append(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.END, spacing=6,
                            visible=False, css_classes=["emblems"]))
        icon_box.append(side)
        inner.append(icon_box)
        label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=3,
                          ellipsize=Pango.EllipsizeMode.MIDDLE, justify=Gtk.Justification.CENTER)
        inner.append(label)
        box.append(Adw.Clamp(maximum_size=0, hexpand=True, child=inner))
        box._ov, box._img, box._emb, box._mark, box._label = ov, img, side.get_first_child(), ov.get_last_child(), label
        li.set_child(box)
        self._attach_menu_gesture(box, li)
        self._attach_drag(box, li)
        self._attach_drop(box)

    def _bind(self, _f, li):
        entry = li.get_item()
        box = li.get_child()
        box._rec = entry.rec
        self._track(box, entry, lambda: self._fill(box, entry.rec))
        self._fill(box, entry.rec)

    def _fill(self, box, rec: Rec):
        img, emb, mark, label = box._img, box._emb, box._mark, box._label
        size = self.pane.grid_icon_size
        box._ov.set_size_request(size, size)
        self._fill_icon(img, emb, rec, size, True, 16)
        label.set_text(shown(rec.name))
        label.set_tooltip_text(shown(rec.name))
        self._apply_copy_mark(mark, rec)
        self._apply_dim(box, img, rec)

    def _on_bg_click(self, gesture, n, x, y):
        self.pane.selection.unselect_all()
        ok, pt = self.view.compute_point(self.pane, Graphene.Point().init(x, y))
        self.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, False)

    def apply_zoom(self):
        pass

    def update_columns(self):
        pass

    def sync_sort(self):
        pass

    def scroll_to(self, pos: int):
        m = self.view.get_model()
        if m is None or not 0 <= pos < m.get_n_items():
            return
        self.view.scroll_to(pos, Gtk.ListScrollFlags.FOCUS, None)

    def focus(self):
        self.view.grab_focus()

