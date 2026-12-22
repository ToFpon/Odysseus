"""Réglages rangés par CHEMIN (couleur, emblèmes, icône, tri, colonnes, vue) : ils suivent l'élément renommé
ou déplacé, comme dans Nautilus.

- Métadonnées GVfs : GIO prévient GVfs à chaque g_file_move / set_display_name (vfs->local_file_moved, contenu
  du dossier compris) et à chaque suppression. Odysseus renomme par renameat2 (jamais d'écrasement) : GVfs n'en
  savait rien, un dossier coloré perdait sa couleur en changeant de nom, et un nouveau dossier créé à l'ancien
  nom en héritait. Même appel ici, depuis fileops / batchrename.
- Fichiers JSON d'Odysseus (metadata.json, sort.json, columns.json, views.json) : `follow`, appelé par la
  fenêtre sur le fil principal, qui est le seul à modifier ces dictionnaires."""

from __future__ import annotations

import os
import threading
from typing import Iterable

from gi.repository import Gio, GLib

_SYNC_MS = 500
_pending = threading.Event()      # des déplacements annoncés à GVfs, pas encore confirmés


def _tell_gvfs(method: str, *paths: str) -> bool:
    vfs = Gio.Vfs.get_default()
    try:
        getattr(type(vfs), method)(vfs, *paths)
        return True
    except (GLib.Error, AttributeError, TypeError, NotImplementedError, UnicodeError):
        return False                 # pas de GVfs (GLocalVfs) : rien n'y est rangé


def settle():
    """Les annonces partent sans attendre de réponse. Un aller-retour vers le même démon les garantit traitées :
    le panneau qui suit un dossier relit son tri tout de suite après. Une fois par opération, pas par élément
    (5000 dossiers déplacés : 8 s au lieu de moins d'une)."""
    if not _pending.is_set():
        return
    _pending.clear()
    try:
        Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.gtk.vfs.Metadata", "/org/gtk/vfs/metadata", "org.gtk.vfs.Metadata", "GetTreeFromDevice",
            GLib.Variant("(uu)", (0, 0)), None, Gio.DBusCallFlags.NONE, _SYNC_MS, None)
    except GLib.Error:
        pass


def moved(src: str, dst: str):
    """src est devenu dst (déjà fait sur le disque)."""
    if _tell_gvfs("do_local_file_moved", src, dst):
        _pending.set()


def removed(path: str):
    """path (et son contenu) n'existe plus."""
    if _tell_gvfs("do_local_file_removed", path):
        _pending.set()


def _moves(pairs) -> dict:
    return {s.rstrip("/"): d.rstrip("/") for s, d in pairs if s.startswith("/") and d.startswith("/")}


def _new_path(path: str, moves: dict) -> str:
    """Où est `path` après ces déplacements : la source la plus précise décide seule ; inchangé sinon."""
    src = path
    while src and src not in ("/", "//"):  # dirname("//") reste "//" sous Linux
        if src in moves:
            return moves[src] + path[len(src):]
        src = os.path.dirname(src)
    return path


def rekey(data: dict, pairs: Iterable[tuple[str, str]]) -> bool:
    """Chemins de `data` déplacés selon pairs [(ancien, nouveau)…], contenu des dossiers compris. Les
    destinations sont finales : la source la plus précise décide seule, et tout est retiré avant d'être reposé
    (échange A ↔ B). Une destination qui a déjà ses réglages les garde (fusion de dossiers)."""
    moves = _moves(pairs)
    if not moves or not data:
        return False
    out = []
    for path in list(data):
        new = _new_path(path, moves)
        if new != path:
            out.append((new, data.pop(path)))
    for path, value in out:
        data.setdefault(path, value)
    return bool(out)


def follow(pairs: list[tuple[str, str]]):
    settle()
    from . import bookmarks, folder_colors, folder_columns, folder_sort, folder_view
    for module in (folder_colors, folder_columns, folder_sort, folder_view):
        module.moved(pairs)
    try:
        bookmarks.moved(pairs)
    except OSError:
        pass        # signets illisibles, en lecture seule ou enregistrés par un autre programme au même instant
