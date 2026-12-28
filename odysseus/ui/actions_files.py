"""Actions sur les fichiers de la fenêtre principale."""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import subprocess
import threading
from typing import Callable, Optional

from gi.repository import Adw, Gio, GLib, Gtk

from .. import features
from ..backend import (batchrename, fileops, folder_colors, folder_prefs, formats, fsinfo, gioops, scanner, starred,
                       trashwatch)
from ..backend.engine import Job, ToolError, human_size
from ..i18n import ntr, tr
from ..settings import settings
from . import clipboard
from .batch_rename import BatchRenameDialog
from .common import (AlertDialog, alert, choose_folder, copy_to_clipboard, describe_paths, full_date, item_name,
                     launch_default, launch_defaults, name_order, open_with_default, shown, toast)
from .jobs import ProgressWindow, finished_toast, manager

TERMINALS = ["x-terminal-emulator", "gnome-terminal", "kgx", "ptyxis", "tilix", "terminator", "konsole",
             "xfce4-terminal", "mate-terminal", "lxterminal", "ghostty", "alacritty", "kitty", "wezterm",
             "foot", "xterm"]
EDITORS = ["gnome-text-editor", "gedit", "xed", "pluma", "mousepad", "kate", "kwrite", "featherpad", "geany"]

_GSETTINGS_TERMINALS = (
    (("cinnamon",), "org.cinnamon.desktop.default-applications.terminal"),
    (("mate",), "org.mate.applications-terminal"),
    (("gnome", "zorin", "ubuntu", "budgie", "pantheon", "unity", "pop", "cosmic"),
     "org.gnome.desktop.default-applications.terminal"),
)
_GENERIC_TERMINALS = {"x-terminal-emulator", "sensible-terminal", "xdg-terminal-exec"}
_WORKDIR_EQUALS = {"gnome-terminal", "kgx", "ptyxis", "ghostty", "xfce4-terminal", "mate-terminal",
                   "terminator", "tilix", "alacritty", "foot"}


def _split_cmd(cmd: str) -> list[str]:
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.split()


def _which_terminal(prog: str) -> Optional[str]:
    """Résout l'exécutable d'un terminal, y compris dans ~/.local/bin (installateur officiel de kitty…)
    souvent absent de PATH quand Odysseus est lancé depuis un fichier .desktop ou par D-Bus."""
    if not prog:
        return None
    if os.path.isabs(prog):
        return prog if os.path.isfile(prog) and os.access(prog, os.X_OK) else None
    found = shutil.which(prog)
    if found:
        return found
    for extra_dir in (
        os.path.expanduser("~/.local/bin"),
        os.path.expanduser("~/.local/kitty.app/bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/snap/bin",
    ):
        cand = os.path.join(extra_dir, prog)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _kde_terminal() -> Optional[str]:
    cfg_dir = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(cfg_dir, "kdeglobals")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            in_general = False
            for raw in fh:
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    in_general = (line.lower() == "[general]")
                elif in_general and "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    if k.strip() == "TerminalApplication":
                        val = v.strip()
                        if val.endswith(".desktop"):
                            val = val[:-8]
                        parts = _split_cmd(val)
                        if parts and parts[0] not in _GENERIC_TERMINALS and _which_terminal(parts[0]):
                            return val
    except OSError:
        pass
    return None


def _desktop_terminal() -> Optional[str]:
    """Terminal par défaut choisi dans l'environnement de bureau actif (GSettings sous GNOME / Zorin /
    Cinnamon / MATE, kdeglobals sous KDE Plasma) : prioritaire sur x-terminal-emulator, dont l'alternative
    système Debian/Ubuntu ne suit pas le réglage utilisateur du bureau."""
    desktop = ":".join((os.environ.get("XDG_CURRENT_DESKTOP", ""),
                        os.environ.get("DESKTOP_SESSION", ""))).lower()
    tokens = {t.strip() for t in desktop.replace("-", ":").split(":") if t.strip()}
    if "kde" in tokens or "plasma" in tokens:
        kde = _kde_terminal()
        if kde:
            return kde

    schema_src = Gio.SettingsSchemaSource.get_default()
    if schema_src is None:
        return None
    matched = [s for keys, s in _GSETTINGS_TERMINALS if tokens & set(keys)]
    ordered = matched if matched else ([s for _k, s in _GSETTINGS_TERMINALS] if not tokens else [])
    for schema_id in ordered:
        try:
            schema = schema_src.lookup(schema_id, True)
            if schema is None or not schema.has_key("exec"):
                continue
            # get_string fournit la valeur brute. Les guillemets appartiennent à la commande.
            val = (Gio.Settings.new(schema_id).get_string("exec") or "").strip()
            parts = _split_cmd(val)
            if not parts or os.path.basename(parts[0]) in _GENERIC_TERMINALS:
                continue
            if _which_terminal(parts[0]):
                return val
        except Exception:  # noqa: BLE001
            pass
    return None


def find_terminal() -> Optional[str]:
    for candidate in ((settings["terminal"] or "").strip(),
                      _desktop_terminal() or "",
                      (os.environ.get("TERMINAL") or "").strip()):
        if candidate:
            parts = _split_cmd(candidate)
            if parts and _which_terminal(parts[0]):
                return candidate
    for t in TERMINALS:
        if _which_terminal(t):
            return t
    return None


def _terminal_argv_and_kinds(term: str) -> tuple[list[str], set[str]]:
    argv = _split_cmd(term)
    if not argv:
        return [], set()
    exe = _which_terminal(argv[0]) or argv[0]
    if not os.path.isabs(argv[0]) and not shutil.which(argv[0]) and exe != argv[0]:
        argv[0] = exe
    # Ne pas retirer « .wrapper » : sous Debian / Ubuntu, /usr/bin/gnome-terminal.wrapper traduit les
    # options de type xterm (-e) et ignore « -- » comme « --working-directory= ».
    kinds = {os.path.basename(p) for p in (argv[0], exe, os.path.realpath(exe))}
    return argv, kinds


def terminal_open_argv(term: str, folder: str) -> list[str]:
    """Ligne de commande pour ouvrir un terminal interactif dans `folder`. Les terminaux à instance
    unique (D-Bus : gnome-terminal, Ptyxis, Console, Ghostty, WezTerm…) demandent une nouvelle fenêtre
    au processus déjà ouvert — qui ignore le `cwd` passé à `Popen` et s'ouvrait dans `~` sans option."""
    argv, kinds = _terminal_argv_and_kinds(term)
    if not argv or not folder:
        return argv
    if any(a.startswith(("--working-directory", "--directory", "--workdir", "--cwd")) for a in argv[1:]):
        return argv
    if "kitty" in kinds:
        return argv + [f"--directory={folder}"]
    if kinds & _WORKDIR_EQUALS:
        return argv + [f"--working-directory={folder}"]
    if "konsole" in kinds:
        return argv + ["--workdir", folder]
    if "wezterm" in kinds:
        return argv + ["start", "--cwd", folder]
    return argv


def terminal_command(term: str, command: list) -> list:
    """Ligne de commande qui fait exécuter `command` par le terminal `term` : chacun a sa syntaxe."""
    argv, kinds = _terminal_argv_and_kinds(term)
    if kinds & {"gnome-terminal", "kgx", "ptyxis", "xdg-terminal-exec"}:
        return argv + ["--"] + command
    if "kitty" in kinds:
        return argv + command
    if "wezterm" in kinds:
        return argv + ["start", "--"] + command
    if kinds & {"xfce4-terminal", "mate-terminal", "terminator"}:
        return argv + ["-x"] + command
    if "lxterminal" in kinds:
        return argv + ["-e", shlex.join(command)]
    return argv + ["-e"] + command          # x-terminal-emulator (*.wrapper : options xterm), ghostty, xterm…


# Programmes binaires : lancés directement au double-clic, comme Nautilus 46 (un script texte, lui, s'ouvre
# dans l'éditeur ; « Exécuter comme un programme » le lance). Les exécutables « PIE » d'aujourd'hui sont
# application/x-pie-executable (ou x-sharedlib dans les vieilles bases MIME), que GLib ne dit pas
# « exécutables » : ils sont comptés quand même.
BINARY_TYPES = ("application/x-executable", "application/x-pie-executable", "application/x-sharedlib",
                "application/vnd.appimage", "application/x-appimage")


def _is_binary_type(ctype: str) -> bool:
    return any(Gio.content_type_is_a(ctype, t) for t in BINARY_TYPES) and not Gio.content_type_is_a(ctype, "text/plain")


def can_run(rec) -> bool:
    """Comme Nautilus : script ou programme exécutable (pas un .desktop, lancé autrement). D'après le nom
    seulement (aucun accès disque dans le menu) : un exécutable au type inconnu (programme sans extension,
    vu comme « octet-stream ») est compté."""
    if not (rec is not None and rec.path and not rec.is_dir and rec.is_executable
            and not rec.name.endswith(".desktop")):
        return False
    ctype = rec.content_type
    return bool(Gio.content_type_can_be_executable(ctype) or _is_binary_type(ctype)
                or Gio.content_type_is_unknown(ctype))


def launches_directly(rec) -> bool:
    """Double-clic : programme binaire exécutable (ELF, AppImage), lancé directement comme dans Nautilus 46
    (retour d'un utilisateur). Programme sans extension : type lu dans le contenu (4 Ko), seulement sur un
    disque local — aucun appel système sur un chemin réseau depuis le fil principal."""
    if not can_run(rec):
        return False
    ctype = rec.content_type
    if _is_binary_type(ctype):
        return True
    if not Gio.content_type_is_unknown(ctype) or fsinfo.is_network(rec.path):
        return False                    # script texte, document… : l'application par défaut
    try:
        with open(rec.path, "rb") as fh:
            data = fh.read(4096)
    except OSError:
        return False
    return _is_binary_type(Gio.content_type_guess(rec.name, data)[0] or "")


NAME_DIALOG_MIN = 420     # « Nouveau dossier », noms courts : un peu plus large que la boîte d'origine
NAME_DIALOG_MAX = 760


def name_dialog_width(widget: Gtk.Widget, text: str) -> int:
    """Largeur de la boîte « Renommer » / « Nouveau dossier » : le nom entier lisible dans le champ, comme la
    bulle de Nautilus (remarque d'un utilisateur : Adw.MessageDialog seul fait ~370 px, un nom long y était
    coupé aux deux bouts). Mesuré dans la police du champ ; marges de la boîte (2 × 24), du champ (2 × 12),
    bouton crayon, plus une marge pour taper."""
    try:
        w = widget.create_pango_layout(text).get_pixel_size()[0]
    except (TypeError, AttributeError):
        w = 8 * len(text)
    return max(NAME_DIALOG_MIN, min(NAME_DIALOG_MAX, w + 150))


def find_editor() -> Optional[str]:
    if settings["text_editor"] and shutil.which(settings["text_editor"].split()[0]):
        return settings["text_editor"]
    for e in EDITORS:
        if shutil.which(e):
            return e
    return None




def _desktop_app_for(command: str):
    """Application installée correspondant à une commande (pour lancer l'éditeur par URI)."""
    if not command:
        return None
    exe = os.path.basename(command.split()[0])
    for app in Gio.AppInfo.get_all():
        if app.get_executable() and os.path.basename(app.get_executable()) == exe:
            return app
    return None
def _case_only(folder: str, text: str, same: Optional[str]) -> bool:
    """Renommer en ne changeant que la casse sur un support insensible à la casse (FAT, exFAT) :
    « Photo.jpg » « existe » parce que c'est le fichier lui-même. Seulement si aucun élément ne porte
    exactement ce nom (sur ext4, « Photo.jpg » et « photo.jpg » peuvent être deux fichiers)."""
    if not same or text.casefold() != same.casefold():
        return False
    try:
        return text not in os.listdir(folder)
    except OSError:
        return False


def _moved_by(job) -> list:
    """(ancien, nouveau) de ce qu'une opération a vraiment déplacé, finie ou arrêtée en route."""
    res = job.result if isinstance(job.result, fileops.Result) else getattr(job, "partial", None)
    return list(res.new_moves) if isinstance(res, fileops.Result) else []


def _replay_moves(job, res, pairs: list, back: bool, guard=lambda: None, replaced=()):
    """Annuler (back) ou rétablir des déplacements [(origine, destination)…], rangés dans l'ordre où ils ont été
    faits : rétablir les refait dans cet ordre, annuler dans l'ordre INVERSE (un élément versé dans un dossier
    déplacé juste avant en ressort d'abord, sinon il partait avec lui). res.new_moves reçoit ceux qui ont vraiment
    été faits, toujours dans l'ordre et le sens d'origine : l'entrée de l'autre pile. Un dossier retiré par une fusion
    (`Place.folder`) est recréé avec ses droits et ses dates, ou retiré de nouveau s'il est vide. Pour chacun, deux
    contrôles SÉPARÉS : l'élément qu'on reprend (`check_ours`) et le dossier où on le remet (`remake_home`) — remplacé
    par un autre depuis, rien n'y est versé. replaced (annuler) : ce que l'opération avait remplacé
    (`Result.replaced`). « Annuler » en route : ce qui n'est pas encore fait reste dans res.left et res.replaced."""
    if any("://" in place for pair in pairs for place in pair):       # Google Drive, admin://…
        return gioops.replay(job, res, pairs, back)
    folders = [p for p in pairs if getattr(p[0], "folder", None)]
    items = [p for p in pairs if not getattr(p[0], "folder", None)]
    made, again, barred = [], [], set()
    waiting = {} if back else {str(src): (src, dst) for src, dst in folders}
    homes: dict = {}
    full: set = set()                # annuler : dossiers d'arrivée où quelque chose est resté
    thrown = {str(place): (place, uri) for place, uri in replaced}
    infos = fileops.look_in_trash(uri for _place, uri in thrown.values() if uri)
    todo = {id(pair): pair for pair in pairs}
    res.back = back

    def refuse(src, where, e):
        barred.add(str(src))
        res.errors.append((where, e.strerror or str(e)))

    def parents(path) -> list:
        out = []
        while path not in ("/", "//", ""):
            path = os.path.dirname(path)
            out.append(path)
        return out

    def is_barred(path) -> bool:
        return bool(barred) and any(p in barred for p in parents(path))

    def enter(path):
        """Rétablir : avant de vider un dossier (au premier élément, ou à la fin s'il est vide), vérifier la paire.
        Pas plus tôt : son dossier d'arrivée peut être un élément déplacé juste avant."""
        for p in reversed([path] + parents(path)):       # le plus haut d'abord
            if p not in waiting:
                continue
            src, dst = waiting.pop(p)
            if is_barred(src):
                continue
            try:
                fileops.check_folder(src)
                fileops.check_folder(dst)
                now = fileops.folder_place(str(src), prefs=True)     # ses droits d'aujourd'hui, avant de le vider
                now.home, now.merged = src.home, src.merged
                again.append((now, dst))
            except OSError as e:
                refuse(src, src if not os.path.isdir(src) else dst, e)

    def put_back(where):
        """L'élément remplacé sort de la corbeille, à sa place. D'un trait : arrêté ici, celui qui l'avait remplacé
        resterait à côté, sous un autre nom."""
        place, uri = thrown[where]
        res.errors += fileops.restore_trashed_uris(Job("", None), {place: uri}, partial_ok=True, settle=False,
                                                   infos=infos).errors
        del thrown[where]
    try:
        for pair in folders if back else ():
            job.check_cancel()
            guard()
            src, dst = todo.pop(id(pair))
            if is_barred(src):
                continue
            try:
                if os.path.lexists(src):
                    raise fileops._foreign()     # recréé par quelqu'un d'autre : ce n'est plus le nôtre
                fileops.remake_home(src)
                os.mkdir(src, 0o700)             # jamais plus ouvert que l'original, même un instant
                now = fileops.placed(str(src), homes)
                now.folder, now.merged, now.prefs, now.marks = src.folder, src.merged, src.prefs, src.marks
                if now.marks and fileops.replaced(dst):
                    # dossier d'arrivée remplacé depuis : son signet et ses réglages sont à lui
                    now.marks = {name: (value, True) for name, (value, _had) in now.marks.items()}
                fileops.renewed(src.ident, src)
                now.ident = src.ident or now.ident
                made.append(now)
                res.created.append(str(src))
                res.new_moves.append((now, dst))
            except OSError as e:
                refuse(src, src, e)
        for i, pair in enumerate(reversed(items) if back else items):
            src, dst = pair
            job.check_cancel()
            guard()
            enter(os.path.dirname(src))
            old, new = (dst, src) if back else (src, dst)
            if not back and getattr(src, "merged", False) and getattr(new, "home", None) and not is_barred(src):
                try:
                    fileops.check_folder(new.home)   # une fusion ne se refait que dans un dossier toujours là
                except OSError as e:
                    refuse(os.path.dirname(src), new.home, e)
            if is_barred(src):
                del todo[id(pair)]
                if os.path.lexists(old):
                    full.update(parents(old))
                continue
            here = str(old)
            try:
                if back and str(old) in full:
                    # le ramener emporterait chez lui un élément qui vient d'ailleurs et n'a pas pu y retourner
                    raise OSError(0, tr("Contient encore un élément qui n'a pas pu revenir : laissé en place"))
                fileops.check_ours(old)
                if back and str(new).startswith(here + "/"):
                    # sorti du dossier dont il a pris la place (« Film.mkv/Film.mkv ») : celui-ci revient d'abord
                    folder, name = os.path.split(here)
                    here = os.path.join(folder, fileops.unique_name(folder, name, os.path.isdir(here)))
                    fileops.move_new(str(old), here)
                    if str(old) in thrown:
                        put_back(str(old))
                fileops.remake_home(new)             # vérifié, et recréé s'il a été vidé puis retiré
                if os.path.lexists(new):
                    raise OSError(17, tr("« {0} » existe déjà").format(os.path.basename(new)))
                left = fileops.vacant(str(old), homes)
                # jamais par-dessus un élément arrivé entre-temps
                step, back_as = job.part(i / len(items), 1 / len(items)), getattr(old, "back", None)
                way = fileops.move_new(here, str(new), step, back_as, res.aside)
                del todo[id(pair)]
                with contextlib.suppress(OSError):      # dossier créé là-bas, resté : un lien n'avait pas pu l'y suivre
                    folder = os.path.dirname(here)
                    while folder in (back_as or ()):
                        fsinfo.rmdir(folder)
                        folder = os.path.dirname(folder)
                now = fileops.placed(str(new), homes)
                now.back = way
                res.created.append(now)
                res.moved.append((str(old), now))
                if back:
                    now.merged = getattr(src, "merged", False)
                    res.new_moves.insert(len(made), (now, left))
                    if str(old) in thrown:
                        put_back(str(old))   # tout de suite : un élément qui en venait doit y retourner, ou en repartir
                else:
                    left.merged = getattr(src, "merged", False)
                    res.new_moves.append((left, now))
            except OSError as e:
                todo.pop(id(pair), None)
                res.errors.append((old, e.strerror or str(e)))
                if here != old:                      # mis de côté pour rien : il reprend sa place, si elle est libre
                    with contextlib.suppress(OSError):
                        fileops._rename_new(here, str(old))
                if os.path.lexists(old):
                    full.update(parents(old))
        for path in sorted(waiting):
            enter(path)
        for src, dst in reversed(again):
            try:
                fsinfo.rmdir(src)                    # pas vide : quelque chose y est resté, il reste aussi
            except OSError:
                continue
            fileops.retired(src.ident)
            fileops.folder_prefs.removed(src)
            res.created.append(str(dst))
            res.new_moves.insert(0, (src, dst))
        todo.clear()
        if replaced:
            guard()
            for where in list(thrown):               # le nouveau n'a pas pu partir : « nom (2) », à côté
                job.check_cancel()
                put_back(where)
    finally:
        fileops.find_aside(job, res)
        res.left, res.replaced = list(todo.values()), list(thrown.values())
        if replaced:
            trashwatch.settle()
            fileops.folder_prefs.settle()
        for src in reversed(made):
            fileops.restore_folder(src)


def _rename_to(now: str, then: str) -> str:
    """Rend à un élément le nom qu'il a en then (annuler, rétablir un renommage) ; renvoie sa place. Sans jamais
    écraser un élément créé entre-temps sous ce nom."""
    if "://" in now:
        return gioops.spot(gioops.rename(now, then.title), then.title)
    fileops.check_ours(now)
    fileops.rename(now, os.path.basename(then))
    return fileops.placed(str(then))


def _away(path: str) -> bool:
    """Ailleurs que sur un disque d'ici : téléphone, partage réseau, Google Drive, admin://… Une question peut y attendre
    longtemps (un téléphone ne répond à rien tant qu'un envoi n'est pas fini) : jamais depuis le fil principal."""
    return "://" in path or fsinfo.is_network(path)


# genres de l'historique dont l'annulation met à la corbeille ce qui a été posé (`FileActions._undo_made`)
MADE = ("copy", "create", "extract", "compress", "edit", "restore")
# genres dont l'annulation remet une version gardée (`FileActions._keep_steps`) ; « kept » : F8, Annoter, liste de lecture
# complétée ; « chmod » : les permissions d'avant
KEPT = ("tags", "photo-meta", "kept", "chmod")


def _trash_ours(job, paths: list):
    """À la corbeille, sauf ce qui n'est plus l'élément posé par l'opération."""
    kept = fileops.Result("trash")
    mine = fileops.only_ours(paths, kept)
    res = fileops.trash(job, mine) if mine else kept
    if res is not kept:
        res.errors = kept.errors + res.errors
    return res


def admin_uri(path: str) -> str:
    """admin:// d'un chemin, ÉCHAPPÉ comme une URI (comme Nautilus) : collé tel quel, « # », « ? » et « %41 »
    étaient lus par GVfs comme fragment, requête, caractère codé — « Wi-Fi #2.nmconnection » ouvrait (et
    l'éditeur enregistrait en root) « Wi-Fi » (audit 2026)."""
    return "admin://" + Gio.File.new_for_path(path).get_uri()[len("file://"):]


def common_folder_name(recs: list) -> str:
    """Préfixe commun d'au moins 4 caractères des éléments choisis (sans extension pour les fichiers),
    proposé comme nom de dossier initial à la manière de Nautilus 46."""
    if len(recs) < 2:
        return ""
    stems = [shown(r.name) if r.is_dir else (fileops.split_ext(shown(r.name))[0] or shown(r.name))
             for r in recs]
    prefix = os.path.commonprefix(stems).rstrip(" ._-([{").strip()
    return prefix if len(prefix) >= 4 and not fileops.valid_name(prefix) else ""


def _prune_empty_folder(created_dir: str, dst_paths: list[str]) -> bool:
    """Retire created_dir (et ses sous-dossiers devenus vides) par os.rmdir uniquement : si un autre
    fichier a été ajouté dedans entre-temps, ENOTEMPTY préserve le dossier et son contenu."""
    root = os.path.abspath(created_dir)
    prefix = root.rstrip("/") + "/"
    nested = sorted({os.path.abspath(os.path.dirname(p)) for p in dst_paths}, key=len, reverse=True)
    for d in nested:
        while d != root and d.startswith(prefix):
            try:
                fsinfo.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)
    try:
        fsinfo.rmdir(root)
        return True
    except OSError:
        return False


class FileActions:
    """Mélangé à MainWindow."""
    _last_job: Optional[Job] = None
    _replays: tuple = ()        # (Ctrl+Z ou Ctrl+Maj+Z en cours, l'opération qui serait annulée ensuite) : `_replaying`

    def setup_file_actions(self):
        acts = {
            "open": self.open_selected, "open-default": self.open_default, "open-with": self.open_with_dialog,
            "open-tab": self.open_in_tab, "open-other": self.open_in_other, "open-window": self.open_in_window, "open-location": self.open_item_location,
            "cut": lambda: self.clip(True), "copy": lambda: self.clip(False), "paste": self.paste,
            "paste-into": self.paste_into, "move-to": lambda: self.transfer_to(True),
            "copy-to": lambda: self.transfer_to(False),
            "copy-to-other": lambda: self.to_other(False), "move-to-other": lambda: self.to_other(True),
            "rename": self.rename, "make-link": self.make_link, "trash": self.trash, "delete": self.delete,
            "restore": self.restore, "empty-trash": self.empty_trash,
            "new-folder": self.new_folder, "new-folder-with-selection": self.new_folder_with_selection,
            "new-file": self.new_file_named, "new-empty-file": self.new_file_named,
            "copy-path": self.copy_path, "copy-location": self.copy_location, "bookmark": self.bookmark_toggle,
            "properties": self.properties, "properties-folder": self.properties_folder,
            "terminal": self.terminal_here, "terminal-selected": self.terminal_selected,
            "run-program": self.run_program, "email": self.email, "moly-scan": self.moly_scan,
            "ithaca-enqueue": lambda: self.enqueue_in("ithaca", "ithaca_queue", "Ithaca"),
            "nausicaa-enqueue": lambda: self.enqueue_in("nausicaa", "nausicaa_queue", "Nausicaa"),
            "edit-text": self.edit_text, "undo": self.undo, "redo": self.redo,
            "open-admin": self.open_admin, "open-admin-folder": self.open_admin_folder,
            "folder-restore": self.folder_restore, "browse-archive": self.browse_archive,
            "share-folder": self.share_folder, "star": self.star_selected, "unstar": self.unstar_selected,
        }
        for name, cb in acts.items():
            self._add(name, cb)
        self._add("open-with-app", self.open_with_app, "s")
        self._add("send-to-device", self.send_to_device, "s")
        self._add("new-from-template", self.new_from_template, "s")
        self._add("properties-path", lambda p: self._show_properties([p]), "s")
        self._add("folder-color", self.folder_color, "s")
        self._add("emblem", self.emblem, "s")

    def file_accels(self) -> dict:
        return {
            "win.cut": ["<Ctrl>x"], "win.copy": ["<Ctrl>c"], "win.paste": ["<Ctrl>v"],
            "win.rename": ["F2"], "win.trash": ["Delete", "KP_Delete"], "win.delete": ["<Shift>Delete"],
            "win.new-folder": ["<Ctrl><Shift>n"], "win.properties": ["<Ctrl>i", "<Alt>Return"],
            "win.copy-path": ["<Ctrl><Shift>c"], "win.bookmark": ["<Ctrl>d"], "win.make-link": ["<Ctrl>m"],
            "win.open-tab": ["<Ctrl>Return"], "win.undo": ["<Ctrl>z"], "win.redo": ["<Ctrl><Shift>z"],
            "win.copy-to-other": ["F6"], "win.move-to-other": ["<Shift>F6"],
            "win.terminal": ["<Ctrl><Alt>t"],
        }

    # ------------------------------------------------------------------
    # Ouvrir
    # ------------------------------------------------------------------
    def _sel(self):
        return self.pane.selected_recs() if self.pane else []

    def _sel_paths(self):
        return [r.path for r in self._sel() if r.path]

    def _gio_dir(self) -> str:
        """Emplacement GVfs sans chemin local (admin://…) : les opérations passent par GIO."""
        p = self.pane
        return p.location if p is not None and p.mode == "remote" and not p.current_dir() else ""

    @staticmethod
    def _names(pane) -> set:
        """Noms déjà pris dans un dossier sans chemin local : Google Drive accepte deux éléments du même titre."""
        return {r.name for r in pane.model.all}

    def _names_in(self, folder: str) -> set:
        """Noms d'un dossier de téléphone ou de partage, sans l'interroger : ceux qu'un panneau montre (sinon une lecture,
        0,3 s au plus). Une question par lettre tapée dans « Renommer » figeait la fenêtre jusqu'à la fin de l'envoi en
        cours. L'opération elle-même refuse un nom pris."""
        for p in self.all_panes():
            if p.view_mode == "columns" and p.miller is not None:
                shown_here = [(c.path, c.model) for c in p.miller.columns]
            else:
                shown_here = [(p.current_dir(), p.model)] if p.mode in ("fs", "remote") else []
            for path, model in shown_here:
                if path == folder and not model.loading:
                    return {r.name for r in model.all}
        return set(fsinfo.bounded(os.listdir, folder, default=()))

    def _sel_locs(self) -> list[str]:
        """Sélection en chemins, ou en URI pour les éléments sans chemin local."""
        return [r.path or r.uri for r in self._sel() if r.path or r.uri]

    def _sel_gfiles(self, files_only: bool = True) -> list:
        """Sélection en fichiers GIO : par le chemin, ou par l'URI (admin://, smb://… sans chemin)."""
        out = []
        for r in self._sel():
            if files_only and r.is_dir:
                continue
            if r.path:
                out.append(Gio.File.new_for_path(r.path))
            elif r.uri:
                out.append(Gio.File.new_for_uri(r.get("target_uri") or r.uri))
        return out

    def _launch_app(self, app, files) -> bool:
        from .dialogs import launch_app
        try:
            launch_app(app, files, self.get_display().get_app_launch_context())
            return True
        except GLib.Error as e:
            alert(self, tr("Impossible d'ouvrir"), e.message)
            return False

    def open_selected(self):
        p = self.pane
        sel = self._sel()
        dirs = [r for r in sel if r.is_dir]
        if len(sel) == 1 and dirs:
            r = dirs[0]
            if p.mode == "archive":
                p.open_inner(r.get("inner", r.name))
            else:
                p.open(r.path or r.uri)
            return
        for r in dirs:
            self.new_tab(r.path or r.uri, select=False)
        files = []
        for r in sel:
            if r.is_dir:
                continue
            if p.mode in ("archive", "trash") or (r.path and features.available("archives")
                                                  and formats.looks_like_archive(r.name)):
                self._on_activated(p, r)
            else:
                files.append(r)
        self._open_files(files)

    def _open_files(self, recs: list, activate: bool = True):
        """Plusieurs fichiers : un seul lancement par application par défaut, dans l'ordre des noms
        (6 vidéos → une seule fenêtre de VLC, les 6 dans sa liste de lecture, (1) à (6)).
        activate=False (« Ouvrir avec <application> ») : toujours l'application, même pour une
        archive qu'Odysseus ouvrirait lui-même."""
        if len(recs) == 1 and activate:
            self._on_activated(self.pane, recs[0])
            return
        if activate:                     # programmes de la sélection : lancés, chacun le sien
            for r in [r for r in recs if launches_directly(r)]:
                self.launch_program(r)
                recs = [x for x in recs if x is not r]
        broken = [r for r in recs if r.is_broken_link]
        if broken:                       # comme Nautilus : le lien cassé est signalé, le reste s'ouvre
            self.report_broken_link(broken[0])
            recs = [r for r in recs if not r.is_broken_link]
        gfiles = [Gio.File.new_for_path(r.path) if r.path else Gio.File.new_for_uri(r.get("target_uri") or r.uri)
                  for r in recs if r.path or r.uri]
        for f in launch_defaults(self, gfiles):
            if f.get_path():
                open_with_default(self, f.get_path())
            else:
                self._open_uri(f.get_uri())

    def _on_activated(self, pane, rec):
        if pane.mode == "archive":
            self.preview_archive_item(pane, rec)
            return
        if pane.mode == "trash":
            return
        path = rec.path
        if path is None:
            uri = rec.get("target_uri") or rec.uri
            if uri:
                self._open_uri(uri)
            return
        if rec.is_broken_link:
            self.report_broken_link(rec)
            return
        if features.available("archives") and formats.looks_like_archive(rec.name):
            self.browse_archive_path(path, pane)
            return
        if launches_directly(rec):
            self.launch_program(rec)
            return
        open_with_default(self, path)

    def launch_program(self, rec):
        """Programme lancé comme le fait Nautilus : sans terminal, depuis son dossier, détaché d'Odysseus."""
        try:
            subprocess.Popen([rec.path], cwd=os.path.dirname(rec.path), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            alert(self, tr("Impossible de lancer « {0} »").format(rec.name), e.strerror or str(e))

    def report_broken_link(self, rec):
        """Lien cassé ouvert : comme Nautilus (report_broken_symbolic_link), proposer la corbeille."""
        try:
            target = os.readlink(rec.path)
        except OSError:
            target = ""
        detail = (tr("Impossible d’utiliser ce lien car sa cible « {0} » n’existe pas.").format(target) if target
                  else tr("Impossible d’utiliser ce lien car il ne pointe sur rien."))
        if self.pane.mode == "fs":
            ours = self._as_shown([rec.path])
            alert(self, tr("Le lien « {0} » est cassé. Voulez-vous le mettre à la corbeille ?").format(rec.name),
                  detail, responses=(("cancel", tr("Annuler")), ("trash", tr("Mettre à la corbeille"))),
                  default="cancel", callback=lambda r: r == "trash" and self._trash_paths([rec.path], ours))
        else:
            alert(self, tr("Le lien « {0} » est cassé.").format(rec.name), detail,
                  responses=(("cancel", tr("Annuler")),), default="cancel")

    def open_default(self):
        p = self.pane
        if p.mode == "archive":
            for r in self._sel():
                self.preview_archive_item(p, r, external=True)
            return
        self._open_files([r for r in self._sel() if r.path or r.uri], activate=False)

    def _open_uri(self, uri: str):
        f = Gio.File.new_for_uri(uri)
        if not launch_default(self, f):
            Gtk.FileLauncher.new(f).launch(self, None, None)

    def open_with_app(self, app_id: str):
        app = Gio.DesktopAppInfo.new(app_id) if app_id else None
        files = name_order(self._sel_gfiles())
        if app is not None and files:
            self._launch_app(app, files)

    def open_with_dialog(self):
        sel = [r for r in self._sel() if not r.is_dir]
        files = name_order(self._sel_gfiles())
        if not files:
            return
        from .dialogs import AppChooser
        AppChooser(self, sel[0].content_type, files).present(self)

    def open_in_tab(self):
        for r in self._sel():
            if r.is_dir:
                self.new_tab(r.path or r.uri, select=False)

    def open_in_window(self):
        for r in self._sel():
            if r.is_dir:
                self.open_location(r.path or r.uri, "window")

    def open_in_other(self):
        dirs = [r.path or r.uri for r in self._sel() if r.is_dir and (r.path or r.uri)]
        if dirs:
            self.open_location(dirs[0], "other")

    def open_item_location(self):
        sel = self._sel()
        if sel and sel[0].path:
            self.pane.open(os.path.dirname(sel[0].path), select=[sel[0].name])

    def star_selected(self):
        paths = [r.path for r in self._sel() if r.path and starred.can_star(r.path)]
        if paths and features.enabled("starred"):
            starred.star(paths)

    def unstar_selected(self):
        """« Démarquer », avec la notification de Nautilus et « Annuler » (marquées de nouveau)."""
        paths = [r.path for r in self._sel() if r.path and starred.cached_starred(r.path)]
        if not paths:
            return
        starred.unstar(paths)
        msg = (tr("« {0} » est démarqué").format(os.path.basename(paths[0])) if len(paths) == 1 else
               ntr("{0} fichier démarqué", "{0} fichiers démarqués", len(paths)).format(len(paths)))
        toast(self, msg, tr("Annuler"), lambda: starred.star(paths), timeout=6)

    def share_folder(self):
        """Options de partage (Samba) du dossier sélectionné, comme nautilus-share."""
        sel = self._sel()
        if not features.available("samba_share") or len(sel) != 1 or not sel[0].is_dir or not sel[0].path:
            return
        from .share_dialog import ShareDialog
        ShareDialog(self, sel[0].path).present(self)

    def browse_archive(self):
        sel = self._sel()
        if sel and sel[0].path:
            self.browse_archive_path(sel[0].path)

    def browse_archive_path(self, path: str, pane=None):
        """Parcourir une archive (double-clic, menu, F7) : dans sa propre fenêtre, comme Archive Browser
        (réglage archive_window), sinon dans le panneau."""
        if settings["archive_window"]:
            from .archive_window import open_archive_window
            return open_archive_window(self.get_application(), path, self)
        (pane or self.pane).open_archive(path)
        return None

    # ------------------------------------------------------------------
    # Presse-papiers
    # ------------------------------------------------------------------
    def clip(self, cut: bool):
        paths = self._sel_locs() if self._gio_dir() else self._sel_paths()
        if not paths:
            return
        clipboard.put(self.get_display(), paths, cut)
        n = len(paths)
        toast(self, (ntr("{0} élément coupé", "{0} éléments coupés", n) if cut
                     else ntr("{0} élément copié", "{0} éléments copiés", n)).format(n), timeout=2)

    def paste(self, dest: Optional[str] = None):
        # « remote » avec un chemin FUSE (smb://… ouvert par son URI) : on colle dans ce chemin ; sans
        # chemin (Google Drive, admin://) : par GIO
        dest = dest or (self.pane.current_dir() if self.pane and self.pane.mode in ("fs", "remote") else "") \
            or self._gio_dir()
        if not dest:
            return

        def got(paths, cut):
            if not paths:
                toast(self, tr("Rien à coller"))
                return
            if cut and all(_is_in(p, dest) for p in paths):
                # couper puis coller au même endroit : rien ne bouge, le presse-papiers est gardé
                toast(self, tr("Les éléments sont déjà dans ce dossier"))
                return
            self.run_transfer(paths, dest, move=cut)
            if cut:
                clipboard.state.clear()
                self.get_display().get_clipboard().set_content(None)
        clipboard.read(self.get_display(), got)

    def paste_into(self):
        dirs = [r.path or r.uri for r in self._sel() if r.is_dir and (r.path or r.uri)]
        if dirs:
            self.paste(dirs[0])

    def transfer_to(self, move: bool):
        paths = self._sel_locs()
        if not paths:
            return
        other = self.other_pane()
        initial = other.work_dir() if other else os.path.dirname(paths[0])
        choose_folder(self, tr("Déplacer vers") if move else tr("Copier vers"), initial,
                      lambda d: self.run_transfer(paths, d, move=move), uris=True)

    def to_other(self, move: bool):
        other = self.other_pane()
        paths = self._sel_locs()
        if other is None or not paths:
            return
        dest = other.work_dir()
        if not dest:
            toast(self, tr("L'autre panneau n'affiche pas un dossier"))
            return
        if move:
            n = len(paths)
            name = next(r.name for r in self._sel() if r.path or r.uri)
            alert(self, tr("Déplacer ?"),
                  ntr("Déplacer {name} vers {dst} ?", "Déplacer {n} éléments vers {dst} ?", n).format(
                      name=name, n=n, dst=other.title() if "://" in dest else dest),
                  responses=(("cancel", tr("Annuler")), ("move", tr("Déplacer"))), suggested="move",
                  default="move", callback=lambda r: r == "move" and self.run_transfer(paths, dest, move=True))
        else:
            self.run_transfer(paths, dest, move=False)

    def drop_files(self, paths: list[str], dest: str, action: str):
        """Fichiers déposés sur un dossier, un segment du chemin ou la barre latérale."""
        if dest == "trash:///":
            paths = [p for p in paths if "://" not in p]     # Google Drive : pas notre corbeille
            if paths:
                self._trash_paths(paths)
            return
        if not dest or "://" in dest and not fsinfo.is_gio_only_uri(dest):
            return          # Récents, Favoris, Ce PC, Réseau, admin:/// de la barre de chemin : rien à y déposer
        network = fsinfo.is_network(dest) or any(fsinfo.is_network(p) for p in paths)
        # jamais d'appel système bloquant sur le fil principal. Un NAS qui tarde (ses disques dorment) est attendu par
        # l'opération : ce qu'on y déposait était ignoré, sans un mot
        if "://" not in dest and not fsinfo.is_folder(dest):
            return
        paths = [p for p in paths if p != dest and not _is_in(p, dest) or action == "link"]
        if not paths:
            return
        if "://" in dest or any("://" in p for p in paths):      # Google Drive / OneDrive : pas de liens
            if action != "link":
                self.run_transfer(paths, dest, move=(action == "move"))
            return
        if action == "auto" and network:
            # sous gvfsd-fuse, téléphone et NAS ont le même st_dev : « même disque » = même partage (sans stat)
            key = fsinfo.volume_key(dest + "/")
            action = "move" if all(fsinfo.volume_key(p) == key for p in paths) else "copy"
        elif action == "auto":
            try:
                dev = os.stat(dest).st_dev
                action = "move" if all(os.lstat(p).st_dev == dev for p in paths) else "copy"
            except OSError:
                action = "copy"
        if action == "link":
            self._create_links(paths, dest)
            return
        self.run_transfer(paths, dest, move=(action == "move"))

    # ------------------------------------------------------------------
    # Exécution des opérations
    # ------------------------------------------------------------------
    def _ask_conflict(self, c: fileops.Conflict, parent=None) -> tuple:
        """Appelée depuis le fil de la tâche : affiche la question et attend la réponse. `parent` : la fenêtre
        au-dessus de laquelle la poser (fenêtre d'archive), sinon celle-ci."""
        done = threading.Event()
        answer = {"v": ("cancel", False)}
        # regardés ici, pas dans le fil principal : un NAS muet, un téléphone occupé y figeaient la fenêtre
        c.told = tuple(self._describe_item(path) for path in (c.dst, c.src))
        shown = {}

        def show():
            if done.is_set():                   # tâche annulée avant même l'affichage
                return False
            reply = lambda choice, all_: (answer.__setitem__("v", (choice, all_)), done.set())
            if parent is None:
                shown["d"] = self._conflict_dialog(c, reply)
            else:
                shown["d"] = self._conflict_dialog(c, reply, parent)
            return False

        def close():
            d = shown.get("d")
            if d is not None:
                d.close()                       # réponse « cancel » : la fenêtre de progression se remontre
            return False
        # la tâche qui pose la question (ce fil) : annulée pendant que la boîte est ouverte (Quitter…),
        # elle se termine tout de suite au lieu d'attendre une réponse
        job = next((j for j in list(manager.running) if j._thread is threading.current_thread()), None)
        GLib.idle_add(show)
        while not done.wait(0.25):
            if job is not None and job.cancelled:
                done.set()
                GLib.idle_add(close)
                return ("cancel", False)
        return answer["v"]

    @staticmethod
    def _describe_item(path: str) -> str:
        try:
            s = os.lstat(path)
        except OSError:
            return ""
        size = tr("dossier") if fsinfo.bounded(os.path.isdir, path, timeout=2, default=True) else human_size(s.st_size)
        return f"{size} · {full_date(s.st_mtime)}"

    def _conflict_dialog(self, c: fileops.Conflict, reply, parent=None):
        name = os.path.basename(c.dst)
        existing, new = c.told or (self._describe_item(c.dst), self._describe_item(c.src))
        merge = c.src_is_dir and c.dst_is_dir
        heading = tr("Fusionner le dossier « {0} » ?").format(name) if merge else \
            tr("Remplacer le dossier « {0} » ?").format(name) if c.dst_is_dir else \
            tr("Remplacer « {0} » ?").format(name)
        # le nom du dossier, comme Nautilus : un chemin complet d'un seul tenant ne passe pas à la ligne et
        # faisait déborder la fenêtre (titre et boutons coupés, vu chez Tof)
        folder = os.path.basename(os.path.dirname(c.dst).rstrip("/")) or os.path.dirname(c.dst)
        body = (tr("Un élément du même nom existe déjà dans « {0} ».").format(folder) + "\n\n" +
                tr("Existant : {0}").format(existing) + "\n" + tr("Nouveau : {0}").format(new))
        if c.dst_is_dir and not merge:
            body += "\n\n" + tr("Le remplacement va effacer tous les fichiers dans ce dossier.")
        if c.again:
            # Traducteurs : des deux éléments du même nom que montre la question « Remplacer ? » (l'existant, le nouveau)
            body = tr("L'un des deux a changé depuis la question précédente.") + "\n\n" + body
        d = AlertDialog.new(heading, body)
        check = Gtk.CheckButton(label=tr("Appliquer à tous les conflits"))
        d.set_extra_child(check)
        d.add_response("cancel", tr("Annuler"))
        d.add_response("skip", tr("Ignorer"))
        d.add_response("rename", tr("Garder les deux"))
        d.add_response("merge" if merge else "replace", tr("Fusionner") if merge else tr("Remplacer"))
        d.set_response_appearance("merge" if merge else "replace",
                                  Adw.ResponseAppearance.SUGGESTED if merge else Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_close_response("cancel")
        d.set_default_response("rename")
        pw = self.progress_window
        if pw is not None:
            pw.question_opened()

        def answered(_d, r):
            if pw is not None:
                pw.question_closed()
            reply(r, check.get_active())
        d.connect("response", answered)
        d.present(parent if parent is not None and parent.get_visible() else self)
        return d

    def _watch_progress(self, job: Job):
        job.file_operation = True
        if features.enabled("progress_window"):
            if self.progress_window is None:
                self.progress_window = ProgressWindow(self)
            self.progress_window.watch(job, float(settings["progress_window_delay"]))

    def live(self):
        """Cette fenêtre, ou une autre si elle a été fermée : F8 et les Propriétés, pas modales, lui survivent."""
        if not getattr(self, "_torn_down", False):
            return self
        app = Gio.Application.get_default()
        return app._window() or app._new_window(startup=False)

    def _run(self, title: str, func, refresh_dir: Optional[str] = None, on_done=None, undo=None,
             on_failure=None):
        def done(job):
            if aside := getattr(job.result if job.state == "done" else job.partial, "aside", None):
                self._let_go_later(aside)
            self._refresh_devices()      # même annulée ou en erreur : une partie a peut-être changé
            self.sidebar.refresh_trash_count()     # corbeille d'un disque créée à l'instant (« Remplacer » compris)
            if job.state != "done" and isinstance(job.partial, fileops.Result):
                # « Annuler » pendant l'opération, clé débranchée : ce qui a déjà été fait reste annulable par Ctrl+Z
                # (avant : aucune entrée, et Ctrl+Z défaisait l'opération d'AVANT)
                entry = undo(job.partial) if undo is not None else None
                if entry:
                    self._push_undo(entry)
                if job.partial.kind in ("move", "rename"):      # signets, réglages : ce qui est parti est suivi
                    self._update_searches(job.partial)
                    self._follow_moves(job.partial, job.started)
                if job.partial.errors and job.state == "cancelled":     # copie entamée qui n'a pas pu être retirée…
                    self._show_errors(job.title, job.partial.errors, tr("{0} : annulé").format(job.title))
            if job.state == "done":
                res = job.result
                pushed = False
                entry = None
                if undo is not None and isinstance(res, fileops.Result):
                    entry = undo(res)
                    if entry:
                        self._push_undo(entry)
                        pushed = True
                if isinstance(res, fileops.Result):
                    msg = fileops.describe_result(res)
                    if res.errors:
                        msg += " — " + ntr("{0} erreur", "{0} erreurs", len(res.errors)).format(len(res.errors))
                    if res.errors or res.liar:
                        self._show_errors(job.title, res.errors, liar=res.liar)
                    # « Annuler » seulement si une entrée vient d'être posée : sinon il annulerait
                    # l'opération d'avant (étiquettes toutes en échec, sauvegarde impossible…)
                    if res.kind in ("trash", "move", "rename", "tags", "photo", "chmod") and pushed:
                        toast(self, msg, tr("Annuler"), lambda e=entry: self._undo_entry(e), timeout=6)
                    elif res.kind not in ("copy", "move", "create"):
                        toast(self, msg)
                    self._select_created(res)
                    self._update_searches(res)
                    if res.kind in ("move", "rename"):
                        self._follow_moves(res, job.started)
                if on_done:
                    on_done(job)
            else:
                if on_failure:
                    on_failure(job)
                finished_toast(self, job, "")

        def finished(job):
            try:
                done(job)
            finally:
                job.closed = True
                self._update_undo_actions()

        def marked(j):
            # l'identité de ce qui vient d'être posé, pour l'annulation, lue dans le fil de l'opération
            res = None
            try:
                res = func(j)
                return res
            finally:
                fileops.mark_places(res if res is not None else getattr(j, "partial", None))
                fileops.find_thrown(j)
        self._last_job = job = manager.submit(title, marked, finished)
        self._watch_progress(job)
        return job

    def _let_go_later(self, aside: list):
        """Déplacés vers un NAS de la barre latérale : dans deux minutes, leurs originaux quittent la corbeille, s'il a toujours
        les copies (`fileops.let_go`), même rangées ailleurs par nous entre-temps. Toutes les fenêtres fermées, Odysseus reste
        jusque-là ; la session aussi fermée, les originaux restent à la corbeille."""
        app, copies = Gio.Application.get_default(), [c for *_who, c in aside]
        app.hold()
        folder_prefs.followed.append(copies)

        def start() -> bool:
            folder_prefs.followed[:] = [c for c in folder_prefs.followed if c is not copies]
            threading.Thread(target=work, daemon=True).start()
            return False

        def work():
            lost = [place for place, *_rest in aside]
            try:
                lost = fileops.let_go(Job("", None), aside)
            finally:
                GLib.idle_add(told, lost)

        def told(lost) -> bool:
            n = len(lost)
            if lost:
                # Traducteurs : fichiers et dossiers déplacés vers un NAS, qui a peut-être perdu le courant juste après
                alert(self.live(), ntr("Votre original est resté à la corbeille", "Vos originaux sont restés à la corbeille", n),
                      ntr("Le serveur n'en a pas la copie exacte (il a redémarré, n'est plus connecté, ou l'un des deux a changé "
                          "depuis), ou un programme l'a encore ouvert.",
                          "Le serveur n'en a pas les copies exactes (il a redémarré, n'est plus connecté, ou des fichiers ont "
                          "changé depuis), ou un programme les a encore ouverts.", n) + "\n\n" + describe_paths(lost))
            app.release()
            return False
        GLib.timeout_add_seconds(fileops.ASIDE_S, start)

    def run_tool(self, kind: str, title: str, func, done, watch: bool = True) -> Job:
        """Un outil (archive, PDF, son, liste de lecture, F8) : ce qu'il laisse (`fileops.trail`), arrêté en route ou en
        échec compris, s'annule par Ctrl+Z. Avant, c'est l'opération d'AVANT qui était défaite, sans un mot."""
        def work(job):
            left = fileops.trail(job)
            try:
                result = func(job)
                fileops.landed(left, job)
                if said := fileops.away(left.new_items, job):
                    left.errors = [(p, said) for p in left.new_items]
                fileops.leave(job)
                return result
            finally:
                fileops.find_thrown(job)

        def finished(job):
            left = fileops.trail(job)
            entry = (kind, left.kept) if kind in KEPT else \
                (kind, left.new_items, left.replaced, left.new_moves, left.thrown)
            if any(entry[1:]):
                job.entry = entry
                self._push_undo(entry)
                self._warn_no_undo(job)
            self._refresh_devices()
            self.sidebar.refresh_trash_count()
            done(job)
            if left.liar or left.errors:
                self._show_errors(job.title, left.errors, liar=left.liar)
        job = manager.submit(title, work, finished)
        if watch:
            self._watch_progress(job)
        return job

    def _warn_no_undo(self, job):
        """Fichiers modifiés sans possibilité d'annuler (trop gros pour être gardés, sur un autre disque) :
        on le dit, plutôt que de le découvrir au Ctrl+Z."""
        n = getattr(job.result, "no_undo", 0) or sum(not step[1] for step in fileops.trail(job).kept)
        if n:
            alert(self, tr("Annulation impossible"),
                  ntr("{0} fichier a été modifié sans pouvoir être gardé pour Ctrl+Z (trop volumineux, sur un "
                      "autre disque que le dossier personnel).",
                      "{0} fichiers ont été modifiés sans pouvoir être gardés pour Ctrl+Z (trop volumineux, sur un "
                      "autre disque que le dossier personnel).", n).format(n))

    def _make_away(self, title: str, call, old: str = ""):
        """Créer, ou renommer old, ailleurs que sur un disque d'ici (`_away`) ; call() rend la place obtenue. Dans un
        fil : la fenêtre se figeait tant que le support n'avait pas répondu."""
        def work(job):
            try:
                place = call()
            except GLib.Error as e:
                raise ToolError(fileops.why(e)) from None
            # partial : fait quand même si « Annuler » est arrivé pendant l'attente — Ctrl+Z doit défaire CECI
            job.partial = (fileops.Result("rename", moved=[(old, place)]) if old else
                           fileops.Result("create", created=[place]))
            return job.partial

        def select(job):
            place = job.result.moved[0][1] if old else job.result.created[0]
            if place.startswith("/"):
                self._select_in_folder(os.path.dirname(place), [os.path.basename(place)])
        self._run(title, work, undo=lambda r: ("rename", *r.moved[0]) if old else ("create", list(r.created)),
                  on_done=select)

    def _show_errors(self, title, errors, heading="", liar=""):
        text = "\n".join(f"{item_name(p)} : {m}" for p, m in errors[:15])
        if liar:                                 # clé, disque USB : fausse, ou en fin de vie
            heading = tr("« {0} » ne garde pas ce qu'on lui confie").format(liar)
            text = tr("Odysseus a relu ce qu'il venait d'y écrire : ce n'est plus la même chose. Ce support est défectueux, "
                      "ou plus petit que ce qu'il annonce : ne lui confiez plus rien, et vérifiez ce qu'il contenait déjà. "
                      "Vos originaux sont tous restés à leur place.") + ("\n\n" + text if text else "")
        if len(errors) > 15:
            text += "\n" + ntr("… et {0} autre", "… et {0} autres", len(errors) - 15).format(len(errors) - 15)
        alert(self.live(), heading or tr("{0} : certains éléments n'ont pas pu être traités").format(title), text)

    def _follow_moves(self, res: fileops.Result, since: float = float("inf")):
        folders = [(s, d) for s, d in res.new_moves if getattr(s, "folder", None)]
        if res.back:
            folder_prefs.unmerge(folders)
        else:
            folder_prefs.merge(folders, res.moved)
        folder_prefs.follow(list(res.moved))        # tri, colonnes, vue : avant de rouvrir le dossier
        if res.moved and starred.available():
            starred.moved(list(res.moved))          # comme Nautilus : l'étoile suit l'élément
        # Chaque destination est finale. Chercher une seule fois depuis le dossier
        # affiché, puis ses parents, sinon un échange A ↔ B fait suivre les deux noms.
        moves = {src.rstrip("/"): dst for src, dst in res.moved}
        for pane in self.all_panes():
            if pane.mode != "fs" or not pane.location:
                continue
            place = pane.place_since(since)
            src = place.rstrip("/")
            while src:
                if src in moves:
                    dst = moves[src]
                    # Aucun stat sur un partage réseau depuis le fil principal.
                    if fsinfo.is_network(dst) or "://" in dst or os.path.isdir(dst):
                        pane.follow_move(src, dst, place)
                    break
                src = os.path.dirname(src).rstrip("/")

    def _update_searches(self, res=None, gone=(), moved=()):
        """Résultats de recherche de toutes les fenêtres : ce qui vient d'être jeté / supprimé / déplacé."""
        if res is not None:
            gone = list(res.trashed) + (list(res.created) if res.kind == "delete" else [])
            moved = list(res.moved)
        if not gone and not moved:
            return
        app = self.get_application() if hasattr(self, "get_application") else None
        app = app or Gio.Application.get_default()
        windows = [w for w in app.get_windows() if hasattr(w, "all_panes")] if app is not None else [self]
        for w in windows:
            if getattr(w, "_torn_down", False):
                continue
            for p in w.all_panes():
                if p.mode == "search":
                    p.model.static_follow(gone, moved)

    def _follow_rename(self, old: str, new: str):
        """Annuler / rétablir un renommage de dossier : les panneaux ouverts dedans le suivent."""
        folder_prefs.follow([(old, new)])
        if starred.available():
            starred.moved([(old, new)])
        if _away(new) or os.path.isdir(new):
            for p in self.all_panes():
                p.follow_move(old, new)

    def _select_created(self, res: fileops.Result):
        if not res.created or res.kind in ("trash", "delete"):
            return
        folder = os.path.dirname(res.created[0])
        for p in self.all_panes():
            if p.mode == "fs" and p.location == folder:
                p.select_soon([os.path.basename(c) for c in res.created if os.path.dirname(c) == folder], 400)

    def _select_in_folder(self, folder: str, names: list[str]):
        if not folder or not names:
            return
        for p in self.all_panes():
            if p.mode in ("fs", "remote") and p.current_dir() == folder:
                p.select_soon(list(names))

    def run_transfer(self, paths: list[str], dest: str, move: bool = False):
        """Copie ou déplace vers dest : chemins ou URI. Dès qu'il y a une URI (Google Drive, admin://…), par GIO :
        jamais d'écrasement, « (copie) » en cas de doublon."""
        paths = [fsinfo.by_uri(p) for p in paths]
        if fsinfo.is_gio_only(dest + "/"):
            dest = fsinfo.by_uri(dest + "/")
        n = len(paths)
        title = (ntr("Déplacement de {0} élément", "Déplacement de {0} éléments", n) if move else
                 ntr("Copie de {0} élément", "Copie de {0} éléments", n)).format(n)
        # Google Drive : l'adresse n'a que des identifiants, le vrai nom est connu ou demandé (0,3 s au plus)
        name = fsinfo.bounded(scanner.ask_name, dest, default="") if "://" in dest else \
            os.path.basename(dest.rstrip("/")) or dest
        if name:
            title += " → " + name
        # seulement ce qui a été créé / déplacé : dans un dossier fusionné, pas ce qu'il contenait déjà
        # un déplacement ne s'annule pas comme une copie (corbeille) : ses fichiers n'existent plus
        # qu'à la destination ; sauf si aucun original n'a pu partir (dossier en lecture seule, support plein)
        # 3e élément : éléments remplacés (à la corbeille), remis à leur place par l'annulation
        def undo(r):
            moved = move and bool(r.new_moves or not r.new_items)
            made = r.new_moves if moved else r.new_items
            return ("move" if moved else "copy", list(made), list(r.replaced)) if made or r.replaced else None
        if "://" in dest or any("://" in p for p in paths):
            self._run(title, lambda j: gioops.transfer(j, paths, dest, move=move), undo=undo)
            return
        self._run(title, lambda j: fileops.transfer(j, paths, dest, self._ask_conflict, move=move), dest,
                  undo=undo)

    # ------------------------------------------------------------------
    # Renommer, créer
    # ------------------------------------------------------------------
    def ask_name(self, heading: str, initial: str, action: str, callback, folder: str = "",
                 select_stem: bool = True, current: str = "", taken: Optional[set] = None,
                 parent: Optional[Gtk.Window] = None, title_of: str = ""):
        """Saisie d'un nom avec vérification immédiate (vide, « / », déjà existant). parent : fenêtre
        sur laquelle poser la question (la fenêtre d'archive), sinon celle-ci. title_of : chemin d'une vidéo / d'un
        morceau — son titre enregistré, lu dans un fil, est proposé (« Utiliser le titre : « X » », demande de Tof :
        F2 sur UN fichier n'avait pas la balise [Titre] du renommage multiple)."""
        if folder and _away(folder):
            taken, folder = self._names_in(folder), ""
        row = Adw.EntryRow(title=tr("Nom"), text=shown(initial))
        box = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        box.append(row)
        msg = Gtk.Label(xalign=0, css_classes=["error", "caption"], margin_top=6, visible=False, wrap=True)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        col.append(box)
        col.append(msg)
        # vrai bouton (fond du thème, icône) : plat, on ne le voyait qu'au survol (retour de Tof)
        use_title = Gtk.Button(halign=Gtk.Align.START, margin_top=8, visible=False)
        use_title.set_child(Adw.ButtonContent(icon_name="insert-text-symbolic"))
        col.append(use_title)
        d = AlertDialog.new(heading, None)
        d.add_response("cancel", tr("Annuler"))
        d.add_response("ok", action)
        d.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("ok")
        d.set_close_response("cancel")
        d.set_extra_child(col)
        d.set_default_size(name_dialog_width(row, shown(initial)), -1)

        # nom non UTF-8 : le champ montre « caf�.txt » ; inchangé, il ne doit pas renommer le fichier
        same = shown(current) if current else None

        def problem(text: str) -> str:
            err = fileops.valid_name(text)
            if err:
                return err
            if folder and text != same and os.path.lexists(os.path.join(folder, text)) \
                    and not _case_only(folder, text, same):
                return tr("« {0} » existe déjà").format(text)
            if taken is not None and text != same and text in taken:      # archive, téléphone, partage, Drive
                return tr("« {0} » existe déjà").format(text)
            return ""

        def check(*_):
            err = problem(row.get_text())
            msg.set_text(err)
            msg.set_visible(bool(err) and bool(row.get_text()))
            d.set_response_enabled("ok", not err)
        row.connect("changed", check)
        state = {"done": False}

        def finish(ok):
            if state["done"]:
                return
            if ok and problem(row.get_text()):
                return
            state["done"] = True
            if ok and row.get_text() != same:
                callback(row.get_text())

        def activated(*_):
            if not problem(row.get_text()):
                finish(True)
                d.close()
        row.connect("entry-activated", activated)
        d.connect("response", lambda _d, r: finish(r == "ok"))
        check()
        d.present(parent or self)

        def focus():
            row.grab_focus()
            if select_stem and initial:
                stem, _ext = fileops.split_ext(initial)
                row.select_region(0, len(stem))
            return False
        GLib.idle_add(focus)
        if title_of:
            self._offer_title(title_of, initial, row, use_title, state)

    def _offer_title(self, path: str, initial: str, row, button, state):
        """Titre enregistré d'une vidéo / d'un morceau (ffprobe, dans un fil ; titres de rippeurs écartés) proposé
        sous le champ du nom : un clic le met, extension gardée. Lu dans un fil (ffprobe borné à 10 s : un NAS
        lent ne fige rien)."""
        from ..backend import media
        if not media.is_media(os.path.basename(path)):
            return
        if fsinfo.is_gvfs_device(path):
            # téléphone / appareil photo : une seule demande à la fois, ffprobe y passerait devant le renommage
            return
        self._title_offer = (row, button)                # pour les tests

        def work():
            title = batchrename.read_metadata(path).get("title") or ""
            GLib.idle_add(show, title)

        def show(title):
            name = " ".join(str(title).replace("/", "-").split())
            ext = fileops.split_ext(initial)[1]
            if not name or state["done"] or name + ext == initial:
                return False
            button.get_child().set_label(tr("Utiliser le titre : « {0} »").format(name))
            button.set_tooltip_text(name + ext)
            button.connect("clicked", lambda *_: (row.set_text(name + ext), row.grab_focus(),
                                                  row.set_position(-1)))
            button.set_visible(True)
            return False
        threading.Thread(target=work, daemon=True).start()

    def rename(self):
        p = self.pane
        sel = self._sel()
        if len(sel) > 1 and all(r.path for r in sel):
            self.batch_rename(sel)
            return
        if len(sel) != 1:
            return
        rec = sel[0]
        if p.mode == "archive":
            self.rename_in_archive(p, rec)
            return
        if not rec.path:
            if rec.uri and p.mode == "remote":
                def apply_gio(new):
                    self._make_away(tr("Renommage"), lambda: gioops.spot(gioops.rename(rec.uri, new), new),
                                    gioops.spot(rec.uri, rec.name))
                self.ask_name(tr("Renommer"), rec.name, tr("Renommer"), apply_gio, select_stem=not rec.is_dir,
                              current=rec.name, taken=self._names(p))
            return
        folder = os.path.dirname(rec.path)

        def apply(new):
            if _away(folder):
                self._make_away(tr("Renommage"), lambda: fileops.rename(rec.path, new), rec.path)
                return
            try:
                target = fileops.rename(rec.path, new)
            except (OSError, Exception) as e:  # noqa: BLE001
                alert(self, tr("Renommage impossible"), getattr(e, "strerror", None) or str(e))
                return
            self._push_undo(("rename", rec.path, fileops.placed(target)))
            folder_prefs.follow([(rec.path, target)])
            self._update_searches(moved=[(rec.path, target)])
            if starred.available():
                starred.moved([(rec.path, target)])
            if rec.is_dir:
                for other in self.all_panes():           # panneaux ouverts dans ce dossier : suivre
                    other.follow_move(rec.path, target)
            p.select_soon([new])
        self.ask_name(tr("Renommer"), rec.name, tr("Renommer"), apply, folder, select_stem=not rec.is_dir,
                      current=rec.name, title_of="" if rec.is_dir else rec.path)

    def batch_rename(self, sel):
        """Plusieurs éléments : le dialogue « Renommer » de Nautilus (modèle, rechercher / remplacer)."""
        items, known = [], {}
        for r in sel:
            folder = os.path.dirname(r.path)
            if _away(folder):
                mtime = r.mtime
                if folder not in known:
                    known[folder] = self._names_in(folder)
            else:
                try:
                    mtime = os.lstat(r.path).st_mtime
                except OSError:
                    mtime = 0.0
            items.append(batchrename.Item(r.path, is_dir=r.is_dir, mtime=mtime))

        def apply(pairs):
            def work(j):
                res = fileops.Result("rename")
                done, errors = batchrename.apply(pairs, lambda n, total: j.progress(n / max(1, total)),
                                                 cancelled=lambda: j.cancelled)
                res.moved = done
                res.created = [new for _old, new in done]
                res.errors = errors
                j.partial = res
                return res
            self._run(tr("Renommage"), work,
                      undo=lambda r: ("batch-rename", list(r.moved)) if r.moved else None)
        BatchRenameDialog(self, items, apply, known).present()

    def _refresh_devices(self):
        """Après nos propres opérations, les dossiers que personne ne surveille pour nous sont relus, dans TOUTES
        les fenêtres (copie d'une fenêtre vers une autre) : téléphone / appareil photo (pas de surveillance, voir
        DirModel.load), partage réseau et smb://… (retour d'un utilisateur : photo copiée sur le NAS absente,
        photo supprimée encore là, jusqu'à F5 — inotify ne voit rien de ce que GIO fait sur le partage, et GVfs
        n'a pas de surveillance pour smb). Relecture discrète : défilement et sélection gardés."""
        app = self.get_application() if hasattr(self, "get_application") else None
        if app is None and hasattr(self, "get_application"):
            # fenêtre fermée pendant l'opération (elle n'a plus d'application) : les AUTRES fenêtres doivent quand
            # même voir le résultat (audit 2026)
            app = Gio.Application.get_default()
        windows = [w for w in app.get_windows() if hasattr(w, "all_panes")] if app is not None else [self]
        for w in windows:
            if getattr(w, "_torn_down", False):
                continue
            for p in w.all_panes():
                if not p.location:
                    continue
                if p.mode == "fs" and not fsinfo.is_network(p.location):
                    continue
                if p.mode == "fs" and p.model._monitor is not None and not fsinfo.is_gvfs(p.location + "/"):
                    continue        # cifs / nfs / sshfs du noyau : inotify voit nos propres opérations
                if p.mode not in ("fs", "remote"):
                    continue
                if p.miller is not None and p.view_mode == "columns":
                    p.refresh()
                else:
                    p.model.refresh_quiet()     # téléphone compris : sans tout recharger (une demande à la fois)

    def new_folder(self):
        p = self.pane
        if p.mode == "archive":
            self.new_folder_in_archive(p)
            return
        folder = p.current_dir()
        where = folder or self._gio_dir()
        if where and _away(where):
            create = fileops.make_folder if folder else gioops.make_folder
            taken = self._names_in(folder) if folder else self._names(p)
            self.ask_name(tr("Nouveau dossier"), fileops.unique_name("", tr("Nouveau dossier"), True, taken=taken),
                          tr("Créer"), lambda name: self._make_away(tr("Nouveau dossier"), lambda: create(where, name)),
                          select_stem=False, taken=taken)
            return
        if not folder:
            return

        def make(name):
            try:
                path = fileops.make_folder(folder, name)
            except Exception as e:  # noqa: BLE001
                alert(self, tr("Création impossible"), getattr(e, "strerror", None) or str(e))
                return
            self._push_undo(("create", [fileops.placed(path)]))
            p.select_soon([name])
        self.ask_name(tr("Nouveau dossier"), fileops.unique_name(folder, tr("Nouveau dossier"), True),
                      tr("Créer"), make, folder, select_stem=False)

    def new_folder_with_selection(self):
        """« Nouveau dossier contenant la sélection » de Nautilus 46 : crée le dossier puis y déplace
        la sélection par fileops.transfer, avec une seule entrée Ctrl+Z qui défait le tout."""
        p = self.pane
        if p is None or p.mode not in ("fs", "remote"):
            return
        folder = p.current_dir()
        sel = self._sel()
        if not folder or len(sel) <= 1 or not all(r.path for r in sel):
            return
        paths = [r.path for r in sel]
        base = common_folder_name(sel) or tr("Nouveau dossier")
        initial = fileops.unique_name(folder, base, True, taken=self._names_in(folder) if _away(folder) else None)

        def make(name):
            dest = ""

            def create():
                nonlocal dest
                dest = fileops.placed(fileops.make_folder(folder, name))
            if not _away(folder):              # ailleurs : dans le fil de l'opération
                try:
                    create()
                except (OSError, ToolError) as e:
                    alert(self, tr("Création impossible"), getattr(e, "strerror", None) or str(e))
                    return
            n = len(paths)
            title = (ntr("Déplacement de {0} élément", "Déplacement de {0} éléments", n).format(n)
                     + " → " + name)

            def work(j):
                if not dest:
                    create()
                try:
                    fileops.check_folder(dest)
                    return fileops.transfer(j, paths, dest, self._ask_conflict, move=True)
                finally:
                    partial = getattr(j, "partial", None)
                    if not (isinstance(partial, fileops.Result) and (partial.new_moves or partial.created)):
                        try:
                            fileops.check_folder(dest)
                            fsinfo.rmdir(dest)
                        except OSError:
                            pass

            def undo(res):
                return ("folder-selection", dest, list(res.new_moves), list(res.replaced)) if res.new_moves else None

            self._run(title, work, folder, undo=undo,
                      on_done=lambda _j: self._select_in_folder(folder, [name]))
        self.ask_name(tr("Nouveau dossier"), initial, tr("Créer"), make, folder, select_stem=False)

    def new_file_named(self, template: str = ""):
        p = self.pane
        # même règle que « Nouveau dossier » : aussi dans une recherche (dossier de départ) et un smb://
        # ouvert par son URI (chemin FUSE) — avant, rien ne se passait, sans message
        folder = p.current_dir()
        where = folder or self._gio_dir()
        initial = os.path.basename(template) if template else tr("Nouveau document.txt")
        if where and _away(where):
            create = fileops.make_file if folder else gioops.make_file
            taken = self._names_in(folder) if folder else self._names(p)
            self.ask_name(tr("Nouveau document"), fileops.unique_name("", initial, taken=taken), tr("Créer"),
                          lambda name: self._make_away(tr("Nouveau document"), lambda: create(where, name, template)),
                          taken=taken)
            return
        if not folder:
            return
        initial = fileops.unique_name(folder, initial)

        def make(name):
            try:
                path = fileops.make_file(folder, name, template)
            except Exception as e:  # noqa: BLE001
                alert(self, tr("Création impossible"), getattr(e, "strerror", None) or str(e))
                return
            self._push_undo(("create", [fileops.placed(path)]))
            p.select_soon([name])
        self.ask_name(tr("Nouveau document"), initial, tr("Créer"), make, folder)

    def new_from_template(self, path: str):
        self.new_file_named(path)

    def make_link(self):
        paths = self._sel_paths()
        folder = self.pane.current_dir()
        if paths and folder:
            self._create_links(paths, folder)

    def _create_links(self, paths: list[str], folder: str):
        self._run(tr("Création de liens"), lambda j: fileops.make_link(j, paths, folder), folder,
                  undo=lambda r: ("create", list(r.created)) if r.created else None)

    # ------------------------------------------------------------------
    # Corbeille et suppression
    # ------------------------------------------------------------------
    def trash(self):
        p = self.pane
        if p.mode == "archive":
            self.delete_in_archive(p)
            return
        if p.mode == "trash" or self._gio_dir():
            self.delete()        # admin://… : pas de corbeille, suppression après confirmation
            return
        paths = self._sel_paths()
        if not paths:
            return
        if settings["confirm_trash"]:
            ours = self._as_shown(paths)
            alert(self, tr("Mettre à la corbeille ?"), describe_paths(paths),
                  responses=(("cancel", tr("Annuler")), ("trash", tr("Mettre à la corbeille"))), destructive="trash",
                  default="trash", callback=lambda r: r == "trash" and self._trash_paths(paths, ours))
        else:
            self._trash_paths(paths)

    @staticmethod
    def _as_shown(paths: list, look: Optional[Callable] = None) -> Callable[[], list]:
        """Une question s'ouvre sur ces éléments : de quoi ne toucher ensuite qu'à EUX (`fileops.only_ours`). Elle peut
        rester ouverte longtemps ; un autre fichier, qui a pris ce nom entre-temps, était supprimé pour de bon. Relevé
        dans un fil (100 000 éléments choisis : 2 s ; un NAS peut ne plus répondre)."""
        seen, homes = [], {}
        look = look or (lambda p: fileops.shown(p, homes))
        thread = threading.Thread(target=lambda: seen.extend(look(p) for p in paths), daemon=True)
        thread.start()
        return lambda: thread.join() or seen

    def _trash_paths(self, paths: list[str], ours: Optional[Callable[[], list]] = None):
        def undo(res):
            return ("trash", list(res.trashed), dict(res.trash_uris)) if res.trashed else None

        def done(job):
            # pas de corbeille sur ce support : comme Nautilus, proposer la suppression définitive
            left = getattr(job.result, "no_trash", None) if job.state == "done" else None
            if left:
                self._offer_delete(left)
        self._run(ntr("Mise à la corbeille de {0} élément", "Mise à la corbeille de {0} éléments",
                      len(paths)).format(len(paths)), lambda j: _trash_ours(j, ours() if ours else paths),
                  undo=undo, on_done=done)

    def _offer_delete(self, left: list):
        """Support sans corbeille : comme Nautilus, proposer la suppression définitive."""
        ours = self._as_shown(left)
        alert(self, ntr("Impossible de déplacer le fichier vers la corbeille, voulez-vous le supprimer "
                        "immédiatement ?",
                        "Impossible de déplacer les fichiers vers la corbeille, voulez-vous les supprimer "
                        "immédiatement ?", len(left)),
              describe_paths(left) + "\n" + tr("Ce support n'a pas de corbeille."),
              responses=(("cancel", tr("Annuler")), ("delete", tr("Supprimer"))), destructive="delete",
              default="cancel",
              callback=lambda r: r == "delete" and self._run(
                  tr("Suppression définitive"),
                  lambda j: (gioops if any("://" in p for p in left) else fileops).delete(j, ours())))

    def delete(self):
        p = self.pane
        if p.mode == "archive":
            self.delete_in_archive(p)
            return
        sel = self._sel()
        if not sel:
            return
        if p.mode == "trash":
            ours = self._as_shown([r.uri for r in sel if r.uri], lambda u: (u, fileops.trashed_as(u)))

            def go_trash(r):
                if r != "delete":
                    return

                def work(j):
                    res, chosen = fileops.Result("delete"), dict(ours())

                    def check(f):
                        if fileops.trashed_as(f.get_uri()) != chosen[f.get_uri()]:
                            raise fileops._foreign()
                    infos = fileops.look_in_trash(chosen)
                    left = fileops.expunge(j, [(infos.get(u), Gio.File.new_for_uri(u)) for u in chosen], check)
                    left = {f.get_uri(): fileops.why(e) for f, e in left}
                    res.errors, res.created = list(left.items()), [u for u in chosen if u not in left]
                    return res
                self._run(tr("Suppression définitive"), work, on_done=lambda j: p.refresh())
            alert(self, _delete_question([r.name for r in sel]),
                  tr("Les éléments définitivement supprimés ne peuvent pas être restaurés"),
                  responses=(("cancel", tr("Annuler")), ("delete", tr("Supprimer"))), destructive="delete",
                  default="cancel", callback=go_trash)
            return
        paths = [r.path for r in sel if r.path]
        gio = bool(self._gio_dir())
        if gio:
            paths = self._sel_locs()
        if not paths:
            return
        ours = self._as_shown(paths)

        def go(r):
            if r == "delete":
                self._run(tr("Suppression définitive"), lambda j: (gioops if gio else fileops).delete(j, ours()))
        if settings["confirm_delete"] or gio:
            # Google Drive : l'URI ne porte qu'un identifiant (« 1AbC… ») — la question montre les vrais noms
            names = [r.name for r in sel if r.path or r.uri] if gio else \
                [os.path.basename(p.rstrip("/")) or p for p in paths]
            alert(self, _delete_question(names),
                  tr("Les éléments définitivement supprimés ne peuvent pas être restaurés"),
                  responses=(("cancel", tr("Annuler")), ("delete", tr("Supprimer"))), destructive="delete",
                  default="cancel", callback=go)
        else:
            go("delete")

    def restore(self):
        p = self.pane
        uris = [r.uri for r in self._sel() if r.uri]
        if p.mode == "trash" and uris:
            self._run(tr("Restauration"), lambda j: fileops.restore_from_trash(j, uris), on_done=lambda j: p.refresh(),
                      undo=lambda r: ("restore", list(r.created)) if r.created else None)

    def empty_trash(self):
        try:
            info = Gio.File.new_for_uri("trash:///").query_info("trash::item-count", Gio.FileQueryInfoFlags.NONE, None)
            if info.get_attribute_uint32("trash::item-count") == 0:
                toast(self, tr("La corbeille est vide"))
                return
        except GLib.Error:
            pass

        def go(r):
            if r == "empty":
                def done(job):
                    for p in self.all_panes():
                        if p.mode == "trash":
                            p.refresh()
                    # ce qui passait par la corbeille ne peut plus être annulé / rétabli
                    self.undo_stack[:] = [e for e in self.undo_stack if e[0] != "trash"]
                    self.redo_stack[:] = [e for e in self.redo_stack if e[0] not in MADE]
                    self._update_undo_actions()
                    if job.result:
                        self._show_errors(job.title, job.result)
                    else:
                        toast(self, tr("Corbeille vidée"))
                self._run(tr("Vidage de la corbeille"), fileops.empty_trash, on_done=done)
        alert(self, tr("Vider tous les éléments de la corbeille ?"),
              tr("Tous les éléments de la corbeille seront définitivement supprimés."),
              responses=(("cancel", tr("Annuler")), ("empty", tr("Vider la corbeille"))), destructive="empty",
              default="cancel", callback=go)

    # ------------------------------------------------------------------
    # Annuler
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Ouvrir en tant qu'administrateur (admin:// de GVfs, comme Nautilus)
    # ------------------------------------------------------------------
    def is_admin(self) -> bool:
        p = self.pane
        return bool(p and p.location.startswith("admin:"))

    def open_admin(self):
        sel = [r for r in self._sel() if r.path]
        if len(sel) == 1:
            r = sel[0]
            if r.is_dir:
                self._admin_window(r.path)
            else:
                self._admin_file(r)

    def open_admin_folder(self):
        d = self.pane.current_dir() if self.pane else ""
        if d:
            self._admin_window(d)

    def _admin_window(self, path: str):
        """Dossier : nouvelle fenêtre sur admin://, bandeau d'avertissement ; le mot de passe est
        demandé par polkit au montage."""
        if not features.available("admin"):
            return
        self.get_application()._new_window(admin_uri(path))

    def _admin_file(self, rec):
        """Fichier : l'application par défaut l'ouvre par admin:// (ou par le chemin FUSE de GVfs si
        elle ne gère pas les URI) ; l'enregistrement se fait alors avec les droits root."""
        f = Gio.File.new_for_uri(admin_uri(rec.path))
        app = Gio.AppInfo.get_default_for_type(rec.content_type, False)
        if app is None:
            alert(self, tr("Aucune application"), tr("Aucune application n'ouvre ce type de fichier."))
            return

        def launch():
            try:
                if app.supports_uris():
                    app.launch_uris([f.get_uri()], None)
                elif f.get_path():
                    app.launch([Gio.File.new_for_path(f.get_path())], None)
                else:
                    raise GLib.Error(tr("Cette application ne sait pas ouvrir les fichiers distants."))
            except GLib.Error as e:
                alert(self, tr("Ouverture impossible"), e.message)

        def mounted(src, res):
            try:
                src.mount_enclosing_volume_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                    alert(self, tr("Accès administrateur refusé"), e.message)
                    return
            launch()
        f.mount_enclosing_volume(Gio.MountMountFlags.NONE, Gtk.MountOperation.new(self), None, mounted)

    def _push_undo(self, entry, keep_redo: bool = False):
        if getattr(self, "_torn_down", False):
            # opération finie après la fermeture de SA fenêtre : son annulation va à une fenêtre vivante (avant :
            # posée sur la fenêtre morte, Ctrl+Z ailleurs ne faisait rien — audit 2026)
            app = Gio.Application.get_default()
            live = app._window(visible_only=True) if app is not None and hasattr(app, "_window") else None
            if live is not None and live is not self:
                live._push_undo(entry, keep_redo)
                return
        self.undo_stack.append(entry)
        dropped = self.undo_stack[:-30]
        del self.undo_stack[:-30]
        if not keep_redo:
            dropped += self.redo_stack
            self.redo_stack.clear()
        self._release_backups(dropped)
        self._update_undo_actions()

    def _release_backups(self, dropped: list):
        """Versions gardées (étiquettes, photos) d'entrées sorties des deux piles : effacées tout de suite,
        plutôt qu'au démarrage suivant (Odysseus, service D-Bus, reste lancé des jours)."""
        import shutil

        def dirs(entries):
            out = set()
            for e in entries:
                if e and e[0] in KEPT:
                    for item in e[1]:
                        for kept in item[1:3]:
                            if isinstance(kept, str) and kept:          # pas les valeurs d'un MKV
                                out.add(os.path.dirname(kept))
            return out
        gone = dirs(dropped) - dirs(self.undo_stack) - dirs(self.redo_stack)
        for d in gone:
            shutil.rmtree(d, ignore_errors=True)

    def _can_redo(self):
        # Une restauration ou annulation en cours réserve sa place, sans chemin à rejouer tant qu'elle tourne.
        if not self.redo_stack:
            return False
        top = self.redo_stack[-1]
        return bool(top[2] if top[0] == "folder-selection" else top[1])

    def _replaying(self) -> bool:
        """Un Ctrl+Z (ou Ctrl+Maj+Z) est en cours, et rien n'a été fait depuis."""
        top = self.undo_stack[-1] if self.undo_stack else None
        return any(not job.closed and below is top for job, below in self._replays)

    def _one_step(self, act):
        """Un pas à la fois, comme Nautilus : celui qui dure (gros fichiers, autre disque) grise le suivant. Avant,
        appuyer encore défaisait en même temps l'opération d'AVANT, qui ne trouvait pas toujours ses fichiers."""
        self._last_job = None
        act()
        self._replays = tuple(r for r in self._replays if not r[0].closed)
        if self._last_job is not None:
            self._replays += ((self._last_job, self.undo_stack[-1] if self.undo_stack else None),)
        self._update_undo_actions()

    def _update_undo_actions(self):
        for name, stack in (("undo", self.undo_stack), ("redo", self.redo_stack)):
            a = self.lookup_action(name)
            if a is not None:
                a.set_enabled(not self._replaying() and (self._can_redo() if name == "redo" else bool(stack)))

    @staticmethod
    def undo_label(entry, redo: bool = False) -> str:
        """Libellé du menu, comme Nautilus : « Annuler la mise à la corbeille »…"""
        kind = entry[0] if entry else ""
        if kind == "batch-rename":
            kind = "rename"
        elif kind == "folder-selection":
            kind = "create"
        if redo:
            return {"rename": tr("Rétablir le renommage"), "move": tr("Rétablir le déplacement"),
                    "tags": tr("Rétablir la modification des étiquettes"),
                    "photo-meta": tr("Rétablir la modification des métadonnées"),
                    "trash": tr("Rétablir la mise à la corbeille"), "copy": tr("Rétablir la copie"),
                    "extract": tr("Rétablir l'extraction"), "compress": tr("Rétablir la compression"),
                    "edit": tr("Rétablir la modification"), "kept": tr("Rétablir la modification"),
                    "restore": tr("Rétablir la restauration depuis la corbeille"),
                    "chmod": tr("Rétablir les modifications de permissions"),
                    "create": tr("Rétablir la création")}.get(kind, tr("Rétablir"))
        return {"rename": tr("Annuler le renommage"), "move": tr("Annuler le déplacement"),
                "tags": tr("Annuler la modification des étiquettes"),
                "photo-meta": tr("Annuler la modification des métadonnées"),
                "trash": tr("Annuler la mise à la corbeille"), "copy": tr("Annuler la copie"),
                "extract": tr("Annuler l'extraction"), "compress": tr("Annuler la compression"),
                "edit": tr("Annuler la modification"), "kept": tr("Annuler la modification"),
                "restore": tr("Annuler la restauration depuis la corbeille"),
                "chmod": tr("Annuler les modifications de permissions"),
                "create": tr("Annuler la création")}.get(kind, tr("Annuler la dernière opération"))

    def _keep_rest(self, job, stack: list, *entry):
        """« Annuler » pendant un Ctrl+Z ou un Ctrl+Maj+Z : ce qui n'est pas encore défait (ou refait) garde son entrée.
        Avant, elle disparaissait : des photos remplacées restaient à la corbeille, les anciennes comme les nouvelles,
        et la touche suivante s'en prenait à l'opération d'AVANT."""
        if job.state == "cancelled" and any(entry[1:]):
            stack.append(entry)
            self._update_undo_actions()

    def _batch_rename_steps(self, pairs, redo: bool):
        """Annuler (ou refaire) un renommage multiple : les mêmes renommages à l'envers, dans un ordre
        sûr (batchrename.apply). Seul ce qui a réussi passe dans l'autre pile."""
        steps = [(old, os.path.basename(new)) for old, new in pairs] if redo else \
            [(new, os.path.basename(old)) for old, new in pairs]

        def work(j):
            res = fileops.Result("rename")
            mine = set(fileops.only_ours([p for p, _n in steps], res))
            done, errors = batchrename.apply([(p, n) for p, n in steps if p in mine])
            res.moved, res.errors = done, res.errors + errors
            res.created = [new for _o, new in done]
            return res

        def finished(j):
            res = j.result
            if not isinstance(res, fileops.Result) or not res.moved:
                return
            if redo:
                self._push_undo(("batch-rename", list(res.moved)), keep_redo=True)
            else:
                # l'entrée garde le sens d'origine (ancien → nouveau) ; ici res.moved va du nouveau à l'ancien
                self.redo_stack.append(("batch-rename", [(dst, src) for src, dst in res.moved]))
                self._update_undo_actions()
        self._run(tr("Renommage"), work, on_done=finished, on_failure=finished)     # « Annuler » arrive trop tard

    def _keep_steps(self, entry, redo: bool):
        """Annuler / rétablir ce qui a été réécrit (`KEPT`) : chaque fichier reprend sa version gardée d'avant (ou
        d'après), octet pour octet, ou ses permissions ; le dernier changé d'abord. Un fichier modifié ailleurs depuis
        n'est pas touché ; seuls les fichiers remis passent dans l'autre pile."""
        from ..backend import keep
        kind, items = entry[0], entry[1]

        def work(job):
            res = job.partial = fileops.Result({"photo-meta": "photo"}.get(kind, kind), left=list(items), back=not redo)
            res.count = 0
            versions = keep.Backups("retablir")
            while res.left:
                job.check_cancel()
                job.progress(1 - len(res.left) / len(items), os.path.basename(res.left[-1][0]))
                step = res.left.pop()
                try:
                    res.kept.append(fileops.replay_rights(step, redo) if kind == "chmod"
                                    else keep.replay(step, redo, versions))
                    res.count += 1
                except OSError as e:
                    res.errors.append((step[0], e.strerror or str(e)))
            return res

        def finished(job):
            res = job.partial
            if res.kept and redo:
                self._push_undo((kind, res.kept), keep_redo=True)
            elif res.kept:
                self.redo_stack.append((kind, res.kept))
                self._update_undo_actions()
            self._keep_rest(job, self.redo_stack if redo else self.undo_stack, kind, res.left)
        self._run({"tags": tr("Étiquettes"), "photo-meta": tr("Métadonnées des photos")}.get(kind) or
                  (self.undo_label(entry, True) if redo else tr("Annulation de la dernière opération")),
                  work, on_done=finished, on_failure=finished)

    def redo(self):
        """Refait la dernière opération annulée."""
        self._one_step(self._redo)

    def _redo(self):
        if not self._can_redo():
            return
        entry = self.redo_stack.pop()
        self._update_undo_actions()
        kind = entry[0]
        if kind in KEPT:
            self._keep_steps(entry, redo=True)
        elif kind == "batch-rename":
            self._batch_rename_steps(entry[1], redo=True)
        elif kind == "rename":
            _k, old, new = entry
            self._rename_again(old, new, lambda now: self._push_undo((kind, old if "://" in old else str(old), now),
                                                                     keep_redo=True), tr("Rétablissement impossible"))
        elif kind == "move":
            pairs = entry[1]

            def work(j):
                res = fileops.Result("move")
                j.partial = res
                _replay_moves(j, res, pairs, back=False)
                return res

            def redone(j):
                # n'annuler ensuite que ce qui a réellement bougé, opération arrêtée en route comprise
                moved = _moved_by(j)
                if moved:
                    self._push_undo(("move", moved), keep_redo=True)
                self._keep_rest(j, self.redo_stack, "move", j.partial.left)
            self._run(tr("Déplacement"), work, on_done=redone, on_failure=redone)
        elif kind == "folder-selection":
            _k, created_dir, pairs, kept = entry

            def work(j):
                res = fileops.Result("move", left=list(pairs))
                j.partial = res
                made_dir = False
                try:
                    j.check_cancel()
                    if not os.path.lexists(created_dir):
                        fileops.remake_home(created_dir)
                        os.makedirs(created_dir, mode=0o700 if getattr(created_dir, "folder", None) else 0o777)
                        fileops.renewed(getattr(created_dir, "ident", None), created_dir)
                        made_dir = True
                    elif not kept:
                        # Ctrl+Z avait retiré le dossier. Tout occupant est nouveau.
                        raise OSError(17, tr("« {0} » existe déjà").format(os.path.basename(created_dir)))
                    _replay_moves(j, res, pairs, back=False, guard=lambda: fileops.check_folder(created_dir))
                except OSError as e:
                    res.errors.append((created_dir, e.strerror or str(e)))
                finally:
                    if made_dir and not res.moved:
                        try:
                            fileops.check_folder(created_dir)
                            fsinfo.rmdir(created_dir)
                            fileops.retired(getattr(created_dir, "ident", None))
                        except OSError:
                            pass
                    elif made_dir and getattr(created_dir, "folder", None):
                        fileops.restore_folder(created_dir)      # ses droits d'avant Ctrl+Z
                fileops._raise_partial(res)
                return res

            def redone(j):
                moved = _moved_by(j)
                if moved:
                    self._push_undo(("folder-selection", created_dir, moved, []), keep_redo=True)
                    self._select_in_folder(os.path.dirname(created_dir), [os.path.basename(created_dir)])

            def failed(j):
                moved = _moved_by(j) if j.state == "cancelled" else []
                if moved:
                    self._push_undo(("folder-selection", created_dir, moved, []), keep_redo=True)
                self._keep_rest(j, self.redo_stack, "folder-selection", created_dir, j.partial.left, kept or bool(moved))
            self._run(tr("Déplacement"), work, on_done=redone, on_failure=failed)
        elif kind == "trash":
            originals = [p for p in entry[1] if os.path.lexists(p)]

            def done(j):
                res = j.result or j.partial
                if isinstance(res, fileops.Result):
                    if res.trashed:
                        self._push_undo(("trash", list(res.trashed), dict(res.trash_uris)), keep_redo=True)
                    self._keep_rest(j, self.redo_stack, "trash", res.left)
            self._run(tr("Mise à la corbeille"), lambda j: _trash_ours(j, originals), on_done=done, on_failure=done)
        elif kind in MADE:
            # l'annulation les avait mis à la corbeille : on sort de la corbeille CES éléments-là (URI
            # notées à l'annulation), et l'entrée suivante vise l'endroit où ils sont réellement revenus
            # (« a (2).txt » si un autre « a.txt » est apparu entre-temps — avant, le Ctrl+Z suivant mettait
            # ce fichier-là, le travail de l'utilisateur, à la corbeille)
            uris = entry[3] if len(entry) > 3 else None

            def work(j):
                if uris:
                    return fileops.restore_trashed_uris(j, uris)
                return fileops.restore_trashed_paths(j, entry[1])

            def redone(j):
                res = j.result or j.partial
                if isinstance(res, fileops.Result):
                    if res.created:
                        self._push_undo((kind, list(res.created)), keep_redo=True)
                    self._keep_rest(j, self.redo_stack, kind, [p for p, _uri in res.left], [], dict(res.left))
            self._run(tr("Restauration depuis la corbeille"), work, on_done=redone, on_failure=redone)

    def _rename_again(self, now: str, then: str, done, failure: str, refused=lambda: None):
        """Annuler, rétablir un renommage : now reprend le nom qu'il a en then, dans un fil si ça peut attendre (`_away`).
        done(sa place), ou refused() et le message."""
        got = []

        def work(_job=None):
            try:
                got.append(_rename_to(now, then))
            except GLib.Error as e:
                raise ToolError(fileops.why(e)) from None

        def over(_job=None):
            if not got:
                refused()
                return
            done(got[0])                       # « Annuler » arrivé trop tard compris : c'est fait
            self._follow_rename(now, then)
        if _away(now):
            self._run(tr("Renommage"), work, on_done=over, on_failure=over)
            return
        try:
            work()
        except (OSError, ToolError) as e:
            alert(self, failure, fileops.why(e))
        over()

    def _undo_entry(self, entry, where=None) -> bool:
        """Bouton « Annuler » d'une notification : annule CETTE opération, seulement si elle est encore
        la dernière (avant : le sommet de la pile — un renommage fait entre-temps, ou une copie finie
        après, était défait à sa place)."""
        if self.undo_stack and self.undo_stack[-1] is entry and not self._replaying():
            self.undo()
            return True
        toast(where or self, tr("Une autre opération a été faite depuis : rien n'a été annulé"))
        return False

    def undo(self):
        self._one_step(self._undo)

    def _undo(self):
        if not self.undo_stack:
            toast(self, tr("Rien à annuler"))
            return
        entry = self.undo_stack.pop()
        kind = entry[0]
        # place réservée, sans rien à rejouer : l'entrée de rétablissement est faite à la fin, avec ce qui a
        # VRAIMENT été annulé (avant : l'entrée entière, et Ctrl+Maj+Z emportait un nouveau fichier du même nom)
        if kind in ("trash", "move", *MADE):
            pending = (kind, [])
        elif kind == "folder-selection":
            pending = ("folder-selection", entry[1], [])
        elif kind == "rename":
            pending = ("rename", "", "")
        else:
            pending = entry
        self.redo_stack.append(pending)
        self._update_undo_actions()
        if kind in KEPT:
            self.redo_stack.pop()                   # remis par _keep_steps
            self._update_undo_actions()
            self._keep_steps(entry, redo=False)
        elif kind == "batch-rename":
            self.redo_stack.pop()                   # remis par _batch_rename_steps si tout s'est passé
            self._update_undo_actions()
            self._batch_rename_steps(entry[1], redo=False)
        elif kind == "rename":
            _k, old, new = entry

            def undone(place):
                self._set_redo(pending, (kind, place, new if "://" in new else str(new)))
                toast(self, tr("Renommage annulé"))
            self._rename_again(new, old, undone, tr("Annulation impossible"), lambda: self._drop_redo(pending))
        elif kind == "move":
            pairs = entry[1]
            replaced = entry[2] if len(entry) > 2 else []

            def work(j):
                res = fileops.Result("move")
                j.partial = res
                _replay_moves(j, res, pairs, back=True, replaced=replaced)
                return res

            def undone_move(j):
                forward = _moved_by(j)
                if forward and not replaced:       # un remplacement ne se rejoue pas
                    self._set_redo(pending, ("move", forward))
                else:
                    self._drop_redo(pending)
                self._keep_rest(j, self.undo_stack, "move", j.partial.left, j.partial.replaced)
            self._run(tr("Annulation du déplacement"), work, on_done=undone_move, on_failure=undone_move)
        elif kind == "folder-selection":
            _k, created_dir, pairs, replaced = entry
            removed = False

            def work(j):
                nonlocal removed, created_dir
                res = fileops.Result("move")
                j.partial = res
                try:
                    _replay_moves(j, res, pairs, back=True, guard=lambda: fileops.check_folder(created_dir),
                                  replaced=replaced)
                    if not j.cancelled:
                        fileops.check_folder(created_dir)
                        home = fileops.vacant(str(created_dir)).home
                        created_dir = fileops.folder_place(str(created_dir))      # de quoi le recréer pareil
                        created_dir.home = home
                        removed = _prune_empty_folder(created_dir, [dst for _src, dst in pairs])
                        if removed:
                            fileops.retired(created_dir.ident)
                except OSError as e:
                    res.errors.append((created_dir, e.strerror or str(e)))
                fileops._raise_partial(res)
                return res

            def finish_undo(forward):
                if not os.path.lexists(created_dir):
                    self._update_searches(gone=[created_dir])
                    parent = os.path.dirname(created_dir)
                    for p in self.all_panes():
                        if p.mode == "fs" and p.location == created_dir and parent:
                            p.open(parent, push=False)
                if forward and not replaced:
                    self._set_redo(pending, ("folder-selection", created_dir, forward, not removed))
                else:
                    self._drop_redo(pending)

            def undone(j):
                finish_undo(_moved_by(j) if j.state in ("done", "cancelled") else [])
                self._keep_rest(j, self.undo_stack, "folder-selection", created_dir, j.partial.left, j.partial.replaced)
            self._run(tr("Annulation du déplacement"), work, on_done=undone, on_failure=undone)
        elif kind == "trash":
            originals = entry[1]
            uris = entry[2] if len(entry) > 2 else {}

            def work_trash(j):
                # les éléments jetés par CETTE opération (URI notées), pas le plus récent homonyme de la
                # corbeille ; ceux sans URI connue (pas de GVfs) : par leur chemin d'origine, comme avant
                rest = [p for p in originals if p not in uris]
                known = {**uris, **dict(zip(rest, fileops.trashed_uris(j, rest)))}
                return fileops.restore_trashed_uris(j, {p: known[p] for p in originals})

            def restored(j):
                # Rétablir doit renvoyer à la corbeille ce qui vient d'en sortir, là où c'est arrivé :
                # « a (2).txt » si un nouveau « a.txt » a été créé entre-temps (et pas ce dernier)
                res = j.result or j.partial
                if isinstance(res, fileops.Result) and res.created:
                    self._set_redo(pending, ("trash", list(res.created)))
                else:
                    self._drop_redo(pending)
                if isinstance(res, fileops.Result):
                    self._keep_rest(j, self.undo_stack, "trash", [p for p, _uri in res.left], dict(res.left))
            self._run(tr("Restauration depuis la corbeille"), work_trash, on_done=restored, on_failure=restored)
        elif kind in ("copy", "create") and any("://" in p for p in entry[1]):
            self._drop_redo(pending)
            self._offer_delete(entry[1])             # pas de corbeille par GIO : supprimer, si l'on veut
        elif kind in MADE:
            self._undo_made(pending, *entry)

    def _undo_made(self, pending, kind: str, made: list, replaced: list = (), aside: list = (), thrown: list = (),
                   final: bool = False):
        """Annuler une copie, une création, le travail d'un outil : ce qui a été posé part à la corbeille, ce qu'il avait
        remplacé en revient. Les originaux qu'il avait rangés (thrown : « supprimer après compression », conversion) en
        reviennent AVANT : tant qu'il en manque un, ce qu'on en a tiré reste, c'est peut-être leur seule copie. Pareil
        pour un document remplacé dont la version d'avant n'existe plus (corbeille vidée, partage réseau). aside :
        renommés par une extraction pour lui laisser la place. final : pas de Rétablir, un remplacement ne se rejoue
        pas ; arrêtée en route, l'annulation le retient."""
        todo = [[p for p in made if os.path.lexists(p)], list(replaced), list(aside), list(thrown)]
        final = final or bool(replaced or aside or thrown)

        def work(j):
            res = fileops.Result("restore")
            if todo[3]:                # le dernier parti d'abord : un élément, puis son dossier, avaient pu être jetés
                res = fileops.restore_trashed_uris(j, dict(reversed(todo[3])), partial_ok=True)
                todo[3] = []
                if res.errors:
                    res.errors += [(p, tr("Laissé en place : c'est peut-être la seule copie")) for p in todo[0]]
                    todo[:] = [], [], [], []
            if todo[1]:
                there = fileops.still_thrown(todo[1])
                lost = {str(p) for p, _uri in todo[1]} - {str(p) for p, _uri in there}
                res.errors += [(p, tr("Sa version d'avant n'existe plus : laissé tel quel")) for p in sorted(lost)]
                todo[0], todo[1] = [p for p in todo[0] if str(p) not in lost], there
            if any(todo):
                said, res = res.errors, _trash_ours(j, todo[0])
                if todo[1] or todo[2]:
                    moves = j.partial = fileops.Result("move")
                    _replay_moves(j, moves, todo[2], back=True, replaced=todo[1])
                    res.errors += moves.errors
                res.errors += said
            elif res.errors and not res.created:
                raise ToolError("\n".join(f"{item_name(p)} : {m}" for p, m in res.errors[:15]))
            return res

        def redo_with(res):
            if final or res is None or not res.trashed:
                self._drop_redo(pending)                       # rien à rétablir
            else:
                self._set_redo(pending, (kind, list(res.trashed), [], dict(res.trash_uris)))

        def stopped(j):
            res = j.partial if j.state == "cancelled" and isinstance(j.partial, fileops.Result) else None
            redo_with(res)
            if res is None:
                return
            if res.kind == "restore":                          # un original manquant le reste : à redire la fois suivante
                rest = {str(p) for p, _more in res.left + res.errors}
                todo[3] = [(p, uri) for p, uri in todo[3] if not uri or str(p) in rest]
            elif res.kind == "trash":
                todo[0] = res.no_trash + res.left
            else:
                todo[:3] = [], res.replaced, res.left
            if any(todo):
                self._keep_rest(j, self.undo_stack, kind, *todo, final)

        def undone(j):
            redo_with(j.result)
            if j.result.no_trash:
                # support sans corbeille : rien n'a été retiré, on le dit et on propose de supprimer
                self._offer_delete(j.result.no_trash)
        if any(todo):
            self._run(tr("Annulation de la dernière opération"), work, on_done=undone, on_failure=stopped)
        else:
            self._drop_redo(pending)

    def _drop_redo(self, entry):
        self.redo_stack[:] = [e for e in self.redo_stack if e is not entry]
        self._update_undo_actions()

    def _set_redo(self, entry, new):
        for i, e in enumerate(self.redo_stack):
            if e is entry:
                self.redo_stack[i] = new
                break
        self._update_undo_actions()

    # ------------------------------------------------------------------
    # Divers
    # ------------------------------------------------------------------
    def copy_path(self):
        p = self.pane
        if p.mode == "archive":
            sel = [p.archive_path + "/" + r.get("inner", r.name) for r in self._sel()]
        else:
            sel = [r.path or r.uri for r in self._sel()]
        text = "\n".join(s for s in sel if s) or p.location_text()
        copy_to_clipboard(self, text)
        toast(self, tr("Chemin copié"), timeout=2)

    def copy_location(self):
        copy_to_clipboard(self, self.pane.location_text())
        toast(self, tr("Emplacement copié"), timeout=2)

    def properties(self):
        paths = self._sel_locs()
        if paths:
            self._show_properties(paths)
        else:
            self.properties_folder()

    def properties_folder(self):
        d = (self.pane.current_dir() or self.pane.work_dir()) if self.pane else ""
        if d:
            self._show_properties([d])

    def _show_properties(self, paths: list[str]):
        from .properties import PropertiesDialog
        PropertiesDialog(self, paths).present(self)

    def _launch_terminal(self, folder: str):
        term = find_terminal()
        if not term:
            alert(self, tr("Aucun terminal trouvé"), tr("Indiquez votre terminal dans les préférences."))
            return
        argv = terminal_open_argv(term, folder)
        try:
            subprocess.Popen(argv, cwd=folder, start_new_session=True)
        except OSError as e:
            alert(self, tr("Impossible de lancer le terminal"), str(e))

    def _regular_files(self) -> list:
        return [r.path for r in self._sel() if r.path and not r.is_dir]

    def email(self):
        """« Courriel… » comme Nautilus : nouveau message du logiciel de courriel par défaut, avec les
        fichiers en pièces jointes (xdg-email : Thunderbird, Evolution, Geary…)."""
        paths = self._regular_files()
        if not paths:
            return
        from ..backend import mail

        def launch(argv):
            if argv[0] == "xdg-email" and not shutil.which("xdg-email"):
                alert(self, tr("Courriel impossible"), tr("Installez xdg-utils ({0}).").format(
                    features.install_line("xdg-utils")))
                return False
            try:
                subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except OSError as e:
                alert(self, tr("Courriel impossible"), str(e))
            return False

        # dans un fil : Thunderbird en Flatpak = un « flatpak document-export » par fichier (jusqu'à 10 s
        # chacun), la fenêtre restait figée pendant ce temps
        def work():
            argv = mail.compose_argv(paths)    # Thunderbird (deb, snap, Flatpak) en direct, sinon xdg-email
            GLib.idle_add(launch, argv)
        threading.Thread(target=work, daemon=True).start()

    def send_to_device(self, path: str):
        from ..backend import gsconnect
        uris = [Gio.File.new_for_path(p).get_uri() for p in self._regular_files()]
        name = dict(gsconnect.devices.capable()).get(path, "")
        if uris and gsconnect.devices.send(path, uris):
            toast(self, ntr("{0} fichier envoyé vers {1}", "{0} fichiers envoyés vers {1}", len(uris))
                  .format(len(uris), name))

    def run_program(self):
        """« Exécuter comme un programme », comme Nautilus : dans un terminal, depuis le dossier du
        fichier. Le terminal reste ouvert à la fin pour qu'on puisse lire ce qui s'est passé."""
        sel = self._sel()
        rec = sel[0] if len(sel) == 1 else None
        if not can_run(rec):
            return
        term = find_terminal()
        if not term:
            alert(self, tr("Aucun terminal trouvé"), tr("Indiquez votre terminal dans les préférences."))
            return
        end = tr("Terminé (code {0}). Appuyez sur Entrée pour fermer.")
        # message traduit passé en argument (jamais dans le script) ; « {0} » remplacé par le code de sortie
        script = '"$1"; code=$?; printf "\\n%s\\n" "${2//"{0}"/$code}"; read -r _'
        command = ["bash", "-c", script, "odysseus", rec.path, end]
        try:
            subprocess.Popen(terminal_command(term, command), cwd=os.path.dirname(rec.path),
                             start_new_session=True)
        except OSError as e:
            alert(self, tr("Impossible de lancer le terminal"), str(e))

    def moly_scan(self):
        """« Analyser avec Moly » : les éléments choisis passés à Moly (`moly CHEMIN…` : analyse dans sa fenêtre ;
        Moly déjà ouvert la reçoit, instance unique)."""
        if not features.available("moly_scan"):
            return
        paths = [r.path for r in self._sel() if r.path]
        if not paths:
            return
        try:
            subprocess.Popen([shutil.which("moly") or "moly", *paths], start_new_session=True,
                             stdin=subprocess.DEVNULL)
        except OSError as e:
            alert(self, tr("Impossible de lancer Moly"), str(e))

    def enqueue_in(self, program: str, feature: str, name: str):
        """« Ajouter à la file d'Ithaca / de Nausicaa » : `PROGRAMME --enqueue CHEMIN…` — au bout de la file sans
        couper ce qui joue, lecture du premier ajouté si rien ne joue (instance unique : le lecteur déjà ouvert les
        reçoit). Ordre de la vue, comme une liste de lecture faite ici."""
        if not features.available(feature):
            return
        paths = [r.path for r in self._sel() if r.path]
        if not paths:
            return
        try:
            subprocess.Popen([shutil.which(program) or program, "--enqueue", *paths], start_new_session=True,
                             stdin=subprocess.DEVNULL)
        except OSError as e:
            alert(self, tr("Impossible de lancer {0}").format(name), str(e))

    def terminal_here(self):
        if not features.enabled("terminal"):
            return
        d = self.pane.current_dir()
        if d:
            self._launch_terminal(d)

    def terminal_selected(self):
        if not features.enabled("terminal"):
            return
        dirs = [r.path for r in self._sel() if r.is_dir and r.path]
        if dirs:
            self._launch_terminal(dirs[0])

    def edit_text(self):
        files = self._sel_gfiles()
        if not files:
            return
        paths = [fsinfo.location(f) for f in files]
        editor = find_editor()
        if any("://" in p for p in paths):
            # fichiers sans chemin local (admin://, Google Drive…) : l'éditeur les ouvre par leur URI
            app = _desktop_app_for(editor) or Gio.AppInfo.get_default_for_type("text/plain", False)
            if app is not None:
                self._launch_app(app, files)
            return
        if editor:
            try:
                subprocess.Popen(editor.split() + paths, start_new_session=True)
                return
            except OSError:
                pass
        for p in paths:
            open_with_default(self, p)

    # ------------------------------------------------------------------
    # Couleurs et emblèmes (Folder Color Revival)
    # ------------------------------------------------------------------
    def _refresh_meta(self, paths: list[str]):
        wanted = set(paths)
        for pane in self.all_panes():
            for r in pane.model.items:
                if r.path in wanted and r.extra:
                    r.extra.pop("meta", None)
                    pane.model.notify_rec(r)
            if pane.miller is not None:
                pane.miller.refresh_rows()

    def folder_color(self, color: str):
        from .icons import has_icon
        paths = [r.path for r in self._sel() if r.is_dir and r.path]
        for p in paths:
            folder_colors.set_color(p, color, has_icon)
        self._refresh_meta(paths)

    def emblem(self, emblem: str):
        paths = self._sel_paths()
        for p in paths:
            folder_colors.toggle_emblem(p, emblem)
        self._refresh_meta(paths)

    def folder_restore(self):
        paths = self._sel_paths()
        for p in paths:
            folder_colors.restore(p)
        self._refresh_meta(paths)


def _is_in(place: str, folder: str) -> bool:
    """Cet élément est-il rangé dans ce dossier (chemins ou URI) ?"""
    if "://" not in place and "://" not in folder:
        place, folder = os.path.abspath(place), os.path.abspath(folder)
    return os.path.dirname(place.rstrip("/")) == (folder.rstrip("/") or "/")


def _delete_question(names: list[str]) -> str:
    """Titre de la confirmation, mot pour mot comme Nautilus."""
    n = len(names)
    return ntr("Supprimer définitivement « {name} » ?", "Supprimer définitivement les {n} éléments sélectionnés ?",
               n).format(name=names[0] if names else "", n=n)
