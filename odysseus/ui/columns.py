"""Vue en colonnes (colonnes de Miller, à la manière du Finder), reprise de Column Browser.

Chaque colonne a son propre modèle virtuel chargé en arrière-plan. Sélectionner un dossier
ajoute une colonne à droite ; ← et → passent d'une colonne à l'autre. La fenêtre ne change plus
de taille : la chaîne défile horizontalement et la dernière colonne reste visible.
"""

from __future__ import annotations

import contextlib
import os
import weakref
from typing import TYPE_CHECKING, Optional

from gi.repository import Gdk, Gio, GLib, Graphene, Gtk, Pango

from .. import features
from ..backend import folder_sort
from ..backend.scanner import Rec
from ..settings import settings
from . import clipboard, icons
from .common import SpringLoad, drop_locations, same_or_descendant, shown
from .model import DirModel, Selection
from .views import DRAG_PATHS

if TYPE_CHECKING:
    from .pane import Pane

COLUMN_WIDTH = 230
COLUMN_MIN = 120
COLUMN_MAX = 640
ANCESTORS = 3      # colonnes d'ancêtres affichées en ouvrant un emplacement


def _column_sort(path: str) -> tuple[str, bool]:
    """Tri du dossier de la colonne (folder_sort, sinon tri par défaut) ; sans colonne Durée,
    « duration » retombe sur le nom."""
    key, rev = folder_sort.get(path) or (settings["sort_key"], settings["sort_reverse"])
    return ("name" if key == "duration" else key), bool(rev)


class MillerColumn(Gtk.Box):
    __gtype_name__ = "OdysseusMillerColumn"

    def __init__(self, view: "MillerView", path: str, width: int = COLUMN_WIDTH):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, css_classes=["miller-column"])
        self.view = view
        self.path = path
        self.width = width
        self.set_size_request(width, -1)
        self.model = DirModel()
        self.model.sort_key, self.model.sort_reverse = _column_sort(path)
        self.model.folders_first = settings["folders_first"]
        self.selection = Selection(self.model)
        self.model.selection = self.selection
        self.model.selection_update = self.preserve_selection
        self.selection.connect("selection-changed", self._on_selected)
        self._pending_select: Optional[str] = None
        self._quiet = False
        self._springs: weakref.WeakSet = weakref.WeakSet()
        f = Gtk.SignalListItemFactory()
        f.connect("setup", self._setup)
        f.connect("bind", self._bind)
        f.connect("unbind", lambda _f, li: self._untrack(li.get_child()))
        self.list = Gtk.ListView(model=self.selection, factory=f, css_classes=["navigation-sidebar", "miller-list"])
        self.list.connect("activate", self._on_activate)
        click = Gtk.GestureClick(button=1, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_click_pressed)
        click.connect("released", self._on_click_released)
        click.connect("cancel", lambda *_: self._on_click_released())
        self.list.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.list.add_controller(keys)
        bg = Gtk.GestureClick(button=3)
        bg.connect("pressed", self._on_bg_menu)
        self.list.add_controller(bg)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_: view.set_focused(self))
        self.list.add_controller(focus)
        sw = Gtk.ScrolledWindow(child=self.list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(sw)
        self._setup_column_drop()
        self.model.connect("state", self._on_state)
        self.model.connect("reset", self._on_reset)
        self.model.load(path)

    @contextlib.contextmanager
    def preserve_selection(self, notify=True):
        """Une sélection restaurée par le modèle n’est pas un choix de navigation."""
        # Avant items_changed, le modèle peut déjà avoir rétréci. get_selection()
        # limiterait alors les anciennes positions à la nouvelle longueur.
        before = self.selection.bits.get_size()
        quiet, self._quiet = self._quiet, True
        try:
            yield
            # Un dossier resté seul doit encore pouvoir s’ouvrir au prochain clic.
            if before > 1 and self.selection.bits.get_size() == 1 \
                    and self.view.columns and self is self.view.columns[-1]:
                rec = self.selected_rec()
                if rec is not None and rec.is_dir:
                    self.selection.unselect_all()
        finally:
            self._quiet = quiet
        if notify and before != self.selection.bits.get_size() and self.view.active_column is self \
                and self.view.pane.active_view is self.view:
            self.view.pane._on_selection()

    def _on_reset(self, _m):
        """Liste republiée (Ctrl+H) : au-delà de 2000 éléments elle est vidée puis remplie, et la
        sélection perd l'élément choisi alors que la colonne suivante reste affichée — clic droit /
        sélection sur une colonne « vide ». On resélectionne celui qu'elle montre."""
        if self.selected_recs():
            return
        cols = self.view.columns
        i = cols.index(self) if self in cols else -1
        if 0 <= i < len(cols) - 1:
            self.select_name(os.path.basename(cols[i + 1].path.rstrip("/")), quiet=True)

    def _on_state(self, _m, state):
        if state == "ready" and self._pending_select:
            name, self._pending_select = self._pending_select, None
            self.select_name(name, quiet=True)

    def sync_sort(self) -> bool:
        key, rev = _column_sort(self.path)
        ff = settings["folders_first"]
        if (key, rev, ff) == (self.model.sort_key, self.model.sort_reverse, self.model.folders_first):
            return False
        with self.preserve_selection(notify=False):
            self.model.set_sort(key, rev, ff)
        return True

    def select_name(self, name: str, quiet: bool = False):
        i = self.model.find_name(name)
        if i < 0:
            self._pending_select = name
            return
        self._quiet = quiet
        self.selection.select_item(i, True)
        self._quiet = False
        self.list.scroll_to(i, Gtk.ListScrollFlags.NONE, None)

    def scroll_to(self, pos: int):
        if 0 <= pos < self.model.get_n_items():
            self.list.scroll_to(pos, Gtk.ListScrollFlags.FOCUS, None)

    def selected_recs(self) -> list[Rec]:
        return self.model.selected_recs()

    def selected_rec(self) -> Optional[Rec]:
        recs = self.model.selected_recs()
        return recs[0] if len(recs) == 1 else None

    # -- cellules ----------------------------------------------------------
    def _setup(self, _f, li):
        box = Gtk.Box(spacing=8, margin_start=4, margin_end=2)
        box.append(Gtk.Box(css_classes=["copy-mark"], visible=False))
        box.append(Gtk.Image(pixel_size=20))
        box.append(Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        chev = Gtk.Image(icon_name="go-next-symbolic", pixel_size=12, css_classes=["miller-chevron"])
        box.append(chev)
        li.set_child(box)
        g = Gtk.GestureClick(button=3)

        # ni la cellule ni le Gtk.ListItem ne sont capturés (cycle → GTK libère dans le désordre,
        # voir views._cell_pos) : retrouvés depuis le geste et l'élément affiché
        def pressed(gesture, n, x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.selection.cancel_pending()
            box = gesture.get_widget()
            rec = getattr(box, "_rec", None)
            # index_of : parcourir get_item créait un Entry par ligne jusqu'à la cible
            # (100 000 objets au bas d'une grosse colonne)
            pos = self.model.index_of(rec) if rec is not None else -1
            if pos >= 0 and not self.selection.is_selected(pos):
                self.selection.select_item(pos, True)
            self.view.set_focused(self)
            ok, pt = box.compute_point(self.view.pane, Graphene.Point().init(x, y))
            self.view.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, True)
        g.connect("pressed", pressed)
        box.add_controller(g)

        # clic du milieu : ouvrir un dossier dans un nouvel onglet, comme dans la liste et la grille
        mid = Gtk.GestureClick(button=2)
        mid.connect("pressed", self._on_middle_pressed)
        box.add_controller(mid)

        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK,
                              propagation_phase=Gtk.PropagationPhase.CAPTURE)
        drag.connect("prepare", self._on_drag_prepare)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-end", self._on_drag_end)
        box.add_controller(drag)
        self._attach_row_drop(box)

    def _bind(self, _f, li):
        entry = li.get_item()
        box = li.get_child()
        box._rec = entry.rec
        old = getattr(box, "_entry", None)
        if old is not None:
            old.disconnect(box._hid)
        box._entry = entry
        box._hid = entry.connect("changed", lambda *_: self._fill(box, entry.rec))
        self._fill(box, entry.rec)

    def _untrack(self, box):
        old = getattr(box, "_entry", None)
        if old is not None:
            old.disconnect(box._hid)
        box._entry = None
        box._rec = None
        box.remove_css_class("drop-row")

    def _fill(self, box, rec: Rec):
        mark = box.get_first_child()
        img = mark.get_next_sibling()
        lbl = img.get_next_sibling()
        chev = box.get_last_child()
        img.set_from_gicon(icons.gicon_for(rec))
        icons.request_meta(rec, self.model)
        lbl.set_text(shown(rec.name))
        chev.set_visible(rec.is_dir)
        dim_icon = dim_all = 1.0
        if rec.hidden and features.enabled("hidden_dim"):
            if settings["hidden_dim_mode"] == "all":
                dim_all = 0.55
            else:
                dim_icon = 0.35
        if features.enabled("cut_dim") and clipboard.state.is_cut(rec.path or rec.uri):
            dim_all = 0.5
        img.set_opacity(dim_icon)
        box.set_opacity(dim_all)
        from .views import _CellMixin
        _CellMixin._apply_copy_mark(mark, rec)

    # -- événements --------------------------------------------------------
    def _on_click_pressed(self, gesture, n_press, x, y):
        mods = gesture.get_current_event_state() & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        self.selection.clicking = not mods
        if n_press == 1:
            self.selection.activated = False
        if not mods and n_press == 1:
            w = self.list.pick(x, y, Gtk.PickFlags.DEFAULT)
            while w is not None and w is not self.list:
                if getattr(w, "_rec", None) is not None or w.get_css_name() in ("row", "child"):
                    return
                w = w.get_parent()
            self._unselect_empty()

    def _unselect_empty(self):
        had = bool(self.selected_recs())
        self.selection.unselect_all()
        if not had:
            self.view._truncate_after(self)
            self.view.set_focused(self)
            self.view.pane.columns_location(self.path)

    def _on_click_released(self, *_):
        def done():
            self.selection.clicking = False
            delay = Gtk.Settings.get_default().get_property("gtk-double-click-time")
            self.selection.finish_click(delay)
            return False
        GLib.idle_add(done)

    def _on_selected(self, *_):
        if not self._quiet:
            self.view.column_selected(self, self.selected_recs())

    def _on_activate(self, _lv, pos):
        rec = self.model.rec_at(pos)
        if rec is None:
            return
        if rec.is_dir:
            self.selection.cancel_pending()
            if len(self.selected_recs()) != 1 or not self.selection.is_selected(pos):
                self.selection.select_item(pos, True)
            return
        self.selection.cancel_pending()
        self.selection.activated = True
        self.view.pane.emit("activated", rec)

    def _on_key(self, _c, keyval, _code, state):
        if keyval in (Gdk.KEY_Right, Gdk.KEY_KP_Right):
            return self.view.focus_next(self)
        if keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left):
            return self.view.focus_previous(self)
        if (keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down)
                and not (state & Gdk.ModifierType.CONTROL_MASK)
                and not self.selected_recs() and self.model.get_n_items()):
            self.selection.select_item(0, True)
            self.list.scroll_to(0, Gtk.ListScrollFlags.FOCUS, None)
            return True
        return False

    def _on_middle_pressed(self, gesture, _n, _x, _y):
        rec = getattr(gesture.get_widget(), "_rec", None)
        if rec is not None and rec.is_dir:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.view.pane.emit("open-in-tab", rec)

    def _on_bg_menu(self, gesture, n, x, y):
        self._unselect_empty()
        ok, pt = self.list.compute_point(self.view.pane, Graphene.Point().init(x, y))
        self.view.pane.emit("context-menu", pt.x if ok else x, pt.y if ok else y, False)

    # -- glisser-déposer ---------------------------------------------------
    def cancel_drops(self):
        self.remove_css_class("drop-hover")
        for s in list(self._springs):
            s.cancel()

    def _column_drop_action(self, drop: Optional[Gdk.Drop]) -> Gdk.DragAction:
        if self.view.pane.mode != "fs" or not self.path:
            return Gdk.DragAction(0)
        return self.view.pane.preferred_action(drop, Rec(os.path.basename(self.path) or "/", self.path, True))

    def _over_folder_row(self, x: float, y: float) -> bool:
        w = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and w is not self:
            rec = getattr(w, "_rec", None)
            if rec is not None:
                return self._row_drop_target(rec) is not None
            w = w.get_parent()
        return False

    def _setup_column_drop(self):
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)

        def hover(t, x, y):
            if self._over_folder_row(x, y):
                self.remove_css_class("drop-hover")
                return Gdk.DragAction(0)
            act = self._column_drop_action(t.get_current_drop())
            if act:
                self.add_css_class("drop-hover")
                self.view.pane.remove_css_class("drop-hover")
            else:
                self.remove_css_class("drop-hover")
            return act
        drop.connect("enter", hover)
        drop.connect("motion", hover)
        drop.connect("leave", lambda *_: self.remove_css_class("drop-hover"))

        def on_drop(t, value, _x, _y):
            self.remove_css_class("drop-hover")
            paths = drop_locations(value)
            if not paths or self.view.pane.mode != "fs" or not self.path:
                return False
            cur = t.get_current_drop()
            acts = int(cur.get_actions()) if cur is not None else 0
            if acts != int(Gdk.DragAction.LINK):
                if any(same_or_descendant(p, self.path) for p in paths):
                    return False
                if all(os.path.dirname(p.rstrip("/")) == self.path.rstrip("/") for p in paths):
                    return False
            self.view.pane.handle_drop(paths, self.path, cur)
            return True
        drop.connect("drop", on_drop)
        self.add_controller(drop)

    def _on_drag_prepare(self, source, _x, _y):
        if self.view.pane.mode != "fs":
            return None
        self.selection.cancel_pending()
        self.selection.clicking = False
        rec = getattr(source.get_widget(), "_rec", None)
        pos = self.model.index_of(rec) if rec is not None else -1
        if pos < 0 or rec is None:
            return None
        if self.selection.is_selected(pos):
            self.view.set_focused(self)
            recs = self.selected_recs()
        else:
            # Glisser depuis une colonne parente : garder sa sélection pour ne pas fermer les colonnes à
            # droite où l'on s'apprête peut-être à déposer ; un dossier non sélectionné de la dernière
            # colonne n'ouvre pas non plus sa sous-colonne au simple début du glisser.
            if self.view.columns and self is self.view.columns[-1]:
                if rec.is_dir:
                    if self.selected_recs():
                        self.selection.unselect_all()
                    self.view.set_focused(self)
                else:
                    self.selection.select_item(pos, True)
            recs = [rec]
        paths = [r.path for r in recs if r.path]
        if not paths:
            return None
        source._paths = paths
        source._icon_rec = recs[0]
        DRAG_PATHS[:] = paths
        return Gdk.ContentProvider.new_for_value(
            Gdk.FileList.new_from_list([Gio.File.new_for_path(p) for p in paths]))

    def _on_drag_begin(self, source, drag_obj):
        paths = getattr(source, "_paths", ())
        rec = getattr(source, "_icon_rec", None)
        icon = Gtk.DragIcon.get_for_drag(drag_obj)
        dbox = Gtk.Box(spacing=6, css_classes=["drag-icon"])
        img = Gtk.Image(pixel_size=32)
        img.set_from_gicon(icons.gicon_for(rec) if rec is not None else Gio.ThemedIcon.new("text-x-generic"))
        dbox.append(img)
        if len(paths) > 1:
            dbox.append(Gtk.Label(label=str(len(paths)), css_classes=["drag-count"]))
        icon.set_child(dbox)

    def _on_drag_end(self, source, *_):
        source._paths = ()
        source._icon_rec = None
        DRAG_PATHS.clear()
        self.view.pane.clear_drop_highlight()

    def _row_drop_target(self, rec: Optional[Rec]) -> Optional[str]:
        if rec is None or not rec.is_dir or not rec.path or self.view.pane.mode != "fs":
            return None
        return rec.path

    def _on_row_drop_accept(self, target, _drop) -> bool:
        return bool(self._row_drop_target(getattr(target.get_widget(), "_rec", None)))

    def _on_row_spring(self, target):
        if self not in self.view.columns or self.view.pane.mode != "fs" or self.view.pane.view_mode != "columns":
            return
        drop = target.get_current_drop()
        if drop is None:
            return
        w = target.get_widget()
        rec = getattr(w, "_rec", None) if w is not None else None
        dest = self._row_drop_target(rec)
        if not dest or dest != target._spring_path:
            return
        if not self.view.pane.preferred_action(drop, rec):
            return
        idx = self.view.columns.index(self)
        if idx + 1 < len(self.view.columns) and self.view.columns[idx + 1].path == dest:
            return
        w.remove_css_class("drop-row")
        target._spring_path = None
        self.select_name(rec.name, quiet=False)

    def _on_row_drop_enter(self, target, x, y):
        w = target.get_widget()
        rec = getattr(w, "_rec", None)
        dest = self._row_drop_target(rec)
        act = self.view.pane.preferred_action(target.get_current_drop(), rec) if dest else Gdk.DragAction(0)
        self.remove_css_class("drop-hover")
        self.view.pane.remove_css_class("drop-hover")
        if act and dest:
            w.add_css_class("drop-row")
            if dest != target._spring_path:
                target._spring_path = dest
                target._spring.enter(x, y)
        else:
            w.remove_css_class("drop-row")
            target._spring.leave()
            target._spring_path = None
        return act

    def _on_row_drop_motion(self, target, x, y):
        act = self._on_row_drop_enter(target, x, y)
        if act:
            target._spring.motion(x, y)
        return act

    def _on_row_drop_leave(self, target):
        w = target.get_widget()
        if w is not None:
            w.remove_css_class("drop-row")
        target._spring.leave()
        target._spring_path = None

    def _on_row_drop(self, target, value, _x, _y) -> bool:
        self._on_row_drop_leave(target)
        rec = getattr(target.get_widget(), "_rec", None)
        dest = self._row_drop_target(rec)
        paths = drop_locations(value)
        if not dest or not paths:
            return False
        cur = target.get_current_drop()
        acts = int(cur.get_actions()) if cur is not None else 0
        if acts != int(Gdk.DragAction.LINK):
            if any(same_or_descendant(p, dest) for p in paths):
                return False
            if all(os.path.dirname(p.rstrip("/")) == dest.rstrip("/") for p in paths):
                return False
        self.view.pane.handle_drop(paths, dest, cur)
        return True

    def _attach_row_drop(self, box):
        """Déposer sur un dossier d'une colonne, ou l'ouvrir à droite après HOVER_TIMEOUT (SpringLoad)."""
        t = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        t._spring = SpringLoad(t, lambda _r=weakref.ref(t): self._on_row_spring(_r()) if _r() is not None else None)
        t._spring_path = None
        self._springs.add(t._spring)
        t.connect("accept", self._on_row_drop_accept)
        t.connect("enter", self._on_row_drop_enter)
        t.connect("motion", self._on_row_drop_motion)
        t.connect("leave", self._on_row_drop_leave)
        t.connect("drop", self._on_row_drop)
        box.add_controller(t)


def _resize_handle(column: MillerColumn) -> Gtk.Widget:
    handle = Gtk.Box(css_classes=["miller-resize-handle"], width_request=5)
    handle.set_cursor(Gdk.Cursor.new_from_name("col-resize", None))
    state = {"w": 0}
    drag = Gtk.GestureDrag()
    drag.connect("drag-begin", lambda *_: state.__setitem__("w", column.width))

    def update(_g, dx, _dy):
        w = max(COLUMN_MIN, min(COLUMN_MAX, int(state["w"] + dx)))
        column.width = w
        column.set_size_request(w, -1)
    drag.connect("drag-update", update)
    handle.add_controller(drag)
    return handle


class MillerView(Gtk.ScrolledWindow):
    __gtype_name__ = "OdysseusMillerView"

    def __init__(self, pane: "Pane"):
        super().__init__(vexpand=True, hexpand=True, vscrollbar_policy=Gtk.PolicyType.NEVER)
        self.pane = pane
        self.add_css_class("miller-view")
        self.chain = Gtk.Box()
        self.set_child(self.chain)
        self.columns: list[MillerColumn] = []
        self.focused: Optional[MillerColumn] = None
        self.root = ""
        self._pending_scroll = False
        self.connect("map", self._on_map)
        self.get_hadjustment().connect("changed", self._on_hadj_changed)

    # -- chaîne --------------------------------------------------------------
    def open(self, path: str):
        """Affiche path et quelques ancêtres pour garder le contexte."""
        if self.columns and self.columns[-1].path == path:
            self.set_focused(self.columns[-1])
            return
        for i, c in enumerate(self.columns):
            if c.path == path:
                self._truncate_after(c)
                c.selection.unselect_all()
                self.set_focused(c)
                return
        chain = [path]
        p = path
        for _ in range(ANCESTORS):
            parent = os.path.dirname(p.rstrip("/")) or "/"
            if parent == p:
                break
            chain.insert(0, parent)
            p = parent
        while (c := self.chain.get_first_child()) is not None:
            self.chain.remove(c)
        self.stop()
        for i, d in enumerate(chain):
            col = self._append(d)
            if i + 1 < len(chain):
                col.select_name(os.path.basename(chain[i + 1].rstrip("/")), quiet=True)
        self.set_focused(self.columns[-1])
        self._queue_scroll_end()

    def _append(self, path: str) -> MillerColumn:
        col = MillerColumn(self, path)
        if self.columns:
            self.chain.append(_resize_handle(self.columns[-1]))
        self.chain.append(col)
        self.columns.append(col)
        return col

    def _truncate_after(self, column: MillerColumn):
        idx = self.columns.index(column)
        for c in self.columns[idx + 1:]:
            c.cancel_drops()
            c.model.cancel()
        del self.columns[idx + 1:]
        children = []
        w = self.chain.get_first_child()
        while w is not None:
            children.append(w)
            w = w.get_next_sibling()
        pos = children.index(column)
        for w in children[pos + 1:]:
            self.chain.remove(w)

    def _queue_scroll_end(self):
        # Un onglet ouvert en arrière-plan (clic du milieu) n'est pas encore affiché (upper == 0) :
        # attendre qu'il soit projeté et mesuré pour faire défiler jusqu'à la dernière colonne.
        self._pending_scroll = True
        GLib.idle_add(self._scroll_end)

    def _on_map(self, *_):
        if self._pending_scroll:
            GLib.idle_add(self._scroll_end)

    def _on_hadj_changed(self, adj):
        if self._pending_scroll and self.get_mapped() and adj.get_upper() > 0:
            GLib.idle_add(self._scroll_end)

    def _scroll_end(self):
        if self.get_root() is None:
            self._pending_scroll = False
            return False
        adj = self.get_hadjustment()
        if not self.get_mapped() or (self.columns and adj.get_upper() <= 0):
            return False
        self._pending_scroll = False
        adj.set_value(adj.get_upper())
        return False

    def stop(self):
        """Colonnes retirées : leurs dossiers cessent d'être surveillés (sinon chaque saut par la barre
        latérale laissait des moniteurs inotify vivants, retenus par leur propre rappel)."""
        self._pending_scroll = False
        self.focused = None
        for c in self.columns:
            c.cancel_drops()
            c.model.cancel()
        self.columns.clear()

    def clear_drop_highlight(self):
        for c in self.columns:
            c.remove_css_class("drop-hover")

    def refresh(self):
        # Une sélection mémorisée ici écraserait un choix fait pendant la lecture.
        for c in self.columns:
            c.model.load(c.path, keep_selection=True)

    def set_filter(self, text: str):
        active = self.active_column
        self._refilter(lambda c: c.model.set_filter(text if c is active else ""))

    def set_show_hidden(self, value: bool):
        self._refilter(lambda c: c.model.set_show_hidden(value))

    def _refilter(self, update):
        for c in self.columns:
            with c.preserve_selection(notify=False):
                update(c)
        if self.pane.active_view is self:
            self.pane._update_floating()
            self.pane.emit("selection-changed")

    def refresh_rows(self):
        for c in self.columns:
            c.model.refresh_rows()

    def sync_sort(self, place: Optional[str] = None) -> bool:
        matched = False
        for c in self.columns:
            if place is None or c.path == place:
                matched = True
                c.sync_sort()
        return matched

    # -- sélection ------------------------------------------------------------
    def column_selected(self, column: MillerColumn, recs):
        if recs is None:
            recs = []
        elif isinstance(recs, Rec):
            recs = [recs]
        rec = recs[0] if len(recs) == 1 else None
        if rec is not None and rec.is_dir:
            # La surveillance peut resélectionner le dossier déjà affiché à droite.
            # Le rouvrir supprimerait les colonnes suivantes et leur sélection.
            nxt = self.columns.index(column) + 1
            if nxt < len(self.columns) and self.columns[nxt].path == rec.path:
                return
        self._truncate_after(column)
        focus_changed = self.focused is not column
        self.set_focused(column, notify=False)
        if rec is not None and rec.is_dir and rec.path:
            self._append(rec.path)
            self._queue_scroll_end()
            self.pane.columns_location(rec.path)
        else:
            self.pane.columns_location(column.path)
        self.pane._update_floating()
        self.pane.emit("selection-changed")
        if focus_changed:
            self.pane.emit("sort-changed")

    def set_focused(self, column: MillerColumn, notify: bool = True):
        if self.focused is column:
            return
        if self.focused is not None:
            self.focused.remove_css_class("focused")
        self.focused = column
        column.add_css_class("focused")
        if self.pane.type_ahead_active:
            self.pane.type_ahead_cancel()
        if notify:
            self.pane._update_floating()
            self.pane.emit("selection-changed")
            self.pane.emit("sort-changed")

    def focus_next(self, column: MillerColumn) -> bool:
        idx = self.columns.index(column)
        if idx + 1 < len(self.columns):
            nxt = self.columns[idx + 1]
            nxt.list.grab_focus()
            if not nxt.selected_recs() and nxt.model.get_n_items():
                nxt.selection.select_item(0, True)
                nxt.list.scroll_to(0, Gtk.ListScrollFlags.FOCUS, None)
            return True
        return False

    def focus_previous(self, column: MillerColumn) -> bool:
        idx = self.columns.index(column)
        if idx > 0:
            self.columns[idx - 1].list.grab_focus()
            return True
        return False

    @property
    def active_column(self) -> Optional[MillerColumn]:
        return self.focused or (self.columns[-1] if self.columns else None)

    def selected_recs(self) -> list[Rec]:
        """La sélection est celle de la colonne active (celle qui a le focus)."""
        col = self.active_column
        return col.selected_recs() if col is not None else []

    def current_dir(self) -> str:
        col = self.active_column
        return col.path if col else ""

    def focus(self):
        col = self.active_column
        if col:
            col.list.grab_focus()
