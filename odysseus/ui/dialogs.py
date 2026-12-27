"""Préférences (dont la page Fonctionnalités, qui remplace le gestionnaire d'extensions),
raccourcis clavier et choix d'une application."""

from __future__ import annotations

import os

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .. import features
from ..backend import fsinfo
from ..i18n import LANGUAGE_NAMES, ntr, tr
from ..settings import settings
from ..defaultapp import set_default_app
from .common import DialogWindow, combo_row, shown, toast


def apply_theme():
    Adw.StyleManager.get_default().set_color_scheme({
        "light": Adw.ColorScheme.FORCE_LIGHT,
        "dark": Adw.ColorScheme.FORCE_DARK,
    }.get(settings["theme"], Adw.ColorScheme.DEFAULT))


def _switch(title: str, key: str, subtitle: str = "") -> Adw.SwitchRow:
    row = Adw.SwitchRow(title=title, active=bool(settings[key]))
    if subtitle:
        row.set_subtitle(subtitle)
    row.connect("notify::active", lambda r, *_: settings.__setitem__(key, r.get_active()))
    return row


def _lock_switch(row: Adw.SwitchRow):
    """Interrupteur grisé, ligne lisible : seul le Gtk.Switch interne est rendu insensible (rendre la
    ligne insensible grisait aussi « ⚠ Manquant … », qu'il faut pouvoir lire)."""
    row.set_activatable(False)

    def walk(w):
        if isinstance(w, Gtk.Switch):
            w.set_sensitive(False)
        c = w.get_first_child()
        while c is not None:
            walk(c)
            c = c.get_next_sibling()
    walk(row)


def _full_choice(row: Adw.ComboRow, labels: list[str]):
    """Le choix affiché d'une ComboRow garde la largeur de SON libellé : avec un sous-titre long, GTK
    donnait toute la place au titre et tronquait le choix (« D… » au lieu de « Dossier choisi ») ; le
    sous-titre passe alors sur deux lignes. Largeur du choix affiché, recalculée à chaque changement :
    réserver celle du plus long laissait un blanc avant la flèche pour un choix plus court."""
    widths = [Gtk.Label(label=t).measure(Gtk.Orientation.HORIZONTAL, -1)[1] for t in labels]

    def find(w):
        if isinstance(w, Gtk.Popover):
            return None                       # la liste déroulante, pas le choix affiché
        if isinstance(w, Gtk.ListView):
            return w
        c = w.get_first_child()
        while c is not None:
            found = find(c)
            if found is not None:
                return found
            c = c.get_next_sibling()
        return None
    view = find(row)
    if view is None:
        return

    def fit(*_):
        i = row.get_selected()
        if 0 <= i < len(widths):
            view.set_size_request(widths[i], -1)
    row.connect("notify::selected", fit)
    fit()


def _choice(title: str, key: str, labels: list[str], values: list, subtitle: str = "") -> Adw.ComboRow:
    cur = settings[key]
    row = combo_row(title, labels, values.index(cur) if cur in values else 0, subtitle)
    row.connect("notify::selected", lambda r, *_: settings.__setitem__(key, values[r.get_selected()]))
    return row


# les tris de Nautilus 46 (nautilus-toolbar-view-menu.ui) : (clé, inverse)
DEFAULT_SORTS = [("name", False, lambda: tr("A-Z")), ("name", True, lambda: tr("Z-A")),
                 ("date", True, lambda: tr("Date de modification (récents d'abord)")),
                 ("date", False, lambda: tr("Date de modification (anciens d'abord)")),
                 ("size", True, lambda: tr("Taille (plus gros d'abord)")), ("type", False, lambda: tr("Type"))]


def _default_sort() -> Adw.ComboRow:
    """Tri des dossiers qui n'ont pas le leur : un tri choisi dans un dossier ne vaut que pour lui."""
    cur = (settings["sort_key"], settings["sort_reverse"])
    pairs = [(k, r) for k, r, _l in DEFAULT_SORTS]
    sel = pairs.index(cur) if cur in pairs else next((i for i, (k, _r) in enumerate(pairs) if k == cur[0]), 0)
    row = combo_row(tr("Tri par défaut"), [label() for _k, _r, label in DEFAULT_SORTS], sel,
                    tr("Pour les dossiers sans tri à eux : un tri choisi dans un dossier est gardé pour lui, "
                       "comme dans Nautilus"))

    def changed(r, *_):
        key, rev, _l = DEFAULT_SORTS[r.get_selected()]
        settings.data["sort_key"] = key
        settings["sort_reverse"] = rev        # un seul nouveau tri pour les deux réglages
    row.connect("notify::selected", changed)
    return row


class PreferencesDialog(Adw.PreferencesWindow):
    def __init__(self):
        # vraie fenêtre comme les préférences de Nautilus 46 : le thème du système s'y applique
        super().__init__(title=tr("Préférences"), search_enabled=True, default_width=720, default_height=720)
        self.add(self._general())
        self.add(self._features())
        self.add(self._archives())
        self.add(self._components())

    # ------------------------------------------------------------------
    def _startup_rows(self, g: Adw.PreferencesGroup):
        """« Ouvrir Odysseus sur » (ui/startup.py) : dossier personnel, dernier emplacement ou un dossier
        choisi — quand Odysseus s'ouvre sans dossier précis."""
        from . import startup
        values = ["home", "last", "folder"]
        cur = settings["startup_location"]
        mode = combo_row(tr("Ouvrir Odysseus sur"),
                         [tr("Dossier personnel"), tr("Dernier emplacement"), tr("Dossier choisi")],
                         values.index(cur) if cur in values else 0,
                         tr("Quand Odysseus s'ouvre sans dossier précis : dock, menu des applications"))
        _full_choice(mode, [tr("Dossier personnel"), tr("Dernier emplacement"), tr("Dossier choisi")])
        folder = Adw.ActionRow(title=tr("Dossier d'ouverture"), use_markup=False)
        pick = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                          tooltip_text=tr("Choisir un dossier…"), css_classes=["flat"])
        folder.add_suffix(pick)
        folder.set_activatable_widget(pick)

        def show():
            path = settings["startup_folder"]
            home = os.path.expanduser("~")
            if path == home or path.startswith(home + "/"):
                path = "~" + path[len(home):]             # « ~/Documents », plus lisible
            folder.set_subtitle(shown(path) if path else tr("Aucun dossier choisi"))
            folder.set_sensitive(settings["startup_location"] == "folder")

        def choose(*_):
            dialog = Gtk.FileDialog(title=tr("Dossier d'ouverture"), modal=True)
            path = settings["startup_folder"]
            there = path and fsinfo.bounded(os.path.isdir, path, default=False)
            dialog.set_initial_folder(Gio.File.new_for_path(path if there else os.path.expanduser("~")))

            def done(d, res):
                try:
                    f = d.select_folder_finish(res)
                except GLib.Error:
                    f = None
                if f is not None and f.get_path():
                    settings["startup_folder"] = f.get_path()
                elif not settings["startup_folder"]:       # rien de choisi : le dossier personnel
                    settings["startup_folder"] = os.path.expanduser("~")
                show()
            dialog.select_folder(self, None, done)
        pick.connect("clicked", choose)

        def changed(r, *_):
            settings["startup_location"] = values[r.get_selected()]
            show()
            if settings["startup_location"] == "folder" and not settings["startup_folder"]:
                choose()
            elif settings["startup_location"] == "last":
                app = Gio.Application.get_default()
                win = app._window() if hasattr(app, "_window") else None
                if win is not None:
                    startup.remember(win)                  # dès maintenant : l'emplacement affiché
        mode.connect("notify::selected", changed)
        show()
        g.add(mode)
        g.add(folder)

    def _general(self):
        page = Adw.PreferencesPage(title=tr("Général"), icon_name="preferences-system-symbolic", name="general")
        g = Adw.PreferencesGroup(title=tr("Apparence"))
        theme = combo_row(tr("Thème"), [tr("Suivre le système"), tr("Clair"), tr("Sombre")],
                          ["system", "light", "dark"].index(settings["theme"]) if settings["theme"]
                          in ("system", "light", "dark") else 0)

        def set_theme(r, *_):
            settings["theme"] = ["system", "light", "dark"][r.get_selected()]
            apply_theme()
        theme.connect("notify::selected", set_theme)
        g.add(theme)
        langs = list(LANGUAGE_NAMES)
        lang = combo_row(tr("Langue"), [tr("Langue du système")] + [LANGUAGE_NAMES[k] for k in langs[1:]],
                         langs.index(settings["language"]) if settings["language"] in langs else 0,
                         subtitle=tr("Prend effet au prochain démarrage d'Odysseus"))

        def set_lang(r, *_):
            settings["language"] = langs[r.get_selected()]
            toast(self, tr("Redémarrez Odysseus pour changer de langue"))
        lang.connect("notify::selected", set_lang)
        g.add(lang)
        g.add(_switch(tr("Bouton « Dossier parent »"), "up_button",
                      tr("Une flèche vers le haut après Précédent et Suivant, comme dans Nemo (Alt+↑)")))
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Affichage des dossiers"))
        g.add(_choice(tr("Vue par défaut"), "view_mode", [tr("Liste"), tr("Grille"), tr("Colonnes")],
                      ["list", "grid", "columns"]))
        g.add(_switch(tr("Retenir la vue de chaque dossier"), "folder_view",
                      tr("Liste ou grille, retrouvée à la prochaine ouverture du dossier")))
        g.add(_default_sort())
        g.add(_switch(tr("Dossiers en premier"), "folders_first"))
        g.add(_switch(tr("Afficher les fichiers cachés"), "show_hidden"))
        # Traducteurs : « Moyenne » : taille moyenne des icônes de la liste (petite, moyenne, grande)
        g.add(_choice(tr("Taille des icônes de la liste"), "list_zoom",
                      [tr("Petite (compacte)"), tr("Moyenne"), tr("Grande")], ["small", "medium", "large"]))
        g.add(_choice(tr("Miniatures"), "thumbnails",
                      [tr("Fichiers locaux seulement"), tr("Toujours"), tr("Jamais")], ["local", "always", "never"]))
        g.add(_switch(tr("Ouvrir d'un simple clic"), "single_click",
                      tr("Sinon, double-clic comme dans Nautilus")))
        g.add(_switch(tr("Taper au clavier pour aller au fichier"), "type_ahead",
                      tr("Taper le début d'un nom sélectionne le fichier, comme dans Nemo ou Thunar ; "
                         "sinon, taper lance la recherche, comme dans Nautilus (Ctrl+F reste disponible)")))
        g.add(_switch(tr("Ouvrir les dossiers survolés pendant un glisser"), "dnd_hover_open",
                      tr("Tenir un élément une demi-seconde au-dessus d'un dossier l'ouvre, comme dans Nautilus")))
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Barre latérale"))
        this_pc = _switch(tr("Afficher « Ce PC »"), "sidebar_this_pc",
                          tr("Dossiers et disques avec leur espace libre sur une seule page, comme sous Windows"))
        g.add(this_pc)
        pc_folders = _switch(tr("Dossiers dans « Ce PC »"), "this_pc_folders",
                             tr("Sinon, seulement les disques et le réseau : les dossiers restent dans la barre latérale"))
        this_pc.bind_property("active", pc_folders, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        g.add(pc_folders)
        g.add(_switch(tr("Afficher le Bureau"), "sidebar_desktop"))
        g.add(_switch(tr("Nombre d'éléments à côté de la Corbeille"), "sidebar_trash_count"))
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Comportement"))
        self._startup_rows(g)
        g.add(_switch(tr("Confirmer la mise à la corbeille"), "confirm_trash"))
        g.add(_switch(tr("Confirmer la suppression définitive"), "confirm_delete"))
        g.add(_switch(tr("Rechercher dans les sous-dossiers par défaut"), "search_recursive"))
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Applications"))
        from .actions_files import find_editor, find_terminal
        term = Adw.EntryRow(title=tr("Terminal (vide = automatique : {0})").format(find_terminal() or "—"),
                            text=settings["terminal"])
        term.connect("changed", lambda r: settings.__setitem__("terminal", r.get_text().strip()))
        g.add(term)
        ed = Adw.EntryRow(title=tr("Éditeur de texte (vide = automatique : {0})").format(find_editor() or "—"),
                          text=settings["text_editor"])
        ed.connect("changed", lambda r: settings.__setitem__("text_editor", r.get_text().strip()))
        g.add(ed)
        exts = Adw.EntryRow(title=tr("Extensions ouvertes dans l'éditeur"), text=settings["text_editor_exts"])
        exts.connect("changed", lambda r: settings.__setitem__("text_editor_exts", r.get_text()))
        g.add(exts)
        g.add(self._default_fm_row())
        page.add(g)
        return page

    @staticmethod
    def _default_fm_row() -> Adw.SwitchRow:
        """Un seul interrupteur : dossiers (xdg-mime) + « Afficher dans le dossier » (FileManager1)."""
        from .. import defaultapp
        row = Adw.SwitchRow(title=tr("Gestionnaire de fichiers par défaut"),
                            active=defaultapp.is_default())
        row.set_subtitle(tr("Dossiers ouverts depuis le bureau, le dock et les autres applications, « Afficher "
                            "dans le dossier » (Firefox, téléchargements…) ; coupé, Nautilus reprend la main.")
                         + "\n" + defaultapp.COMMAND)
        row.set_subtitle_lines(0)
        if not defaultapp.installed():
            row.set_subtitle(row.get_subtitle() + "\n" + tr("Odysseus n'est pas installé (lancé depuis les sources)"))
            _lock_switch(row)
            return row

        def toggled(r, *_):
            if r.get_active() != defaultapp.is_default() and not defaultapp.set_default(r.get_active()):
                r.set_active(defaultapp.is_default())
        row.connect("notify::active", toggled)
        return row

    # ------------------------------------------------------------------
    def _features(self):
        page = Adw.PreferencesPage(title=tr("Fonctionnalités"), icon_name="application-x-addon-symbolic",
                                   name="features",
                                   description=tr("Toutes les extensions Nautilus de Tof sont intégrées. "
                                                  "Désactivez celles dont vous n'avez pas besoin : "
                                                  "le changement est immédiat."))
        from ..features import CATEGORIES, FEATURES
        for cat, label in CATEGORIES:
            g = Adw.PreferencesGroup(title=label)
            for f in [f for f in FEATURES if f.category == cat]:
                # programme indispensable absent : interrupteur grisé et éteint (on ne peut pas activer
                # une fonction qui ne marcherait pas) ; le réglage revient quand le paquet est installé
                blocked = features.blocked(f.id)
                row = Adw.SwitchRow(title=f.title, active=features.enabled(f.id) and not blocked)
                sub = f.description
                if f.shortcut:
                    sub += "  ·  " + f.shortcut
                missing = features.missing_tools(f.id)
                if missing:     # la commande d'installation est dans l'onglet Composants
                    sub += "\n" + tr("⚠ Manquant : {0} (voir l'onglet Composants)").format(", ".join(missing))
                row.set_subtitle(sub)
                from .icons import first_icon
                row.add_prefix(Gtk.Image(icon_name=first_icon(f.icon, "view-dual-symbolic"
                                                              if f.id == "column_view" else "application-x-addon-symbolic")))
                if blocked:
                    _lock_switch(row)
                else:
                    row.connect("notify::active", lambda r, *_a, fid=f.id: features.set_enabled(fid, r.get_active()))
                g.add(row)
                if f.id == "hidden_dim":
                    g.add(_choice(tr("Atténuation des fichiers cachés"), "hidden_dim_mode",
                                  [tr("Icône seulement"), tr("Icône et nom")], ["icon", "all"]))
                if f.id == "progress_window":
                    delay = Adw.SpinRow.new_with_range(0, 10, 0.5)
                    delay.set_title(tr("Délai avant affichage (secondes)"))
                    delay.set_digits(1)
                    delay.set_value(float(settings["progress_window_delay"]))
                    delay.connect("notify::value", lambda r, *_: settings.__setitem__("progress_window_delay",
                                                                                     r.get_value()))
                    g.add(delay)
            page.add(g)
        return page

    # ------------------------------------------------------------------
    def _archives(self):
        from .archive_dialogs import OVERWRITE_LABELS, OVERWRITE_VALUES, SUBFOLDER_LABELS, SUBFOLDER_VALUES
        page = Adw.PreferencesPage(title=tr("Archives"), icon_name="package-x-generic-symbolic", name="archives")
        g = Adw.PreferencesGroup(title=tr("Parcourir les archives"))
        g.add(_switch(tr("Ouvrir les archives dans une fenêtre à part"), "archive_window",
                      tr("Double-clic sur une archive : sa propre fenêtre, d'où glisser n'importe quel élément "
                         "vers n'importe quel dossier ; sinon, l'archive s'ouvre dans le panneau")))
        page.add(g)
        g = Adw.PreferencesGroup(title=tr("Extraction"))
        g.add(_choice(tr("Sous-dossier par défaut"), "extract_subfolder", SUBFOLDER_LABELS, SUBFOLDER_VALUES))
        g.add(_choice(tr("Fichiers déjà présents"), "extract_overwrite", OVERWRITE_LABELS, OVERWRITE_VALUES))
        g.add(_switch(tr("Ouvrir le dossier après extraction"), "open_after_extract"))
        g.add(_switch(tr("Mémoriser les mots de passe pendant la session"), "remember_passwords",
                      tr("Jamais enregistrés sur le disque")))
        page.add(g)
        return page

    # ------------------------------------------------------------------
    def _components(self):
        """Programmes externes, groupés par usage, et la commande qui installe tout ce qui manque."""
        from ..backend.engine import sevenzip_version
        from .icons import first_icon
        page = Adw.PreferencesPage(title=tr("Composants"), name="components",
                                   icon_name=first_icon("application-x-executable-symbolic", "system-run-symbolic"),
                                   description=tr("Programmes externes utilisés par Odysseus. S'il en manque un, "
                                                  "seules les fonctions qui en ont besoin sont touchées."))
        missing = [alts[0] for _cat, comps in features.COMPONENTS for _n, alts, _u in comps
                   if not features.component_path(alts)]
        if missing:
            cmd = features.install_line(*(features.PACKAGE_OF.get(m, m) for m in missing))
            g = Adw.PreferencesGroup(title=tr("Installer ce qui manque"),
                                     description=tr("À copier dans un terminal (mot de passe administrateur demandé)"))
            row = Adw.ActionRow(title=cmd, title_selectable=True)
            row.add_css_class("monospace")
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                              tooltip_text=tr("Copier"))
            copy.connect("clicked", lambda b: (b.get_clipboard().set(cmd), self.add_toast(Adw.Toast(title=tr("Copié")))))
            row.add_suffix(copy)
            g.add(row)
            page.add(g)
            self.install_command = cmd
        for cat, comps in features.COMPONENTS:
            g = Adw.PreferencesGroup(title=cat)
            for name, alts, usage in comps:
                path = features.component_path(alts)
                ver = sevenzip_version() if name == "7-Zip" and path else ""
                state = (ver + " — " if ver else "") + path if path else \
                    tr("non installé — paquet {0}").format(features.packages_here(features.PACKAGE_OF.get(alts[0], alts[0])))
                r = Adw.ActionRow(title=name, subtitle=usage + "\n" + state)
                img = Gtk.Image.new_from_icon_name("emblem-ok-symbolic" if path else "dialog-warning-symbolic")
                img.add_css_class("success" if path else "warning")
                r.add_suffix(img)
                g.add(r)
            page.add(g)
        return page


SHORTCUTS = [
    (tr("Navigation"), [
        (tr("Ctrl+L"), tr("Saisir un emplacement")), (tr("Alt+← / Retour arrière"), tr("Précédent")),
        (tr("Alt+→"), tr("Suivant")), (tr("Boutons latéraux de la souris"), tr("Précédent / suivant")),
        (tr("Alt+↑"), tr("Dossier parent")), (tr("Alt+Origine"), tr("Dossier personnel")),
        (tr("F5 / Ctrl+R"), tr("Actualiser")), (tr("Ctrl+F"), tr("Rechercher")), (tr("Ctrl+H"), tr("Fichiers cachés")),
        (tr("Ctrl+T / Ctrl+W"), tr("Ouvrir / fermer un onglet")), (tr("Ctrl+N"), tr("Nouvelle fenêtre")),
        (tr("Ctrl+D"), tr("Ajouter aux signets")), (tr("Ctrl+F9"), tr("Barre latérale"))]),
    (tr("Affichage"), [
        (tr("Ctrl+1 / Ctrl+2 / Ctrl+3"), tr("Liste / grille / colonnes")), (tr("Ctrl++ / Ctrl+− / Ctrl+0"), tr("Taille des icônes")),
        (tr("F3"), tr("Double panneau")), (tr("Ctrl+Tab"), tr("Changer de panneau (ou d'onglet)")), (tr("F4"), tr("Panneau d'aperçu")),
        (tr("F9"), tr("Basculer la vue en colonnes"))]),
    (tr("Fichiers"), [
        (tr("Ctrl+C / Ctrl+X / Ctrl+V"), tr("Copier / couper / coller")), (tr("F2"), tr("Renommer")),
        (tr("Suppr"), tr("Mettre à la corbeille")), (tr("Maj+Suppr"), tr("Supprimer définitivement")),
        (tr("Ctrl+Maj+N"), tr("Nouveau dossier")), (tr("Ctrl+I"), tr("Propriétés")), (tr("Ctrl+M"), tr("Créer un lien")),
        (tr("Ctrl+Z"), tr("Annuler")), (tr("Ctrl+A"), tr("Tout sélectionner")), (tr("Ctrl+Maj+I"), tr("Inverser la sélection")),
        (tr("F6 / Maj+F6"), tr("Copier / déplacer vers l'autre panneau")), (tr("Ctrl+Maj+C"), tr("Copier le chemin")),
        (tr("Ctrl+Alt+T"), tr("Terminal ici"))]),
    (tr("Outils"), [
        (tr("F7"), tr("Parcourir l'archive sélectionnée")), (tr("Ctrl+E"), tr("Extraire vers…")),
        (tr("Ctrl+Maj+E"), tr("Extraire ici")), (tr("F8"), tr("Rechercher dans le contenu des fichiers"))]),
]


def show_shortcuts(parent):
    dlg = DialogWindow(title=tr("Raccourcis clavier"), content_width=560, content_height=680)
    tv = Adw.ToolbarView()
    tv.add_top_bar(Adw.HeaderBar())
    page = Adw.PreferencesPage()
    for title, rows in SHORTCUTS:
        g = Adw.PreferencesGroup(title=title)
        for keys, label in rows:
            r = Adw.ActionRow(title=label)
            r.add_suffix(Gtk.Label(label=keys, css_classes=["keycap"]))
            g.add(r)
        page.add(g)
    tv.set_content(page)
    dlg.set_child(tv)
    dlg.present(parent)


def launch_app(app: Gio.AppInfo, files: list, context=None):
    """Lance une application sur des fichiers : par leur chemin, ou par leur URI quand ils n'ont
    pas de chemin local (admin://, smb://… de GVfs). Lève GLib.Error."""
    if all(f.get_path() for f in files):
        app.launch(files, context)
    elif app.supports_uris():
        app.launch_uris([f.get_uri() for f in files], context)
    else:
        raise GLib.Error(tr("Cette application ne sait pas ouvrir les fichiers distants."))


class AppChooser(DialogWindow):
    """« Ouvrir avec une autre application », comme Nautilus 46 : application par défaut, applications
    recommandées puis autres (Gtk.AppChooserWidget, le même composant), et « Toujours utiliser pour
    ce type de fichiers »."""

    def __init__(self, parent, ctype: str, files: list):
        """files : chemins ou Gio.File (fichiers d'admin://, smb://… sans chemin local)."""
        self.files = [f if isinstance(f, Gio.File) else Gio.File.new_for_path(f) for f in files]
        n = len(self.files)
        super().__init__(title=tr("Ouvrir le fichier") if n == 1 else tr("Ouvrir les fichiers"), content_width=460,
                         content_height=600)
        self.ctype = ctype
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label=tr("Annuler"))
        cancel.connect("clicked", lambda *_: self.close())
        hb.pack_start(cancel)
        self.open_btn = Gtk.Button(label=tr("Ouvrir"), css_classes=["suggested-action"], sensitive=False)
        self.open_btn.connect("clicked", lambda *_: self._open())
        hb.pack_end(self.open_btn)
        tv.add_top_bar(hb)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        name = GLib.markup_escape_text(shown(self.files[0].get_basename() or "")) if n == 1 else ""
        label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, use_markup=True)
        label.set_markup(tr("Choisir une application pour ouvrir <b>{0}</b>").format(name) if n == 1 else
                         ntr("Choisir une application pour ouvrir le fichier",
                             "Choisir une application pour ouvrir les {0} fichiers", n).format(n))
        box.append(label)
        self.chooser = Gtk.AppChooserWidget(content_type=ctype, show_default=True, show_recommended=True,
                                            show_fallback=True, show_other=True, vexpand=True)
        self.chooser.connect("application-selected", self._selected)
        self.chooser.connect("application-activated", lambda *_: self._open())
        # liste sans fond propre (comme Nautilus) : celui de la fenêtre, donc du thème, transparaît
        box.append(Gtk.Frame(child=self.chooser, vexpand=True, css_classes=["odysseus-app-chooser"]))
        tv.set_content(box)
        self.default_row = Adw.SwitchRow(title=tr("Toujours utiliser pour ce type de fichiers"),
                                         subtitle=Gio.content_type_get_description(ctype), sensitive=False)
        bottom = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE,
                             margin_start=12, margin_end=12, margin_bottom=12)
        bottom.append(self.default_row)
        tv.add_bottom_bar(bottom)
        self.set_child(tv)
        app = self.chooser.get_app_info()
        if app is not None:
            self._selected(self.chooser, app)

    def _selected(self, _chooser, app):
        self.open_btn.set_sensitive(app is not None)
        default = Gio.AppInfo.get_default_for_type(self.ctype, False)
        # comme Nautilus : application par défaut choisie → interrupteur allumé mais grisé ;
        # une autre → éteint, à activer si on veut en faire l'application par défaut
        is_default = app is not None and default is not None and app.equal(default)
        self.default_row.set_active(is_default)
        self.default_row.set_sensitive(app is not None and not is_default)

    def _open(self):
        app = self.chooser.get_app_info()
        if app is None:
            return
        if self.default_row.get_active() and self.default_row.get_sensitive():
            try:
                set_default_app(app, self.ctype)        # alias du type compris (audio/x-m4a…)
            except GLib.Error:
                pass
        try:
            launch_app(app, self.files, self.get_display().get_app_launch_context())
        except GLib.Error as e:
            toast(self, e.message)
        self.close()
