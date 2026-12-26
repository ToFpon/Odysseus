"""Réécrire un fichier sans risque, et garder l'original pour Ctrl+Z (étiquettes audio, métadonnées photo, F8, Annoter).

`rewrite` : le fichier n'est jamais modifié sur place — copie cachée dans le même dossier (avec la même
extension : mutagen reconnaît un MP3 sans étiquette à son nom), modification de la copie, mise sur disque,
échange d'un coup. Un lien symbolique est suivi (c'est sa cible qui change, le lien reste un lien) ; un
fichier à plusieurs liens durs est refusé (l'échange casserait les autres liens) ; propriétaire et groupe
sont gardés quand c'est permis (dossier partagé en groupe).

`Backups` : l'original est gardé tel quel dans ~/.cache/odysseus/undo, par lien dur (même disque : rien
n'est copié) ou par copie (autre disque, 512 Mo au plus par opération) ; Ctrl+Z le remet à l'identique,
octet pour octet — pochettes secondaires, étiquettes inconnues, version ID3 comprises. Balayé au
démarrage au-delà d'un jour.
"""

from __future__ import annotations

import contextlib
import filecmp
import os
import secrets
import shutil
import time
from dataclasses import replace
from typing import Callable, Optional

from gi.repository import GLib

from ..i18n import tr
from . import fileops, fsinfo
from .engine import Job, Original

UNDO_DIR = os.path.join(GLib.get_user_cache_dir(), "odysseus", "undo")
COPY_LIMIT = 512 * 1024 * 1024


class MultipleLinks(OSError):
    pass


def _fsync(path: str):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def real(path: str) -> str:
    return os.path.realpath(path)


def _own_links(st: os.stat_result) -> int:
    """Liens durs vers ce fichier posés par nos propres sauvegardes (~/.cache/odysseus/undo) : ils ne
    comptent pas comme « plusieurs liens » — sinon la modification suivant une sauvegarde était refusée."""
    n = 0
    try:
        ops = list(os.scandir(UNDO_DIR))
    except OSError:
        return 0
    for op in ops:
        try:
            for e in os.scandir(op.path):
                s = e.stat(follow_symlinks=False)
                if s.st_ino == st.st_ino and s.st_dev == st.st_dev:
                    n += 1
        except OSError:
            continue
    return n


def _other_names(st: os.stat_result) -> bool:
    return st.st_nlink > 1 and st.st_nlink - _own_links(st) > 1


def rewrite(path: str, edit: Callable[[str], None], job: Optional[Job] = None) -> str:
    """Applique `edit(copie)` à une copie cachée de `path` (cible réelle d'un lien), puis l'échange avec
    l'original. Renvoie le chemin réellement réécrit. L'original reste intact en cas d'échec. job : pour suivre et
    annuler le trajet d'un gros fichier rangé sur un partage."""
    original = Original.read(path)
    target = original.target
    if _other_names(os.stat(target)):
        raise MultipleLinks(0, tr("Ce fichier a plusieurs liens durs : le modifier les séparerait"))
    tmp = fileops.work_copy(target, "edit", job)
    try:
        os.chmod(tmp, (os.stat(tmp).st_mode & 0o7777) | 0o200)     # photo / morceau en lecture seule : copie modifiable
        edit(tmp)
        _fsync(tmp)
        fileops.swap_in(tmp, original, path, job)
        fileops._fsync_dir(os.path.dirname(target))
        return target
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def restore(backup: str, path: str, *, expected: Optional[tuple] = None):
    """Remet `backup` sous `path` (cible réelle d'un lien), par une copie cachée échangée d'un coup :
    la sauvegarde reste intacte (Rétablir / annuler de nouveau). Si l'historique fournit une
    empreinte, vérifier taille et date sur la même cible que celle à surveiller pendant la copie."""
    try:
        original = Original.read(path)
    except FileNotFoundError:
        if expected is not None:
            raise
        original = None
    else:
        if expected is not None and (original.size, original.mtime_ns) != tuple(expected)[:2]:
            raise OSError(0, tr("Modifié depuis : laissé tel quel"))
    target = original.target if original else real(path)
    folder = os.path.dirname(target)
    tmp = fileops.work_name(folder, "edit") + os.path.splitext(target)[1].lower()
    try:
        fileops.copy2(backup, tmp)
        _fsync(tmp)
        if original:
            fileops.swap_in(tmp, original, path)
        else:
            fileops.pose(tmp, target)
        fileops._fsync_dir(folder)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Backups:
    """Versions gardées pour Ctrl+Z, dans un dossier propre à l'opération."""

    def __init__(self, kind: str = "edit"):
        self.dir = os.path.join(UNDO_DIR, f"{int(time.time())}-{kind}-{secrets.token_hex(4)}")
        self.copied = 0
        self.n = 0

    @staticmethod
    def stamp(path: str) -> tuple:
        """Empreinte légère de l'état d'un fichier (taille, date à la nanoseconde, inode)."""
        fsinfo.ask_server(path := real(path))
        st = os.stat(path)
        return (st.st_size, st.st_mtime_ns, st.st_ino)

    def keep(self, path: str) -> Optional[str]:
        """Garde l'état actuel de `path` ; None s'il est trop gros pour être copié (autre disque), ou faute de place : le
        dossier personnel plein n'empêche pas d'écrire ailleurs."""
        src = real(path)
        st = os.stat(src)
        self.n += 1
        dst = os.path.join(self.dir, str(self.n))
        try:
            os.makedirs(self.dir, exist_ok=True)
            # même disque : lien dur, instantané, rien n'est copié. Pas d'un fichier qui a déjà un autre nom ailleurs :
            # ce qu'on y écrirait ensuite changerait aussi la version gardée
            if not _other_names(st):
                with contextlib.suppress(OSError):
                    os.link(src, dst)
                    return dst
            if self.copied + st.st_size > COPY_LIMIT:
                return None
            shutil.copy2(src, dst)
        except OSError:
            self.drop(dst)                             # pas de copie entamée laissée là un jour
            return None
        self.copied += st.st_size
        return dst

    def take(self, path: str, original: Original) -> tuple[str, Original]:
        """Garde la version relevée par `original`, juste avant de la remplacer ("" : pas possible). Rend aussi de quoi la
        contrôler à partir de maintenant : le lien dur vient de changer son ctime."""
        original.check(path)
        kept, now = self.keep(path) or "", Original.read(path)
        if replace(now, ctime_ns=original.ctime_ns) != original:
            self.drop(kept)
            raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)
        return kept, now

    @staticmethod
    def drop(kept: str):
        """Cette version ne servira pas : rien n'a été remplacé, ou elle est incomplète."""
        with contextlib.suppress(OSError):
            os.unlink(kept)


def replay(step: tuple, redo: bool, versions: Backups) -> tuple:
    """Annuler (ou rétablir) une réécriture : le fichier reprend sa version d'avant (ou d'après), s'il est encore tel que
    nous l'avions laissé. step : (fichier, version d'avant, d'après, empreinte[, sauvegarde .bak de F8]) ; la version
    d'après peut n'être gardée que maintenant (""). Rend l'élément à jour, pour l'autre pile."""
    path, before, after, stamp, *bak = step
    src = after if redo else before
    values = isinstance(src, tuple) and src and src[0] == "values"         # MKV modifié sur place
    if not values and not (src and os.path.exists(src)):
        raise OSError(2, tr("Version gardée introuvable"))
    # empreinte notée juste après notre écriture (pas celle de la sauvegarde « après » : c'est un lien dur vers le
    # fichier, une modification sur place par un autre programme la suivrait)
    if Backups.stamp(path)[:2] != tuple(stamp)[:2]:
        raise OSError(0, tr("Modifié depuis : laissé tel quel"))
    if values:
        from . import tags
        try:
            tags.put_values(path, src[1])
        except (ValueError, RuntimeError, SyntaxError) as e:
            # SyntaxError : xml ParseError — un fichier en erreur ne doit pas faire perdre l'annulation des suivants
            raise OSError(0, str(e)) from None
    else:
        after = after or versions.keep(path) or ""
        restore(src, path, expected=stamp)
    return path, before, after, Backups.stamp(path), *(_bak(b, before, redo) for b in bak)


def _bak(bak: str, before: str, redo: bool) -> str:
    """La sauvegarde .bak faite avec un remplacement (F8) s'en va quand il est annulé : le fichier a retrouvé ce contenu
    (comparé, elle peut avoir servi à autre chose). « Rétablir » la refait."""
    with contextlib.suppress(OSError):
        if redo:
            tmp = fileops.work_name(os.path.dirname(bak), "remplacer")
            fileops.copy2(before, tmp)
            return fileops.place_new(tmp, bak)
        if filecmp.cmp(bak, before, shallow=False):
            os.unlink(bak)
    return bak


def sweep(max_age: float = 24 * 3600):
    """Au démarrage : versions gardées de plus d'un jour retirées (et l'ancien dossier photo-undo), copies de travail
    d'un Odysseus tué (fileops.work_dir)."""
    old = os.path.join(GLib.get_user_cache_dir(), "odysseus", "photo-undo")
    for base in (UNDO_DIR, old, fileops.WORK_DIR):
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        now = time.time()
        for e in entries:
            try:
                if now - e.stat(follow_symlinks=False).st_mtime > max_age:
                    os.remove(e.path) if e.is_file() else shutil.rmtree(e.path, ignore_errors=True)
            except OSError:
                pass
