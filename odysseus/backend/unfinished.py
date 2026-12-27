"""Noms cachés en cours : ce qu'une opération écrit à côté avant de lui donner son vrai nom, et ce qui est à
l'utilisateur mais passe un instant sous un nom à nous. Chacun est noté dans un petit carnet AVANT de servir. Odysseus
tué, session fermée, courant coupé, clé retirée au milieu : au démarrage suivant, ou quand le disque revient, `tidy` met
le morceau inachevé à la corbeille. Ce qui est entier, à lui ou à nous, n'est jamais jeté : il prend sa place, ou se
retrouve à côté, visible. Avant, des gigaoctets restaient là sans que rien ne les montre, et un fichier pris au vol
semblait avoir disparu.
Seuls les noms de ce carnet sont touchés, jamais tous ceux qu'on trouverait dans un dossier : sur un NAS, ils sont
peut-être à un autre PC, qui copie en ce moment."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import stat
import threading
import time
from typing import Optional

from gi.repository import Gio, GLib

from ..i18n import tr
from . import fsinfo

FOLDER = os.path.join(GLib.get_user_cache_dir(), "odysseus", "en-cours")      # un carnet par Odysseus qui tourne
KEEP_S = 365 * 24 * 3600         # une clé qui n'est jamais revenue
SYNC_S = 3                       # le noyau garderait le carnet trente secondes en mémoire, perdues avec le courant
RUN = secrets.token_hex(4)       # cet Odysseus-ci : tous ses noms cachés le portent
# Un morceau inachevé, à nous. Un élément entier, qui n'attend que son nom ; il est peut-être à l'utilisateur. Un dossier
# qu'on remplit : ses petits fichiers ne sont pas notés un par un, ce serait trop long ; leurs noms cachés ont une marque
# à eux, SMALL, que rien d'autre ne porte, et on les y cherchera
PIECE, WHOLE, TREE, SMALL = "morceau", "entier", "dossier", "petit"

_lock = threading.Lock()
_notes: dict[str, _Note] = {}    # nom caché -> sa note
_book: Optional[int] = None      # notre carnet, ouvert et verrouillé : celui que personne ne tient est à un mort
_book_path, _syncing = "", False
_volume = ("", "")               # le dernier dossier noté, et son disque
_mine = threading.local()        # la tâche en cours dans ce fil


class _Note:
    __slots__ = ("tmp", "name", "kind", "other", "volume", "at", "owner", "waiting", "line")

    def __init__(self, tmp: str, name: str, kind: str, other: str, volume: str, at: int, owner=None):
        self.name, self.kind, self.other, self.volume, self.at, self.owner = name, kind, other, volume, at, owner
        self.waiting = False     # plus personne ne s'en occupe : à `tidy`
        self.move(tmp)

    def move(self, tmp: str):
        self.tmp = tmp
        self.line = json.dumps((tmp, self.name, self.kind, self.other, self.volume, self.at)).encode() + b"\n"


def note(tmp: str, name: str, kind: str = PIECE, other: str = "", sure: bool = False, volume: str = "") -> str:
    """tmp va servir à écrire ce qui s'appellera name, dans le même dossier. WHOLE : il n'attend que ce nom, ou other.
    sure : pas avant que ce soit noté sur le disque."""
    global _volume
    path = tmp if tmp.startswith("/") else os.path.abspath(tmp)
    folder = path[:path.rindex("/")]
    with _lock:
        if volume:
            _volume = folder, volume
        elif _volume[0] != folder:
            _volume = folder, fsinfo.volume_key(folder + "/")
        if kind == WHOLE:
            _notes.pop(_root(tmp), None)         # commencé sans son extension
        _notes[tmp] = _Note(path, name, kind, other, _volume[1], int(time.time()), getattr(_mine, "task", None))
        _write(sure)
    return tmp


def fill(folder: str):
    """On commence à remplir ce dossier ; s'il a lui-même un nom caché, il est déjà noté, en entier."""
    if folder not in _notes:
        note(folder, os.path.basename(folder), TREE, RUN)


def filled(folder: str):
    if folder in _notes and _notes[folder].kind == TREE:
        forget(folder)


def stuck(tmp: str, name: str):
    """Ce morceau n'a pas pu être retiré (clé arrachée…). Noté avec son dossier jusque-là, il l'est maintenant à part ; sur
    le disque de ce dossier : le sien n'est peut-être déjà plus là."""
    if tmp not in _notes:
        path = os.path.abspath(tmp)
        note(tmp, name, volume=next((n.volume for n in list(_notes.values())
                                     if n.kind == TREE and path.startswith(n.tmp + "/")), ""))


def forget(tmp: str):
    """tmp a pris son vrai nom, ou a été retiré. Le carnet n'est pas réécrit : seul y compte un nom qui existe encore."""
    if tmp in _notes:
        with _lock:
            _notes.pop(tmp, None)
            if not _notes and getattr(_mine, "task", None) is None:      # F2, hors d'une tâche : personne ne le fermera
                _close()


def follow(old: str, new: str):
    """Un dossier vient de changer de nom : ce qui s'y trouve sous un nom caché aussi."""
    if not _notes:
        return
    old, new = old.rstrip("/"), new.rstrip("/")
    with _lock:
        moved = [(key, n) for key, n in _notes.items()
                 if n.tmp.startswith(old + "/") or n.kind == TREE and n.tmp == old]
        for key, n in moved:
            del _notes[key]
            n.move(new + n.tmp[len(old):])
            _notes[n.tmp] = n
        if moved:
            _write()


@contextlib.contextmanager
def task():
    """Le temps d'une tâche, dans son fil. À la fin, ses noms cachés ont tous servi ou disparu ; ceux qui restent (clé
    retirée au milieu, serveur qui a refusé) attendent `tidy`."""
    global _volume
    outer, _mine.task, _volume = getattr(_mine, "task", None), object(), ("", "")
    try:
        yield
    finally:
        me, _mine.task = _mine.task, outer
        left = [(key, n) for key, n in list(_notes.items()) if n.owner is me]
        for _key, n in left:
            n.waiting = n.kind != TREE and (not _there(n) or fsinfo.bounded(os.path.lexists, n.tmp, default=True))
        with _lock:
            for key, n in left:
                if not n.waiting:
                    _notes.pop(key, None)
            if not _notes:
                _close()


def waiting() -> bool:
    return any(n.waiting for n in list(_notes.values()))


def tidy() -> list:
    """Range ce qu'ont laissé les opérations arrêtées net. Peut attendre un serveur : jamais dans le fil principal.
    Renvoie [(« corbeille », « supprimé » ou « là », nom)]."""
    _adopt()
    with _lock:
        left = [(key, n) for key, n in _notes.items() if n.waiting]
        for _key, n in left:
            n.waiting = False                    # à nous : un autre `tidy` (une clé revient) ne s'en mêle pas
    out = []
    for key, n in sorted(left, key=lambda x: fsinfo.is_network(x[1].tmp)):       # en dernier : il peut se taire
        try:
            n.waiting = not _there(n)
            if n.waiting:
                continue
            out += _put_away(n)
        except FileNotFoundError:
            pass                                 # son dossier n'existe plus
        except OSError:
            n.waiting = True                     # une autre fois
            continue
        with _lock:
            _notes.pop(key, None)
    with _lock:
        if not _notes:
            _close()
    return out


def _put_away(n: _Note) -> list:
    from . import folder_prefs
    if n.kind == TREE:
        small, errors = re.compile(rf"\.odysseus-{SMALL}-{n.other}-[0-9a-f]+"), []
        found = [os.path.join(root, x) for root, _dirs, files in fsinfo.walk(n.tmp, onerror=errors.append)
                 for x in files if small.fullmatch(x)]
        for e in errors:
            if not isinstance(e, (FileNotFoundError, PermissionError)):
                raise e                          # NAS éteint : il paraîtrait vide
        return [_throw_away(path, n.name) for path in found]
    folder, base = os.path.split(n.tmp)
    # complété après coup : « ….7z », « ….7z.001 ». Rien d'autre qu'un point : « …-1f » n'est pas la suite de « …-1 »
    found = [os.path.join(folder, x) for x in sorted(os.listdir(folder)) if x == base or x.startswith(base + ".")]
    if n.kind == PIECE:
        return [_throw_away(path, n.name, path[len(n.tmp):]) for path in found]
    out = []
    for path in found:
        place = _give_place(path, folder, n)
        if n.other:                              # un lot : sa couleur, ses emblèmes l'avaient suivi sous ce nom
            folder_prefs.moved(path, place)
        out.append(("là", os.path.basename(place)))
    return out


def _throw_away(path: str, name: str, more: str = "") -> tuple:
    """Un morceau de name à la corbeille, sous un nom qui dit ce que c'est ; more : ce qui suivait son nom caché."""
    from . import fileops
    if stat.S_ISREG((s := os.lstat(path)).st_mode) and not s.st_size:        # rien à y retrouver
        os.remove(path)
        return "supprimé", name
    stem, ext = (name, "") if fsinfo.is_real_folder(path) else fileops.split_ext(name)
    with contextlib.suppress(OSError):           # nom trop long : il garde le sien
        # Traducteurs : nom donné, dans la corbeille, à ce qu'une copie interrompue avait commencé d'écrire
        shown = tr("{0} (inachevé)").format(stem) + (more or ext)
        path = fileops.place_new(path, os.path.join(os.path.dirname(path), shown))
    try:
        Gio.File.new_for_path(path).trash(None)
        return "corbeille", name
    except GLib.Error:                           # pas de corbeille ici (NAS…), ou plus de place, à cause de lui
        fileops.discard(path)
        return "supprimé", name


def _give_place(path: str, folder: str, n: _Note) -> str:
    """Sa place, sinon l'autre ; prises toutes les deux : « nom (2) »."""
    from . import fileops
    for name in filter(None, (n.name, n.other)):
        with contextlib.suppress(FileExistsError):
            fileops._rename_new(path, os.path.join(folder, name))
            return os.path.join(folder, name)
    return fileops.place_new(path, os.path.join(folder, n.name))


def _there(n: _Note) -> bool:
    """Son disque est-il branché, son partage monté ?"""
    return fsinfo.volume_key(os.path.dirname(n.tmp) + "/") == n.volume and \
        fsinfo.bounded(os.path.lexists, n.volume, default=True)


def _root(tmp: str) -> str:
    """Le nom caché tel qu'il a été tiré, sans l'extension ajoutée ensuite."""
    folder, base = os.path.split(tmp)
    end = base.find(".", 1)
    return tmp if end < 0 else os.path.join(folder, base[:end])


# -- le carnet ---------------------------------------------------------------------------------------------------------

def _write(sure: bool = False):
    """Toutes les notes, d'un trait, en tête du carnet. Ce qui dépasse n'est pas coupé : une vieille ligne ne gêne pas."""
    global _book, _syncing
    try:
        if _book is None:
            _book = _open()
        if _book >= 0:
            os.pwrite(_book, b"".join(n.line for n in _notes.values()), 0)
            if sure:
                os.fdatasync(_book)
            elif not _syncing:
                _syncing = True
                timer = threading.Timer(SYNC_S, _sync)
                timer.daemon = True
                timer.start()
    except OSError:
        pass                     # plus de place… : l'opération passe avant


def _sync():
    """Le carnet sur le disque, sans faire attendre l'opération."""
    global _syncing
    with _lock:
        _syncing = False
        fd = os.dup(_book) if _book is not None and _book >= 0 else -1
    if fd >= 0:
        with contextlib.suppress(OSError):
            os.fdatasync(fd)
        os.close(fd)


def _open() -> int:
    """Notre carnet ; -1 là où l'on ne peut pas le verrouiller, un autre Odysseus le prendrait pour celui d'un mort."""
    global _book_path
    for _attempt in range(3):
        name = f"{os.uname().nodename}-{os.getpid()}-{secrets.token_hex(4)}"
        early, _book_path = os.path.join(FOLDER, "." + name), os.path.join(FOLDER, name)
        fd = -1
        try:
            os.makedirs(FOLDER, 0o700, exist_ok=True)
            fd = os.open(early, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.rename(early, _book_path)         # verrouillé AVANT de porter son nom
            return fd
        except OSError:
            if fd >= 0:                          # un autre Odysseus, qui range, l'a pris à l'instant : un autre nom
                os.close(fd)
                with contextlib.suppress(OSError):
                    os.unlink(early)
    return -1


def _close():
    global _book
    if _book is not None and _book >= 0:
        with contextlib.suppress(OSError):
            os.unlink(_book_path)
        os.close(_book)
    _book = None


def _adopt():
    """Carnets que plus personne ne tient, sur ce PC : leurs notes passent dans le nôtre, à ranger."""
    try:
        names = os.listdir(FOLDER)
    except OSError:
        return
    for name in names:
        path = os.path.join(FOLDER, name)
        if not name.lstrip(".").startswith(os.uname().nodename + "-"):
            continue                             # dossier personnel partagé entre deux PC
        with contextlib.suppress(OSError), open(path, "rb+") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            found = [n for line in f if (n := _read(line))]
            with _lock:
                for n in found:
                    _notes.setdefault(n.tmp, n)
                if found:
                    _write(sure=True)
            os.unlink(path)


def _read(line: bytes) -> Optional[_Note]:
    """Une ligne de carnet ; None si elle est abîmée (tué pendant l'écriture, courant coupé) ou trop vieille."""
    try:
        tmp, name, kind, other, volume, at = json.loads(line)
        ours = other.isalnum() if kind == TREE else os.path.basename(tmp).startswith((".odysseus-", "odysseus-"))
        if not (ours and tmp.startswith("/") and kind in (PIECE, WHOLE, TREE) and name and "/" not in name + other
                and volume.startswith("/") and time.time() - at < KEEP_S):
            return None
        n = _Note(tmp, name, kind, other, volume, at)
        n.waiting = True
        return n
    except (ValueError, TypeError, AttributeError):
        return None
