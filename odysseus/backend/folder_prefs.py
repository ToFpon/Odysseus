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

from . import unfinished

_SYNC_MS = 500
_pending = threading.Event()      # des déplacements annoncés à GVfs, pas encore confirmés
followed: list = []               # listes de {chemin : …} à tenir à jour aussi (`follow`) : voir FileActions._let_go_later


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
    unfinished.follow(src, dst)
    if _tell_gvfs("do_local_file_moved", src, dst):
        _pending.set()


def removed(path: str):
    """path (et son contenu) n'existe plus."""
    if _tell_gvfs("do_local_file_removed", path):
        _pending.set()


def _moves(pairs) -> dict:
    return {s.rstrip("/"): d.rstrip("/") for s, d in pairs if s.startswith("/") and d.startswith("/")}


def new_path(path: str, moves: dict) -> str:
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
    return _rekey(data, _moves(pairs))


def _rekey(data: dict, moves: dict) -> bool:
    if not moves or not data:
        return False
    out = []
    for path in list(data):
        new = new_path(path, moves)
        if new != path:
            out.append((new, data.pop(path)))
    for path, value in out:
        data.setdefault(path, value)
    return bool(out)


def follow(pairs: list[tuple[str, str]]):
    pairs = [(old, new) for old, new in pairs if old != new]      # Google Drive : renommé, l'adresse reste la même
    settle()
    from . import bookmarks, folder_colors, folder_columns, folder_sort, folder_view
    for module in (folder_colors, folder_columns, folder_sort, folder_view):
        module.moved(pairs)
    moves = _moves(pairs)
    for data in (d for some in followed for d in some):
        _rekey(data, moves)
    try:
        bookmarks.moved(pairs)
    except OSError:
        pass        # signets illisibles, en lecture seule ou enregistrés par un autre programme au même instant


# ---------------------------------------------------------------------------
# Fusion : une seule destination pour plusieurs dossiers. Les correspondances de chemins ne se renversent pas
# (deux signets sur C/P : lequel venait de B/P ?), il faut retenir d'où vient quoi.
# ---------------------------------------------------------------------------

def _stores() -> list:
    """(nom, lire(chemins) -> {chemin: valeur}, écrire({chemin: valeur ou None}))."""
    from . import bookmarks, folder_colors, folder_columns, folder_sort, folder_view, starred

    def table(load, save):
        def read(paths):
            data = load()
            return {p: data[p] for p in paths if p in data}

        def write(changes):
            data = load()
            for p, value in changes.items():
                if value is None:
                    data.pop(p, None)
                else:
                    data[p] = value
            save()
        return read, write

    def write_stars(changes):
        off, on = [p for p, v in changes.items() if v is None], [p for p, v in changes.items() if v]
        if off:
            starred.unstar(off)
        if on:
            starred.star(on)
    out = [(m.__name__.rsplit(".", 1)[-1], *table(m._fb, m._fb_save))
           for m in (folder_colors, folder_columns, folder_sort)]
    out.append(("folder_view", *table(folder_view._load, lambda: folder_view._write(folder_view._load()))))
    if starred.available():
        starred.reload()
        out.append(("starred", lambda paths: {p: True for p in paths if starred.cached_starred(p)}, write_stars))
    out.append(("bookmarks", bookmarks.at, bookmarks.put))
    return out


def _edit(paths, change):
    """change(nom, état) modifie l'état {chemin: valeur} de chaque sorte de réglage ; seul ce qui change est écrit."""
    for name, read, write in _stores():
        try:
            before = read(paths)
            state = dict(before)
            change(name, state)
            changes = {p: state.get(p) for p in paths if state.get(p) != before.get(p)}
            if changes:
                write(changes)
        except OSError:
            pass                    # signets illisibles ou enregistrés par un autre programme au même instant


def merge(folders: list, moved: list):
    """Dossiers retirés par une fusion [(Place, destination)…], AVANT `follow` : signet, étoile et réglages passent à
    la destination si elle n'en a pas, et la Place retient ce qui était à elle. moved : les autres déplacements."""
    if not folders:
        return
    ours = {str(s) for s, _d in folders}
    # Qui d'autre arrive à la même place ? Pas seulement par sa propre correspondance : « D » peut être venu avec
    # son parent (A/P -> C/P emmène A/P/D en C/P/D).
    pairs = [(str(s), str(d)) for s, d in [*moved, *folders]]
    moves, sources = _moves(pairs), {}
    for s, d in pairs:
        sources.setdefault(d, set()).add(s)
    others: dict = {}
    for d in {str(d) for _s, d in folders}:
        up = d
        while up not in ("/", "//", ""):
            for s in sources.get(up, ()):
                old = s + d[len(up):]
                if old not in ours and new_path(old, moves) == d:
                    others.setdefault(d, []).append(old)
            up = os.path.dirname(up)
    for src, _d in folders:
        src.marks = {}

    def change(name, state):
        for src, dst in folders:
            s, d = str(src), str(dst)
            value = state.pop(s, None)
            if value is None:
                continue
            had = d in state or any(o in state for o in others.get(d, ()))
            src.marks[name] = (value, had)
            if not had:
                state[d] = value
    _edit([*ours, *{str(d) for _s, d in folders}, *(o for v in others.values() for o in v)], change)


def unmerge(folders: list):
    """L'inverse, AVANT `follow` : chaque dossier recréé reprend ce qui était à lui. Ce qu'il avait donné à la
    destination lui revient tel qu'il est aujourd'hui (signet renommé), ou pas du tout s'il a été retiré depuis."""
    folders = [(s, d) for s, d in folders if s.marks]

    def change(name, state):
        for src, dst in folders:
            value, had = src.marks.get(name, (None, True))
            if not had:
                value = state.pop(str(dst), None)
            if value is not None:
                state[str(src)] = value
    if folders:
        _edit([*{str(p) for pair in folders for p in pair}], change)
