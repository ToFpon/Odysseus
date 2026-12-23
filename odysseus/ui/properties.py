"""Fenêtre Propriétés (Ctrl+I), disposition de Nautilus 46 : icône, nom, taille et espace libre en tête ;
dossier parent ; dates ; « Permissions » sur une page à part (Adw.NavigationView), avec « Changer les
permissions des fichiers inclus… » pour un dossier."""

from __future__ import annotations

import functools
import grp
import os
import stat as st
import threading
import time

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..backend import fileinfo, fileops, folder_colors, fsinfo, scanner
from ..backend.engine import human_size
from ..i18n import ntr, tr
from . import icons
from .common import DialogWindow, combo_row, dialog_shell, shown, toast

# NAS lent (Wi-Fi) : l'attendre un peu, plutôt qu'une fiche à trous
_ask = functools.partial(fsinfo.bounded, timeout=2)

IMAGE_TYPES = ("image/png", "image/jpeg", "image/svg+xml", "image/gif", "image/webp", "image/bmp",
               "image/x-icon", "image/tiff")


# accès proposés (ceux de Nautilus) : (libellé, bits rwx d'une catégorie)
def folder_choices():
    return [(tr("Aucun"), 0), (tr("Lister seulement les fichiers"), 4), (tr("Accès aux fichiers"), 5),
            (tr("Création et suppression des fichiers"), 7)]


def file_choices():
    return [(tr("Aucun"), 0), (tr("Lecture seule"), 4), (tr("Lecture et écriture"), 6)]


def access_label(bits: int, is_dir: bool) -> str:
    """Libellé de Nautilus pour n'importe quelle combinaison (« Écriture seule », « Accès seul »…)."""
    r, w, x = bits & 4, bits & 2, bits & 1
    if not is_dir:
        if r:
            return tr("Lecture et écriture") if w else tr("Lecture seule")
        return tr("Écriture seule") if w else tr("Aucun")
    if r and w:
        return tr("Création et suppression des fichiers") if x else tr("Lecture et écriture, pas d'accès")
    if r:
        return tr("Accès aux fichiers") if x else tr("Lister seulement les fichiers")
    if w:
        return tr("Écriture seule") if x else tr("Écriture seule, pas d'accès")
    return tr("Accès seul") if x else tr("Aucun")


def long_date(t: float) -> str:
    """« 21 octobre 2026 à 22:27:04 », comme Nautilus."""
    d = GLib.DateTime.new_from_unix_local(int(t))
    if d is None:
        return ""
    return tr("{0} à {1}").format(d.format("%e %B %Y").strip(), d.format("%H:%M:%S"))


def info_row(title: str, value: str) -> Adw.ActionRow:
    """Petit titre au-dessus de la valeur (classe « property » de libadwaita), comme Nautilus."""
    # use_markup=False : un chemin « Sub & <i>y » s'affichait vide (libadwaita lit du balisage)
    # (sous-titre posé APRÈS use_markup=False : passé au constructeur, il était encore lu comme balisage)
    row = Adw.ActionRow(title=title, subtitle_selectable=True, use_markup=False, css_classes=["property"])
    row.set_subtitle(shown(value))
    return row


def value_row(title: str, value: str) -> Adw.ActionRow:
    row = Adw.ActionRow(title=title)
    row.add_suffix(Gtk.Label(label=shown(value), selectable=True))
    return row


class FittedPage(Gtk.ScrolledWindow):
    """Comme Adw.PreferencesPage (mêmes marges, groupes centrés), mais la fenêtre prend la hauteur du
    contenu : Adw.PreferencesPage ne la transmet pas, et à 640 px fixes il fallait faire défiler les
    propriétés d'un fichier (dossier parent long, « Ouvrir avec »). Défilement seulement au-delà de
    85 % de la hauteur de l'écran."""

    def __init__(self):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                         max_content_height=self._max_height())
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                           margin_start=12, margin_end=12)
        self.set_child(Adw.Clamp(maximum_size=600, tightening_threshold=400, child=self.box))

    @staticmethod
    def _max_height() -> int:
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display is not None else None
        if monitors is not None and monitors.get_n_items():
            # le plus petit écran : la fenêtre ne sait pas encore où elle s'ouvrira, et le premier écran
            # (pris avant) pouvait être le plus grand — la fenêtre débordait du petit
            height = min(monitors.get_item(i).get_geometry().height for i in range(monitors.get_n_items()))
            return int(height * 0.85) - 60
        return 700

    def add(self, group: Gtk.Widget):
        self.box.append(group)


class PropertiesDialog(DialogWindow):
    def _host(self):
        """Fenêtre principale où agir : celle d'origine, ou une autre si elle a été fermée entre-temps
        (Propriétés n'est pas modale) — sinon « Ouvrir le dossier parent » ranimait une fenêtre vide."""
        return self.window.live()

    def _open_in_host(self, folder: str):
        self.close()
        host = self._host()
        host.open_location(folder)
        host.present()

    def __init__(self, window, paths: list[str]):
        # hauteur : celle du contenu (comme Nautilus), sans défilement tant que l'écran le permet
        super().__init__(title=tr("Propriétés"), content_width=480, content_height=-1)
        # comme Nautilus 46 : pas modale. On peut ouvrir les propriétés d'un autre élément à côté (comparer
        # une archive et l'original) ; avant, la fenêtre principale ne répondait plus tant qu'elle était ouverte.
        self.set_modal(False)
        self.window = window
        self.paths = paths
        self._cancel = threading.Event()
        self.connect("closed", lambda *_: self._cancel.set())
        self.nav = Adw.NavigationView()
        self.toast_overlay = Adw.ToastOverlay(child=self.nav)       # « Icône retirée — Annuler »
        self.set_child(self.toast_overlay)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar(show_title=False))
        page = FittedPage()
        tv.set_content(page)
        self.nav.add(Adw.NavigationPage(title=tr("Propriétés"), child=tv, tag="main"))

        def read():
            return [r for p in paths if (r := scanner.rec_for_path(p, set())) is not None]
        if any("://" in p for p in paths):
            self._remote(page, paths)
        elif any(fsinfo.is_network(p) for p in paths):
            self._when_read(page, read, lambda recs: self._fill(page, recs))      # ses disques dorment, il est éteint…
        else:
            self._fill(page, read())

    def _when_read(self, page, read, show):
        """Réseau : la fenêtre s'ouvre tout de suite, sa fiche suit : show(ce que read() rend, dans un fil)."""
        waiting = Adw.PreferencesGroup(title=tr("Calcul…"))
        page.add(waiting)

        def done(found):
            if not self._cancel.is_set():
                waiting.set_visible(False)
                self.set_content_height(-1)              # à la hauteur du contenu, qui arrive après l'ouverture
                show(found)
            return False
        threading.Thread(target=lambda: GLib.idle_add(done, read()), daemon=True).start()

    def _fill(self, page, recs):
        paths = self.paths
        if not recs:
            page.add(Adw.PreferencesGroup(title=tr("Élément introuvable")))
            return
        self.recs = recs
        one = recs[0] if len(recs) == 1 else None
        self._one = one

        # --- en-tête : icône, nom, taille, espace libre
        hero_g = Adw.PreferencesGroup()
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["info-hero"])
        img = Gtk.Image(pixel_size=72)
        self.hero_img = img
        if one and one.is_dir and one.path and one.path != "/":
            # comme Nautilus 46 : crayon pour choisir une image, croix pour revenir à l'icône du dossier
            for side in ("start", "end", "top", "bottom"):
                getattr(img, "set_margin_" + side)(12)           # boutons dans les coins, pas sur le dessin
            ov = Gtk.Overlay(halign=Gtk.Align.CENTER, child=img)
            self.icon_edit = Gtk.Button(icon_name="document-edit-symbolic", halign=Gtk.Align.END,
                                        valign=Gtk.Align.END, css_classes=["circular"],
                                        tooltip_text=tr("Définir une icône personnalisée"))
            self.icon_edit.connect("clicked", lambda *_: self._choose_icon(one))
            self.icon_reset = Gtk.Button(icon_name="edit-clear-symbolic", halign=Gtk.Align.END,
                                         valign=Gtk.Align.START, css_classes=["circular"],
                                         tooltip_text=tr("Supprimer l'icône personnalisée"))
            self.icon_reset.connect("clicked", lambda *_: self._reset_icon(one))
            ov.add_overlay(self.icon_edit)
            ov.add_overlay(self.icon_reset)
            hero.append(ov)
            self._show_icon(one)
        else:
            img.set_from_gicon(icons.gicon_for(one) if one else Gio.ThemedIcon.new("edit-select-all-symbolic"))
            hero.append(img)
        title = one.name if one else ntr("{0} élément", "{0} éléments", len(recs)).format(len(recs))
        name = Gtk.Label(label=shown(title), css_classes=["title-2"], wrap=True, justify=Gtk.Justification.CENTER,
                         selectable=True)
        hero.append(name)
        # nom copiable, mais pas sélectionné d'office (GTK lui donne le focus, premier élément focusable)
        self.connect("map", lambda *_: GLib.idle_add(lambda: (name.select_region(0, 0), False)[1]))
        self.summary = Gtk.Label(label=tr("Calcul…"), wrap=True, justify=Gtk.Justification.CENTER)
        hero.append(self.summary)
        if (v := _ask(os.statvfs, paths[0])) is not None:
            hero.append(Gtk.Label(label=tr("{0} libre").format(human_size(v.f_bavail * v.f_frsize)),
                                  css_classes=["caption"]))
        hero_g.add(hero)
        page.add(hero_g)

        # --- emplacement
        g = Adw.PreferencesGroup()
        parent = os.path.dirname(paths[0])
        loc = info_row(tr("Dossier parent"), shown(parent.rstrip("/") + "/"))
        btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                         tooltip_text=tr("Ouvrir le dossier parent"))
        btn.connect("clicked", lambda *_: self._open_in_host(parent))
        loc.add_suffix(btn)
        g.add(loc)
        if one and one.is_link:
            try:
                target = os.readlink(one.path)
                row = info_row(tr("Cible du lien"), shown(target))
                full = os.path.normpath(os.path.join(parent, target))
                b = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                               tooltip_text=tr("Ouvrir la cible du lien"))
                b.connect("clicked", lambda *_: self._open_in_host(os.path.dirname(full)))
                row.add_suffix(b)
                g.add(row)
            except OSError:
                pass
        page.add(g)

        # --- dates
        if one:
            # lien cassé : les dates du lien, comme Nautilus
            s = _ask(os.stat, one.path) or _ask(os.lstat, one.path)
            if s is not None:
                g = Adw.PreferencesGroup()
                g.add(info_row(tr("Dernière modification"), long_date(s.st_mtime)))
                created = _ask(self._created, one.path)
                if created:
                    g.add(info_row(tr("Date de création"), long_date(created)))
                if not one.is_dir:
                    g.add(info_row(tr("Dernier accès"), long_date(s.st_atime)))
                page.add(g)

        if one and not one.is_dir and not one.is_broken_link:      # lien cassé : rien à ouvrir
            self._open_with(page, one)
        if one:
            self._permissions_row(page, one)
        if one and not one.is_dir and not one.is_broken_link and one.path:
            self._details_row(page, one)
        self._compute_size()

    def _remote(self, page, uris: list[str]):
        """Éléments sans chemin local (Google Drive, admin://…) : ce que GIO en dit. Ni permissions, ni contenu d'un
        dossier (au moins une requête par sous-dossier)."""
        def read():
            recs = []
            for uri in uris:
                if self._cancel.is_set():
                    break
                f = Gio.File.new_for_uri(uri) if "://" in uri else Gio.File.new_for_path(uri)
                try:
                    info = f.query_info(scanner.ATTRS + ",time::created", Gio.FileQueryInfoFlags.NONE, None)
                except GLib.Error:
                    continue
                recs.append((scanner.rec_from_info(info, f.get_parent() or f),
                             info.get_attribute_uint64("time::created")))
            parent = Gio.File.new_for_uri(uris[0]).get_parent() if "://" in uris[0] else None
            folder = parent.get_uri() if parent else ""
            return recs, folder, scanner.ask_name(folder) if folder else ""

        def show(found):
            recs, folder, folder_name = found
            if not recs:
                page.add(Adw.PreferencesGroup(title=tr("Élément introuvable")))
                return
            one, created = recs[0] if len(recs) == 1 else (None, 0)
            g = Adw.PreferencesGroup()
            hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["info-hero"])
            img = Gtk.Image(pixel_size=72)
            img.set_from_gicon(icons.gicon_for(one) if one else Gio.ThemedIcon.new("edit-select-all-symbolic"))
            hero.append(img)
            hero.append(Gtk.Label(label=shown(one.name) if one else
                                  ntr("{0} élément", "{0} éléments", len(recs)).format(len(recs)),
                                  css_classes=["title-2"], wrap=True, justify=Gtk.Justification.CENTER))
            text = scanner.type_description(one.content_type) if one else ""
            if not any(r.is_dir for r, _created in recs):
                size = human_size(sum(r.size or 0 for r, _created in recs))
                text = tr("{0}, {1}").format(text, size) if text else size
            hero.append(Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER, visible=bool(text)))
            g.add(hero)
            page.add(g)
            if folder:
                g = Adw.PreferencesGroup()
                row = info_row(tr("Dossier parent"), folder_name or folder)
                btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                 tooltip_text=tr("Ouvrir le dossier parent"))
                btn.connect("clicked", lambda *_: self._open_in_host(folder))
                row.add_suffix(btn)
                g.add(row)
                page.add(g)
            if one and one.mtime:
                g = Adw.PreferencesGroup()
                g.add(info_row(tr("Dernière modification"), long_date(one.mtime)))
                if created:
                    g.add(info_row(tr("Date de création"), long_date(created)))
                page.add(g)
        self._when_read(page, read, show)

    @staticmethod
    def _created(path: str) -> float:
        try:
            info = Gio.File.new_for_path(path).query_info("time::created", Gio.FileQueryInfoFlags.NONE, None)
            if info.has_attribute("time::created"):
                return float(info.get_attribute_uint64("time::created"))
        except GLib.Error:
            pass
        return 0.0

    # ------------------------------------------------------------------
    def _compute_size(self):
        paths = list(self.paths)
        cancel = self._cancel

        def work():
            total = items = 0
            unreadable = False
            last = time.monotonic()
            stack = list(paths)
            roots = set(paths)
            while stack and not cancel.is_set():
                p = stack.pop()
                try:
                    s = os.lstat(p)
                except OSError:
                    continue
                if len(paths) > 1 or p not in roots:      # ensemble : la liste coûtait N² (100 000 éléments)
                    items += 1
                if st.S_ISDIR(s.st_mode):
                    try:
                        with os.scandir(p) as it:
                            stack.extend(e.path for e in it)
                    except OSError:
                        unreadable = True
                else:
                    total += s.st_size
                now = time.monotonic()
                if now - last > 0.3:
                    last = now
                    GLib.idle_add(self._set_size, total, items, unreadable, False)
            GLib.idle_add(self._set_size, total, items, unreadable, True)
        threading.Thread(target=work, daemon=True).start()

    def _set_size(self, total, items, unreadable, final):
        """Comme Nautilus : « 43 éléments, totalisant 4,9 Mo » (dossier), « Type, 4,9 Mo » (fichier)."""
        one = self._one
        if one is not None and not one.is_dir:
            text = human_size(total)
            kind = scanner.type_description(one.content_type)
            if kind:
                text = tr("{0}, {1}").format(kind, text)
        elif items == 0 and unreadable:
            text = tr("Contenus illisibles")
        elif items == 0 and final:
            text = tr("Dossier vide")
        else:
            text = ntr("{0} élément, de taille {1}", "{0} éléments, totalisant {1}", items).format(
                f"{items:,}".replace(",", " "), human_size(total))
            if unreadable:
                text += " " + tr("(certains contenus illisibles)")
        if not final:
            text += " …"
        self.summary.set_label(text)
        return False

    def _open_with(self, page, rec):
        g = Adw.PreferencesGroup()
        app = Gio.AppInfo.get_default_for_type(rec.content_type, False)
        row = Adw.ActionRow(title=tr("Ouvrir avec"),
                            subtitle=app.get_display_name() if app else tr("Aucune application"),
                            css_classes=["property"])
        if app and app.get_icon():
            row.add_prefix(Gtk.Image(gicon=app.get_icon(), pixel_size=32))
        btn = Gtk.Button(label=tr("Changer…"), valign=Gtk.Align.CENTER)

        def change(*_):
            from .dialogs import AppChooser
            d = AppChooser(self.window, rec.content_type,
                           [rec.path] if rec.path else [Gio.File.new_for_uri(rec.uri)])
            d.default_row.set_active(True)
            d.present(self)
        btn.connect("clicked", change)
        row.add_suffix(btn)
        g.add(row)
        page.add(g)

    # ------------------------------------------------------------------
    # Permissions : ligne de résumé, réglages sur une page à part
    def _permissions_row(self, page, rec):
        s = _ask(os.lstat, rec.path)
        if s is None:
            return
        g = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=tr("Permissions"), activatable=True)
        self.perm_summary = Gtk.Label(css_classes=["dim-label"], ellipsize=Pango.EllipsizeMode.END, xalign=1)
        row.add_suffix(self.perm_summary)
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        row.connect("activated", lambda *_: self.nav.push_by_tag("permissions"))
        g.add(row)
        page.add(g)
        self._mode_path = rec.path
        self._is_dir = rec.is_dir
        self._rereading = False
        self.nav.add(self._permissions_page(rec, s))
        self._sync_summary()
        if not fsinfo.is_network(rec.path):       # poser la surveillance attendrait un serveur muet
            try:
                monitor = Gio.File.new_for_path(rec.path).monitor_file(Gio.FileMonitorFlags.NONE, None)
            except GLib.Error:
                return
            monitor.connect("changed", lambda *_: self._reread_rights())
            self.connect("closed", lambda *_: monitor.cancel())

    # ------------------------------------------------------------------
    # « Propriétés de l'image » / « Propriétés audio et vidéo » (extensions livrées avec Nautilus 46)
    def _details_row(self, page, rec):
        kind = fileinfo.kind_of(rec.content_type, rec.name)
        if kind is None:
            return
        if kind == "media":
            # titre provisoire d'après le type (Nautilus aussi), précisé une fois le fichier lu
            ct = rec.content_type or ""
            kind = "audio" if ct.startswith("audio/") else "both"
        title = fileinfo.page_title(kind)
        g = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=title, activatable=True)
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        row.connect("activated", lambda *_: self.nav.push_by_tag("details"))
        g.add(row)
        page.add(g)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        content = FittedPage()
        tv.set_content(content)
        group = Adw.PreferencesGroup()
        spinner = Gtk.Spinner(spinning=True, margin_top=12, margin_bottom=12)
        group.add(spinner)
        content.add(group)
        nav_page = Adw.NavigationPage(title=title, child=tv, tag="details")
        self.nav.add(nav_page)
        path, cancel = rec.path, self._cancel

        def work():
            # dans un fil : ffprobe, lecture de l'image (gros fichier, partage réseau)
            try:
                if kind == "image":
                    result = ("image", fileinfo.image_properties(path))
                else:
                    result = fileinfo.media_properties(path)
            except Exception as e:  # noqa: BLE001 — jamais de page vide : l'erreur s'affiche
                result = (kind, [(tr("Oups ! Quelque chose s'est mal passé."), str(e))])
            if not cancel.is_set():
                GLib.idle_add(done, *result)

        def done(found, rows):
            if cancel.is_set():
                return False
            label = fileinfo.page_title(found)
            row.set_title(label)
            nav_page.set_title(label)
            group.remove(spinner)
            for name, value in rows:
                group.add(info_row(name, value))
            return False
        threading.Thread(target=work, daemon=True).start()

    def _sync_summary(self):
        try:
            mode = os.lstat(self._mode_path).st_mode
        except OSError:
            return
        self.perm_summary.set_label(access_label((mode >> 6) & 7, self._is_dir))

    def _reread_rights(self):
        """Droits changés ailleurs (Ctrl+Z dans la fenêtre principale, terminal) : la page suit, comme dans Nautilus."""
        try:
            s = os.lstat(self._mode_path)
        except OSError:
            return
        self._rereading = True
        for row in self._access_rows:
            self._show_access(row, s.st_mode)
        if self.exec_row is not None:
            self.exec_row.set_active(bool(s.st_mode & 0o100))
        if self.group_row is not None and s.st_gid in self.group_row._gids:
            self.group_row.set_selected(self.group_row._gids.index(s.st_gid))
        self._rereading = False
        self._sync_summary()

    def _show_access(self, row, mode: int):
        bits = (mode >> row._shift) & 7
        key = bits if self._is_dir else bits & 6
        idx = next((i for i, (_l, b) in enumerate(row._opts) if b == key), -1)
        if idx < 0:                                   # « -wx », « écriture seule »… : montré tel quel
            idx = len(row._opts)
            row._opts.append((access_label(bits, self._is_dir), key))
            row.get_model().append(row._opts[idx][0])
        row.set_selected(idx)

    def _rights_changed(self, before, after):
        """Ctrl+Z, dans la fenêtre principale, rend les droits d'avant, comme dans Nautilus."""
        step = fileops.rights_step(fileops._real_location(self._mode_path), before, after)
        if step:
            self.window._push_undo(("chmod", [step]))

    def _permissions_page(self, rec, s) -> Adw.NavigationPage:
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        tv.set_content(page)
        mine = s.st_uid == os.getuid()
        link = st.S_ISLNK(s.st_mode)
        if link:
            # chmod suit le lien et changerait la cible, alors que les droits lus sont ceux du lien (777)
            page.add(Adw.PreferencesGroup(description=tr(
                "C'est un lien : ses droits sont ceux de sa cible ; ouvrez les propriétés de la cible pour les "
                "modifier.")))
            mine = False
        elif not mine:
            page.add(Adw.PreferencesGroup(description=tr(
                "Vous n'êtes pas le propriétaire de cet élément, vous ne pouvez donc pas en changer les "
                "permissions.")))
        mode = s.st_mode
        choices = folder_choices() if rec.is_dir else file_choices()
        self._access_rows = []

        def access_row(shift):
            row = combo_row(tr("Accès"), [label for label, _b in choices])
            row._shift, row._opts = shift, list(choices)
            self._show_access(row, mode)
            row.set_sensitive(mine)
            row.connect("notify::selected", lambda r, _p: self._apply_mode(changed=r))
            self._access_rows.append(row)
            return row

        owner = Adw.PreferencesGroup()
        name = scanner.owner_name(s.st_uid)
        owner.add(value_row(tr("Propriétaire"), tr("{0} (vous)").format(name) if s.st_uid == os.getuid() else name))
        owner.add(access_row(6))
        page.add(owner)

        group = Adw.PreferencesGroup()
        gids = sorted(set(os.getgroups()) | {os.getgid(), s.st_gid})
        names = []
        for gid in gids:
            try:
                names.append(grp.getgrgid(gid).gr_name)
            except KeyError:
                names.append(str(gid))
        if mine and len(gids) > 1:
            # le propriétaire peut donner l'élément à un de ses groupes (chown sans root)
            self.group_row = combo_row(tr("Groupe"), names, gids.index(s.st_gid))
            self.group_row._gids = gids
            self.group_row.connect("notify::selected", lambda r, _p: self._apply_group(r))
            group.add(self.group_row)
        else:
            self.group_row = None
            group.add(value_row(tr("Groupe"), names[gids.index(s.st_gid)]))
        group.add(access_row(3))
        page.add(group)

        others = Adw.PreferencesGroup()
        others.add(Adw.ActionRow(title=tr("Autres"), sensitive=False))
        others.add(access_row(0))
        page.add(others)

        self.exec_row = None
        if not rec.is_dir:
            g = Adw.PreferencesGroup()
            self.exec_row = Adw.SwitchRow(title=tr("Exécutable comme programme"), active=bool(mode & 0o100),
                                          sensitive=mine)
            self.exec_row.connect("notify::active", lambda *_: self._apply_mode(exec_changed=True))
            g.add(self.exec_row)
            page.add(g)
        elif mine:
            g = Adw.PreferencesGroup()
            self.enclosed_button = Gtk.Button(label=tr("Changer les permissions des fichiers _inclus…"),
                                              use_underline=True, halign=Gtk.Align.START)
            self.enclosed_button.connect("clicked", lambda *_: self._enclosed(rec.path))
            g.add(self.enclosed_button)
            page.add(g)
        return Adw.NavigationPage(title=tr("Définir des permissions personnalisées"), child=tv, tag="permissions")

    def _apply_group(self, row):
        if self._rereading:
            return
        gid = row._gids[row.get_selected()]
        try:
            before = os.lstat(self._mode_path)
            if st.S_ISLNK(before.st_mode):
                return                  # un lien : rien (et lchown ci-dessous ne le suivrait jamais)
            os.chown(self._mode_path, -1, gid, follow_symlinks=False)
            self._rights_changed(before, os.lstat(self._mode_path))
        except OSError as e:
            toast(self, e.strerror or str(e))

    def _apply_mode(self, changed=None, exec_changed: bool = False):
        """Ne touche que la catégorie modifiée (ou le bit d'exécution) : les autres gardent leurs bits
        exacts, même ceux que la liste ne sait pas montrer (« écriture seule », « -wx »). Avant, tout
        était recalculé depuis les listes : dossier 0754, propriétaire → lecture donnait 0555."""
        if self._rereading:
            return
        try:
            s = os.lstat(self._mode_path)
        except OSError:
            return
        if st.S_ISLNK(s.st_mode):
            return                      # jamais de chmod à travers un lien
        old = st.S_IMODE(s.st_mode)
        mode = old
        for row in self._access_rows:
            shift = row._shift
            if row is changed:
                bits = row._opts[row.get_selected()][1]
                if not self._is_dir:
                    # fichier : le bit d'exécution reste celui de la catégorie, seul l'interrupteur
                    # « Exécutable comme programme » le change
                    bits |= (old >> shift) & 1
                mode = (mode & ~(7 << shift)) | (bits << shift)
            elif exec_changed and self.exec_row is not None and (old >> shift) & 4:
                x = 1 << shift
                mode = (mode | x) if self.exec_row.get_active() else (mode & ~x)
        if mode == old:
            return
        try:
            # jamais à travers un lien, même posé depuis le lstat ci-dessus (audit 2026)
            done = fileops.chmod_nofollow(self._mode_path, lambda s: mode if st.S_IMODE(s.st_mode) == old else None)
            if done:
                self._rights_changed(*done)
        except OSError as e:
            toast(self, e.strerror or str(e))
        self._sync_summary()

    # ------------------------------------------------------------------
    # « Changer les permissions des fichiers inclus » (nautilus-file-properties-change-permissions.ui)
    def _enclosed(self, folder: str):
        dialog, page, action = dialog_shell(tr("Changer les permissions des fichiers inclus"), tr("_Changer"),
                                            540, 560)
        action.set_use_underline(True)
        dialog.set_transient_for(self)
        umask = os.umask(0)                              # valeurs proposées : celles d'un élément neuf
        os.umask(umask)
        rows = {}
        for kind, title, choices, default in (("files", tr("Fichiers"), file_choices(), 0o666 & ~umask),
                                              ("dirs", tr("Dossiers"), folder_choices(), 0o777 & ~umask)):
            g = Adw.PreferencesGroup(title=title)
            for who, shift in ((tr("Propriétaire"), 6), (tr("Groupe"), 3), (tr("Autres"), 0)):
                want = (default >> shift) & (7 if kind == "dirs" else 6)
                idx = next((i for i, (_l, b) in enumerate(choices) if b == want), 0)
                r = combo_row(who, [label for label, _b in choices], idx)
                rows[(kind, shift)] = (r, choices)
                g.add(r)
            page.add(g)
        self._enclosed_rows = rows

        def go(*_):
            fperm = fmask = dperm = dmask = 0
            for (kind, shift), (r, choices) in rows.items():
                bits = choices[r.get_selected()][1]
                if kind == "files":
                    fperm |= bits << shift
                    fmask |= 6 << shift                  # lecture / écriture ; l'exécution reste
                else:
                    dperm |= bits << shift
                    dmask |= 7 << shift
            dialog.close()
            self._host()._run(tr("Changement des permissions"),
                             lambda j: chmod_tree(j, folder, fperm, fmask, dperm, dmask),
                             undo=lambda r: ("chmod", r.kept) if r.kept else None,
                             on_done=lambda _j: self._reread_rights())
        action.connect("clicked", go)
        self._enclosed_go = go
        dialog.present(self)

    # ------------------------------------------------------------------
    # Icône personnalisée d'un dossier (Nautilus : « Définir une icône personnalisée »)
    def _show_icon(self, rec):
        meta = _ask(folder_colors.read, rec.path, default={})
        if rec.extra:
            rec.extra.pop("meta", None)
        if meta:
            rec.set("meta", meta)
        self.hero_img.set_from_gicon(icons.gicon_for(rec))
        self.icon_reset.set_visible(bool(meta.get("icon_uri") or meta.get("icon_name")))

    def _changed(self, rec):
        self._show_icon(rec)
        refresh = getattr(self.window, "_refresh_meta", None)
        if refresh:
            refresh([rec.path])

    def _choose_icon(self, rec):
        dlg = Gtk.FileDialog(title=tr("Sélectionnez une icône personnalisée"), accept_label=tr("_Sélectionner"),
                             modal=True, initial_folder=Gio.File.new_for_path(rec.path))
        flt = Gtk.FileFilter(name=tr("Images"))
        for t in IMAGE_TYPES:
            flt.add_mime_type(t)
        dlg.set_default_filter(flt)

        def done(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            if f is None or not f.get_path():
                toast(self, tr("Seules les images locales peuvent servir d'icône."))
                return
            folder_colors.set_custom_icon(rec.path, f.get_uri())
            self._changed(rec)
        dlg.open(self, None, done)

    def _reset_icon(self, rec):
        old = folder_colors.reset_icon(rec.path)
        self._changed(rec)

        def undo():
            folder_colors.restore_icon(rec.path, old)
            self._changed(rec)
        toast(self, tr("Icône personnalisée retirée"), tr("Annuler"), undo)


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def chmod_tree(job, folder: str, fperm: int, fmask: int, dperm: int, dmask: int) -> fileops.Result:
    """Comme Nautilus (nautilus_file_set_permissions_recursive) : le dossier et tout ce qu'il contient ;
    fichiers : lecture / écriture (l'exécution reste), dossiers : lecture / écriture / accès. Les liens
    symboliques ne sont ni suivis ni modifiés : parcours par descripteurs (chaque dossier ouvert en O_NOFOLLOW
    RELATIVEMENT à son parent), un lien glissé entre deux étapes ne mène nulle part. Un dossier dont le
    propriétaire perd la lecture ou l'accès est changé APRÈS son contenu (sinon on s'enfermait dehors) ; Ctrl+Z refait
    donc le chemin exactement à l'envers."""
    res = job.partial = fileops.Result("chmod")
    folder = fileops._real_location(folder)
    done = 0

    def note(path, before, after):
        nonlocal done
        done += 1
        step = fileops.rights_step(path, before, after)
        if step:
            res.kept.append(step)

    def enter(fd, path):
        """Dossier ouvert : changé tout de suite, ou noté pour après son contenu ; ses éléments listés."""
        before = os.fstat(fd)
        mode = (st.S_IMODE(before.st_mode) & ~dmask) | dperm
        later = (mode & 0o500) != 0o500
        if not later:
            os.fchmod(fd, mode)
            note(path, before, os.fstat(fd))
        with os.scandir(fd) as it:
            entries = [(e.name, e.is_dir(follow_symlinks=False), e.is_file(follow_symlinks=False)) for e in it]
        return [fd, path, entries, mode if later else None]

    try:
        top = os.open(folder, _DIR_FLAGS)
    except OSError as err:
        res.errors.append((folder, err.strerror or str(err)))
        return res
    try:
        stack = [enter(top, folder)]
    except OSError as err:
        os.close(top)
        res.errors.append((folder, err.strerror or str(err)))
        return res
    try:
        while stack:
            job.check_cancel()
            frame = stack[-1]
            fd, path, entries, later = frame
            if not entries:
                stack.pop()
                try:
                    if later is not None:
                        before = os.fstat(fd)
                        os.fchmod(fd, later)
                        note(path, before, os.fstat(fd))
                except OSError as err:
                    res.errors.append((path, err.strerror or str(err)))
                finally:
                    os.close(fd)
                job.progress(None, ntr("{0} élément", "{0} éléments", done).format(done))
                continue
            name, is_dir, is_file = entries.pop()
            child = os.path.join(path, name)
            try:
                if is_dir:
                    cfd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                    try:
                        stack.append(enter(cfd, child))
                    except OSError:
                        os.close(cfd)
                        raise
                elif is_file:
                    states = fileops.chmod_nofollow(name, lambda s: (st.S_IMODE(s.st_mode) & ~fmask) | fperm
                                                    if st.S_ISREG(s.st_mode) else None, dir_fd=fd)
                    if states:
                        note(child, *states)
            except OSError as err:
                res.errors.append((child, err.strerror or str(err)))
    finally:
        for frame in stack:          # annulé : descripteurs rendus
            os.close(frame[0])
    res.count = done
    return res
