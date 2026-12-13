"""Briques d'interface partagées."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk  # noqa: E402

from ..i18n import ntr, tr  # noqa: E402
from ..backend import scanner  # noqa: E402


def shown(text) -> str:
    """Texte affichable par GTK : un nom de fichier non UTF-8 arrive de Python avec des caractères
    de substitution (surrogateescape) que Gtk refuse (UnicodeEncodeError : ligne vide, titre figé).
    Les octets invalides deviennent « � », comme dans Nautilus ; le vrai chemin reste intact ailleurs."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def markup_safe(text) -> str:
    """Nom de fichier pour un titre / sous-titre de libadwaita (ActionRow, PreferencesGroup…), qui lit
    du balisage Pango : « Tom & Jerry » s'affichait vide, « <b>x » en gras."""
    return GLib.markup_escape_text(shown(text))


def toast(widget: Gtk.Widget, text: str, button: str = "", callback: Optional[Callable] = None,
          timeout: int = 4):
    win = widget.get_root() if widget else None
    overlay = getattr(win, "toast_overlay", None)
    if overlay is None:
        return
    # texte brut : un nom « Tom & Jerry » donnait un toast vide (libadwaita lit le titre comme du
    # balisage), un nom non UTF-8 une exception qui interrompait la fin de l'opération
    t = Adw.Toast.new("")
    t.set_use_markup(False)
    t.set_title(shown(text))
    t.set_timeout(timeout)
    if button and callback:
        t.set_button_label(button)
        t.connect("button-clicked", lambda *_: callback())
    overlay.add_toast(t)


# ---------------------------------------------------------------------------
# Dialogues : de vraies fenêtres, comme Nautilus 46 (GNOME 46 / libadwaita 1.5). Les feuilles
# Adw.Dialog / Adw.AlertDialog sont dessinées DANS la fenêtre principale : le thème GTK du système
# (fond, transparence, bordure de fenêtre) ne s'y applique pas, et la fenêtre de progression, elle
# une vraie fenêtre, passait devant la question « Remplacer ? ».
# ---------------------------------------------------------------------------

def focus_later(widget: Gtk.Widget):
    """Donne le focus une fois la fenêtre affichée. Jamais GLib.idle_add(widget.grab_focus) :
    grab_focus renvoie True, ce qui fait rappeler la fonction sans fin — le champ reprenait le
    focus en boucle et resélectionnait son texte, chaque lettre tapée remplaçait la précédente."""
    GLib.idle_add(lambda: (widget.grab_focus(), False)[1])


_space_waiting: dict[str, list] = {}


def space_later(path: str, done: Callable[[Optional[tuple]], None]):
    """Espace (libre, total) en octets du disque de path, lu dans un fil puis rendu à done() sur le
    fil principal (None si illisible). Un partage réseau mort bloque statvfs sans fin : jamais sur
    le fil principal, et une seule lecture en attente par chemin (pas un fil de plus à chaque
    rafraîchissement de la barre latérale)."""
    waiting = _space_waiting.get(path)
    if waiting is not None:
        waiting.append(done)
        return
    _space_waiting[path] = [done]

    def work():
        try:
            s = os.statvfs(path)
            result = (s.f_bavail * s.f_frsize, s.f_blocks * s.f_frsize)
        except OSError:
            result = None

        def deliver():
            for cb in _space_waiting.pop(path, []):
                cb(result)
            return False
        GLib.idle_add(deliver)
    threading.Thread(target=work, daemon=True).start()


HOVER_TIMEOUT = 500     # ms, comme Nautilus 46 (nautilus-dnd.h)


class SpringLoad:
    """Glisser des fichiers au-dessus d'un dossier : il s'ouvre au bout de HOVER_TIMEOUT, comme
    dans Nautilus. Le minuteur ne part qu'une fois le pointeur entré d'un seuil de glisser dans la
    cible, et repart de zéro tant qu'il bouge encore : traverser un dossier ne l'ouvre pas.
    open_cb() décide au dernier moment (cible toujours valable ?) et ouvre."""

    def __init__(self, widget, open_cb: Callable[[], None]):
        """widget : le widget cible, ou le contrôleur de dépôt qui y est attaché (cellules de liste :
        garder la cellule ici la retenait à jamais, cellule → contrôleur → cellule)."""
        self.widget = widget
        self.open_cb = open_cb
        self._start = None
        self._timer = 0

    def enter(self, x: float, y: float):
        self.cancel()
        self._start = (x, y)

    def motion(self, x: float, y: float):
        if self._start is None:
            self._start = (x, y)
            return
        w = self.widget.get_widget() if isinstance(self.widget, Gtk.EventController) else self.widget
        if w is not None and w.drag_check_threshold(int(self._start[0]), int(self._start[1]), int(x), int(y)):
            self.cancel()
            self._start = (x, y)
            from ..settings import settings
            if settings["dnd_hover_open"]:
                self._timer = GLib.timeout_add(HOVER_TIMEOUT, self._fire)

    def cancel(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def leave(self):
        self.cancel()
        self._start = None

    def _fire(self):
        self._timer = 0
        self._start = None
        self.open_cb()
        return False


def dialog_parent(widget) -> Optional[Gtk.Window]:
    if widget is None:
        return None
    root = widget.get_root() if isinstance(widget, Gtk.Widget) else None
    return root if isinstance(root, Gtk.Window) else None


def repaint_parent_on_close(win: Gtk.Window):
    """Fenêtre posée sur une autre (question, dialogue, progression) qui se ferme ou se cache : la fenêtre
    de dessous se redessine en entier, tout de suite puis une fois l'animation de fermeture passée. Avec un
    thème transparent / flouté, le gestionnaire de fenêtres gardait sinon l'image de la boîte fermée par-
    dessus la liste (« fantôme » à moitié effacé après « Fusionner », vu chez Tof)."""
    def repaint(*_):
        parent = win.get_transient_for()
        if parent is None:
            return False
        # 0 et 250 ms ne suffisaient pas toujours (encore vu chez Tof, plus rarement) : l'animation de
        # fermeture du gestionnaire de fenêtres peut durer plus longtemps
        for delay in (0, 250, 700, 1500):
            GLib.timeout_add(delay, lambda p=parent: (force_redraw(p), False)[1])
        return False
    win.connect("unmap", repaint)


def force_redraw(win: Gtk.Window):
    """Fenêtre réellement redessinée en entier. queue_draw() ne suffit pas : GTK 4 compare la nouvelle image
    à la précédente (diff des nœuds de rendu) et ne renvoie au compositeur que ce qui a CHANGÉ — rien, si la
    liste n'a pas bougé : l'image fantôme de la boîte fermée restait. Le contenu passe une image à une opacité
    de 254/255 (invisible ; GTK garde l'opacité sur 255 niveaux, 0,999 était arrondi à 1 et ne changeait rien)
    puis revient : deux images différentes, toute la fenêtre est renvoyée."""
    if not win.get_mapped() or getattr(win, "_odysseus_nudged", False):
        return
    nudged = []
    child = win.get_first_child()
    while child is not None:
        if child.get_opacity() == 1.0:
            child.set_opacity(254 / 255)
            nudged.append(child)
        child = child.get_next_sibling()
    if not nudged:
        win.queue_draw()
        return
    win._odysseus_nudged = True

    def restore():
        for c in nudged:
            c.set_opacity(1.0)
        win._odysseus_nudged = False
        return False
    GLib.timeout_add(60, restore)


class DialogWindow(Adw.Window):
    """Remplace Adw.Dialog (même usage : title, content_width/height, set_child, present(parent),
    close, signal « closed », Échap pour fermer), en fenêtre modale."""

    __gsignals__ = {"closed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, title: str = "", content_width: int = -1, content_height: int = -1, **kw):
        super().__init__(title=title, modal=True, **kw)
        self.set_default_size(content_width, content_height)
        self.connect("close-request", self._on_close_request)
        repaint_parent_on_close(self)
        keys = Gtk.ShortcutController()
        keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("Escape"),
                                       action=Gtk.CallbackAction.new(lambda *_: (self.close(), True)[1])))
        self.add_controller(keys)

    def _on_close_request(self, *_):
        self.emit("closed")
        return False

    def set_child(self, child):
        self.set_content(child)

    def get_child(self):
        return self.get_content()

    def set_content_width(self, width: int):
        self.set_default_size(width, self.get_default_size()[1])

    def set_content_height(self, height: int):
        self.set_default_size(self.get_default_size()[0], height)

    def force_close(self):
        self.close()

    def present(self, parent=None):
        win = dialog_parent(parent)
        if win is not None and win is not self:
            self.set_transient_for(win)
        super().present()


class AlertDialog(Adw.MessageDialog):
    """Remplace Adw.AlertDialog : Adw.MessageDialog, la boîte de Nautilus 46, large comme elle."""

    def __init__(self, heading: str = "", body: Optional[str] = None, **kw):
        super().__init__(heading=heading, body=body or "", modal=True, **kw)
        if len(heading) + len(body or "") > 50:
            self.set_default_size(600, -1)       # texte sur peu de lignes, comme chez Nautilus
        repaint_parent_on_close(self)

    @classmethod
    def new(cls, heading: str, body: Optional[str] = None) -> "AlertDialog":
        return cls(heading, body)

    def present(self, parent=None):
        win = dialog_parent(parent)
        if win is not None and win is not self:
            self.set_transient_for(win)
        super().present()


def alert(parent: Gtk.Widget, heading: str, body: str = "", responses=(("ok", "OK"),),
          default: str = "", destructive: str = "", suggested: str = "",
          callback: Optional[Callable[[str], None]] = None, extra: Optional[Gtk.Widget] = None):
    d = AlertDialog.new(shown(heading), shown(body) or None)
    for rid, label in responses:
        d.add_response(rid, label)
    if destructive:
        d.set_response_appearance(destructive, Adw.ResponseAppearance.DESTRUCTIVE)
    if suggested:
        d.set_response_appearance(suggested, Adw.ResponseAppearance.SUGGESTED)
    if default:
        d.set_default_response(default)
        d.set_close_response(responses[0][0])
    if extra is not None:
        d.set_extra_child(extra)
    if callback:
        d.connect("response", lambda _d, r: callback(r))
    d.present(parent)
    return d


def error(parent: Gtk.Widget, heading: str, body: str = ""):
    alert(parent, heading, body)


def ask_password(parent: Gtk.Widget, archive: str, callback: Callable[[Optional[str]], None],
                 wrong: bool = False):
    row = Adw.PasswordEntryRow(title=tr("Mot de passe"))
    box = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
    box.append(row)
    body = os.path.basename(archive)
    if wrong:
        body = tr("Le mot de passe est incorrect. Réessayez.\n") + body
    d = AlertDialog.new(tr("Archive protégée"), body)
    d.add_response("cancel", tr("Annuler"))
    d.add_response("ok", tr("Déverrouiller"))
    d.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    d.set_default_response("ok")
    d.set_close_response("cancel")
    d.set_extra_child(box)
    row.connect("entry-activated", lambda *_: (d.close(), callback(row.get_text())))
    d.connect("response", lambda _d, r: callback(row.get_text() if r == "ok" else None))
    d.present(parent)
    focus_later(row)


def ask_text(parent: Gtk.Widget, heading: str, label: str, initial: str,
             callback: Callable[[str], None], action: str = tr("Valider")):
    row = Adw.EntryRow(title=label, text=initial)
    box = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
    box.append(row)
    d = AlertDialog.new(heading, None)
    d.add_response("cancel", tr("Annuler"))
    d.add_response("ok", action)
    d.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    d.set_default_response("ok")
    d.set_close_response("cancel")
    d.set_extra_child(box)
    done = {"v": False}

    def finish(ok):
        if done["v"]:
            return
        done["v"] = True
        if ok and row.get_text().strip():
            callback(row.get_text().strip())
    row.connect("entry-activated", lambda *_: (finish(True), d.close()))
    d.connect("response", lambda _d, r: finish(r == "ok"))
    d.present(parent)
    focus_later(row)


def choose_folder(parent: Gtk.Widget, title: str, initial: str, callback: Callable[[str], None]):
    dlg = Gtk.FileDialog(title=title, modal=True)
    if initial and os.path.isdir(initial):
        dlg.set_initial_folder(Gio.File.new_for_path(initial))

    def done(d, res):
        try:
            f = d.select_folder_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            callback(f.get_path())
    dlg.select_folder(parent.get_root(), None, done)


def choose_files(parent: Gtk.Widget, title: str, initial: str, callback: Callable[[list], None],
                 multiple: bool = True, filters: Optional[list] = None):
    dlg = Gtk.FileDialog(title=title, modal=True)
    if initial and os.path.isdir(initial):
        dlg.set_initial_folder(Gio.File.new_for_path(initial))
    if filters:
        store = Gio.ListStore.new(Gtk.FileFilter)
        for name, patterns in filters:
            ff = Gtk.FileFilter(name=name)
            for p in patterns:
                ff.add_pattern(p)
            store.append(ff)
        dlg.set_filters(store)

    def done(d, res):
        try:
            if multiple:
                model = d.open_multiple_finish(res)
                paths = [model.get_item(i).get_path() for i in range(model.get_n_items())]
            else:
                f = d.open_finish(res)
                paths = [f.get_path()] if f else []
        except GLib.Error:
            return
        paths = [p for p in paths if p]
        if paths:
            callback(paths)
    if multiple:
        dlg.open_multiple(parent.get_root(), None, done)
    else:
        dlg.open(parent.get_root(), None, done)


def choose_save(parent: Gtk.Widget, title: str, initial_path: str, callback: Callable[[str], None]):
    dlg = Gtk.FileDialog(title=title, modal=True)
    if initial_path:
        folder = os.path.dirname(initial_path)
        if os.path.isdir(folder):
            dlg.set_initial_folder(Gio.File.new_for_path(folder))
        dlg.set_initial_name(os.path.basename(initial_path))

    def done(d, res):
        try:
            f = d.save_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            callback(f.get_path())
    dlg.save(parent.get_root(), None, done)


def _default_app(f: Gio.File) -> Optional[Gio.AppInfo]:
    try:
        info = f.query_info("standard::content-type,standard::fast-content-type",
                            Gio.FileQueryInfoFlags.NONE, None)
        ctype = info.get_content_type() or info.get_attribute_string("standard::fast-content-type")
        # « doit accepter les URI » seulement sans chemin local, comme Nautilus
        # (nautilus_file_has_local_path) : un fichier smb:// a son chemin FUSE de GVfs, qu'une
        # application en %F reçoit. Avant : not is_native() → TextMaker (%F) écarté au double-clic
        # sur le NAS, LibreOffice (%U) ouvert à sa place (retour d'utilisateur).
        return Gio.AppInfo.get_default_for_type(ctype, f.get_path() is None) if ctype else None
    except GLib.Error:
        return None


def _launch_context(parent: Optional[Gtk.Widget]):
    win = parent.get_root() if parent else None
    return win.get_display().get_app_launch_context() if win is not None else None


def launch_default(parent: Optional[Gtk.Widget], f: Gio.File) -> bool:
    """Ouvre f avec l'application par défaut de son type, directement, comme Nautilus.
    (Gtk.FileLauncher passe par le portail, qui affiche « Ouvrir avec… » sous GNOME même quand une
    application par défaut existe.) False s'il n'y a pas d'application par défaut."""
    app = _default_app(f)
    if app is None:
        return False
    try:
        return bool(app.launch([f], _launch_context(parent)))
    except GLib.Error:
        return False


def name_order(files: list) -> list:
    """Fichiers (Gio.File) dans l'ordre naturel des noms, celui de Nautilus : « (2) » avant « (10) »,
    pistes « 01 - », « 02 - »…"""
    return sorted(files, key=lambda f: scanner.collate_key(
        GLib.filename_display_name(f.get_basename() or "")))


def launch_defaults(parent: Optional[Gtk.Widget], files: list) -> list:
    """Ouvre plusieurs fichiers comme Nautilus : regroupés par application par défaut, UN lancement
    par application avec tous ses fichiers (VLC, Rhythmbox… les mettent dans leur file), dans
    l'ordre naturel des noms. Une application qui n'accepte qu'un fichier (%f) est lancée une fois
    par fichier par GIO lui-même. Renvoie les fichiers restés sans application."""
    from .dialogs import launch_app
    groups: dict = {}
    left = []
    for f in name_order(files):
        app = _default_app(f)
        if app is None:
            left.append(f)
        else:
            groups.setdefault(app.get_id() or id(app), (app, []))[1].append(f)
    ctx = _launch_context(parent)
    for app, group in groups.values():
        try:
            launch_app(app, _vlc_playlist(app, group), ctx)
        except GLib.Error:
            left.extend(group)
    return left


def _vlc_playlist(app: Gio.AppInfo, files: list) -> list:
    """VLC déjà ouvert (« une seule instance ») : les fichiers reçus sont passés un par un à la
    fenêtre existante, et la lecture partait d'un fichier au hasard de la liste (vérifié avec VLC
    3.0.20 d'Ubuntu 24.04 : le dernier, ou un du milieu). Une liste de lecture .m3u, elle, est lue
    depuis le début, dans l'ordre, dans tous les cas. Pour VLC seulement : d'autres lecteurs
    (Rhythmbox…) importeraient la liste dans leur bibliothèque."""
    if len(files) < 2 or "vlc" not in (app.get_id() or "").lower():
        return files
    folder = os.path.join(GLib.get_user_cache_dir(), "odysseus", "playlists")
    try:
        os.makedirs(folder, exist_ok=True)
        now = time.time()
        for old in os.listdir(folder):              # listes des jours précédents
            full = os.path.join(folder, old)
            if now - os.path.getmtime(full) > 86400:
                os.unlink(full)
        parent = files[0].get_parent()
        name = (parent.get_basename() if parent is not None else "") or "Odysseus"
        fd, path = tempfile.mkstemp(prefix=name.replace("/", "_") + " ", suffix=".m3u", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("#EXTM3U\n" + "".join(f.get_uri() + "\n" for f in files))
    except OSError:
        return files
    return [Gio.File.new_for_path(path)]


def open_with_default(parent: Gtk.Widget, path: str, folder: bool = False):
    f = Gio.File.new_for_path(path)
    if not folder and launch_default(parent, f):
        return
    launcher = Gtk.FileLauncher.new(f)      # pas d'application par défaut : le choix du système
    win = parent.get_root() if parent else None

    def done(l, res):
        try:
            l.launch_finish(res) if not folder else l.open_containing_folder_finish(res)
        except GLib.Error:
            try:
                subprocess.Popen(["xdg-open", path if not folder else os.path.dirname(path)])
            except OSError:
                pass
    if folder:
        launcher.open_containing_folder(win, None, done)
    else:
        launcher.launch(win, None, done)


def open_folder(parent: Gtk.Widget, folder: str):
    f = Gio.File.new_for_path(folder)
    if launch_default(parent, f):
        return
    launcher = Gtk.FileLauncher.new(f)

    def done(l, res):
        try:
            l.launch_finish(res)
        except GLib.Error:
            try:
                subprocess.Popen(["xdg-open", folder])
            except OSError:
                pass
    launcher.launch(parent.get_root() if parent else None, None, done)


def copy_to_clipboard(widget: Gtk.Widget, text: str):
    widget.get_clipboard().set(shown(text))


def combo_row(title: str, labels: list[str], selected: int = 0, subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, model=Gtk.StringList.new(labels))
    if subtitle:
        row.set_subtitle(subtitle)
    row.set_list_factory(_combo_list_factory(row))
    row.set_selected(max(0, min(selected, len(labels) - 1)))
    return row


def _combo_list_factory(row: Adw.ComboRow) -> Gtk.SignalListItemFactory:
    """Liste déroulante d'un Adw.ComboRow : celle de libadwaita abrège les choix longs
    (« Intelligent (bei mehreren E… ») ; ici, texte entier et même coche pour le choix actuel."""
    boxes: list = []

    def setup(_f, li):
        box = Gtk.Box(spacing=6)
        box._label = Gtk.Label(xalign=0, hexpand=True)
        box._check = Gtk.Image(icon_name="object-select-symbolic")
        box.append(box._label)
        box.append(box._check)
        box._pos = -1
        boxes.append(box)
        li.set_child(box)

    def bind(_f, li):
        box = li.get_child()
        box._pos = li.get_position()
        box._label.set_label(li.get_item().get_string())
        box._check.set_opacity(1 if box._pos == row.get_selected() else 0)

    def refresh(*_):
        for box in boxes:
            box._check.set_opacity(1 if box._pos == row.get_selected() else 0)

    f = Gtk.SignalListItemFactory()
    f.connect("setup", setup)
    f.connect("bind", bind)
    row.connect("notify::selected", refresh)
    return f


def path_row(title: str, path: str, on_browse: Callable, icon: str = "folder-open-symbolic") -> Adw.EntryRow:
    row = Adw.EntryRow(title=title, text=path)
    btn = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tr("Parcourir…"),
                     css_classes=["flat"])
    btn.connect("clicked", lambda *_: on_browse(row))
    row.add_suffix(btn)
    return row


def command_group(title: str = tr("Commande équivalente")) -> tuple[Adw.PreferencesGroup, Gtk.Label]:
    """Affiche la ligne de commande générée, comme la console de PeaZip."""
    group = Adw.PreferencesGroup(title=title)
    exp = Adw.ExpanderRow(title=tr("Afficher la commande"), subtitle=tr("Utile pour vos scripts"))
    exp.add_prefix(Gtk.Image.new_from_icon_name("utilities-terminal-symbolic"))
    label = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["monospace", "command-label"],
                      margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
    label.set_wrap_mode(2)  # PANGO_WRAP_CHAR
    copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                      tooltip_text=tr("Copier"), css_classes=["flat"])
    copy.connect("clicked", lambda b: (copy_to_clipboard(b, label.get_text()), toast(b, tr("Commande copiée"))))
    exp.add_suffix(copy)
    exp.add_row(label)
    group.add(exp)
    return group, label


def dialog_shell(title: str, action_label: str, width: int = 560, height: int = 680,
                 destructive: bool = False):
    """Fenêtre de dialogue avec barre d'en-tête Annuler / Action et page de préférences."""
    dialog = DialogWindow(title=title, content_width=width, content_height=height)
    tv = Adw.ToolbarView()
    header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
    cancel = Gtk.Button(label=tr("Annuler"))
    cancel.connect("clicked", lambda *_: dialog.close())
    header.pack_start(cancel)
    action = Gtk.Button(label=action_label,
                        css_classes=["destructive-action" if destructive else "suggested-action"])
    header.pack_end(action)
    tv.add_top_bar(header)
    page = Adw.PreferencesPage()
    tv.set_content(page)
    dialog.set_child(tv)
    dialog.set_default_widget(action)
    return dialog, page, action


def describe_paths(paths: list[str]) -> str:
    if not paths:
        return tr("Aucun élément")
    if len(paths) == 1:
        return os.path.basename(paths[0].rstrip("/")) or paths[0]
    n = len(paths) - 1
    return ntr("{name} et {n} autre", "{name} et {n} autres", n).format(
        name=os.path.basename(paths[0].rstrip("/")), n=n)


# Mois abrégés comme dans Nautilus (indépendants de la locale C du processus)
MONTHS = [tr("janv."), tr("févr."), tr("mars"), tr("avril"), tr("mai"), tr("juin"), tr("juil."),
          tr("août"), tr("sept."), tr("oct."), tr("nov."), tr("déc.")]


def date_label(mtime: float) -> str:
    """Date à la manière de Nautilus : « Aujourd'hui à 23:25 », « Hier à 23:35 », « 4 sept. 2026 »."""
    if not mtime:
        return ""
    dt = datetime.fromtimestamp(mtime)
    now = datetime.now()
    if dt.date() == now.date():
        return tr("Aujourd'hui à {0}").format(dt.strftime("%H:%M"))
    if (now.date() - dt.date()).days == 1:
        return tr("Hier à {0}").format(dt.strftime("%H:%M"))
    return tr("{day} {month} {year}").format(day=dt.day, month=MONTHS[dt.month - 1], year=dt.year)


def full_date(mtime: float) -> str:
    return datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M:%S") if mtime else ""


def perms_label(mode: int) -> str:
    import stat as st
    if not mode:
        return ""
    kind = "d" if st.S_ISDIR(mode) else ("l" if st.S_ISLNK(mode) else "-")
    out = kind
    for shift in (6, 3, 0):
        bits = (mode >> shift) & 7
        out += ("r" if bits & 4 else "-") + ("w" if bits & 2 else "-") + ("x" if bits & 1 else "-")
    return out


def clear_box(box: Gtk.Widget):
    while (c := box.get_first_child()) is not None:
        box.remove(c)


def popup_menu(parent: Gtk.Widget, model, x: float, y: float) -> Gtk.PopoverMenu:
    """Menu contextuel. Un seul menu par widget, gardé et réutilisé (comme Nautilus), jamais détruit à
    la fermeture : fermé par Échap, la souris encore dessus, GTK 4.14 gardait une entrée du menu
    détruit comme widget sous le pointeur, et la mise en page suivante de la fenêtre plantait
    (gtk_window_native_layout → gdk_surface_request_motion sur une surface nulle)."""
    pop = getattr(parent, "_odysseus_popover", None)
    if pop is None or pop.get_parent() is not parent:
        pop = Gtk.PopoverMenu.new_from_model(model)
        pop.set_parent(parent)
        pop.set_has_arrow(False)
        pop.set_halign(Gtk.Align.START)
        parent._odysseus_popover = pop
        # widget retiré pour de bon (panneau fermé, ligne de résultats supprimée) : menu détaché avec
        # lui, sinon GTK signale un enfant encore attaché quand il le libère
        parent.connect("unrealize", _drop_popover)
    else:
        pop.set_menu_model(model)
    r = Gdk.Rectangle()
    r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
    pop.set_pointing_to(r)
    pop._odysseus_fit = 0
    pop._odysseus_click = int(y)
    pop.set_opacity(0)              # montré une fois sa place trouvée (pas de saut visible)
    pop.popup()
    GLib.timeout_add(30, _fit_menu, pop, parent)
    return pop


def _menu_scroller(pop):
    stack = [pop]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.ScrolledWindow):
            return w
        c = w.get_first_child()
        while c is not None:
            stack.append(c)
            c = c.get_next_sibling()
    return None


def _work_height(surface) -> int:
    """Hauteur de la zone utile de l'écran de la fenêtre (sans les barres du bureau sous X11)."""
    display = surface.get_display()
    mon = display.get_monitor_at_surface(surface)
    if mon is None:
        return 0
    try:
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11
        if isinstance(mon, GdkX11.X11Monitor):
            return mon.get_workarea().height
    except (ImportError, ValueError):
        pass
    return mon.get_geometry().height


def _fit_menu(pop, parent):
    """Menu raccourci avec barre de défilement alors qu'il tiendrait sur l'écran : GTK 4.14 retourne le
    menu (au-dessus / en dessous du clic) puis le RACCOURCIT, sans jamais le faire glisser — clic au
    milieu d'une fenêtre haute, menu long (archive : ~25 entrées), il manquait le bas. Le menu raccourci
    touche un bord de la zone utile de l'écran : ce bord + la hauteur de la zone donnent l'autre. On cherche
    alors l'ancre la plus proche du clic, DANS la fenêtre (Wayland refuse une ancre hors de la fenêtre), où
    le menu entier tient en dessous, sinon au-dessus (GTK le retourne de lui-même) — fenêtre basse sur
    l'écran : l'ancre ne pouvait pas monter assez, il faut ouvrir vers le haut. Trois essais au plus."""
    if not pop.get_visible() or pop.get_parent() is not parent:
        pop.set_opacity(1)
        return False
    sw = _menu_scroller(pop)
    adj = sw.get_vadjustment() if sw is not None else None
    missing = adj.get_upper() - adj.get_page_size() if adj is not None else 0
    root = parent.get_root()
    popup = pop.get_surface()
    if missing <= 0.5 or pop._odysseus_fit >= 3 or root is None or popup is None:
        pop.set_opacity(1)
        return False
    pop._odysseus_fit += 1
    ok, r = pop.get_pointing_to()
    res = parent.compute_point(root, Graphene.Point())
    pt = res[1] if isinstance(res, tuple) else res
    tr = root.get_surface_transform() if hasattr(root, "get_surface_transform") else None
    off = (pt.y if pt is not None else 0) + (tr.y if tr is not None else 0)   # pane → surface
    win_top, win_bottom = (tr.y if tr else 0) + 1, (tr.y if tr else 0) + root.get_height() - 2
    try:
        below = popup.get_surface_anchor() in (Gdk.Gravity.NORTH_WEST, Gdk.Gravity.NORTH,
                                               Gdk.Gravity.NORTH_EAST)
        py, ph = popup.get_position_y(), popup.get_height()
    except (AttributeError, TypeError):
        pop.set_opacity(1)
        return False
    work = _work_height(root.get_surface()) or 0
    anchor = r.y + off
    if below:
        gap = py - (anchor + 1)
        bottom = py + ph
        top = bottom - work if work else bottom - ph - missing - 1e6
    else:
        gap = anchor - (py + ph)
        top = py
        bottom = top + work if work else top + ph + missing + 1e6
    need = ph + missing
    click = pop._odysseus_click + off
    down = min(click, bottom - need - gap - 1)      # ancre pour s'ouvrir vers le bas
    up = max(click, top + need + gap)               # ancre pour s'ouvrir vers le haut
    choices = [y for y in (down, up) if win_top <= y <= win_bottom]
    if choices:
        target = min(choices, key=lambda y: abs(y - click))
    else:                                           # ne tient nulle part : le côté le plus grand
        target = win_top if (bottom - win_top) >= (win_bottom - top) else win_bottom
    target = int(max(win_top, min(win_bottom, target)))
    if target == anchor:
        pop.set_opacity(1)
        return False
    r.y = target - int(off)
    pop.set_pointing_to(r)
    pop.present()
    GLib.timeout_add(30, _fit_menu, pop, parent)
    return False


def _drop_popover(parent: Gtk.Widget):
    pop = getattr(parent, "_odysseus_popover", None)
    if pop is not None and pop.get_parent() is parent:
        pop.unparent()
    parent._odysseus_popover = None


def bidir():
    return GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE


def drop_mode(target) -> str:
    """Action d'un dépôt sur une cible qui n'est pas une vue (barre latérale, barre de chemin) : Ctrl
    (copie) et Maj (déplacement) respectés, une source qui n'offre que la copie n'est jamais déplacée ;
    sinon « auto » (même disque : déplacer, ailleurs : copier), comme Pane._decide_action."""
    drop = target.get_current_drop() if target is not None else None
    acts = drop.get_actions() if drop is not None else 0
    if acts == Gdk.DragAction.COPY:
        return "copy"
    if acts == Gdk.DragAction.MOVE:
        return "move"
    return "auto"


def drop_locations(value) -> list[str]:
    """Fichiers d'un Gdk.FileList déposé : chemins, sauf Google Drive / OneDrive (URI : leur chemin
    FUSE n'a que des identifiants)."""
    from .clipboard import location
    return [loc for f in value.get_files() if (loc := location(f))]

