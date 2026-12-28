"""Opérations sur les fichiers par GIO, pour les emplacements sans chemin local.

admin:// (fenêtre administrateur) et certains partages GVfs n'exposent pas de chemin local : on ne
peut pas y utiliser os.* ni copy_file_range. Copier, déplacer, supprimer, renommer et créer passent
alors par Gio.File, et c'est le démon GVfs (root pour admin://) qui fait le travail.
"""

from __future__ import annotations

import contextlib
import errno
import itertools
import os
import stat
import time
from dataclasses import dataclass
from typing import Optional

from gi.repository import Gio, GLib

from ..i18n import tr
from . import fsinfo, scanner, unfinished
from .engine import Cancelled, Job
from .fileops import (ANSWER_S, CUT_S, FOLDER, GONE, LOOK, OTHER, READ_BACK, VERIFY_S, Leaving, Listing, Patience, Place, Result,
                      UMASK, Sent, _Held, _date, _io_code, _real_location, _rename_new, _state, _trust, arrived, ask_state, away, busy, check_ours, children,
                      cut_short, expected, flush_to_disk, gio_state, hidden, interruption, landed, last_look, left_alone, must_hold, outwait, placed as marked,
                      really_there, remake_home, same_state, seal, sealed, snapshot, split_ext, take_back, take_out, untouched,
                      vacant, why)
from .fsinfo import location as place      # emplacement d'un élément, dans un résultat ou une erreur : chemin ou URI

READ = 1 << 20                           # lu d'un coup, au plus
COPY_FLAGS = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.ALL_METADATA


def gfile(location: str) -> Gio.File:
    return Gio.File.new_for_uri(location) if "://" in location else Gio.File.new_for_path(location)


def _exists(f: Gio.File) -> bool:
    return f.query_exists(None)


def _real(f: Gio.File) -> Gio.File:
    """L'élément qu'on vient de créer, à sa vraie adresse. Google Drive : créé sous son titre, il est nommé par un
    identifiant ; le titre n'y mène plus que par un raccourci (« volatil »), que tout le reste prenait pour un lien — un
    déplacement gardait toujours l'original : « Sa copie a changé ». Comme Nautilus ; aucune requête au service."""
    if not fsinfo.is_gio_only_uri(f.get_uri()):
        return f
    try:
        with Patience(ANSWER_S) as limit:
            info = f.query_info("standard::display-name,standard::is-volatile,standard::symlink-target",
                                Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, limit)
    except GLib.Error:
        return f
    target = info.get_attribute_byte_string("standard::symlink-target")
    if target and info.get_attribute_boolean("standard::is-volatile"):
        f = f.resolve_relative_path(target)
    scanner.remember_name(f.get_uri(), info.get_attribute_string("standard::display-name") or "")
    return f


def spot(loc: str, title: str = "") -> str:
    """Emplacement gardé pour Ctrl+Z, avec son nom : l'adresse d'un élément de Google Drive ne le dit pas."""
    if "://" not in loc:
        return loc
    out = Place(loc)
    out.title = title or scanner.display_name(loc) or gfile(loc).get_basename() or ""
    return out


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
    « . » / « .. » / vide → « _ » ; FAT / NTFS : caractères interdits remplacés (fsinfo.safe_name). Vers Drive, un vieux
    nom qui n'est pas en UTF-8 : « caf�.txt », leurs titres le sont toujours."""
    name = name.replace("/", "_").replace("\0", "_")
    if fsinfo.is_gio_only_uri(folder.get_uri()):
        name = name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    if name in ("", ".", ".."):
        name = "_"
    path = folder.get_path()
    return fsinfo.safe_name(name) if path and fsinfo.is_windows_like(path + "/") else name


def child_named(folder: Gio.File, name: str) -> Gio.File:
    """Élément « name » de folder (nom rendu valide : valid_name). Hors disque local, par le nom affiché
    (get_child_for_display_name) : Google Drive crée alors un élément de ce titre au lieu de chercher un
    identifiant « name »."""
    name = valid_name(name, folder)
    if folder.is_native():
        return folder.get_child(name)
    try:
        return folder.get_child_for_display_name(name)
    except (GLib.Error, UnicodeError):            # pas en UTF-8 : tel quel, comme Nautilus
        return folder.get_child(name)


def _variants(name: str):
    """nom.ext, « nom (copie).ext », « nom (copie 2).ext »… comme pour les fichiers locaux."""
    yield name
    stem, ext = split_ext(name)
    for n in itertools.count(1):
        suffix = tr(" (copie)") if n == 1 else tr(" (copie {0})").format(n)
        yield f"{stem}{suffix}{ext}"


def _onedrive(f: Gio.File) -> bool:
    """Chez OneDrive, « Photo.jpg » et « photo.jpg » ne font qu'un : envoyer l'un REMPLACE l'autre, sans un mot, et GVfs
    les croit différents. Il ne dit pas non plus si une suppression a été refusée (GVfs 1.54, libmsgraph 0.2)."""
    return f.get_uri().startswith("onedrive:")


def _taken(folder: Gio.File) -> Optional[set]:
    """Les noms déjà pris dans ce dossier de OneDrive, sans leur casse. None ailleurs : chacun se demande (`_exists`)."""
    return {info.get_name().casefold() for info in children(folder, ANSWER_S)} if _onedrive(folder) else None


def unique_child(folder: Gio.File, name: str, taken: Optional[set] = None) -> Gio.File:
    """« nom », « nom (copie) »… : le premier de libre. taken : `_taken(folder)`, où il est noté."""
    if taken is None:
        return next(child for n in _variants(name) if not _exists(child := child_named(folder, n)))
    name = next(n for n in _variants(valid_name(name, folder)) if n.casefold() not in taken)
    taken.add(name.casefold())
    return child_named(folder, name)


def _new_child(folder: Gio.File, name: str) -> Gio.File:
    """L'élément à créer sous ce nom, pas un autre ; OneDrive : refusé s'il est pris, à la casse près."""
    if valid_name(name, folder).casefold() in (_taken(folder) or ()):
        raise GLib.Error.new_literal(Gio.io_error_quark(), tr("« {0} » existe déjà").format(name),
                                     Gio.IOErrorEnum.EXISTS)
    return child_named(folder, name)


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
    dossier Google Drive de 70 petits fichiers). part : (rang, nombre) de l'élément choisi, quand ils sont recensés
    et déplacés l'un après l'autre."""

    def __init__(self, job: Job, part: tuple = (0, 1)):
        self.job = job
        self.part = part
        self.total = 0
        self.files = 0
        self.done = 0
        self.done_files = 0
        self._last = 0.0
        self.cancellable = interruption(job)

    def add(self, size: int):
        self.files += 1
        self.total += size + FILE_WEIGHT

    def step(self, name: str, current: int = 0):
        import time
        now = time.monotonic()
        if current and now - self._last < 0.1:
            return
        self._last = now
        before, parts = self.part
        frac = (self.done + current) / self.total if self.total else 0.0
        rank, count = (self.done_files + 1, self.files) if self.files > 1 else (before + 1, parts)
        self.job.progress((before + frac) / parts, f"{name} ({min(rank, count)} / {count})" if count > 1 else name)

    def finished(self, size: int):
        self.done += size + FILE_WEIGHT
        self.done_files += 1


def _scan(job: Job, src: Gio.File, is_dir: bool, size: int, prog: _Progress, errors: Optional[list]) -> list:
    """Éléments à copier, dossier avant son contenu : (source, chemin relatif en noms, dossier ?, taille).
    Le type et la taille viennent de l'énumération : pas de requête de plus par fichier (sur Drive, chacune
    est un aller-retour vers Google). Chaque nom une seule fois par dossier : Google Drive accepte plusieurs fichiers du
    même titre côte à côte."""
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
            errors.append((place(folder), e.message))
            continue
        taken = set()
        try:
            while (info := en.next_file(prog.cancellable)) is not None:
                name = info.get_name()
                child = folder.get_child(name)
                if not folder.is_native():       # Google Drive : identifiant → vrai nom
                    name = info.get_attribute_string("standard::display-name") or name
                    if fsinfo.is_gio_only_uri(child.get_uri()):
                        scanner.remember_name(child.get_uri(), name)      # pour les messages d'erreur
                    name = next(n for n in _variants(name) if n not in taken)
                    taken.add(name)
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
    where: str                    # son chemin sous la copie (`_under`)
    copy: Gio.File
    origin: Gio.File
    seal: tuple                   # son état, en le posant (`fileops.seal`)
    trust: str                    # ce que vaut cet état (`fileops._trust`) ; vide : ailleurs que sur un disque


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


def _under(top: Gio.File, f: Gio.File) -> str:
    """Chemin de f sous top (« » : lui-même, « /a/b ») : ce qui le désigne dans `_look`. Jamais les noms affichés :
    Google Drive accepte plusieurs fichiers du même titre."""
    rel = top.get_relative_path(f)
    return "/" + rel if rel else ""


def _look(root: Gio.File, info: Optional[Gio.FileInfo] = None, seconds: float = ANSWER_S) -> dict:
    """{chemin sous root : état}, à comparer avant de supprimer un original. Disque local : `snapshot`. Ailleurs
    (Drive, WebDAV, admin://) : `gio_state`, par énumération, une requête par DOSSIER et pas par fichier. info :
    root, s'il vient d'être demandé."""
    if root.is_native():
        return snapshot(root.get_path())
    out = {"": gio_state(info) if info else ask_state(root)}
    pending = [(root, "")] if out[""] == FOLDER else []
    while pending:
        folder, where = pending.pop()
        for info in children(folder, seconds):
            key = where + "/" + info.get_name()
            out[key] = gio_state(info)
            if out[key] == FOLDER:
                pending.append((folder.get_child(info.get_name()), key))
    return out


def _try_look(root: Gio.File, info: Optional[Gio.FileInfo] = None) -> dict:
    try:
        return _look(root, info)
    except (OSError, GLib.Error):
        return {}                     # pas de quoi vérifier : l'original restera


def _looker(dst: Gio.File, seconds: float = ANSWER_S):
    """look(p, fresh) : ce qu'est maintenant une copie posée sous dst (voir `fileops.identical`)."""
    there = None

    def look(p: _Placed, fresh: bool) -> tuple:
        nonlocal there
        if p.trust:
            return _state(p.copy.get_path(), p.trust)
        if there is None:
            try:
                there = Listing(_look(dst, None, seconds))
            except GLib.Error as e:
                if _io_code(e) not in GONE:
                    raise
                there = Listing()         # dst a disparu, et tout avec lui
        state = there[p.where]
        return last_look(p.copy, {}, VERIFY_S) if fresh else state
    return look


def _note_dates(waiting: list):
    """On va attendre le serveur (`outwait`) : la date de chaque copie, qu'elle devra encore avoir après. Leur sceau n'a que
    leur taille, et un collègue peut les retoucher pendant ces deux minutes."""
    for _s, _src, dst, _name, _done, _entries, placed, *_rest in waiting:
        look = _looker(dst)
        for p in placed.values():
            try:
                now = look(p, False)
            except (OSError, GLib.Error) as e:
                if _io_code(e) not in GONE:
                    return                    # il ne répond plus : `settle` le dira, pour chacun
            else:
                if not p.trust and sealed(now, p.seal):
                    p.seal = now[:4]


def _remove_copied(src: Gio.File, dst: Gio.File, entries: list, placed: dict, before: dict,
                   patience: Patience, outlived: bool = False) -> tuple[list, list]:
    """Déplacement par copie : retire ce qui a été COPIÉ, contenu avant dossier, si la source est restée la même
    (`before`) et sa copie aussi (`placed` : chemin relatif -> `_Placed`). Un fichier
    arrivé entre-temps dans le dossier n'a pas été copié : il reste, son dossier aussi. Chacun est regardé juste avant de
    partir : en retirer des centaines d'un serveur prend des minutes, et ce qu'un collègue y enregistrait pendant ce temps
    partait avec eux. Renvoie (déplacés, erreurs) ; déplacés : (ancien, nouveau) des éléments les plus hauts vraiment partis,
    comme `fileops._follow_copied`. Lève une erreur, sans avoir rien retiré, si la source ou la destination ne répond plus.
    outlived : on a attendu (`outwait`), chaque copie est relue pour de vrai."""
    errors, gone, blocked, look = [], set(), set(), _looker(dst)
    there = {rel: arrived(p.origin, p.copy, lambda fresh: look(p, fresh), p.seal, p.trust, patience)
             for rel, p in placed.items()}
    for rel, now in there.items() if outlived else ():
        if now and now[0] == "fichier" and not really_there(placed[rel].copy, placed[rel].origin, now[1]):
            there[rel] = None
    now, lists = _look(src), {}               # en dernier : relire une copie a pu prendre du temps
    far = not src.is_native()

    def keep(child, rel, message):
        errors.append((place(child), message))
        blocked.update(rel[:n] for n in range(len(rel)))      # ses dossiers restent, sans une erreur chacun

    def changed(p: _Placed, was: tuple) -> bool:
        """La copie n'est plus celle qu'on a contrôlée ?"""
        if p.trust:
            return not same_state(p.copy.get_path(), (p.trust, was))
        try:
            fresh = last_look(p.copy, lists)
        except (OSError, GLib.Error) as e:
            if _io_code(e) in GONE:
                return True
            raise
        return (*fresh[:2], _date(fresh)) != (*was[:2], _date(was))
    for child, rel, is_dir, _size_ in reversed(entries):
        key, p = _under(src, child), placed.get(rel)
        if rel in blocked:
            continue
        try:
            if key not in now:
                gone.add(rel)             # retiré par un autre programme
                continue
            if not there.get(rel) or changed(p, there[rel]):
                keep(child, rel, tr("Sa copie a changé ou disparu : original gardé"))
                continue
            if (last_look(child, lists) if far else now[key]) != before.get(key):      # ici, `take_out` regardera
                keep(child, rel, tr("Modifié depuis : laissé tel quel"))
                continue
            if not far:
                take_out(src.get_path(), {key: now[key]})
            else:
                with left_alone(child) if p.seal != FOLDER else contextlib.nullcontext(True) as free, Patience(ANSWER_S) as limit:
                    if not free:
                        raise busy()
                    child.delete(limit)
        except (OSError, GLib.Error) as e:
            if _io_code(e) == Gio.IOErrorEnum.CANCELLED:             # serveur muet : inutile d'essayer un par un
                keep(src, (), tr("{0} : original gardé").format(why(e)))
                break
            if _io_code(e) != Gio.IOErrorEnum.NOT_FOUND:
                keep(child, rel, why(e))
                continue
        gone.add(rel)
    if _onedrive(src) and gone:                  # une seule demande, à la fin : voir `_check_gone`
        still = _try_look(src)
        for child, rel, _is_dir, _size_ in entries:
            if rel in gone and _under(src, child) in still:
                gone.discard(rel)
                keep(child, rel, tr("OneDrive a refusé de le supprimer"))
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
    if not placed:
        return []
    top, lists, silent = placed[()].copy, {}, None
    look = _looker(top, VERIFY_S)
    trust = _trust(src.get_path()) if src.is_native() else ""

    def same(rel, cancel):
        p = placed[rel]
        key = _under(src, p.origin)

        def source(fresh):
            nonlocal silent
            if p.origin.is_native():
                return _state(p.origin.get_path(), trust)
            if silent:                            # inutile d'attendre un serveur muet pour chacun
                raise silent
            try:
                return last_look(p.origin, {} if fresh else lists, VERIFY_S)
            except GLib.Error as e:
                if _io_code(e) not in GONE:
                    silent = e
                raise

        def intact():
            try:
                return source(False) == before.get(key)
            except (OSError, GLib.Error):
                return False
        return untouched(p.origin, p.copy, lambda fresh: look(p, fresh), p.seal, p.trust, intact, source,
                         not p.origin.is_native(), cancel)
    return take_back(place(top),
                     [(p.copy, None if p.seal == FOLDER else rel) for rel, p in placed.items()], same)


def _copy_entries(job: Job, src: Gio.File, dst: Gio.File, entries: list, errors: Optional[list],
                  prog: _Progress, placed: Optional[dict] = None) -> dict:
    """Renvoie ce qui a été posé : {chemin relatif : `_Placed`}."""
    made, names = {(): dst}, {}                   # names : OneDrive, dossier -> noms déjà donnés
    placed = {} if placed is None else placed
    trust = _trust(dst.get_path()) if dst.is_native() else ""
    for child, rel, is_dir, size in entries:
        job.check_cancel()
        parent = made.get(rel[:-1]) if rel else None
        if rel and parent is None:
            continue                              # son dossier n'a pas pu être créé (erreur déjà notée)
        target = dst if not rel else unique_child(parent, rel[-1], names.setdefault(rel[:-1], set())) \
            if _onedrive(dst) else child_named(parent, rel[-1])
        label = rel[-1] if rel else source_name(src)
        try:
            if is_dir:
                target.make_directory(prog.cancellable)
                made[rel] = target = _real(target)
                placed[rel] = _Placed(_under(made[()], target), target, child, FOLDER, trust)
            else:
                prog.step(label)
                sent = Sent(child, target, size)

                def step(current, total, *_):
                    sent(current, total)
                    prog.step(label, current)
                    if job.cancelled and current != total:
                        prog.cancellable.cancel()
                if target.is_native():
                    mark = _arrive(child, target, sent.seal, trust, prog, step)
                else:
                    try:
                        child.copy(target, COPY_FLAGS, prog.cancellable, step, None)
                    except GLib.Error as e:
                        # GIO laisse le fichier entamé sous son vrai nom (film tronqué, vu avec un montage GVfs).
                        # Rien d'envoyé, ou nom pris : ce fichier peut être celui d'un autre
                        if sent.last and not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                            with contextlib.suppress(GLib.Error), Patience(CUT_S) as limit:
                                target.delete(limit)
                        raise
                    target = _real(target)
                    mark = sent.seal
                prog.finished(size)
                placed[rel] = _Placed(_under(made[()], target) if rel else "", target, child, mark, trust)
        except GLib.Error as e:
            job.check_cancel()                    # annulé : Cancelled, pas une erreur de plus
            if errors is None or not rel:
                raise
            errors.append((place(child), e.message))
    return placed


def _arrive(child: Gio.File, target: Gio.File, mark: tuple, trust: str, prog: _Progress, step) -> tuple:
    """Copie child vers un disque d'ici : sous un nom caché, puis le vrai d'un coup, sans rien écraser. Rend son sceau. mark :
    ce qu'elle doit être. GIO ne fait que lire : tout ce qu'il écrivait passait par un NOM. Le vrai : un document rangé là au
    dernier octet, de la même taille, recevait notre sceau, et l'original partait. Le caché : le fichier d'un autre, mis à sa
    place, était retiré, ou recevait les droits de l'original (0600 devenu 0644, lisible par tous). Contenu, droits, date et
    étiquettes vont donc au fichier que NOUS avons créé, par son descripteur (rapports de Codex)."""
    path, held = target.get_path(), None

    def free():
        if os.path.lexists(path):                 # avant de tout télécharger pour rien
            raise GLib.Error.new_literal(Gio.io_error_quark(), tr("« {0} » existe déjà").format(target.get_basename()),
                                         Gio.IOErrorEnum.EXISTS)
    free()
    tmp = hidden(path, "envoi")
    try:
        # pas « metadata::* », les réglages de Nautilus : une question de plus par fichier (6 000 petits, 5 s au lieu de 0,6),
        # et ils seraient notés pour /proc/self/fd/N
        wanted = [a for a in target.build_attribute_list_for_copy(Gio.FileCopyFlags.ALL_METADATA, prog.cancellable).split(",")
                  if not a.startswith("metadata::")]
        info = child.query_info(",".join(("standard::type,standard::symlink-target", *wanted)),
                                Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, prog.cancellable)
        kind = info.get_file_type()
        if kind == Gio.FileType.SYMBOLIC_LINK:
            os.symlink(info.get_symlink_target(), path)
            unfinished.forget(tmp)
            return ("lien", info.get_symlink_target())
        if kind == Gio.FileType.SPECIAL:
            raise OSError(errno.EINVAL, tr("Fichier spécial ignoré"))
        size = info.get_attribute_uint64("standard::size") if info.has_attribute("standard::size") else 0
        stream, done = child.read(prog.cancellable), 0
        with contextlib.closing(stream), os.fdopen(fsinfo.create(tmp), "wb") as out:
            held = _Held(tmp, out.fileno())
            held.check(tmp)
            while data := stream.read_bytes(READ, prog.cancellable).get_data():
                out.write(data)
                done += len(data)
                step(done, size)
        if done < size and not fsinfo.is_gio_only_uri(child.get_uri()):
            # « c'est fini », au milieu (`all_read`). Google et OneDrive n'annoncent pas toujours la bonne taille : la copie reste,
            # mais ne vaut pas l'original, qui reste aussi (`same_bytes`)
            raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))
        step(done, done)
        # ses droits après ses étiquettes : un fichier protégé n'en accepte plus. Drive n'en donne pas : ceux d'un fichier ordinaire
        mode = info.get_attribute_uint32("unix::mode") if info.has_attribute("unix::mode") else 0o666 & ~UMASK
        info.remove_attribute("unix::mode")
        with contextlib.suppress(GLib.Error):        # comme GIO : ce que ce disque ne sait pas noter ne l'arrête pas
            Gio.File.new_for_path(held.path).set_attributes_from_info(info, Gio.FileQueryInfoFlags.NONE, None)
        dated = os.stat(held.path)
        with contextlib.suppress(OSError):
            os.chmod(held.path, stat.S_IMODE(mode))
            if not mode & 0o200:
                fsinfo.keep_date(held.path, dated)
        seen = _state(tmp, trust)
        held.check(tmp)
        if seen[:2] != ("fichier", done):            # le dossier d'un autre, un instant à sa place : il n'a pas de taille
            raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))
        _rename_new(tmp, path)
    except BaseException as e:
        with contextlib.suppress(OSError):
            if held is not None and held.at(tmp):
                held = None                      # NFS ne supprime pas ce que l'on tient, il le cache (« .nfs… »)
                os.remove(tmp)
        unfinished.forget(tmp)
        if isinstance(e, FileExistsError):
            free()
        if isinstance(e, OSError):
            raise GLib.Error.new_literal(Gio.io_error_quark(), why(e), Gio.io_error_from_errno(e.errno or 0)) from None
        raise
    # une autre taille que l'annoncée, au recensement ou à l'instant : l'original a changé pendant l'envoi, ou n'a pas tout rendu
    size = max(size, expected(mark))
    return seal(path, trust, seen) if done == size or not size else (*OTHER, size)


def delete_tree(f: Gio.File):
    if _is_dir(f):
        en = f.enumerate_children("standard::name", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        try:
            while (info := en.next_file(None)) is not None:
                delete_tree(f.get_child(info.get_name()))
        finally:
            en.close(None)
    f.delete(None)


def transfer(job: Job, sources: list[str], dest: str, move: bool = False, title: str = "") -> Result:
    """Copie ou déplace (chemins ou URI) dans dest (chemin ou URI). En cas de nom déjà pris :
    « nom (copie) », jamais d'écrasement. title : un seul élément, le nom à lui donner là-bas (`replay`)."""
    res = job.partial = Result("move" if move else "copy")      # annulé : ce qui a déjà été fait est suivi
    folder = _real(gfile(dest))         # dossier créé à l'instant dans la boîte de choix : connu par son seul titre
    here, wanted = _where(folder, resolve=True), sources
    sources = []
    for s in wanted:
        me = _where(gfile(s))
        if here == me or here.startswith(me + "/"):
            # copié dans son propre sous-dossier puis « l'original » supprimé : TOUT disparaissait
            res.errors.append((s, tr("Impossible de copier « {0} » dans lui-même").format(
                os.path.basename(me) if "://" not in me else scanner.display_name(s) or os.path.basename(me))))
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
        return _copy_all(job, sources, folder, _Progress(job), res)
    patience, taken = Patience(), _taken(folder)
    # déplacés vers un NAS de la barre latérale : les originaux attendent, une fois pour tous, qu'il ait tout écrit. Pas pour
    # Ctrl+Z, qui les ramène un par un
    waiting: Optional[list] = [] if fsinfo.unsure(dest) and not title else None
    silent = ""

    def settle(s, src, dst, name, done, entries, placed, before, missed):
        """Tout est copié : l'original peut partir. missed : [(emplacement, message)] ; s'il y en a, il reste."""
        nonlocal silent
        moved, start = [], time.monotonic()
        try:
            if silent and not missed:                 # il ne répond plus : inutile de l'attendre encore, pour chacun
                missed = [(s, silent)]
            if not missed:
                if len(entries) > 1:
                    job.progress(done if waiting is None else None, tr("Vérification des copies…"))
                if dst.is_native():
                    flush_to_disk(dst.get_path())     # coupure de courant : ni l'original ni la copie
                    must_hold([dst.get_path()], job)
                moved, missed = _remove_copied(src, dst, entries, placed, before, patience, waiting is not None)
        except (OSError, GLib.Error) as e:
            missed = [(s, tr("{0} : original gardé").format(why(e)))]
            silent = missed[0][1] if waiting is not None and time.monotonic() - start > CUT_S else ""
        res.moved.extend(moved)
        res.errors.extend(missed)
        res.created.append(place(dst))
        if not moved:
            res.new_items.append(place(dst))      # incomplet, l'original est resté : Ctrl+Z retire la copie
        names, gone = {place(p.origin): rel[-1] for rel, p in placed.items() if rel}, {a for a, _b in moved}
        res.new_moves.extend((vacant(spot(a, names.get(a, name))), spot(b)) for a, b in moved
                             if not any(up in gone for up in _above(a)))
    try:
        _move_all(job if waiting is None else job.part(0, READ_BACK), sources, folder, title, res, taken,
                  settle if waiting is None else lambda *item: waiting.append(item))
        if waiting:
            _note_dates(waiting)
            outwait(job)
            with contextlib.suppress(GLib.Error):     # d'un FTP, GVfs redit sinon les tailles qu'il connaissait
                next(children(folder, ANSWER_S), None)
    except BaseException:                         # « Annuler », ou une panne imprévue : le serveur n'a pas eu ses deux minutes
        for item in waiting or ():
            item[-1].append((item[0], tr("Annulé avant d'avoir tout vérifié : les originaux sont restés, avec leurs copies")))
        raise
    finally:
        for item in waiting or ():
            settle(*item)
    job.progress(1.0, "")
    return res


def _move_all(job: Job, sources: list[str], folder: Gio.File, title: str, res: Result, taken: Optional[set], settle):
    for i, s in enumerate(sources):
        job.check_cancel()
        src, prog = gfile(s), _Progress(job, (i, len(sources)))
        try:
            # une seule requête : vrai nom (Drive), type, taille, date
            info = src.query_info(LOOK, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
            name = (info.get_attribute_string("standard::display-name") if not src.is_native() else None) \
                or src.get_basename() or "?"
            dst = unique_child(folder, title or name, taken)
            try:
                # un simple renommage, ou rien : seul, GIO copie un fichier puis supprime l'original sans rien vérifier
                # (la version enregistrée pendant l'envoi disparaissait), sans avancement et sans pouvoir être annulé
                src.move(dst, Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE, None, None)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_RECURSE) and \
                        not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED):
                    raise
                # autre système de fichiers : copier puis supprimer — l'original seulement si TOUT
                # est arrivé ; sinon il reste, la copie partielle aussi (comme une copie)
                missed, placed = [], {}
                before = _try_look(src, info)
                try:
                    entries, placed = _copy_tree(job, src, dst, missed, prog, info, placed)
                    job.check_cancel()                # au dernier fichier : rien n'est encore retiré
                except Cancelled:
                    job.progress(0.0, tr("Retrait de la copie entamée…"))
                    res.errors.extend(_withdraw(src, placed, before))
                    raise
                settle(s, src, placed[()].copy if placed else dst, name, (i + 1) / len(sources), entries, placed, before,
                       missed)
                continue
            res.created.append(place(_real(dst)))
            res.moved.append((s, res.created[-1]))
            res.new_moves.append((vacant(spot(s, name)), spot(res.created[-1])))
        except GLib.Error as e:
            job.check_cancel()
            res.errors.append((s, e.message))


def replay(job: Job, res: Result, pairs: list, back: bool):
    """Annuler (back) ou rétablir des déplacements faits par GIO [(place quittée, place d'arrivée)] : chaque élément
    retourne dans le dossier qu'il a quitté, sous son nom, « (copie) » si un autre l'a pris. res.new_moves reçoit ce qui
    a vraiment été fait, dans l'ordre et le sens d'origine : l'entrée de l'autre pile. res.left, ce qui ne l'est pas."""
    res.back, res.left = back, list(pairs)
    for i, pair in enumerate(reversed(pairs) if back else pairs):
        job.check_cancel()
        old, new = reversed(pair) if back else pair
        step = job.part(i / len(pairs), 1 / len(pairs))
        try:
            check_ours(old)
            if "://" not in new:
                remake_home(new)
            transfer(step, [str(old)], place(gfile(new).get_parent()), True,
                     getattr(new, "title", "") or os.path.basename(new))
        except (OSError, GLib.Error) as e:
            res.errors.append((old, why(e)))
        finally:
            if not job.cancelled or step.partial is not None and step.partial.new_moves:
                res.left.remove(pair)
            if step.partial is not None:
                res.errors += step.partial.errors
                res.moved += step.partial.moved
                res.created += step.partial.created
                for left, there in step.partial.new_moves:
                    if back:
                        res.new_moves.insert(0, (marked(there), left))
                    else:
                        res.new_moves.append((left, there))


def _copy_all(job: Job, sources: list[str], folder: Gio.File, prog: _Progress, res: Result) -> Result:
    """Copie : tout est recensé d'abord (fichiers, octets), puis copié — la barre avance d'un bout à
    l'autre, même pour un seul dossier."""
    planned, taken = [], _taken(folder)
    for s in sources:
        job.check_cancel()
        src = gfile(s)
        job.progress(0.0, os.path.basename(s.rstrip("/")) if "://" not in s else (scanner.display_name(s) or ""))
        try:
            info = src.query_info("standard::display-name,standard::type,standard::size",
                                  Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
            missed: list = []
            entries = _scan(job, src, info.get_file_type() == Gio.FileType.DIRECTORY, _size(info),
                            prog, missed)
            planned.append((s, src, info, entries, missed))
        except GLib.Error as e:
            job.check_cancel()
            res.errors.append((s, e.message))
    for s, src, info, entries, missed in planned:
        job.check_cancel()
        name = (info.get_attribute_string("standard::display-name") if not src.is_native() else None) \
            or src.get_basename() or "?"
        placed: dict = {}
        try:
            _copy_entries(job, src, unique_child(folder, name, taken), entries, missed, prog, placed)
        except GLib.Error as e:
            res.errors.append((s, e.message))
        finally:                                  # arrêtée en route : ce qui est arrivé reste, et s'annule
            if placed:
                res.created.append(place(placed[()].copy))
                res.new_items.append(res.created[-1])
            res.errors.extend(missed)
            res.errors.extend((place(p.origin), cut_short(expected(p.seal))) for p in placed.values() if p.seal[:1] == OTHER)
    if folder.is_native():
        landed(res, job)
        if said := away(res.new_items, job):
            res.errors.extend((p, said) for p in res.new_items)
    job.progress(1.0, "")
    return res


def _check_gone(f: Gio.File):
    """OneDrive refuse (fichier ouvert dans Word en ligne, trop de demandes à la fois), et GVfs répond « supprimé »."""
    if _onedrive(f) and _exists(f):
        raise GLib.Error.new_literal(Gio.io_error_quark(), tr("OneDrive a refusé de le supprimer"), Gio.IOErrorEnum.BUSY)


def delete(job: Job, locations: list[str]) -> Result:
    res = Result("delete")
    for loc in locations:
        job.check_cancel()
        try:
            delete_tree(gfile(loc))
            _check_gone(gfile(loc))
            res.created.append(loc)
        except GLib.Error as e:
            res.errors.append((loc, e.message))
    return res


def rename(location: str, new_name: str) -> str:
    """Renomme ; renvoie le nouvel emplacement. Lève GLib.Error."""
    f = gfile(location)
    new = f.set_display_name(new_name, None)
    # OneDrive : une adresse faite d'identifiants, que ses listes ne montrent jamais
    return place(f.get_parent().get_child(new_name) if _onedrive(f) else new)


def make_folder(folder: str, name: str) -> str:
    f = _new_child(gfile(folder), name)
    f.make_directory(None)
    return place(_real(f))


def make_file(folder: str, name: str, template: Optional[str] = None) -> str:
    f = _new_child(gfile(folder), name)
    if template:
        gfile(template).copy(f, Gio.FileCopyFlags.NONE, None, None)
    elif fsinfo.is_gio_only_uri(f.get_uri()):
        # Google Drive : fermé sans rien y écrire, il répond « Error writing file », alors que le document est créé
        empty, stream = Gio.File.new_tmp(None)
        stream.close(None)
        try:
            empty.copy(f, Gio.FileCopyFlags.NONE, None, None)
        finally:
            empty.delete(None)
    else:
        f.create(Gio.FileCreateFlags.NONE, None).close(None)
    return place(_real(f))
