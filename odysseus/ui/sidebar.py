"""Barre latérale à la manière de Nautilus : emplacements, signets, périphériques.

Les signets sont ceux de GTK (partagés avec Nautilus). Les périphériques : clés USB et disques amovibles (montage en un clic, bouton d'éjection) et disques
montés en permanence ; jamais de bouton d'éjection pour un disque de /etc/fstab ni un disque interne.
"""

from __future__ import annotations

import os
import threading
from typing import Optional

from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gtk

from .. import features
from ..backend import bookmarks, devices, fsinfo, scanner, starred, trashwatch
from ..backend.engine import human_size
from ..i18n import ntr, tr
from ..settings import settings
from .common import SpringLoad, alert, ask_text, drop_locations, drop_mode, popup_menu, shown, space_later, toast
from .jobs import manager

UNMOUNT_NOTIFICATION = "unmount"        # même identifiant : « Écriture… » est remplacée par « … retiré »


def notify_unmount(widget, title: str, body: str = "", icon=None):
    """Retrait d'un support : une vraie notification du bureau, comme Nautilus (un toast dans la fenêtre
    passait inaperçu). Sans bus de session ni application enregistrée : le toast, faute de mieux."""
    app = Gio.Application.get_default()
    if app is None or not app.get_is_registered() or app.get_dbus_connection() is None:
        toast(widget, title)
        return False
    n = Gio.Notification.new(shown(title))
    if body:
        n.set_body(shown(body))
    if icon is not None:
        n.set_icon(icon)
    app.send_notification(UNMOUNT_NOTIFICATION, n)
    return False


def withdraw_unmount(_widget=None):
    app = Gio.Application.get_default()
    if app is not None and app.get_is_registered():
        app.withdraw_notification(UNMOUNT_NOTIFICATION)


def own_questions(op: Gtk.MountOperation, parent: Gtk.Widget):
    """Questions de GIO pendant un démontage (« Le volume est occupé » : Annuler / Démonter tout de même)
    posées dans NOTRE dialogue : celui de Gtk.MountOperation tronquait « Démonter tout d… » et ne suivait
    pas le thème. Mêmes textes et mêmes choix (ceux de GVfs, déjà traduits) ; GIO réémet show-processes pour
    tenir la liste à jour : un seul dialogue à la fois, fermé si GIO n'attend plus de réponse (aborted)."""
    state = {"dialog": None}

    def ask(op, message, *rest):
        choices = list(rest[-1])
        op.stop_emission_by_name("show-processes" if len(rest) == 2 else "ask-question")
        if state["dialog"] is not None:
            return
        heading, _, body = (message or "").partition("\n")
        last = str(len(choices) - 1)

        def answer(r):
            if state["dialog"] is None:       # déjà répondu (ou GIO a abandonné) : une seule réponse
                return
            state["dialog"] = None
            if r.isdigit():
                op.set_choice(int(r))
                op.reply(Gio.MountOperationResult.HANDLED)
            else:
                op.reply(Gio.MountOperationResult.ABORTED)
        # GVfs : choix 0 = « Démonter tout de même », le dernier = « Annuler » (en premier, comme GTK)
        state["dialog"] = alert(parent, heading, body,
                                responses=[(str(i), c) for i, c in reversed(list(enumerate(choices)))],
                                destructive="0" if len(choices) > 1 else "", default=last, callback=answer)

    def aborted(_op):
        d, state["dialog"] = state["dialog"], None
        if d is not None:
            d.close()
    op.connect("show-processes", ask)
    op.connect("ask-question", ask)
    op.connect("aborted", aborted)

TRASH = "trash:///"

PRIVACY_SCHEMA = "org.gnome.desktop.privacy"


COMPUTER = "computer:///"


def places(desktop: bool = True, trash: bool = True) -> list[tuple[str, str, str]]:
    """Dossier personnel, puis les dossiers de l'utilisateur comme Nautilus : sous leur vrai nom sur
    le disque (« Music », « Telechargements »… s'ils s'appellent ainsi) et par ordre alphabétique,
    puis la Corbeille."""
    home = GLib.get_home_dir()
    out = [("user-home-symbolic", tr("Dossier personnel"), home)]
    dirs = []
    for d, icon in (
            (GLib.UserDirectory.DIRECTORY_DESKTOP, "user-desktop-symbolic"),
            (GLib.UserDirectory.DIRECTORY_DOCUMENTS, "folder-documents-symbolic"),
            (GLib.UserDirectory.DIRECTORY_DOWNLOAD, "folder-download-symbolic"),
            (GLib.UserDirectory.DIRECTORY_MUSIC, "folder-music-symbolic"),
            (GLib.UserDirectory.DIRECTORY_PICTURES, "folder-pictures-symbolic"),
            (GLib.UserDirectory.DIRECTORY_VIDEOS, "folder-videos-symbolic")):
        if d == GLib.UserDirectory.DIRECTORY_DESKTOP and not desktop:
            continue
        p = GLib.get_user_special_dir(d)
        if p and p != home and _local_isdir(p):
            dirs.append((icon, GLib.filename_display_basename(p), p))
    dirs.sort(key=lambda e: scanner.collate_key(e[1]))
    out.extend(dirs)
    if trash:
        out.append(("user-trash-symbolic", tr("Corbeille"), TRASH))
    return out


def _network_target(p: str) -> bool:
    """Dossier sur un partage réseau, ou lien (« ~/Musique » → NAS) qui y mène : lu sans le suivre."""
    if fsinfo.is_network(p):
        return True
    try:
        if os.path.islink(p):                   # lstat du lien, sur le disque local
            target = os.path.join(os.path.dirname(p), os.readlink(p))
            return fsinfo.is_network(os.path.abspath(target))
    except OSError:
        pass
    return False


def _local_isdir(p: str) -> bool:
    """Dossier utilisateur (Musique, Vidéos…) : sur un partage réseau, montré sans vérification — un NAS
    éteint figeait sinon la fenêtre à l'ouverture (isdir sur le fil principal ; audit de novembre 2026)."""
    return True if _network_target(p) else os.path.isdir(p)


def _local_realpath(p: str) -> str:
    return p if _network_target(p) else os.path.realpath(p)


def _gvfs(scheme: str) -> bool:
    return scheme in Gio.Vfs.get_default().get_supported_uri_schemes()


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, icon, label: str, target: Optional[str], kind: str = "place", tooltip: str = ""):
        super().__init__(css_classes=["sidebar-row"])
        self.target = target
        self.kind = kind
        self.mount = None
        self.volume = None
        box = Gtk.Box(spacing=12, margin_start=6, margin_end=4, margin_top=1, margin_bottom=1)
        self.icon = Gtk.Image()
        if isinstance(icon, str):
            self.icon.set_from_icon_name(icon)
        elif icon is not None:
            self.icon.set_from_gicon(icon)
        box.append(self.icon)
        self.label = Gtk.Label(label=shown(label), xalign=0, ellipsize=3, hexpand=True)
        box.append(self.label)
        self.box = box
        self.set_child(box)
        tip = tooltip or (target if target and "://" not in target else None)
        self.set_tooltip_text(shown(tip) if tip else None)


class Sidebar(Gtk.Box):
    __gtype_name__ = "OdysseusSidebar"
    __gsignals__ = {
        "open": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),      # cible, où : here / tab / other
        "drop": (GObject.SignalFlags.RUN_FIRST, None, (object, str, str)),   # chemins, cible, action
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.current = ""
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_bottom=12, margin_top=4)
        scroll.set_child(self.box)
        self.append(scroll)
        self.lists: list[Gtk.ListBox] = []
        self.places_list = self._section(None)
        self.recent_row = None
        if _gvfs("recent"):
            self.recent_row = SidebarRow("document-open-recent-symbolic", tr("Récents"), "recent:///")
            self.places_list.append(self.recent_row)
            # comme Nautilus : masqué quand « Historique des fichiers » est désactivé dans les
            # Paramètres de GNOME (Vie privée), et suivi en direct
            src = Gio.SettingsSchemaSource.get_default()
            if src is not None and src.lookup(PRIVACY_SCHEMA, True) is not None:
                self._privacy = Gio.Settings.new(PRIVACY_SCHEMA)     # gardé : sinon plus de signal
                self._privacy.connect("changed::remember-recent-files", lambda *_: self._sync_recent())
                self._sync_recent()
        self.fill_places()
        # comme Nautilus : un simple séparateur avant les signets (masqué s'il n'y en a pas)
        self.bm_list = self._section(None)
        self.bm_label = self.bm_list.get_prev_sibling()
        self.dev_label, self.dev_list = self._section(tr("Périphériques"), with_label=True)
        self.other_list = self._section(None)
        # disques, réseau et connexion à un serveur : page « Autres emplacements », comme Nautilus
        self.other_list.append(SidebarRow("list-add-symbolic", tr("Autres emplacements"), "other-locations:///"))
        self._sync_other()
        self._fill_bookmarks()
        self._watch_bookmarks()
        self._watch_devices()

    def fill_places(self):
        """Emplacements : « Ce PC » (option, comme sous Windows), Récents, dossier personnel et
        dossiers de l'utilisateur (Bureau en option), Corbeille. Suit les Préférences en direct."""
        row = self.places_list.get_first_child()
        while row is not None:
            nxt = row.get_next_sibling()
            if row is not self.recent_row:
                self.places_list.remove(row)
            row = nxt
        if settings["sidebar_this_pc"]:
            self.places_list.prepend(SidebarRow("computer-symbolic", tr("Ce PC"), COMPUTER))
        if features.enabled("starred") and starred.available():
            starred.start()
            # comme Nautilus : « Favoris » juste après « Récents »
            pos = self.recent_row.get_index() + 1 if self.recent_row is not None else \
                (1 if settings["sidebar_this_pc"] else 0)
            self.places_list.insert(SidebarRow("starred-symbolic", tr("Favoris"), starred.URI), pos)
        for icon, label, target in places(desktop=settings["sidebar_desktop"]):
            row = SidebarRow(icon, label, target)
            self.places_list.append(row)
            if target == TRASH:
                self._setup_trash_row(row)
        self.select(self.current)
        self._sync_other()
        if getattr(self, "bm_list", None) is not None:     # Bureau affiché ou non : son signet aussi
            self._fill_bookmarks()

    # -- nombre d'éléments de la corbeille ------------------------------------------------
    def _setup_trash_row(self, row: SidebarRow):
        """Compteur à côté de « Corbeille » (et icône pleine / vide, comme Nautilus). Compté par nous
        (trashwatch), pas par GVfs, qui perd les corbeilles des autres disques ; suivi par inotify sur
        les dossiers des corbeilles, sans relecture périodique (un disque interne au repos le reste)."""
        self.trash_row = row
        row.count = Gtk.Label(css_classes=["trash-count", "numeric"], visible=False, valign=Gtk.Align.CENTER)
        row.box.append(row.count)
        if getattr(self, "_trash_n", None) is not None:
            self._show_trash_count(self._trash_n)
        if not getattr(self, "_trash_watching", False):
            self._trash_watching = True
            self._trash_monitors = {}
            self.refresh_trash_count()

    def refresh_trash_count(self):
        """Recompte (dans un fil : un disque peut être lent), au plus deux fois par seconde."""
        if getattr(self, "_trash_pending", 0) or getattr(self, "_stopped", False):
            return
        def run():
            self._trash_pending = 0
            # comptages superposés (corbeille vidée, clé lente) : seul le plus récent s'affiche, sinon
            # un comptage lent fini en dernier laissait « 523 » sur une corbeille vide
            self._trash_seq = seq = getattr(self, "_trash_seq", 0) + 1
            busy = bool(manager.running)         # ne pas relancer GVfs sous une opération : recompté à la fin

            def work():
                n = trashwatch.expected_count() if busy else trashwatch.count_and_sync()
                dirs = [d for d in trashwatch.trash_dirs() if os.path.isdir(d)]
                GLib.idle_add(lambda: (seq == self._trash_seq and self._trash_counted(n, dirs), False)[1])
            threading.Thread(target=work, daemon=True).start()
            return False
        self._trash_pending = GLib.timeout_add(500, run)

    def _trash_counted(self, n: int, dirs: list):
        if getattr(self, "_stopped", False):     # fenêtre fermée pendant le comptage : rien à réarmer
            return
        self._trash_n = n
        self._show_trash_count(n)
        mons = self._trash_monitors
        for d in list(mons):
            if d not in dirs:
                mons.pop(d).cancel()
        for d in dirs:
            if d not in mons:
                try:
                    m = Gio.File.new_for_path(d).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                except GLib.Error:
                    continue
                m.connect("changed", lambda *_: self.refresh_trash_count())
                mons[d] = m

    def _show_trash_count(self, n: int):
        row = getattr(self, "trash_row", None)
        if row is None or row.get_parent() is None:
            return
        shown = settings["sidebar_trash_count"] and n > 0
        row.count.set_text(str(n) if n < 1000 else "999+")
        row.count.set_visible(shown)
        row.icon.set_from_icon_name("user-trash-full-symbolic" if n else "user-trash-symbolic")
        row.set_tooltip_text(ntr("{0} élément dans la corbeille", "{0} éléments dans la corbeille", n).format(n)
                             if n else tr("La corbeille est vide"))

    def fixed_width(self) -> int:
        """Largeur qu'il faut pour lire en entier les emplacements fixes (« Autres emplacements »,
        « Ce PC », dossiers de l'utilisateur…), selon la langue. Les signets et les disques, de
        longueur libre, restent abrégés au besoin."""
        lists = [self.places_list] + [lb for lb in (getattr(self, "other_list", None),)
                                      if lb is not None and lb.get_visible()]
        return max(lb.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for lb in lists)

    def _sync_other(self):
        """« Ce PC » affiché : il montre aussi le réseau et la connexion à un serveur, « Autres
        emplacements » ferait doublon (et réciproquement)."""
        other = getattr(self, "other_list", None)
        if other is not None:
            shown = not settings["sidebar_this_pc"]
            other.set_visible(shown)
            other.get_prev_sibling().set_visible(shown)

    def _section(self, title, with_label=False):
        label = None
        if title:
            label = Gtk.Label(label=title, xalign=0, css_classes=["sidebar-heading"])
            self.box.append(label)
        else:
            self.box.append(Gtk.Separator(css_classes=["sidebar-separator"]) if self.lists else Gtk.Box())
        lb = Gtk.ListBox(css_classes=["navigation-sidebar"], selection_mode=Gtk.SelectionMode.SINGLE)
        lb.connect("row-activated", self._on_row)
        menu = Gtk.GestureClick(button=3)
        menu.connect("pressed", self._on_menu, lb)
        lb.add_controller(menu)
        mid = Gtk.GestureClick(button=2)
        mid.connect("pressed", self._on_middle, lb)
        lb.add_controller(mid)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
        drop.connect("motion", self._drop_motion, lb)
        drop.connect("leave", lambda *_a, lb=lb: (self._drop_clear(lb), self._spring_leave()))
        drop.connect("drop", self._on_drop, lb)
        lb.add_controller(drop)
        self.box.append(lb)
        self.lists.append(lb)
        return (label, lb) if with_label else lb

    # -- signets ---------------------------------------------------------------
    def _watch_bookmarks(self):
        try:
            f = Gio.File.new_for_path(bookmarks.BOOKMARKS_FILE)
            self._bm_monitor = f.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._bm_monitor.connect("changed", lambda *_: self._bookmarks_soon())
        except GLib.Error:
            self._bm_monitor = None

    def _bookmarks_soon(self):
        # une écriture du fichier donne 3 ou 4 événements : une seule relecture
        if not getattr(self, "_bm_pending", 0) and not getattr(self, "_stopped", False):
            self._bm_pending = GLib.timeout_add(100, self._fill_bookmarks)

    def _fill_bookmarks(self):
        self._bm_pending = 0
        if getattr(self, "_stopped", False):
            return False
        while (c := self.bm_list.get_first_child()) is not None:
            self.bm_list.remove(c)
        items = bookmarks.load()
        # comme Nautilus : un signet vers un dossier déjà affiché plus haut (Documents, Images…,
        # que Thunar met souvent en signets) n'est pas montré une seconde fois. Il reste dans le
        # fichier des signets, partagé avec Thunar et Nautilus : le supprimer ici l'enlevait partout.
        shown = {_local_realpath(t) for _i, _l, t in places(desktop=settings["sidebar_desktop"], trash=False)}
        for b in items:
            p = b.path
            # signet vers un disque réseau : montré sans vérification (serveur mort : stat et realpath
            # bloquaient le démarrage et chaque relecture des signets)
            if p is not None and not _network_target(p) and (not os.path.exists(p) or os.path.realpath(p) in shown):
                continue
            icon = "folder-symbolic" if p else "folder-remote-symbolic"
            self.bm_list.append(SidebarRow(icon, b.title, p or b.uri, kind="bookmark",
                                           tooltip=p or GLib.uri_unescape_string(b.uri, None)))
        has = self.bm_list.get_first_child() is not None
        self.bm_label.set_visible(has)
        self.bm_list.set_visible(has)
        self.select(self.current)
        return False

    # -- périphériques -----------------------------------------------------------
    def _watch_devices(self):
        self.monitor = Gio.VolumeMonitor.get()
        self._dev_ids = [self.monitor.connect(sig, lambda *_: self._queue_devices())
                         for sig in ("mount-added", "mount-removed", "mount-changed", "volume-added",
                                     "volume-removed", "volume-changed", "drive-connected", "drive-disconnected")]
        self._mounts_sig = devices.mounts_signature()
        self._poll_id = GLib.timeout_add_seconds(3, self._poll_mounts)
        self._fill_devices()

    def stop(self):
        """Fenêtre fermée : plus de relecture des disques toutes les 3 s ni de recomptage de la
        corbeille pour une barre latérale que personne ne voit (ça continuait sans fin). Un comptage
        lancé juste avant (opération finie après la fermeture) ne réarme plus rien (_stopped)."""
        self._stopped = True
        if getattr(self, "_trash_pending", 0):
            GLib.source_remove(self._trash_pending)
            self._trash_pending = 0
        if getattr(self, "_bm_pending", 0):
            GLib.source_remove(self._bm_pending)
            self._bm_pending = 0
        if getattr(self, "_bm_monitor", None) is not None:
            self._bm_monitor.cancel()
            self._bm_monitor = None
        if getattr(self, "_poll_id", 0):
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        for i in getattr(self, "_dev_ids", []):
            self.monitor.disconnect(i)
        self._dev_ids = []
        for m in getattr(self, "_trash_monitors", {}).values():
            m.cancel()
        self._trash_monitors = {}

    def _poll_mounts(self):
        sig = devices.mounts_signature()
        if sig != self._mounts_sig:
            self._mounts_sig = sig
            self._fill_devices()
        return True

    def _queue_devices(self):
        if not getattr(self, "_dev_pending", False) and not getattr(self, "_stopped", False):
            self._dev_pending = True
            GLib.timeout_add(250, self._fill_devices)

    @staticmethod
    def _unix_device(volume) -> str:
        dev = volume.get_identifier("unix-device") if volume is not None else None
        return os.path.realpath(dev) if dev else ""

    @staticmethod
    def _is_ejectable(path, device: str, drive, fstab: tuple) -> bool:
        points, devs = fstab
        if (path and path.rstrip("/") in points) or (device and device in devs):
            return False
        if drive is not None and not (drive.is_removable() or drive.can_eject() or drive.is_media_removable()):
            return False
        return True

    @staticmethod
    def _show_space(row, path: str, prefix: str = ""):
        """Espace libre dans l'infobulle, lu en fond (common.space_later) : un partage réseau mort
        bloque statvfs, la barre latérale se remplissait à chaque montage / démontage et figeait
        toute la fenêtre. En attendant (ou si illisible), le chemin."""
        def done(space):
            if space is not None:
                row.set_tooltip_text(shown(prefix + tr("{0} libres sur {1}").format(human_size(space[0]),
                                                                                  human_size(space[1]))))
        space_later(path, done)

    def _device_row(self, label, icon, target, mount=None, volume=None, tooltip="", ejectable=False):
        row = SidebarRow(icon, label, target, kind="device", tooltip=tooltip)
        row.mount, row.volume = mount, volume
        can = ejectable and ((mount is not None and (mount.can_eject() or mount.can_unmount())) or
                             (mount is None and volume is not None and volume.can_eject()))
        if can:
            btn = Gtk.Button(icon_name="media-eject-symbolic", css_classes=["flat", "circular", "row-eject"],
                             valign=Gtk.Align.CENTER,
                             tooltip_text=tr("Éjecter") if (mount and mount.can_eject()) or (not mount and volume)
                             else tr("Démonter"))
            btn.connect("clicked", lambda *_: self.eject(row))
            row.box.append(btn)
        if target is None:
            row.label.add_css_class("dim-label")
        return row

    def _fill_devices(self):
        self._dev_pending = False
        if getattr(self, "_trash_watching", False):
            self.refresh_trash_count()             # disque monté / démonté : sa corbeille compte ou plus
        while (c := self.dev_list.get_first_child()) is not None:
            self.dev_list.remove(c)
        rows, seen = [], set()
        fstab = devices.fstab_entries()
        for mount in self.monitor.get_mounts():
            if mount.is_shadowed():
                continue
            root = mount.get_root()
            path = root.get_path() if root else None
            target = path or (root.get_uri() if root else None)
            if path and fsinfo.is_gio_only(path):
                target = root.get_uri()       # Google Drive : ouvert par GIO (ligne sélectionnée)
            if not target or target in seen:
                continue
            seen.add(target)
            row = self._device_row(mount.get_name(), mount.get_symbolic_icon(), target, mount,
                                   mount.get_volume(), target,
                                   self._is_ejectable(path, self._unix_device(mount.get_volume()),
                                                      mount.get_drive(), fstab))
            if path:
                self._show_space(row, path)
            rows.append(row)
        for volume in self.monitor.get_volumes():
            if volume.get_mount() is None and volume.can_mount():
                rows.append(self._device_row(volume.get_name(), volume.get_symbolic_icon(), None, None, volume,
                                             tr("Cliquez pour monter"),
                                             self._is_ejectable(None, self._unix_device(volume),
                                                                volume.get_drive(), fstab)))
        for disk in devices.mounted_disks():
            if disk.path not in seen:
                seen.add(disk.path)
                row = self._device_row(disk.name, "drive-harddisk-symbolic", disk.path, tooltip=disk.path)
                self._show_space(row, disk.path, disk.path + "\n")
                rows.append(row)
        for r in rows:
            self.dev_list.append(r)
        self.dev_label.set_visible(bool(rows))
        self.dev_list.set_visible(bool(rows))
        self.select(self.current)
        return False

    def mount_volume(self, row: SidebarRow, where: str = "here"):
        op = Gtk.MountOperation.new(self.get_root())

        def done(vol, res):
            try:
                vol.mount_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.FAILED_HANDLED):
                    alert(self, tr("Impossible de monter {0}").format(vol.get_name()), e.message)
                return
            mount = vol.get_mount()
            root = mount.get_root() if mount else None
            self._fill_devices()
            if root:
                self.emit("open", root.get_path() or root.get_uri(), where)
        row.volume.mount(Gio.MountMountFlags.NONE, op, None, done)

    def eject(self, row: SidebarRow):
        """Comme Nautilus : si le support a des éléments dans sa corbeille, proposer de la vider
        d'abord (sinon ils occupent la place sans être visibles ailleurs)."""
        root = self._mount_root(row)
        if not root or fsinfo.is_network(root):
            # partage réseau : pas de corbeille, et la chercher sur un serveur muet bloquait le fil
            # jusqu'au délai du réseau — l'éjection ne partait pas
            self._do_eject(row)
            return

        def check():
            full = trashwatch.has_trash_files(root)
            GLib.idle_add(lambda: (self._ask_empty_trash(row, root) if full else self._do_eject(row), False)[1])
        threading.Thread(target=check, daemon=True).start()

    @staticmethod
    def _mount_root(row: SidebarRow) -> str:
        if row.mount is not None:
            r = row.mount.get_root()
            if r is not None and r.get_path():
                return r.get_path()
        return row.target if row.target and "://" not in row.target else ""

    def _ask_empty_trash(self, row: SidebarRow, root: str):
        win = self.get_root()

        def answer(r):
            if r == "keep":
                self._do_eject(row)
            elif r == "empty":
                def work(_job):
                    errors = trashwatch.empty_mount_trash(root)
                    if errors:
                        raise OSError(errors[0][1] + " : " + errors[0][0])
                    return True

                def done(job):
                    self.refresh_trash_count()
                    if getattr(job, "state", "done") == "done":
                        self._do_eject(row)
                if hasattr(win, "_run"):
                    win._run(tr("Vidage de la corbeille"), work, on_done=done)
                else:
                    trashwatch.empty_mount_trash(root)
                    self._do_eject(row)
        alert(self, tr("Souhaitez-vous vider la corbeille avant de démonter ?"),
              tr("Afin de récupérer l'espace libre sur ce volume, la corbeille doit être vidée. Tous les éléments "
                 "de ce volume dans la corbeille seront définitivement perdus."),
              responses=(("cancel", tr("Annuler")), ("keep", tr("Ne pas vider la corbeille")),
                         ("empty", tr("Vider la corbeille"))),
              destructive="empty", default="empty", callback=answer)

    def _do_eject(self, row: SidebarRow):
        mount, volume = row.mount, row.volume
        name = (mount or volume).get_name()
        win = self.get_root()
        if row.target and hasattr(win, "leave_location"):
            win.leave_location(row.target)
        op = Gtk.MountOperation.new(win)
        own_questions(op, win)
        flags = Gio.MountUnmountFlags.NONE
        root = self._mount_root(row)
        if root and fsinfo.is_network(root) and fsinfo.bounded(os.stat, root) is None:
            # serveur qui ne répond plus : rien ne peut plus y être écrit, l'attendre ne sert à rien. Sans
            # forcer, GVfs voit nos accès restés en attente et redemande « Démonter quand même ? » en boucle
            flags = Gio.MountUnmountFlags.FORCE
        icon = (mount or volume).get_icon()
        # données encore en cache (clé lente) : GIO prévient pendant l'écriture, comme pour Nautilus
        op.connect("show-unmount-progress",
                   lambda _op, _msg, _left, bytes_left: bytes_left > 0 and notify_unmount(
                       self, tr("Écriture des données sur {0}").format(name),
                       tr("Ne débranchez pas avant la fin"), icon))

        def done(obj, res, finish):
            try:
                finish(res)
            except GLib.Error as e:
                withdraw_unmount(self)
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.FAILED_HANDLED):
                    alert(self, tr("Impossible d'éjecter {0}").format(name), e.message)
                return
            notify_unmount(self, tr("{0} peut être retiré en toute sécurité").format(name), "", icon)
            self._fill_devices()
        if mount is not None and mount.can_eject():
            mount.eject_with_operation(flags, op, None,
                                       lambda o, r: done(o, r, o.eject_with_operation_finish))
        elif mount is not None:
            mount.unmount_with_operation(flags, op, None,
                                         lambda o, r: done(o, r, o.unmount_with_operation_finish))
        elif volume is not None:
            volume.eject_with_operation(Gio.MountUnmountFlags.NONE, op, None,
                                        lambda o, r: done(o, r, o.eject_with_operation_finish))

    # -- sélection / activation -----------------------------------------------
    def select(self, target: str):
        """Sélectionne la ligne de l'emplacement affiché, comme Nautilus."""
        self.current = target
        found = False
        for lb in self.lists:
            match = None
            if not found:
                row = lb.get_first_child()
                while row is not None:
                    if isinstance(row, SidebarRow) and row.target == target:
                        match = row
                        break
                    row = row.get_next_sibling()
            if match is not None:
                lb.select_row(match)
                found = True
            else:
                lb.unselect_all()

    def _sync_recent(self):
        self.recent_row.set_visible(self._privacy.get_boolean("remember-recent-files"))

    def _on_row(self, _lb, row: SidebarRow, where: str = "here"):
        if row.target is None and row.volume is not None:
            self.mount_volume(row, where)
            return
        if row.target:
            self.emit("open", row.target, where)

    def _on_middle(self, gesture, n, x, y, lb):
        row = lb.get_row_at_y(int(y))
        if isinstance(row, SidebarRow):
            self._on_row(lb, row, "tab")

    def _on_menu(self, gesture, n, x, y, lb):
        row = lb.get_row_at_y(int(y))
        if not isinstance(row, SidebarRow):
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        group = Gio.SimpleActionGroup()
        menu = Gio.Menu()
        s = Gio.Menu()

        def add(name, label, cb, section):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_: cb())
            group.add_action(a)
            section.append(label, f"side.{name}")
        add("open", tr("Ouvrir"), lambda: self._on_row(lb, row), s)
        add("tab", tr("Ouvrir dans un nouvel onglet"), lambda: self._on_row(lb, row, "tab"), s)
        add("window", tr("Ouvrir dans une nouvelle fenêtre"), lambda: self._on_row(lb, row, "window"), s)
        if features.enabled("dual_panel"):
            add("other", tr("Ouvrir dans l'autre panneau"), lambda: self._on_row(lb, row, "other"), s)
        menu.append_section(None, s)
        s2 = Gio.Menu()
        if row.kind == "bookmark":
            add("rename", tr("Renommer…"), lambda: self._rename_bookmark(row), s2)
            add("remove", tr("Retirer des signets"), lambda: self._edit_bookmark(bookmarks.toggle, row.target), s2)
        elif row.target and row.kind == "place" and row.target != TRASH:
            pass
        if row.kind == "device" and (row.mount is not None or row.volume is not None):
            if row.target is None:
                add("mount", tr("Monter"), lambda: self.mount_volume(row), s2)
            elif row.mount is not None and (row.mount.can_eject() or row.mount.can_unmount()):
                add("eject", tr("Éjecter") if row.mount.can_eject() else tr("Démonter"), lambda: self.eject(row), s2)
        if row.target == TRASH:
            s2.append(tr("Vider la corbeille…"), "win.empty-trash")
        if s2.get_n_items():
            menu.append_section(None, s2)
        if row.target and "://" not in row.target:
            s3 = Gio.Menu()
            s3.append(tr("Propriétés"), "win.properties-path::" + row.target)
            menu.append_section(None, s3)
        # sur la barre latérale elle-même : c'est à elle que le menu est attaché, et un menu ne cherche
        # ses actions que chez ses parents (posées sur la liste, toutes les entrées étaient grisées)
        self.insert_action_group("side", group)
        ok, pt = lb.compute_point(self, Graphene.Point().init(x, y))
        popup_menu(self, menu, pt.x if ok else x, pt.y if ok else y)

    def _edit_bookmark(self, operation, *args):
        try:
            operation(*args)
        except OSError as e:
            alert(self, tr("Enregistrement impossible"), str(e))

    def _rename_bookmark(self, row: SidebarRow):
        ask_text(self, tr("Renommer le signet"), tr("Nom"), row.label.get_text(),
                 lambda name: self._edit_bookmark(bookmarks.rename, row.target, name), tr("Renommer"))

    # -- déposer ----------------------------------------------------------------
    def _spring_open(self):
        row = getattr(self, "_spring_row", None)
        if row is not None and row.get_parent() is not None and row.target and row.target not in (TRASH, starred.URI):
            self.emit("open", row.target, "here")

    def _spring_leave(self):
        spring = getattr(self, "_spring", None)
        if spring is not None:
            spring.leave()
        self._spring_row = None

    def _drop_motion(self, target, x, y, lb):
        self._drop_clear(lb)
        row = lb.get_row_at_y(int(y))
        # comme Nautilus : tenir un élément au-dessus d'un emplacement l'ouvre (sauf la Corbeille)
        if getattr(self, "_spring", None) is None:
            self._spring = SpringLoad(self, self._spring_open)
            self._spring_row = None
        if row is not getattr(self, "_spring_row", None):
            self._spring_row = row if isinstance(row, SidebarRow) else None
            self._spring.enter(x, y)
        else:
            self._spring.motion(x, y)
        if isinstance(row, SidebarRow) and row.target == starred.URI:
            row.add_css_class("drop-row")            # comme Nautilus : déposer sur Favoris les marque
            return Gdk.DragAction.LINK
        if isinstance(row, SidebarRow) and row.target and (row.target == TRASH or "://" not in row.target):
            row.add_css_class("drop-row")
            return Gdk.DragAction.MOVE if row.target == TRASH else Gdk.DragAction.COPY
        if lb is self.bm_list or lb is self.places_list:
            lb.add_css_class("drop-bookmark")
            return Gdk.DragAction.LINK
        return 0

    def _drop_clear(self, lb):
        lb.remove_css_class("drop-bookmark")
        row = lb.get_first_child()
        while row is not None:
            row.remove_css_class("drop-row")
            row = row.get_next_sibling()

    def _on_drop(self, target, value, x, y, lb):
        self._drop_clear(lb)
        self._spring_leave()
        paths = drop_locations(value)
        if not paths:
            return False
        row = lb.get_row_at_y(int(y))
        if isinstance(row, SidebarRow) and row.target == starred.URI:
            ok = [p for p in paths if starred.can_star(p)]
            if ok:
                starred.star(ok)
            return bool(ok)
        if isinstance(row, SidebarRow) and row.target and (row.target == TRASH or "://" not in row.target):
            self.emit("drop", paths, row.target, "move" if row.target == TRASH else drop_mode(target))
            return True
        # déposer un dossier entre les lignes : nouveau signet
        added = 0
        try:
            for p in paths:
                if os.path.isdir(p) and bookmarks.toggle(p, add_only=True):
                    added += 1
        except OSError as e:
            alert(self, tr("Enregistrement impossible"), str(e))
        return bool(added)
