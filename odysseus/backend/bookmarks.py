"""Signets GTK (~/.config/gtk-3.0/bookmarks), partagés avec Nautilus et les sélecteurs de fichiers."""

from __future__ import annotations

import io
import os
import urllib.parse
from dataclasses import dataclass
from typing import Optional

from . import fileops
from .engine import Original, blocks, normal_mode

BOOKMARKS_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                              "gtk-3.0", "bookmarks")


@dataclass
class Bookmark:
    uri: str
    label: str = ""

    @property
    def path(self) -> Optional[str]:
        if self.uri.startswith("file://"):
            # comme GTK : octets du nom (non UTF-8 compris) ; unquote(errors=replace) donnait « caf� »,
            # un dossier introuvable, donc un signet masqué
            return os.fsdecode(urllib.parse.unquote_to_bytes(self.uri[7:].split("?", 1)[0].split("#", 1)[0]))
        return None

    @property
    def title(self) -> str:
        if self.label:
            return self.label
        p = self.path
        if p:
            return os.path.basename(p.rstrip("/")) or p
        return urllib.parse.unquote(self.uri.split("://", 1)[-1].rstrip("/").rsplit("/", 1)[-1]) or self.uri


def to_uri(path_or_uri: str) -> str:
    """URI écrite comme GTK / Nautilus (g_file_get_uri : « ( ) & ' , » laissés tels quels). Avec
    urllib.quote, le même dossier avait une autre URI : « Retirer des signets » en ajoutait un second."""
    if "://" in path_or_uri:
        return path_or_uri
    return "file://" + urllib.parse.quote_from_bytes(os.fsencode(os.path.abspath(path_or_uri)),
                                                     safe="/!$&'()*+,=:@~-._")


def _same(a: "Bookmark", uri: str) -> bool:
    """Même signet : chemin identique pour les file://, sinon URI identique."""
    if a.uri == uri:
        return True
    if a.uri.startswith("file://") and uri.startswith("file://"):
        return a.path.rstrip("/") == Bookmark(uri).path.rstrip("/")
    return False


def load(path: str = BOOKMARKS_FILE, *, for_update: bool = False) -> list[Bookmark]:
    """Affichage tolérant. Avant modification, seule l'absence du fichier vaut une liste vide."""
    out, data = [], b""
    try:
        # ligne non UTF-8 (fichier retouché à la main, vieil outil) : lue quand même ; avant, l'erreur
        # empêchait la fenêtre de s'ouvrir
        try:
            stream = open(path, "rb")
        except FileNotFoundError:
            return []
        with stream as fh:
            for block in blocks(fh):
                data += block
    except OSError:
        if for_update:
            raise
    for line in io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace"):
        line = line.strip()
        if line:
            uri, _, label = line.partition(" ")
            out.append(Bookmark(uri, label.strip()))
    return out


def _original(path: str) -> Optional[Original]:
    try:
        return Original.read(path)
    except FileNotFoundError:
        return None


def _for_update(path: str):
    # Relever l'état AVANT la lecture : un autre gestionnaire peut enregistrer pendant celle-ci.
    original = _original(path)
    return load(path, for_update=True), original


def save(items: list[Bookmark], path: str = BOOKMARKS_FILE):
    _save(items, path, _original(path))


def _save(items: list[Bookmark], path: str, original: Optional[Original]):
    # Un lien vers les dotfiles doit rester en place, même sur un autre disque.
    target = original.target if original else path
    folder = os.path.dirname(target)
    if original is None:
        os.makedirs(folder, exist_ok=True)
    tmp = fileops._tmp_name(folder, "bookmarks")
    stream = open(tmp, "x", encoding="utf-8")
    try:
        with stream as fh:
            if original:
                normal_mode(tmp, like=target)
            for b in items:
                fh.write(b.uri + (" " + b.label if b.label else "") + "\n")
        if original is None:
            fileops._rename_new(tmp, path)
        else:
            original.check(path)
            os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def contains(target: str, path: str = BOOKMARKS_FILE) -> bool:
    uri = to_uri(target)
    return any(_same(b, uri) for b in load(path))


def toggle(target: str, path: str = BOOKMARKS_FILE, *, add_only: bool = False) -> bool:
    """Ajoute ou retire un signet ; renvoie True s'il a été ajouté."""
    uri = to_uri(target)
    items, original = _for_update(path)
    if any(_same(b, uri) for b in items):
        if add_only:
            return False
        _save([b for b in items if not _same(b, uri)], path, original)
        return False
    items.append(Bookmark(uri))
    _save(items, path, original)
    return True


def rename(target: str, label: str, path: str = BOOKMARKS_FILE):
    uri = to_uri(target)
    items, original = _for_update(path)
    for b in items:
        if _same(b, uri):
            b.label = label.strip()
    _save(items, path, original)


def move(target: str, index: int, path: str = BOOKMARKS_FILE):
    uri = to_uri(target)
    items, original = _for_update(path)
    cur = [b for b in items if _same(b, uri)]
    if not cur:
        return
    items = [b for b in items if not _same(b, uri)]
    items.insert(max(0, min(index, len(items))), cur[0])
    _save(items, path, original)


def moved(pairs: list[tuple[str, str]], path: Optional[str] = None):
    """Dossiers renommés ou déplacés : leurs signets, et ceux de leur contenu, les suivent (place et nom choisi
    gardés). Avant, le signet visait l'ancien nom et disparaissait de la barre latérale."""
    from .folder_prefs import _moves, new_path
    path = path or BOOKMARKS_FILE
    moves = _moves(pairs)
    if not moves:
        return
    items, original = _for_update(path)
    out, changed = [], []
    for b in items:
        old = b.path.rstrip("/") if b.path else ""
        new = new_path(old, moves)
        if new != old:
            b = Bookmark(to_uri(new), b.label)
            changed.append(b)
        out.append(b)
    if not changed:
        return
    # fusion : le dossier d'arrivée avait déjà son signet
    kept = {b.path.rstrip("/") for b in out if b.path and not any(b is c for c in changed)}
    _save([b for b in out if not any(b is c for c in changed) or b.path not in kept], path, original)


def at(paths) -> dict:
    """{chemin: (nom choisi, rang)} des signets sur ces dossiers (folder_prefs.merge)."""
    wanted = {p.rstrip("/"): p for p in paths}
    out: dict = {}
    for i, b in enumerate(load(BOOKMARKS_FILE, for_update=True)):
        p = wanted.get(b.path.rstrip("/")) if b.path else None
        if p is not None:
            out.setdefault(p, (b.label, i))
    return out


def put(changes: dict):
    """Pose ({chemin: (nom, rang)}) ou retire (None) des signets, en une seule écriture."""
    items, original = _for_update(BOOKMARKS_FILE)
    gone = {p.rstrip("/") for p in changes}
    items = [b for b in items if not b.path or b.path.rstrip("/") not in gone]
    for p, value in sorted(((p, v) for p, v in changes.items() if v), key=lambda c: c[1][1]):
        items.insert(min(value[1], len(items)), Bookmark(to_uri(p), value[0]))
    _save(items, BOOKMARKS_FILE, original)
