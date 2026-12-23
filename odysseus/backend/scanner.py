"""Lecture rapide des dossiers.

Mesuré sur 100 000 fichiers : énumération GIO + objets Python ≈ 1,3 s ; os.scandir seul ≈ 0,07 s,
avec stat() ≈ 0,4 s. On lit donc les dossiers locaux avec os.scandir dans un fil d'exécution,
en deux temps : noms et types d'abord (d_type, sans appel système supplémentaire), triés et
affichés tout de suite ; tailles et dates ensuite. Aucun objet GTK n'est créé ici : le modèle
de la vue ne fabrique un objet que pour les lignes réellement affichées.

Les emplacements non locaux (trash://, sftp:// via GVfs…) passent par GIO, toujours hors du fil
principal.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import os
import stat as st
import threading
from typing import Callable, Optional

from gi.repository import Gio, GLib

from ..i18n import tr
from . import fsinfo


def trash_orig_path(info) -> Optional[str]:
    """trash::orig-path d'un élément de la corbeille. Nom non UTF-8 : PyGObject refuse la chaîne
    d'octets (UnicodeDecodeError) — un seul fichier « caf\\xe9 » cassait toute la page Corbeille et
    l'annulation des mises à la corbeille ; on passe par la forme échappée de GIO."""
    if not info.has_attribute("trash::orig-path"):
        return None
    try:
        return info.get_attribute_byte_string("trash::orig-path")
    except UnicodeDecodeError:
        import codecs
        text = info.get_attribute_as_string("trash::orig-path") or ""
        return os.fsdecode(codecs.escape_decode(text.encode("latin-1", "replace"))[0]) or None

# lien symbolique dont la cible n'existe pas : le type que GIO (donc Nautilus) lui donne
BROKEN_LINK = "inode/symlink"

# Un seul fil lit le disque à la fois. Deux fils Python qui enchaînent des appels système
# (scandir, stat) se disputent le verrou global de l'interpréteur : chaque appel le rend puis
# attend jusqu'à 5 ms pour le reprendre (« effet de convoi »). Mesuré : 100 000 stat() passent
# de 0,4 s à plus de 5 s dès que deux lectures tournent en parallèle. C'est très probablement la
# lenteur pathologique observée autrefois dans Dual Panel. En sérialisant les lectures, chaque
# dossier est lu à pleine vitesse, l'un après l'autre.
SCAN_LOCK = threading.Lock()
SCAN_WAIT = 0.3      # attente maximale du verrou (secondes)


@contextlib.contextmanager
def scan_slot(timeout: float = SCAN_WAIT):
    """Tour de lecture disque. L'attente est plafonnée : si le détenteur reste bloqué (clé USB ou
    montage réseau qui ne répond plus, stat() figé), les autres lectures continuent sans lui au lieu
    de geler tous les panneaux — au pire on retrouve l'effet de convoi le temps du blocage."""
    got = SCAN_LOCK.acquire(timeout=timeout)
    try:
        yield got
    finally:
        if got:
            SCAN_LOCK.release()

ATTRS = ("standard::name,standard::display-name,standard::type,standard::size,standard::is-hidden,"
         "standard::is-backup,standard::is-symlink,standard::fast-content-type,standard::icon,"
         "time::modified,unix::mode,unix::uid,trash::orig-path,trash::deletion-date,standard::target-uri")


def _hidden_name(name: str) -> bool:
    return name.startswith(".") or name.endswith("~")


class Rec:
    """Un élément de dossier, sans aucun objet GTK."""
    __slots__ = ("name", "path", "uri", "is_dir", "is_link", "size", "mtime", "mode", "uid", "hidden",
                 "key", "ctype", "stat_ok", "extra", "obj", "gid")

    def __init__(self, name: str, path: Optional[str], is_dir: bool, is_link: bool = False):
        self.name = name
        self.path = path            # chemin local, ou None pour un emplacement GIO pur
        self.uri = None             # URI pour les emplacements non locaux
        self.is_dir = is_dir
        self.is_link = is_link
        self.size = 0
        self.mtime = 0.0
        self.mode = 0
        self.uid = -1
        self.gid = -1
        self.hidden = _hidden_name(name)
        self.key = None
        self.ctype = None
        self.stat_ok = False
        self.extra = None           # dict facultatif : nombre d'éléments, durée, miniature, emblèmes…
        self.obj = None             # objet GObject créé à la demande par le modèle

    # -- accès pratiques ---------------------------------------------------
    def get(self, k, default=None):
        return self.extra.get(k, default) if self.extra else default

    def set(self, k, v):
        if self.extra is None:
            self.extra = {}
        self.extra[k] = v

    @property
    def gfile(self) -> Gio.File:
        return Gio.File.new_for_path(self.path) if self.path else Gio.File.new_for_uri(self.uri)

    @property
    def content_type(self) -> str:
        if self.ctype is None:
            if self.is_dir:
                self.ctype = "inode/directory"
            else:
                self.ctype = Gio.content_type_guess(self.name, None)[0] or "application/octet-stream"
        return self.ctype

    @property
    def is_broken_link(self) -> bool:
        """Lien dont la cible n'existe pas : seul le lstat a répondu (son mode est celui du lien)."""
        return self.is_link and st.S_ISLNK(self.mode)

    @property
    def is_executable(self) -> bool:
        return bool(self.mode and st.S_ISREG(self.mode) and self.mode & 0o111)


def _glib_collate():
    lib = ctypes.CDLL(ctypes.util.find_library("glib-2.0") or "libglib-2.0.so.0")
    fn = lib.g_utf8_collate_key_for_filename
    fn.argtypes, fn.restype = [ctypes.c_char_p, ctypes.c_ssize_t], ctypes.c_void_p
    free = lib.g_free
    free.argtypes, free.restype = [ctypes.c_void_p], None
    return fn, free


_collate_fn, _g_free = _glib_collate()
_string_at = ctypes.string_at


def collate_key(name: str) -> bytes:
    """g_utf8_collate_key_for_filename, en octets bruts (ordre naturel de Nautilus : 2 < 10).

    La clé vient de strxfrm : selon la langue (de_DE…), elle contient des octets qui ne sont pas de
    l'UTF-8 (0xed pour certains caractères CJK, symboles…). Par PyGObject, qui la décode en texte,
    tout le dossier devenait illisible (« 'utf-8' codec can't decode byte 0xed »). Comparée octet
    par octet, comme le strcmp de GLib. Nom non UTF-8 : octets invalides remplacés (comme GLib)."""
    try:
        raw = name.encode("utf-8")
    except UnicodeEncodeError:
        raw = name.encode("utf-8", "surrogateescape").decode("utf-8", "replace").encode("utf-8")
    if b"\0" in raw:
        raw = raw.replace(b"\0", b"")
    ptr = _collate_fn(raw, -1)
    key = _string_at(ptr)
    _g_free(ptr)
    return key


def sort_name(name: str) -> bytes:
    """Clé de tri des noms identique à Nautilus (g_utf8_collate_key_for_filename : 2 < 10).

    Comme Nautilus, les noms commençant par « . » ou « # » (fichiers cachés, sauvegardes)
    passent après les autres."""
    return (b"1" if name[:1] in (".", "#") else b"0") + collate_key(name)


def apply_stat(r: Rec, s: os.stat_result):
    r.size = s.st_size
    r.mtime = s.st_mtime
    r.mode = s.st_mode
    r.uid = s.st_uid
    r.gid = s.st_gid
    r.stat_ok = True
    if st.S_ISLNK(s.st_mode):
        r.ctype = BROKEN_LINK           # seul le lstat a répondu : lien cassé (« Lien (brisé) »)
    elif not r.is_dir and r.ctype is None:
        r.ctype = sniff_type(r.name, r.path, s)


_SPECIAL = ((st.S_ISFIFO, "inode/fifo"), (st.S_ISSOCK, "inode/socket"), (st.S_ISCHR, "inode/chardevice"),
            (st.S_ISBLK, "inode/blockdevice"))


def sniff_type(name: str, path: Optional[str], s: os.stat_result) -> Optional[str]:
    """Type comme Nautilus (attribut standard::content-type de GIO) : fichier vide →
    application/x-zerosize ; nom qui ne suffit pas (.bashrc, script.sh.bck1, .service…) → le début
    du fichier est lu. Appelé dans le fil de lecture du dossier, jamais dans l'interface."""
    for test, ctype in _SPECIAL:
        if test(s.st_mode):
            return ctype
    if not st.S_ISREG(s.st_mode):
        return None
    if s.st_size == 0:
        return "application/x-zerosize"
    guess, uncertain = Gio.content_type_guess(name, None)
    if not uncertain or not path:
        return guess or None
    try:
        with open(path, "rb") as fh:
            data = fh.read(4096)
    except OSError:
        return guess or None
    return Gio.content_type_guess(name, data)[0] or guess or None


def read_hidden_file(folder: str) -> set:
    """Fichier « .hidden » de Nautilus : un nom par ligne, masqué comme un fichier caché."""
    try:
        with open(os.path.join(folder, ".hidden"), encoding="utf-8", errors="surrogateescape") as fh:
            return {line.rstrip("\n") for line in fh if line.strip()}
    except OSError:
        return set()


def scan_local(path: str, cancel: threading.Event, with_stat: bool = True) -> list[Rec]:
    """Liste un dossier local. Lève OSError si le dossier est illisible."""
    out, here = [], not fsinfo.is_network(path)
    hidden_extra = read_hidden_file(path)
    with os.scandir(path) as it:
        for e in it:
            if cancel.is_set():
                return []
            try:
                is_link = e.is_symlink()
                if is_link and here and fsinfo.is_network(e.path):
                    # raccourci vers un NAS : éteint, il retenait la lecture de tout le dossier (« ~ », souvent)
                    if (r := rec_for_path(e.path, hidden_extra, patience=2)) is not None:
                        out.append(r)
                    continue
                is_dir = e.is_dir()
            except OSError:
                is_link, is_dir = True, False
            r = Rec(e.name, e.path, is_dir, is_link)
            if hidden_extra and e.name in hidden_extra:
                r.hidden = True
            r.key = sort_name(e.name)
            if with_stat:
                try:
                    apply_stat(r, e.stat())
                except OSError:
                    try:
                        apply_stat(r, e.stat(follow_symlinks=False))
                    except OSError:
                        pass
            out.append(r)
    return out


def stat_all(recs: list[Rec], cancel: threading.Event, every: int = 0, on_chunk: Optional[Callable] = None):
    """Complète tailles et dates (second temps du chargement)."""
    for i, r in enumerate(recs):
        if cancel.is_set():
            return
        if r.stat_ok or not r.path:
            continue
        try:
            apply_stat(r, os.stat(r.path))
        except OSError:
            try:
                apply_stat(r, os.lstat(r.path))
            except OSError:
                pass
        if every and on_chunk and i and i % every == 0:
            on_chunk()


def trash_origin_label(orig: str) -> str:
    """Dossier d'origine d'un élément de la corbeille, comme Nautilus : relatif au dossier personnel
    (« Images/Captures d'écran »), « Dossier personnel », ou chemin complet ailleurs."""
    parent = os.path.dirname(orig.rstrip("/")) or "/"
    home = os.path.expanduser("~")
    if parent == home:
        return tr("Dossier personnel")
    if parent.startswith(home + os.sep):
        return os.path.relpath(parent, home)
    return parent


def rec_from_info(info: Gio.FileInfo, parent: Gio.File) -> Rec:
    # Lecture par get_attribute_* : certains backends GVfs (réseau, Freebox…) ne fournissent pas
    # tous les attributs, et get_is_hidden(), get_size()… émettent alors des avertissements critiques.
    name = info.get_name()
    child = parent.get_child(name)
    ftype = Gio.FileType(info.get_attribute_uint32("standard::type"))
    is_dir = ftype == Gio.FileType.DIRECTORY
    r = Rec(info.get_attribute_string("standard::display-name") or name, child.get_path(), is_dir,
            info.get_attribute_boolean("standard::is-symlink"))
    r.uri = child.get_uri()
    if fsinfo.is_gio_only_uri(r.uri):
        # Google Drive / OneDrive : le chemin FUSE n'a que des identifiants (copier dehors donnait des
        # fichiers « 1AbC… ») ; tout passe par l'URI, comme pour admin://
        r.path = None
        remember_name(r.uri, r.name)
    r.hidden = (info.get_attribute_boolean("standard::is-hidden")
                or info.get_attribute_boolean("standard::is-backup"))
    r.size = info.get_attribute_uint64("standard::size")
    r.mtime = float(info.get_attribute_uint64("time::modified") or 0)
    r.mode = info.get_attribute_uint32("unix::mode") or 0
    r.stat_ok = True
    r.ctype = info.get_attribute_string("standard::fast-content-type") or None
    r.key = sort_name(r.name)
    orig = trash_orig_path(info)
    if orig:
        r.set("orig_path", orig)
        r.set("location", trash_origin_label(os.fsdecode(orig)))      # colonne « Emplacement d'origine »
        dt = info.get_attribute_string("trash::deletion-date")
        if dt:
            r.set("deletion_date", dt)
            when = GLib.DateTime.new_from_iso8601(dt, GLib.TimeZone.new_local())
            if when is not None:
                r.set("trashed", float(when.to_unix()))           # « Mis à la corbeille le » (Nautilus)
    target = info.get_attribute_string("standard::target-uri")
    if target:
        r.set("target_uri", target)
    if ftype == Gio.FileType.MOUNTABLE:
        r.set("mountable", True)
        r.is_dir = True
    elif ftype == Gio.FileType.SHORTCUT and target and not target.startswith("file:"):
        r.is_dir = True     # partage réseau (Freebox, smb, dns-sd…) : pas de requête réseau ici
    elif ftype == Gio.FileType.SHORTCUT and target:
        try:
            tf = Gio.File.new_for_uri(target)
            r.is_dir = tf.query_file_type(Gio.FileQueryInfoFlags.NONE, None) == Gio.FileType.DIRECTORY
            if tf.get_path():
                r.path = tf.get_path()
        except GLib.Error:
            pass
    icon = info.get_attribute_object("standard::icon")
    if icon is not None and not r.path:
        r.set("gicon", icon)
    return r


# Google Drive / OneDrive : URI → nom affiché (l'URI ne porte que des identifiants). Rempli par les
# lectures (fil) ; lu par le titre et la barre de chemin, sans requête sur le fil principal.
_display_names: dict[str, str] = {}


def display_name(uri: str) -> Optional[str]:
    return _display_names.get(uri.rstrip("/") or uri)


def remember_name(uri: str, name: str):
    if name:
        _display_names[uri.rstrip("/") or uri] = name


def ask_name(uri: str) -> str:
    """`display_name`, demandé au service si aucune lecture ne l'a encore donné ; vide sans réponse."""
    if display_name(uri) is None:
        with contextlib.suppress(GLib.Error):
            info = Gio.File.new_for_uri(uri).query_info("standard::display-name", Gio.FileQueryInfoFlags.NONE, None)
            remember_name(uri, info.get_attribute_string("standard::display-name") or "")
    return display_name(uri) or ""


def _learn_ancestors(gfile: Gio.File, cancellable):
    """Noms du dossier lu et de ses parents (barre de chemin), une requête par nom encore inconnu."""
    f = gfile
    while f is not None:
        uri = f.get_uri()
        if display_name(uri) is None:
            try:
                info = f.query_info("standard::display-name", Gio.FileQueryInfoFlags.NONE, cancellable)
                remember_name(uri, info.get_attribute_string("standard::display-name") or "")
            except GLib.Error:
                pass
        f = f.get_parent()


def scan_gio(gfile: Gio.File, cancel: threading.Event) -> list[Rec]:
    """Liste un emplacement GIO (corbeille, réseau). Lève GLib.Error."""
    cancellable = Gio.Cancellable()
    out = []
    if fsinfo.is_gio_only_uri(gfile.get_uri()):
        _learn_ancestors(gfile, cancellable)
    en = gfile.enumerate_children(ATTRS, Gio.FileQueryInfoFlags.NONE, cancellable)
    try:
        while not cancel.is_set():
            info = en.next_file(cancellable)   # (next_files n'existe qu'en asynchrone en Python)
            if info is None:
                break
            out.append(rec_from_info(info, gfile))
    finally:
        en.close(None)
    return out


GVFS_ATTRS = ("standard::name,standard::type,standard::size,standard::is-hidden,standard::is-backup,"
              "standard::is-symlink,standard::fast-content-type,time::modified,unix::mode,unix::uid,"
              "unix::gid,access::can-write")


def gvfs_uri(path: str) -> Optional[str]:
    """URI GIO d'un dossier vu par le chemin FUSE de GVfs (/run/user/UID/gvfs/smb-share:…), sinon None.
    À appeler dans un fil : GIO demande au démon GVfs à quel montage le chemin appartient."""
    where, _point, kind = fsinfo.place(path + "/")
    if kind != "fuse.gvfsd-fuse":
        return None
    uri = Gio.File.new_for_path(where).get_uri()
    return None if uri.startswith("file:") else uri


def scan_gvfs(path: str, uri: str, cancel: threading.Event) -> list[Rec]:
    """Partage GVfs (smb, sftp, ftp…) lu par GIO, comme Nautilus, mais avec les chemins FUSE : copier,
    coller, conflits, corbeille restent ceux des dossiers locaux. Par le chemin FUSE, chaque élément
    coûte au moins un aller-retour réseau (lister puis un stat chacun) : 55 éléments au 6e niveau d'un
    partage SMB derrière 30 ms de latence = 73 s + 72 s, contre 0,3 s par GIO, qui lit le dossier en
    quelques requêtes (retour d'utilisateur : NAS en Wi-Fi lent, « une minute ou plus » par dossier).
    Valeurs comme le stat de gvfsd-fuse : droits 0700 (sans écriture si access::can-write est faux),
    propriétaire = l'utilisateur, date à la seconde. Lève GLib.Error."""
    gfile = Gio.File.new_for_uri(uri)
    out = []
    cancellable = Gio.Cancellable()
    en = gfile.enumerate_children(GVFS_ATTRS, Gio.FileQueryInfoFlags.NONE, cancellable)
    uid, gid = os.getuid(), os.getgid()
    try:
        while not cancel.is_set():
            info = en.next_file(cancellable)
            if info is None:
                break
            name = info.get_name()
            ftype = Gio.FileType(info.get_attribute_uint32("standard::type"))
            is_link = info.get_attribute_boolean("standard::is-symlink")
            r = Rec(name, os.path.join(path, name), ftype == Gio.FileType.DIRECTORY, is_link)
            if info.get_attribute_boolean("standard::is-hidden") or info.get_attribute_boolean("standard::is-backup"):
                r.hidden = True
            r.key = sort_name(name)
            r.size = info.get_attribute_uint64("standard::size")
            r.mtime = float(info.get_attribute_uint64("time::modified") or 0)
            kind = st.S_IFDIR if r.is_dir else (st.S_IFLNK if ftype == Gio.FileType.SYMBOLIC_LINK else st.S_IFREG)
            if info.has_attribute("unix::mode"):
                r.mode = info.get_attribute_uint32("unix::mode")
            else:
                perms = 0o700
                if info.has_attribute("access::can-write") and not info.get_attribute_boolean("access::can-write"):
                    perms &= ~0o200
                r.mode = kind | perms
            r.uid = info.get_attribute_uint32("unix::uid") if info.has_attribute("unix::uid") else uid
            r.gid = info.get_attribute_uint32("unix::gid") if info.has_attribute("unix::gid") else gid
            r.stat_ok = True
            if not r.is_dir:
                r.ctype = (("application/x-zerosize" if r.size == 0 and ftype == Gio.FileType.REGULAR else None)
                           or info.get_attribute_string("standard::fast-content-type") or None)
            out.append(r)
    finally:
        en.close(None)
    # « .hidden » lu seulement s'il est dans la liste, et par GIO : l'ouvrir par FUSE coûtait une requête
    # au serveur à chaque dossier, même absent (WebDAV : un PROPFIND de plus par dossier ouvert)
    if not cancel.is_set() and any(r.name == ".hidden" for r in out):
        hidden_extra = _read_hidden_gio(gfile.get_child(".hidden"), cancellable)
        for r in out:
            if r.name in hidden_extra:
                r.hidden = True
    return out


def _read_hidden_gio(gfile: "Gio.File", cancellable=None) -> set:
    try:
        ok, data, _etag = gfile.load_contents(cancellable)
    except GLib.Error:
        return set()
    text = bytes(data).decode("utf-8", "surrogateescape")
    # Même traitement des fins de ligne que open() en mode texte dans read_hidden_file.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return {line for line in text.split("\n") if line.strip()}


def rec_for_path(path: str, hidden: Optional[set] = None, patience: float = 0.3) -> Optional[Rec]:
    """Un seul élément (événement de surveillance du dossier). `hidden` : noms du « .hidden » du dossier déjà
    lus (un lot de changements le lit UNE fois, pas une par fichier — relevé par Codex) ; None : lu ici.
    `patience` : ce qu'on attend un NAS, au bout d'un raccourci."""
    name = os.path.basename(path)
    try:
        s = os.lstat(path)
    except OSError:
        return None
    is_link, silent = st.S_ISLNK(s.st_mode), False
    if is_link:
        target = fsinfo.bounded(_target, path, timeout=patience, default=False)
        s, silent = target or s, target is False
    r = Rec(name, path, st.S_ISDIR(s.st_mode), is_link)
    r.key = sort_name(name)
    if name in (read_hidden_file(os.path.dirname(path)) if hidden is None else hidden):
        r.hidden = True
    apply_stat(r, s)
    if silent:                 # NAS éteint, et non lien cassé : un dossier, sauf si son nom dit « vidéo », « photo »…
        guess, r.is_dir = Gio.content_type_guess(name, None)
        r.ctype, r.mode = (None, st.S_IFDIR | 0o755) if r.is_dir else (guess, st.S_IFREG | 0o644)
    return r


def _target(link: str) -> Optional[os.stat_result]:
    """Ce que montre un raccourci ; None : cassé."""
    try:
        return os.stat(link)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Tri
# ---------------------------------------------------------------------------

SORT_KEYS = ("name", "size", "type", "date", "duration", "perms", "owner", "location", "packed")


def _key_func(key: str) -> Callable:
    if key == "size":
        return lambda r: (r.get("count", -1) if r.is_dir else r.size, r.key)
    if key == "date":           # corbeille : date de mise à la corbeille, comme Nautilus
        return lambda r: (r.get("trashed", r.mtime), r.key)
    if key == "type":
        return lambda r: (type_description(r.content_type), r.key)
    if key == "duration":
        return lambda r: (r.get("duration", -1.0), r.key)
    if key == "perms":
        return lambda r: (r.mode & 0o7777, r.key)
    if key == "owner":
        return lambda r: (owner_name(r.uid), r.key)
    if key == "location":
        return lambda r: (r.get("location", ""), r.key)
    if key == "packed":
        return lambda r: (r.get("packed", -1), r.key)
    return lambda r: r.key


def sort_recs(recs: list[Rec], key: str = "name", reverse: bool = False, folders_first: bool = True) -> list[Rec]:
    """Trie comme Nautilus : l'ordre inverse garde les dossiers en tête."""
    kf = _key_func(key)
    if folders_first:
        dirs = [r for r in recs if r.is_dir]
        files = [r for r in recs if not r.is_dir]
        dirs.sort(key=kf, reverse=reverse)
        files.sort(key=kf, reverse=reverse)
        return dirs + files
    return sorted(recs, key=kf, reverse=reverse)


_type_desc: dict = {}


def type_description(ctype: str) -> str:
    if ctype == BROKEN_LINK:
        return tr("Lien (brisé)")        # comme Nautilus (nautilus_file_get_type_as_string)
    d = _type_desc.get(ctype)
    if d is None:
        d = _type_desc[ctype] = Gio.content_type_get_description(ctype) or ctype
    return d


_owners: dict = {}


def owner_name(uid: int) -> str:
    if uid < 0:
        return ""
    n = _owners.get(uid)
    if n is None:
        try:
            import pwd
            n = pwd.getpwuid(uid).pw_name
        except (KeyError, ImportError):
            n = str(uid)
        _owners[uid] = n
    return n


# Ne pas charger un gros fichier pour une simple cellule du dossier parent.
_COUNT_HIDDEN_LIMIT = 1024 * 1024


def _count_gvfs(uri: str, show_hidden: bool) -> int:
    # Une seule énumération, sans requête par enfant. Le .hidden peut arriver en dernier.
    folder = Gio.File.new_for_uri(uri)
    attrs = "standard::name"
    if not show_hidden:
        attrs += ",standard::type,standard::size,standard::is-hidden,standard::is-backup"
    en = folder.enumerate_children(attrs, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
    names = []
    has_hidden = False
    try:
        if show_hidden:
            n = 0
            while en.next_file(None) is not None:
                n += 1
            return n
        while (info := en.next_file(None)) is not None:
            name = info.get_name()
            if name == ".hidden":
                has_hidden = info.get_attribute_uint32("standard::type") == Gio.FileType.REGULAR
                if has_hidden and info.get_attribute_uint64("standard::size") > _COUNT_HIDDEN_LIMIT:
                    return -1
            elif not (_hidden_name(name) or info.get_attribute_boolean("standard::is-hidden")
                      or info.get_attribute_boolean("standard::is-backup")):
                names.append(name)
    finally:
        en.close(None)
    if not has_hidden:
        return len(names)
    hidden = _read_hidden_gio(folder.get_child(".hidden"))
    return sum(name not in hidden for name in names)


def count_children(path: str, show_hidden: bool) -> int:
    uri = gvfs_uri(path) if fsinfo.is_network(path) else None
    if uri:
        try:
            return _count_gvfs(uri, show_hidden)
        except GLib.Error:
            return -1
    try:
        with os.scandir(path) as it:
            if show_hidden:
                return sum(1 for _ in it)
            n = 0
            for e in it:
                if e.name == ".hidden" and e.is_file(follow_symlinks=False):
                    if e.stat(follow_symlinks=False).st_size > _COUNT_HIDDEN_LIMIT:
                        return -1
                    break
                if not _hidden_name(e.name):
                    n += 1
            else:
                return n
        # Cas rare : recompter avec la liste, sans garder tous les noms en mémoire
        # ni tenter d'ouvrir un .hidden dans chaque sous-dossier.
        hidden = read_hidden_file(path)
        with os.scandir(path) as it:
            return sum(1 for e in it if not _hidden_name(e.name) and e.name not in hidden)
    except OSError:
        return -1
