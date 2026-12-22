"""Opérations sur les fichiers par GIO, pour les emplacements sans chemin local.

admin:// (fenêtre administrateur) et certains partages GVfs n'exposent pas de chemin local : on ne
peut pas y utiliser os.* ni copy_file_range. Copier, déplacer, supprimer, renommer et créer passent
alors par Gio.File, et c'est le démon GVfs (root pour admin://) qui fait le travail.
"""

from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from typing import Optional

from gi.repository import Gio, GLib

from ..i18n import tr
from .engine import Cancelled, Job
from .fileops import (Leaving, Result, _real_location, _state, _trust, flush_to_disk, seal, snapshot, split_ext,
                      take_back, untouched)

COPY_FLAGS = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.ALL_METADATA


def gfile(location: str) -> Gio.File:
    return Gio.File.new_for_uri(location) if "://" in location else Gio.File.new_for_path(location)


def _exists(f: Gio.File) -> bool:
    return f.query_exists(None)


def source_name(f: Gio.File) -> str:
    """Nom à donner à la copie. Google Drive / OneDrive : le nom de l'URI est un identifiant
    (« 1AbC… »), le vrai nom est standard::display-name — comme Nautilus."""
    if f.is_native():
        return f.get_basename() or "?"
    try:
        info = f.query_info("standard::display-name", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        return info.get_attribute_string("standard::display-name") or f.get_basename() or "?"
    except GLib.Error:
        return f.get_basename() or "?"


def _where(f: Gio.File, resolve: bool = False) -> str:
    """Emplacement comparable : chemin (file://, et admin:// qui montre les mêmes fichiers) ou URI. resolve :
    lien suivi jusqu'au bout (dossier où l'on dépose) ; sinon son dossier seulement (élément qu'on déplace)."""
    uri = f.get_uri()
    path = Gio.File.new_for_uri("file://" + uri[8:]).get_path() if uri.startswith("admin:///") else \
        f.get_path() if f.is_native() else None
    if path is None:
        return uri.rstrip("/")
    return os.path.realpath(path) if resolve else _real_location(path)


def _above(where: str) -> list:
    """Dossiers qui contiennent cet emplacement (`_where`), du plus proche au plus haut."""
    out = []
    while "/" in where.rstrip("/"):
        where = where.rstrip("/").rsplit("/", 1)[0]
        out.append(where)
    return out


def valid_name(name: str, folder: Gio.File) -> str:
    """Un titre Google Drive / OneDrive peut contenir « / » (« Budget 2025/2026.ods ») ou valoir « .. » :
    pris tel quel comme nom, la copie partait dans un sous-dossier ou AU-DESSUS de la destination (un
    dossier partagé hostile pouvait écrire n'importe où dans le dossier personnel). « / » → « _ »,
    « . » / « .. » / vide → « _ » ; FAT / NTFS : caractères interdits remplacés (fsinfo.safe_name)."""
    name = name.replace("/", "_").replace("\0", "_")
    if name in ("", ".", ".."):
        name = "_"
    path = folder.get_path()
    if path:
        from . import fsinfo
        if fsinfo.is_fat(path):
            name = fsinfo.safe_name(name)
    return name


def child_named(folder: Gio.File, name: str) -> Gio.File:
    """Élément « name » de folder (nom rendu valide : valid_name). Hors disque local, par le nom affiché
    (get_child_for_display_name) : Google Drive crée alors un élément de ce titre au lieu de chercher un
    identifiant « name »."""
    name = valid_name(name, folder)
    if folder.is_native():
        return folder.get_child(name)
    try:
        return folder.get_child_for_display_name(name)
    except GLib.Error:
        return folder.get_child(name)


def unique_child(folder: Gio.File, name: str) -> Gio.File:
    """« nom (copie).ext », « nom (copie 2).ext »… comme pour les fichiers locaux."""
    child = child_named(folder, name)
    if not _exists(child):
        return child
    stem, ext = split_ext(name)
    n = 1
    while True:
        suffix = tr(" (copie)") if n == 1 else tr(" (copie {0})").format(n)
        child = child_named(folder, f"{stem}{suffix}{ext}")
        if not _exists(child):
            return child
        n += 1


def _is_dir(f: Gio.File) -> bool:
    return f.query_file_type(Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None) == Gio.FileType.DIRECTORY


FILE_WEIGHT = 256 * 1024     # chaque fichier « pèse » aussi ceci dans la progression : sur Google Drive,
                             # c'est le nombre de fichiers qui coûte (un aller-retour chacun), pas leur taille
SCAN_ATTRS = "standard::name,standard::display-name,standard::type,standard::size"


def _size(info: Gio.FileInfo) -> int:
    """Taille, 0 si l'emplacement ne la donne pas : Google Drive n'en a pas pour les dossiers, et
    get_size() sur un attribut absent écrit un CRITICAL de GIO (vu chez Tof)."""
    if info.has_attribute("standard::size"):
        return info.get_attribute_uint64("standard::size")
    return 0


class _Progress:
    """Avancement d'une copie par GIO : fichiers et octets, recensés d'abord (comme Nautilus). Avant, la
    barre n'avançait qu'à chaque élément du haut : un seul dossier = 0 % jusqu'à la fin (retour de Tof,
    dossier Google Drive de 70 petits fichiers)."""

    def __init__(self, job: Job):
        self.job = job
        self.total = 0
        self.files = 0
        self.done = 0
        self.done_files = 0
        self._last = 0.0
        self.cancellable = Gio.Cancellable()

    def add(self, size: int):
        self.files += 1
        self.total += size + FILE_WEIGHT

    def step(self, name: str, current: int = 0):
        import time
        now = time.monotonic()
        if current and now - self._last < 0.1:
            return
        self._last = now
        if self.job.cancelled:
            self.cancellable.cancel()
        frac = (self.done + current) / self.total if self.total else 0.0
        self._frac = max(getattr(self, "_frac", 0.0), frac)      # jamais en arrière (déplacements recensés
        frac = self._frac                                          # l'un après l'autre)
        self.job.progress(frac, f"{name} ({min(self.done_files + 1, self.files)} / {self.files})"
                          if self.files > 1 else name)

    def finished(self, size: int):
        self.done += size + FILE_WEIGHT
        self.done_files += 1


def _scan(job: Job, src: Gio.File, is_dir: bool, size: int, prog: _Progress, errors: Optional[list]) -> list:
    """Éléments à copier, dossier avant son contenu : (source, chemin relatif en noms, dossier ?, taille).
    Le type et la taille viennent de l'énumération : pas de requête de plus par fichier (sur Drive, chacune
    est un aller-retour vers Google)."""
    out = [(src, (), is_dir, size)]
    if not is_dir:
        prog.add(size)
        return out
    pending = [(src, ())]
    while pending:
        job.check_cancel()
        folder, rel = pending.pop(0)
        try:
            en = folder.enumerate_children(SCAN_ATTRS, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
                                           prog.cancellable)
        except GLib.Error as e:
            if errors is None:
                raise
            errors.append((folder.get_path() or folder.get_uri(), e.message))
            continue
        try:
            while (info := en.next_file(prog.cancellable)) is not None:
                name = info.get_name()
                if not folder.is_native():       # Google Drive : identifiant → vrai nom
                    name = info.get_attribute_string("standard::display-name") or name
                child = folder.get_child(info.get_name())
                child_dir = info.get_file_type() == Gio.FileType.DIRECTORY
                out.append((child, rel + (name,), child_dir, _size(info)))
                if child_dir:
                    pending.append((child, rel + (name,)))
                else:
                    prog.add(_size(info))
        finally:
            en.close(None)
    return out


@dataclass
class _Placed:
    """Un élément posé par une copie."""
    where: str                    # son chemin sous dst
    state: Optional[tuple]        # ce qu'était la copie (`_look`) ; None : dossier
    copy: Gio.File
    origin: Gio.File
    trust: str = ""               # copie locale : `fileops._trust` de son disque…
    seal: Optional[tuple] = None  # … et son état précis, en la posant (`fileops.seal`)


def _copy_tree(job: Job, src: Gio.File, dst: Gio.File, errors: Optional[list] = None,
               prog: Optional[_Progress] = None, info: Optional[Gio.FileInfo] = None,
               placed: Optional[dict] = None) -> tuple[list, dict]:
    """Copie src (fichier ou dossier) vers dst. Avec `errors`, un élément du dossier qui échoue y est noté
    (chemin, message) et la copie continue avec les autres ; sans, la première erreur remonte. Renvoie les
    éléments recensés et ceux qui ont été posés (`_copy_entries`) ; placed : ces derniers, au fil de la copie."""
    prog = prog or _Progress(job)
    if info is None:
        info = src.query_info("standard::type,standard::size", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
    entries = _scan(job, src, info.get_file_type() == Gio.FileType.DIRECTORY, _size(info), prog, errors)
    return entries, _copy_entries(job, src, dst, entries, errors, prog, placed)


def _key(rel: tuple) -> str:
    return "".join("/" + name for name in rel)


def _look(root: Gio.File, copy: bool = False, cancel: Optional[Gio.Cancellable] = None) -> dict:
    """{chemin sous root : état}, à comparer avant de supprimer un original. Disque local : `snapshot`. Ailleurs
    (Drive, WebDAV, admin://) : par énumération, une requête par DOSSIER et pas par fichier ; pour une copie, sa
    présence seulement (taille et date peuvent être en retard sur le serveur), taille comprise sous admin://."""
    if root.is_native():
        return snapshot(root.get_path(), copy)
    attrs = SCAN_ATTRS + ",time::modified,time::modified-usec,etag::value"

    def state(info):
        if info.get_file_type() == Gio.FileType.DIRECTORY:
            return None
        if copy:
            return ("présent", _size(info) if root.has_uri_scheme("admin") else 0)
        return (_size(info), info.get_attribute_as_string("time::modified"),
                info.get_attribute_as_string("time::modified-usec"), info.get_attribute_as_string("etag::value"))
    flags = Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS
    out = {"": state(root.query_info(attrs, flags, cancel))}
    pending = [(root, "")] if out[""] is None else []
    while pending:
        folder, where = pending.pop()
        en = folder.enumerate_children(attrs, flags, cancel)
        try:
            while (info := en.next_file(cancel)) is not None:
                key = where + "/" + (info.get_attribute_string("standard::display-name") or info.get_name())
                out[key] = state(info)
                if out[key] is None:
                    pending.append((folder.get_child(info.get_name()), key))
        finally:
            en.close(None)
    return out


def _try_look(root: Gio.File, copy: bool = False, cancel: Optional[Gio.Cancellable] = None) -> dict:
    try:
        return _look(root, copy, cancel)
    except (OSError, GLib.Error):
        return {}                     # pas de quoi vérifier : l'original restera


def _remove_copied(src: Gio.File, dst: Gio.File, entries: list, placed: dict, before: dict) -> tuple[list, list]:
    """Déplacement par copie : retire ce qui a été COPIÉ, contenu avant dossier, si la source est restée la même
    (`before`) et sa copie en place (`placed` : chemin relatif -> `_Placed`). Un fichier
    arrivé entre-temps dans le dossier n'a pas été copié : il reste, son dossier aussi. Renvoie (déplacés,
    erreurs) ; déplacés : (ancien, nouveau) des éléments les plus hauts vraiment partis, comme
    `fileops._follow_copied`."""
    errors, gone, blocked = [], set(), set()
    now, there = _try_look(src), _try_look(dst, copy=True)

    def place(f):
        return f.get_path() or f.get_uri()

    def keep(child, rel, message):
        errors.append((place(child), message))
        blocked.update(rel[:n] for n in range(len(rel)))      # ses dossiers restent, sans une erreur chacun
    for child, rel, is_dir, _size_ in reversed(entries):
        key = _key(rel)
        if is_dir:
            if rel in blocked:
                continue
            # un fichier a pris la place du dossier depuis : jamais copié, il ne doit pas partir
            if not now or now.get(key) is not None:
                keep(child, rel, tr("Modifié depuis : laissé tel quel"))
                continue
        elif now and key not in now:
            gone.add(rel)                 # retiré par un autre programme
            continue
        elif key not in before or now.get(key) != before[key]:
            keep(child, rel, tr("Modifié depuis : laissé tel quel"))
            continue
        elif rel not in placed or there.get(placed[rel].where) != placed[rel].state:
            keep(child, rel, tr("Sa copie a changé ou disparu : original gardé"))
            continue
        try:
            if is_dir and src.is_native():
                try:
                    os.rmdir(child.get_path())        # refuse un fichier, même arrivé à l'instant
                except OSError as e:
                    if e.errno != errno.ENOENT:
                        keep(child, rel, e.strerror or str(e))
                        continue
            else:
                child.delete(None)
        except GLib.Error as e:
            if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
                keep(child, rel, e.message)
                continue
        gone.add(rel)
    moved = []
    for child, rel, _is_dir, _size_ in entries:
        if rel not in gone or rel not in placed:
            continue
        target = placed[rel].copy
        renamed = target.is_native() and bool(rel) and target.get_basename() != rel[-1]
        if not rel or rel[:-1] not in gone or renamed:
            moved.append((place(child), place(target)))
    return moved, errors


def _withdraw(src: Gio.File, placed: dict, before: dict) -> list:
    """Déplacement arrêté au milieu de src : l'original est encore entier, sa copie entamée est retirée, sauf ce qui
    n'est plus identique à l'original (`fileops.take_back`). Renvoie ce qui est resté [(emplacement, message)]."""
    now = None

    def same(rel, cancel):
        p, key = placed[rel], _key(rel)

        def intact():
            nonlocal now
            if now is None:                       # une fois pour tout le dossier, et seulement s'il le faut
                now = _try_look(src, cancel=cancel)
            return key in now and now[key] == before.get(key)
        return untouched(p.origin, p.copy, p.trust, p.seal, intact, not p.origin.is_native(), cancel)
    items = [(p.copy, None if p.state is None else rel) for rel, p in placed.items()]
    return take_back(items[0][0].get_path() or items[0][0].get_uri(), items, same) if items else []


def _copy_entries(job: Job, src: Gio.File, dst: Gio.File, entries: list, errors: Optional[list],
                  prog: _Progress, placed: Optional[dict] = None) -> dict:
    """Renvoie ce qui a été posé : {chemin relatif : `_Placed`}."""
    made = {(): dst}
    placed = {} if placed is None else placed
    trust = _trust(dst.get_path()) if dst.is_native() else ""
    for child, rel, is_dir, size in entries:
        job.check_cancel()
        parent = made.get(rel[:-1]) if rel else None
        if rel and parent is None:
            continue                              # son dossier n'a pas pu être créé (erreur déjà notée)
        target = child_named(parent, rel[-1]) if rel else dst
        where = placed[rel[:-1]].where + "/" + valid_name(rel[-1], parent) if rel else ""
        label = rel[-1] if rel else source_name(src)
        try:
            if is_dir:
                target.make_directory(prog.cancellable)
                made[rel] = target
                placed[rel] = _Placed(where, None, target, child)
            else:
                prog.step(label)
                sent = [0]

                def step(current, _total, *_):
                    sent[0] = current
                    prog.step(label, current)
                try:
                    child.copy(target, COPY_FLAGS, prog.cancellable, step, None)
                except GLib.Error as e:
                    # GIO laisse le fichier entamé sous son vrai nom (film tronqué, vu avec un montage GVfs).
                    # Rien d'envoyé, ou nom pris : ce fichier peut être celui d'un autre
                    if sent[0] and not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                        try:
                            target.delete(None)
                        except GLib.Error:
                            pass
                    raise
                prog.finished(size)
                path = sealed = None
                try:
                    if target.is_native():
                        path = target.get_path()
                        state, seen = _state(path, trust, copy=True), _state(path, trust)
                        # GIO écrit sous le vrai nom : une autre taille, quelqu'un a déjà enregistré par-dessus
                        if not size or seen[0] == "lien" or seen[1] == size:
                            sealed = seal(path, (trust, state), seen)
                    else:
                        state = ("présent", size if target.has_uri_scheme("admin") else 0)
                except OSError:
                    continue                      # déjà disparue : jamais tenue pour copiée
                placed[rel] = _Placed(where, state, target, child, trust if path else "", sealed)
        except GLib.Error as e:
            job.check_cancel()                    # annulé : Cancelled, pas une erreur de plus
            if errors is None or not rel:
                raise
            errors.append((child.get_path() or child.get_uri(), e.message))
    return placed


def delete_tree(f: Gio.File):
    if _is_dir(f):
        en = f.enumerate_children("standard::name", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        try:
            while (info := en.next_file(None)) is not None:
                delete_tree(f.get_child(info.get_name()))
        finally:
            en.close(None)
    f.delete(None)


def transfer(job: Job, sources: list[str], dest: str, move: bool = False) -> Result:
    """Copie ou déplace (chemins ou URI) dans dest (chemin ou URI). En cas de nom déjà pris :
    « nom (copie) », jamais d'écrasement."""
    res = job.partial = Result("move" if move else "copy")      # annulé : ce qui a déjà été fait est suivi
    folder = gfile(dest)
    prog = _Progress(job)
    here, wanted = _where(folder, resolve=True), sources
    sources = []
    for s in wanted:
        me = _where(gfile(s))
        if here == me or here.startswith(me + "/"):
            # copié dans son propre sous-dossier puis « l'original » supprimé : TOUT disparaissait
            res.errors.append((s, tr("Impossible de copier « {0} » dans lui-même").format(
                os.path.basename(me) if "://" not in me else scanner_name(s) or os.path.basename(me))))
        elif not (move and os.path.dirname(me) == here):      # couper puis coller au même endroit : rien
            sources.append(s)
    if move:                      # un élément dont le dossier part aussi part avec lui (fileops.Leaving)
        going = Leaving([s for s in sources if "://" not in s])
        if folder.is_native() and going.cut(folder.get_path()):
            folder = gfile(here)
        sources = [s if "://" in s else going.safe(s) for s in sources]
        sources = list({_where(gfile(s)): s for s in reversed(sources)}.values())[::-1]      # une fois chacun
        going = {_where(gfile(s)) for s in sources}
        sources = [s for s in sources if not any(up in going for up in _above(_where(gfile(s))))]
    if not move:
        return _copy_all(job, sources, folder, prog, res)
    for s in sources:
        job.check_cancel()
        src = gfile(s)
        try:
            # une seule requête : vrai nom (Drive), type et taille
            info = src.query_info("standard::display-name,standard::type,standard::size",
                                  Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
            name = (info.get_attribute_string("standard::display-name") if not src.is_native() else None) \
                or src.get_basename() or "?"
            dst = unique_child(folder, name)
            if move:
                try:
                    src.move(dst, Gio.FileCopyFlags.NOFOLLOW_SYMLINKS, None, None)
                except GLib.Error as e:
                    if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_RECURSE) and \
                            not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED):
                        raise
                    # autre système de fichiers : copier puis supprimer — l'original seulement si TOUT
                    # est arrivé ; sinon il reste, la copie partielle aussi (comme une copie)
                    missed, placed = [], {}
                    before = _try_look(src)
                    try:
                        entries, placed = _copy_tree(job, src, dst, missed, prog, info, placed)
                        job.check_cancel()                # au dernier fichier : rien n'est encore retiré
                    except Cancelled:
                        job.progress(0.0, tr("Retrait de la copie entamée…"))
                        res.errors.extend(_withdraw(src, placed, before))
                        raise
                    if not missed and dst.is_native():
                        try:
                            flush_to_disk(dst.get_path())     # coupure de courant : ni l'original ni la copie
                        except OSError as e:
                            missed.append((s, e.strerror or str(e)))
                    if missed:
                        res.errors.extend(missed)
                        res.created.append(dst.get_path() or dst.get_uri())
                        continue
                    moved, errors = _remove_copied(src, dst, entries, placed, before)
                    res.moved.extend(moved)
                    res.errors.extend(errors)
                    if errors:
                        res.created.append(dst.get_path() or dst.get_uri())
                    continue
                res.moved.append((s, dst.get_path() or dst.get_uri()))
            else:
                missed = []
                _copy_tree(job, src, dst, missed, prog, info)
                res.errors.extend(missed)
                res.created.append(dst.get_path() or dst.get_uri())
        except GLib.Error as e:
            res.errors.append((s, e.message))
    job.progress(1.0, "")
    return res


def _copy_all(job: Job, sources: list[str], folder: Gio.File, prog: _Progress, res: Result) -> Result:
    """Copie : tout est recensé d'abord (fichiers, octets), puis copié — la barre avance d'un bout à
    l'autre, même pour un seul dossier."""
    planned = []
    for s in sources:
        job.check_cancel()
        src = gfile(s)
        job.progress(0.0, os.path.basename(s.rstrip("/")) if "://" not in s else (scanner_name(s) or ""))
        try:
            info = src.query_info("standard::display-name,standard::type,standard::size",
                                  Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
            missed: list = []
            entries = _scan(job, src, info.get_file_type() == Gio.FileType.DIRECTORY, _size(info),
                            prog, missed)
            planned.append((s, src, info, entries, missed))
        except GLib.Error as e:
            res.errors.append((s, e.message))
    for s, src, info, entries, missed in planned:
        job.check_cancel()
        name = (info.get_attribute_string("standard::display-name") if not src.is_native() else None) \
            or src.get_basename() or "?"
        try:
            dst = unique_child(folder, name)
            _copy_entries(job, src, dst, entries, missed, prog)
            res.created.append(dst.get_path() or dst.get_uri())
        except GLib.Error as e:
            res.errors.append((s, e.message))
        res.errors.extend(missed)
    job.progress(1.0, "")
    return res


def scanner_name(uri: str) -> Optional[str]:
    """Nom affiché d'une URI Drive déjà lue (cache du scanner), sans requête."""
    from .scanner import display_name
    return display_name(uri)


def delete(job: Job, locations: list[str]) -> Result:
    res = Result("delete")
    for loc in locations:
        job.check_cancel()
        try:
            delete_tree(gfile(loc))
            res.created.append(loc)
        except GLib.Error as e:
            res.errors.append((loc, e.message))
    return res


def rename(location: str, new_name: str) -> str:
    """Renomme ; renvoie le nouvel emplacement. Lève GLib.Error."""
    f = gfile(location)
    out = f.set_display_name(new_name, None)
    return out.get_path() or out.get_uri()


def make_folder(folder: str, name: str) -> str:
    f = child_named(gfile(folder), name)
    f.make_directory(None)
    return f.get_path() or f.get_uri()


def make_file(folder: str, name: str, template: Optional[str] = None) -> str:
    f = child_named(gfile(folder), name)
    if template:
        gfile(template).copy(f, Gio.FileCopyFlags.NONE, None, None)
    else:
        f.create(Gio.FileCreateFlags.NONE, None).close(None)
    return f.get_path() or f.get_uri()
