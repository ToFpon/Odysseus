"""Icônes des éléments : thème, dossiers spéciaux, couleurs de dossiers, miniatures."""

from __future__ import annotations

import os
import stat as st
from collections import OrderedDict
from typing import Optional

from gi.repository import Gdk, Gio, GLib, Gtk

from .. import features
from ..backend import folder_colors, fsinfo, thumbnails
from ..backend.scanner import Rec
from ..backend.workers import pool_for, thumb_pool
from ..settings import settings

_ctype_icons: dict = {}
_special: Optional[dict] = None
_textures: "OrderedDict[tuple, Gdk.Texture]" = OrderedDict()
TEXTURE_CACHE = 600

SPECIAL_ICONS = [
    (GLib.UserDirectory.DIRECTORY_DESKTOP, "user-desktop"),
    (GLib.UserDirectory.DIRECTORY_DOCUMENTS, "folder-documents"),
    (GLib.UserDirectory.DIRECTORY_DOWNLOAD, "folder-download"),
    (GLib.UserDirectory.DIRECTORY_MUSIC, "folder-music"),
    (GLib.UserDirectory.DIRECTORY_PICTURES, "folder-pictures"),
    (GLib.UserDirectory.DIRECTORY_PUBLIC_SHARE, "folder-publicshare"),
    (GLib.UserDirectory.DIRECTORY_TEMPLATES, "folder-templates"),
    (GLib.UserDirectory.DIRECTORY_VIDEOS, "folder-videos"),
]


def special_folders() -> dict:
    global _special
    if _special is None:
        _special = {GLib.get_home_dir(): "user-home"}
        for d, icon in SPECIAL_ICONS:
            p = GLib.get_user_special_dir(d)
            if p and p != GLib.get_home_dir():
                _special[p] = icon
    return _special


def theme() -> Gtk.IconTheme:
    return Gtk.IconTheme.get_for_display(Gdk.Display.get_default())


def has_icon(name: str) -> bool:
    return theme().has_icon(name)


def first_icon(*names: str) -> str:
    t = theme()
    for n in names:
        if t.has_icon(n):
            return n
    return names[-1]


def ctype_icon(ctype: str) -> Gio.Icon:
    icon = _ctype_icons.get(ctype)
    if icon is None:
        icon = _ctype_icons[ctype] = Gio.content_type_get_icon(ctype)
    return icon


def _usable_icon_file(f: Gio.File) -> bool:
    # GTK 4.14 et 4.18 examinent le suffixe du chemin même s'il est NULL (#117).
    # Les ressources GTK ont leur propre traitement. Aucun accès au disque ici.
    return f.has_uri_scheme("resource") or bool(f.get_path())


def _custom_icon(rec: Rec, uri: str) -> Optional[Gio.FileIcon]:
    if not GLib.uri_parse_scheme(uri):
        # Comme Nautilus, résoudre une URI relative depuis le dossier qu'elle illustre.
        if not rec.is_dir or not rec.path or uri.startswith("/"):
            return None
        base = Gio.File.new_for_path(rec.path).get_uri()
        try:
            uri = GLib.uri_resolve_relative(base if base.endswith("/") else base + "/", uri, GLib.UriFlags.NONE)
        except GLib.Error:
            return None
    f = Gio.File.new_for_uri(uri)
    return Gio.FileIcon.new(f) if _usable_icon_file(f) else None


def gicon_for(rec: Rec) -> Gio.Icon:
    meta = rec.get("meta")
    if meta:
        if meta.get("icon_uri"):
            icon = _custom_icon(rec, meta["icon_uri"])
            if icon is not None:
                return icon
        if meta.get("icon_name"):
            return Gio.ThemedIcon.new(meta["icon_name"])
    g = rec.get("gicon")
    if g is not None and (not isinstance(g, Gio.FileIcon) or _usable_icon_file(g.get_file())):
        return g
    if rec.is_dir:
        name = special_folders().get(rec.path) if rec.path else None
        return Gio.ThemedIcon.new_with_default_fallbacks(name) if name else Gio.ThemedIcon.new("folder")
    ctype = rec.content_type
    if rec.is_executable and Gio.content_type_is_unknown(ctype):
        return Gio.ThemedIcon.new("application-x-executable")
    return ctype_icon(ctype)


_ids: Optional[tuple] = None
_parent_cache: "OrderedDict[str, tuple[float, bool]]" = OrderedDict()


def _rights(mode: int, owner: int, group: int) -> tuple[bool, bool]:
    """(lisible, modifiable) d'après les bits de droits, sans appel système (ACL mises à part)."""
    global _ids
    if _ids is None:
        _ids = (os.geteuid(), set(os.getgroups()) | {os.getegid()})
    uid, groups = _ids
    if uid == 0:
        return True, True
    if owner == uid:
        return bool(mode & st.S_IRUSR), bool(mode & st.S_IWUSR)
    if group in groups:
        return bool(mode & st.S_IRGRP), bool(mode & st.S_IWGRP)
    return bool(mode & st.S_IROTH), bool(mode & st.S_IWOTH)


def _access(rec: Rec) -> tuple[bool, bool]:
    """(lisible, modifiable) de l'élément. Inconnu (GIO, archive) : pas d'emblème."""
    if not rec.stat_ok or not rec.mode or rec.uid < 0 or not rec.path:
        return True, True
    return _rights(rec.mode, rec.uid, rec.gid)


def _parent_writable(path: str) -> bool:
    """Dossier parent modifiable ? Lu une fois par dossier (gardé 5 s), pas une fois par ligne."""
    folder = os.path.dirname(path.rstrip("/")) or "/"
    now = GLib.get_monotonic_time() / 1e6
    hit = _parent_cache.get(folder)
    if hit is not None and now - hit[0] < 5:
        return hit[1]
    if fsinfo.is_network(folder):
        writable = False          # pas de stat sur le fil principal (serveur mort) : pas de cadenas
    else:
        try:
            s = os.stat(folder)
            writable = _rights(s.st_mode, s.st_uid, s.st_gid)[1]
        except OSError:
            writable = False
    _parent_cache[folder] = (now, writable)
    _parent_cache.move_to_end(folder)
    while len(_parent_cache) > 64:
        _parent_cache.popitem(last=False)
    return writable


def emblems_for(rec: Rec) -> list[str]:
    """Emblèmes comme Nautilus : lien ; cadenas si l'élément n'est pas modifiable ALORS QUE son
    dossier l'est (dans / ou /usr, où rien ne l'est, aucun cadenas) ; croix si illisible ; puis
    ceux choisis par l'utilisateur (Folder Color)."""
    out = []
    if rec.is_link:
        out.append("emblem-symbolic-link")
    readable, writable = _access(rec)
    if not writable and _parent_writable(rec.path):
        out.append("emblem-readonly")
    if not readable:
        out.append("emblem-unreadable")
    if rec.is_dir and rec.path and rec.path in shared_paths():
        out.append("emblem-shared")              # partagé sur le réseau (Samba), comme nautilus-share
    meta = rec.get("meta")
    if meta and meta.get("emblems"):
        out.extend(e for e in meta["emblems"] if e not in out)
    return out


def shared_paths() -> dict:
    """Dossiers partagés connus (lus en arrière-plan, jamais pendant le dessin d'une ligne)."""
    from .. import features
    if not features.enabled("samba_share"):
        return {}
    from ..backend import usershare
    return usershare.cached()


# ---------------------------------------------------------------------------
# Requêtes paresseuses (appelées au moment d'afficher une ligne)
# ---------------------------------------------------------------------------

def request_meta(rec: Rec, model):
    """Couleur de dossier / emblèmes (métadonnées GVfs), lus hors du fil principal."""
    if not rec.path or rec.get("meta") is not None or not features.enabled("folder_colors"):
        return
    path = rec.path

    def done(meta):
        rec.set("meta", meta or {})
        if meta:
            model.notify_rec(rec)
    rec.set("meta", {})       # évite les demandes en double avant la réponse
    pool_for(path).submit(("meta", path), lambda: folder_colors.read(path), done,
                          dropped=lambda: rec.set("meta", None))


def thumbnails_wanted(rec: Rec) -> bool:
    if not features.enabled("thumbnails") or rec.is_dir or not rec.path:
        return False
    policy = settings["thumbnails"]
    if policy == "never":
        return False
    if policy == "local" and _is_remote(rec.path):
        return False
    return thumbnails.can_thumbnail(rec.content_type, rec.path)


def _is_remote(path: str) -> bool:
    """Sur un partage réseau, d'après le chemin écrit : par un raccourci du dossier personnel (« ~/Images » → NAS), les
    miniatures restent."""
    return any(kind in fsinfo.NETWORK and path.startswith(point + "/") for point, kind in fsinfo.mounts())


def texture(key: tuple) -> Optional[Gdk.Texture]:
    t = _textures.get(key)
    if t is not None:
        _textures.move_to_end(key)
    return t


def _remember(key: tuple, tex: Gdk.Texture):
    _textures[key] = tex
    while len(_textures) > TEXTURE_CACHE:
        _textures.popitem(last=False)


_CLASSES = ("normal", "large", "x-large")


def request_thumbnail(rec: Rec, pixels: int, model) -> Optional[Gdk.Texture]:
    """Renvoie la miniature si elle est prête, sinon la demande en arrière-plan. `pixels` = taille en
    pixels RÉELS (taille logique × échelle de l'écran) : en HiDPI, la miniature de 128 était étirée.
    Miniature déjà là mais d'une classe plus petite (grille agrandie) : montrée en attendant la bonne,
    demandée une seule fois (`thumb_pending`) — chaque bind la redemandait."""
    if rec.get("thumb_fail"):
        return None
    cls = thumbnails.size_class(pixels)
    png = rec.get("thumb")
    # Le PNG du cache garde le même nom quand la photo est remplacée.
    version = (rec.path, rec.mtime, rec.size, rec.content_type)
    tex = texture((png, version)) if png else None
    if tex is not None and _CLASSES.index(rec.get("thumb_cls") or "normal") >= _CLASSES.index(cls):
        return tex
    if rec.get("thumb_pending") == cls or (tex is not None and rec.get("thumb_fallback") == cls):
        return tex
    path, mtime, _, ctype = version
    key = ("thumb", path, cls, version)

    def current():
        return version == (rec.path, rec.mtime, rec.size, rec.ctype)

    def work():
        found = thumbnails.lookup(path, mtime, pixels, smaller=False)
        if not found and not thumbnails.failed(path, mtime):
            found = thumbnails.generate(path, ctype, mtime, pixels)
        if not found:
            # pas de la bonne taille : une plus petite vaut mieux que l'icône du type
            found = thumbnails.lookup(path, mtime, pixels)
        if not found:
            return None
        try:
            return found, Gdk.Texture.new_from_filename(found)
        except GLib.Error:
            return None

    def done(result):
        if not current():
            return
        if rec.get("thumb_pending") == cls:
            rec.set("thumb_pending", None)
        # Après un zoom, une autre taille a pu réussir depuis le départ du travail.
        if not result:
            if texture((rec.get("thumb"), version)) is None:
                rec.set("thumb_fail", True)
            return
        if rec.get("thumb_fail"):
            rec.set("thumb_fail", None)
        png_path, new_tex = result
        _remember((png_path, version), new_tex)
        rec.set("thumb", png_path)
        got = os.path.basename(os.path.dirname(png_path))
        rec.set("thumb_cls", got if got in _CLASSES else cls)
        # Une taille de secours évite les demandes en boucle tant que sa texture est
        # en mémoire. Après éviction, il faut pouvoir relire le PNG.
        if got in _CLASSES and _CLASSES.index(got) < _CLASSES.index(cls):
            rec.set("thumb_fallback", cls)
        elif rec.get("thumb_fallback"):
            rec.set("thumb_fallback", None)
        model.notify_rec(rec)

    def dropped():
        if current() and rec.get("thumb_pending") == cls:
            rec.set("thumb_pending", None)
    rec.set("thumb_pending", cls)
    pool_for(rec.path, thumb_pool).submit(key, work, done, dropped)
    return tex
