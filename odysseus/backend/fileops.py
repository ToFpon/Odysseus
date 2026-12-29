"""Opérations sur les fichiers : copier, déplacer, corbeille, supprimer, créer, renommer.

Tout s'exécute dans une tâche de fond (engine.Job) avec progression, vitesse et annulation.
La copie passe par os.copy_file_range (copie dans le noyau, très rapide) par blocs de 8 Mo pour
suivre l'avancement ; un déplacement sur le même disque n'est qu'un renommage instantané.
Les conflits de noms sont posés à l'utilisateur par la fonction `ask`, appelée depuis le fil de
la tâche (elle attend la réponse de l'interface).
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import functools
import hashlib
import itertools
import mmap
import os
import secrets
import shutil
import stat as st
import struct
import threading
import time
import unicodedata
import weakref
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, Optional

from gi.repository import Gio, GLib

from ..i18n import ntr, tr
from . import folder_prefs, fsinfo, trashwatch, unfinished
from .engine import UMASK, Cancelled, Job, Original, ToolError, all_read, blocks, human_size, normal_mode, settle_date
from .scanner import trash_orig_path

CHUNK = 8 * 1024 * 1024


class _Taken(Exception):
    """Le nom visé a été pris entre la vérification du conflit et la création (autre copie lancée
    en même temps, depuis une autre fenêtre…) : le conflit est alors posé, rien n'est écrasé."""


class _Changed(_Taken):
    """Un des deux éléments d'une question n'est plus ce qu'elle montrait : elle est reposée. (nom, `Conflict.again`)"""


@dataclass
class Conflict:
    src: str
    dst: str
    src_is_dir: bool
    dst_is_dir: bool
    move: bool = False
    again: int = 0                   # reposée : 1, l'élément n'est plus le même ; 2, il a été enregistré depuis
    told: tuple = ()                 # ce que la question en montre : (taille et date de dst, de src)


# Réponses possibles : "replace", "merge" (dossiers), "rename", "skip", "cancel".
Asker = Callable[[Conflict], tuple]


@dataclass
class Result:
    """Ce qui a été fait (pour annuler, sélectionner les nouveaux éléments, signaler les erreurs)."""
    kind: str
    created: list = field(default_factory=list)      # chemins créés au premier niveau
    moved: list = field(default_factory=list)        # (ancien, nouveau)
    trashed: list = field(default_factory=list)      # chemins d'origine
    errors: list = field(default_factory=list)       # (chemin, message)
    # Pour annuler : seulement ce que l'opération a CRÉÉ. Dans un dossier fusionné, ce sont les
    # éléments ajoutés dedans, pas le dossier (qui existait) : sinon l'annulation emportait aussi
    # ce qu'il contenait déjà.
    new_items: list = field(default_factory=list)    # chemins créés (racines des créations)
    new_moves: list = field(default_factory=list)    # (ancien, nouveau) des éléments déplacés
    no_trash: list = field(default_factory=list)     # corbeille impossible sur ce support
    # « Remplacer » : l'élément remplacé part à la CORBEILLE (avant : supprimé pour de bon, et Ctrl+Z
    # retirait le nouveau sans rien remettre — destination vide). [(place où le remettre, URI trash:/// ou None)].
    replaced: list = field(default_factory=list)
    # Outils (archives, PDF, images) : les originaux que l'utilisateur a voulu remplacer par ce qu'on en a tiré
    # (« Supprimer après compression », conversion), à la corbeille eux aussi, notés pareil. Voir `throw`.
    thrown: list = field(default_factory=list)
    # Réécrits sur place : (fichier, version d'avant, d'après, empreinte), voir keep.replay. Permissions : (élément,
    # droits d'avant, d'après, inode), voir replay_rights
    kept: list = field(default_factory=list)
    back: bool = False                               # annulation : new_moves est défait, pas fait
    trash_uris: dict = field(default_factory=dict)  # mise à la corbeille : chemin d'origine -> URI trash:///
    # arrêtée en route par « Annuler », ce qu'il lui restait à faire : chemins, (ancien, nouveau), (place, URI trash:///)
    left: list = field(default_factory=list)
    copies: dict = field(default_factory=dict)       # extraction faite ici, puis envoyée : {fait ici : arrivé là-bas}
    liar: str = ""                                   # clé, disque USB qui n'a pas rendu ce qu'on lui avait confié
    aside: list = field(default_factory=list)        # originaux à la corbeille, le temps que le serveur ait tout écrit (`let_go`)


def trail(job: Job) -> Result:
    """Ce qu'un outil (archive, PDF, son, image…) laisse sur le disque, ses étapes comprises (`Job.part`) : de quoi le
    défaire par Ctrl+Z, même arrêté en route. new_items : posés ; replaced, thrown : à la corbeille ; kept : réécrits."""
    return job.shared.setdefault("trail", Result("tool"))


class Place(str):
    """Chemin gardé dans l'historique, avec de quoi vérifier SÉPARÉMENT l'élément qu'on y reprend et le dossier où
    on le remet. ident : la fiche de l'élément qu'on y a mis (`check_ours`) — Ctrl+Z ne doit pas emporter un nouveau
    document qui a repris ce nom ; None là où l'inode n'est pas sûr (FAT, FUSE, réseau). home : le dossier qui le
    contient (`folder_place`), seul endroit où le remettre (`check_home`), recréé avec ses droits s'il a disparu.
    folder : pour un dossier, ce qu'il faut pour ça (droits, dates…). merged : parti d'un dossier fusionné dans un
    autre ; il n'est versé de nouveau que dans ce dossier-là, s'il existe encore."""
    ident: Optional[Identity] = None
    folder: Optional[tuple] = None
    home: Optional["Place"] = None
    merged: bool = False
    real: str = ""                   # dossier : où menait son chemin, liens suivis ; ident est la fiche de CELUI-LÀ
    link: bool = False               # et si c'était un lien symbolique (jamais recréé)
    title: str = ""                  # son nom, là où l'adresse ne le dit pas (URI de Google Drive ; voir gioops.spot)
    prefs: object = None             # réglages GVfs du dossier retiré (couleur, emblèmes, tri…), à lui rendre
    marks: Optional[dict] = None     # signet, étoile, réglages partis vers la destination (folder_prefs.merge)
    state: Optional[tuple] = None    # montré par une question : son contenu d'alors (`_seen`)
    held: Optional[_Held] = None     # et de quoi le reconnaître, là où ident ne le peut pas
    look: Optional[tuple] = None     # jeté sans fiche possible (clé, NAS) : sa taille et sa date d'alors
    came: Optional[str] = None       # posé là par l'opération même qui l'a ensuite jeté : d'où il venait
    last: Optional["Place"] = None   # et une fois rendu à cet endroit-là : d'où il a été jeté
    back: Optional[dict] = None      # sur une clé, un NAS Windows, venu d'ailleurs : voir `_Copier.way_back`


class Identity:
    """Un élément suivi par l'historique : UNE fiche partagée par toutes les entrées qui le citent. Quand Odysseus
    lui donne LUI-MÊME un autre inode (dossier recréé par Ctrl+Z, copie vers un autre disque), la fiche suit ; sans
    ça, l'entrée d'avant prenait notre propre dossier pour un étranger et refusait le Ctrl+Z suivant. À mettre à
    jour dès que l'inode est libéré : le système le redonne aussitôt au prochain fichier créé."""
    __slots__ = ("now", "at", "gone", "same", "__weakref__")

    def __init__(self, now: Optional[tuple]):
        self.now = now               # voir _ident ; None : ne peut plus être vérifiée
        self.at = None               # où nous l'avons vu en dernier : (fiche du dossier, nom, quand) ; None : corbeille
        self.gone = False            # retiré par nous : plus rien n'est lui, même avec le même inode
        self.same = None             # fiche réunie à une autre (deux entrées, le même élément) : c'est elle qui vaut

    def root(self) -> "Identity":
        while self.same is not None:
            self = self.same
        return self


_known: weakref.WeakValueDictionary = weakref.WeakValueDictionary()     # now -> fiche, tant qu'une entrée la cite


def _identity(path: str, follow: bool = False) -> Identity:
    key = _ident(path, follow)
    out = _known.get(key)
    if out is None:
        out = _known[key] = Identity(key)
    return out


def retired(who: Optional[Identity]) -> None:
    """Odysseus vient de supprimer cet élément."""
    if who is not None:
        who = who.root()
        if _known.get(who.now) is who:
            del _known[who.now]
        who.gone = True


def renewed(who: Optional[Identity], new: str) -> None:
    """Cet élément est maintenant celui qui se trouve en new, du fait d'Odysseus."""
    if who is None:
        return
    who = who.root()
    retired(who)
    who.gone = False
    got = placed(str(new)).ident         # peut-être déjà connue : l'entrée en cours vient de la noter
    who.now, who.at = (got.now, got.at) if got is not None else (None, None)
    if got is not None:
        got.same = who
        _known[who.now] = who


def _ident(path: str, follow: bool = False) -> tuple:
    """Ce qui distingue cet élément de tout autre : (disque, inode, type, date de création). Le disque, au numéro que
    son système de fichiers tire de son UUID (ext4, btrfs…), pas à st_dev : débranché puis rebranché, il le garde ; un
    AUTRE disque branché à sa place, lui, reprend le même st_dev, et ses inodes commencent pareil. La date, parce qu'un
    inode libéré est aussitôt redonné : un éditeur enregistre un document (écrit à côté puis renommé), et le suivant
    qu'il enregistre porte l'ancien numéro du premier."""
    s = os.stat(path, follow_symlinks=follow)
    disk = os.statvfs(os.path.dirname(path) if st.S_ISLNK(s.st_mode) else path)      # suit toujours les liens
    if s.st_dev not in _dated:
        _dated[s.st_dev] = fsinfo.fs_type(path + "/" * follow) != "overlay"
    return disk.f_fsid, s.st_ino, st.S_IFMT(s.st_mode), _born(path, follow) if _dated[s.st_dev] else 0


_dated: dict = {}        # st_dev -> faux sur overlay (session d'essai) : un dossier y change de date dès qu'on y touche


def _born(path: str, follow: bool) -> int:
    """Date de création de l'inode, en ns ; 0 si le support ne la tient pas."""
    btime = 0x800
    buf = fsinfo.full_stat(path, 0 if follow else fsinfo.NOFOLLOW, btime)
    if buf is None or not struct.unpack_from("=I", buf)[0] & btime:
        return 0
    sec, ns = struct.unpack_from("=qI", buf, 80)
    return sec * 10**9 + ns


_past = itertools.count(10**9 + 2 * secrets.randbelow(10**8), 2)


def _look_again(folder: str):
    """GVfs ne relit une corbeille que si la date de son dossier a changé. Clé, NAS (`fsinfo.dull_dates`) : un changement y
    passait inaperçu ; une date jamais vue, dans le passé, le lui signale. Autre NAS monté par fstab : après un renommage
    « sans écraser », le noyau rend encore l'ancienne. L'élément lui échappait : Ctrl+Z répondait « n'est plus dans la
    corbeille »."""
    if fsinfo.dull_dates(folder):
        with contextlib.suppress(OSError):
            os.utime(folder, (date := next(_past), date))
    elif fsinfo.trust(folder) != "firm":
        fsinfo.full_stat(folder, fsinfo.FORCE_SYNC, fsinfo.BASIC)


def _home(path: str, homes: Optional[dict]) -> Optional[Place]:
    """Dossier qui contient path, retenu dans homes le temps d'une opération. Chaque dossier connaît le sien (`home`),
    jusqu'en haut : plusieurs disparus à la fois sont recréés chacun avec ses droits. None sur un partage réseau."""
    homes = {} if homes is None else homes
    where = os.path.dirname(path.rstrip("/"))
    up = [where]
    while up[-1] not in homes and os.path.dirname(up[-1]) != up[-1]:
        up.append(os.path.dirname(up[-1]))
    for folder in reversed(up):
        if folder in homes:
            continue
        home = None
        if _trust(folder + "/") != "network":
            try:
                home = folder_place(folder)
                home.home = homes.get(os.path.dirname(folder)) if folder != "/" else None
            except OSError:
                pass
        homes[folder] = home
    return homes[where]


def vacant(path: str, homes: Optional[dict] = None) -> str:
    """Place qu'un élément va quitter : le dossier où il faudra le remettre."""
    if isinstance(path, Place) or not path.startswith("/"):
        return path
    out = Place(path)
    out.home = _home(path, homes)
    return out


def placed(path: str, homes: Optional[dict] = None) -> str:
    """path avec l'identité de l'élément qui s'y trouve. Aucun appel système sur un partage réseau."""
    if isinstance(path, Place) or not path.startswith("/"):
        return path
    out = Place(path)
    out.home = _home(path, homes)
    if out.home is not None and out.home.ident is not None:
        try:
            out.ident = _identity(path)
            out.ident.at = (out.home.ident, os.path.basename(path.rstrip("/")), time.time_ns())
        except OSError:
            pass
    return out


def _to_trash(place: str) -> None:
    """Met cet élément à la corbeille (GLib.Error : refusé), en notant de quoi l'y retrouver."""
    who = getattr(place, "ident", None)
    if who is None and isinstance(place, Place):
        with contextlib.suppress(OSError):
            s = os.lstat(place)
            place.look = s.st_size, s.st_mtime_ns // 1000
    Gio.File.new_for_path(place).trash(None)
    if who is not None:
        who.root().at = None         # il n'est plus à cet endroit


def mark_places(res) -> None:
    """Identité de tout ce qu'une opération vient de poser, pour son entrée d'annulation (dans son fil)."""
    if not isinstance(res, Result) or res.kind == "delete":
        return
    homes: dict = {}
    for items in (res.created, res.new_items):
        items[:] = [placed(p, homes) for p in items]
    for pairs in (res.moved, res.new_moves):
        pairs[:] = [(s, placed(d, homes)) for s, d in pairs]


def _still(path: str) -> bool:
    """path est-il encore cet élément ? Dans quelque dossier qu'on arrive : c'est lui. Là où on ne peut pas le savoir
    (FAT, FUSE), vrai si le dossier est le même."""
    who, home = getattr(path, "ident", None), getattr(path, "home", None)
    who = who.root() if who is not None else None
    if who is not None and who.now is not None:
        return _ident(path) == who.now and not who.gone
    return home is None or _same_folder(home)


def _same_folder(home: Place) -> bool:
    """Ce chemin mène-t-il au même dossier qu'avant ? Seul compte celui où l'on ARRIVE : un dossier déplacé avec un
    lien laissé à sa place, un lien refait à l'identique conviennent ; un autre du même nom, non."""
    who = home.ident.root() if home.ident is not None else None
    if who is None or who.now is None:                    # FAT, FUSE : au moins le même endroit
        # aucune fiche et un disque ordinaire à cet endroit : la clé est démontée, il n'en reste que le dossier vide
        return os.path.realpath(home) == home.real and (who is not None or _trust(home.real) != "firm")
    return _ident(home, follow=True) == who.now and not who.gone


def check_ours(path: str) -> None:
    """Refuse (OSError) si path désigne maintenant un autre élément que celui qu'on y avait mis. Un document
    ENREGISTRÉ depuis a souvent un nouvel inode (écrit à côté puis renommé) : c'est toujours lui, sauf si cet inode est
    plus vieux que la dernière fois où nous avons vu l'original (un autre document, mis là depuis), si son dossier a été
    remplacé, si l'original est encore là, dans le même dossier, sous un autre nom (copie de secours « ~ » mise à part),
    ou si nous l'avons NOUS-MÊMES mis ailleurs ou jeté depuis."""
    ident, home = getattr(path, "ident", None), getattr(path, "home", None)
    try:
        if _still(path):
            return
        if ident is None:
            raise _foreign()
        ident = ident.root()
        now, at = ident.now, ident.at
        folder, name = os.path.split(path)
        _disk, _inode, kind, born = _ident(path)
        if not ident.gone and kind == now[2] != st.S_IFDIR and at is not None and at[1] == name and \
                at[0].root() is home.ident.root() and not 0 < born < at[2] - 2 * 10**9 and _same_folder(home):
            with os.scandir(folder) as it:
                others = {e.name for e in it if e.inode() == now[1] and _ident(e.path) == now} - \
                    {name, name + "~", name + ".bak"}
            if not others:
                renewed(ident, path)     # enregistré depuis : sa fiche suit, pour les entrées d'avant aussi
                return
    except FileNotFoundError:
        return                       # absent : l'opération le dira
    raise _foreign()


def check_home(path: str) -> None:
    """Refuse (OSError) si path ne reviendrait pas dans le dossier qu'il a quitté : remplacé par un autre du même nom,
    derrière un lien redirigé ou disparu, sur un disque démonté. Dossiers disparus (seront recréés) : c'est le premier
    encore là, au-dessus, qui doit être le même."""
    home, changed = getattr(path, "home", None), None     # changed : le plus haut, c'est lui qui explique le reste
    while home is not None:
        try:
            if _same_folder(home):
                break
            changed = home
        except (FileNotFoundError, NotADirectoryError):
            if home.link or os.path.lexists(home):
                changed = home
        home = home.home
    if changed is None:
        return
    if not changed.link:
        why = tr("Le dossier « {0} » n'est plus le même : laissé en place")
    elif os.path.lexists(changed):
        why = tr("Le lien symbolique « {0} » ne mène plus au même dossier : laissé en place")
    else:
        why = tr("Le lien symbolique « {0} » n'existe plus : laissé en place")
    raise OSError(0, why.format(os.path.basename(changed) or changed))


def _foreign() -> OSError:
    return OSError(0, tr("Un autre élément a pris ce nom depuis : laissé tel quel"))


class _Busy(OSError):
    """Un programme écrit encore dans ce que l'on allait remplacer."""


def busy(dst: str = "") -> OSError:
    """Un programme peut encore y écrire (`fsinfo.alone`) : ce qu'il y mettrait partirait avec lui. dst : ce qu'on remplaçait."""
    if dst:
        return _Busy(0, tr("Encore ouvert dans un programme : laissé tel quel"), dst)
    return OSError(0, tr("Encore ouvert dans un programme : original gardé"))


def check_folder(path: str) -> None:
    """Dossier d'une fusion : refuse s'il a disparu ou été remplacé (rien n'est versé dans un dossier étranger)."""
    if not fsinfo.is_real_folder(path):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
    if not _still(path):
        raise _foreign()


def replaced(path: str) -> bool:
    """Un autre élément a pris la place de celui-ci (faux s'il a simplement disparu)."""
    try:
        return not _still(path)
    except OSError:
        return False


class _Held:
    """L'élément que montre une question, tenu par une référence O_PATH (idée de Codex) sur une clé ou un NAS. Son numéro
    n'y dure pas : tant qu'on le tient, le noyau le lui garde, et ne le donne à aucun autre. Rien n'est lu, verrouillé, ni
    ouvert chez le serveur ; mais une clé ne s'éjecte pas : lâché dès que la question ne sert plus. fd : un fichier que nous
    venons de créer, tenu par son descripteur ; `path` y mène toujours, quoi qu'il soit arrivé à son nom. Personne d'autre n'a
    à y écrire : le noyau nous le dirait (`fsinfo.sole`)."""
    fd, sole = -1, None

    def __init__(self, path: str, fd: int = -1):
        self.fd = os.open(path, os.O_PATH | os.O_NOFOLLOW) if fd < 0 else os.open(f"/proc/self/fd/{fd}", os.O_PATH)
        self.path = f"/proc/self/fd/{self.fd}"
        if fd >= 0:
            self.sole = fsinfo.sole(path, fd)

    def __del__(self):
        for fd in self.fd, self.sole:
            if fd is not None and fd >= 0:
                os.close(fd)

    def at(self, path: str) -> bool:
        return os.path.samestat(os.fstat(self.fd), os.lstat(path))

    def like(self, path: str) -> bool:
        """`at` ; ou, sur un partage, où son numéro change tout seul : même genre, même taille, même date."""
        with contextlib.suppress(OSError):
            ours, there = os.fstat(self.fd), os.lstat(path)
            return self.at(path) or _trust(path) == "network" and all(
                getattr(ours, a) == getattr(there, a) for a in ("st_mode", "st_size", "st_mtime_ns"))
        return False

    def check(self, path: str):
        """Un autre a mis son fichier sous notre nom caché : il n'est ni retiré, ni posé pour notre copie. Ou il a ouvert le nôtre
        pour y écrire : c'est bien lui, mais plus l'original (rapports de Codex)."""
        with contextlib.suppress(FileNotFoundError):
            if self.at(path) and not (self.sole is not None and fsinfo.shared(self.sole)):
                return
        raise OSError(errno.EBUSY, tr("Sa copie a changé ou disparu : original gardé"))


def _seen(path: str, homes: dict, again: int = 0) -> Place:
    """path tel qu'une question le montre : cet élément-là, avec ce contenu — sauf si elle a déjà été reposée pour ça
    (`Conflict.again`) : un fichier qu'un programme écrit sans arrêt la reposerait sans fin."""
    out = placed(str(path), homes)
    # NAS, un fichier : non, NFS ne supprime pas ce que quelqu'un tient, il le cache (« .nfs… »)
    if out.ident is None and (_trust(path) == "loose" or fsinfo.is_real_folder(path)):
        with contextlib.suppress(OSError):
            out.held = _Held(path)
    if again != 2 or out.ident is None and out.held is None:
        with contextlib.suppress(OSError):
            out.state = _state(path, _trust(path)) if again == 2 else _shown_state(out)
    return out


def _shown_state(place: Place) -> tuple:
    """Son état, et pour un dossier sans fiche (clé, NAS) sa date : elle change dès qu'on y range ou qu'on en retire
    quelque chose, et un autre du même nom n'a pas la même. Là où elle ne dit rien de ce qu'un programme d'ici vient d'y
    mettre (`fsinfo.delegates`) : ce qu'il contient, aussi."""
    state, inside = _state(place, _trust(place)), []
    if state != FOLDER or place.ident is not None:
        return state
    if fsinfo.delegates(fsinfo.fs_type(place)):
        with contextlib.suppress(OSError), os.scandir(place) as entries:
            inside = sorted((e.name, e.inode()) for e in entries)
    return *state, os.lstat(place).st_mtime_ns, inside


def shown(path: str, homes: dict) -> str:
    """path tel que le montre une question qui porte sur lui. Clé, NAS : sa taille et sa date, qui seules le distinguent
    d'un autre (pas sur un WebDAV ni un téléphone : une requête par élément)."""
    out = placed(path, homes)
    if isinstance(out, Place) and out.ident is None and not fsinfo.answers_late(out):
        with contextlib.suppress(OSError):
            out.state = _shown_state(out)
    return out


def _moved_on(seen: Place, gone: bool = False) -> int:
    """0 : toujours ce que montrait la question ; 1 : un autre élément, ou plus rien ; 2 : lui, enregistré depuis. Clé,
    NAS : une référence tenue (`_Held`) le distingue d'un autre, sinon sa taille et sa date. gone : un dossier va
    disparaître, avec tout ce qu'il contient (remplacé, supprimé). Pour y verser quelque chose, sa date n'importe que sur
    un partage : dès qu'un collègue y a renommé un dossier, SMB oublie les numéros du serveur, et dit « le même » de tout
    ce qui porte ce nom."""
    try:
        fsinfo.check_names(seen)
        trust = _trust(seen)
        now = _state(seen, trust, os.lstat(seen))
        known = seen.ident is not None or seen.held is not None
        if known and not (_still(seen) if seen.held is None else seen.held.at(seen)):
            return 1
        if now == seen.state or known and seen.state is None:
            return 0
        if seen.state and seen.state[:1] == FOLDER == now:
            doubt = gone or trust == "network" and not fsinfo.answers_late(seen)
            return 2 if doubt and _shown_state(seen) != seen.state else 0
        return 2 if known else 1
    except OSError:
        return 1


def _came_out(path: str, seen: Place) -> bool:
    """path, qui vient de quitter sa place pour partir, est-il ce que montrait la question ? Le renommer a changé son ctime."""
    try:
        who = seen.ident.root() if seen.ident is not None else None
        if who is not None and who.now is not None and _ident(path) != who.now:
            return False
        trust = _trust(path)
        if trust == "loose" and seen.held is not None and not seen.held.at(path):
            return False
        now = _state(path, trust)
        if seen.state is not None and now == FOLDER:         # clé, NAS : sa date, que le renommer ne change pas
            return seen.state in (FOLDER, _shown_state(Place(path)))
        return seen.state is None or now[:3] == seen.state[:3]
    except OSError:
        return False


def only_ours(paths: list, res: "Result", exact: bool = False) -> list:
    """Les chemins qui désignent encore nos éléments ; les autres sont notés dans res.errors. exact : pour supprimer pour
    de bon — un document tout neuf ressemble à celui qu'un éditeur vient d'enregistrer (`check_ours`), donc ni l'un ni
    l'autre."""
    fsinfo.look_again()
    return [p for p in paths if _ours(p, res, exact)]


def _ours(p: str, res: "Result", exact: bool) -> bool:
    try:
        changed = exact and (replaced(p) or getattr(p, "state", None) and os.path.lexists(p) and _moved_on(p, True))
        if changed:
            raise OSError(0, tr("Modifié depuis : laissé tel quel")) if changed == 2 else _foreign()
        check_ours(p)
        return True
    except OSError as e:
        res.errors.append((p, e.strerror or str(e)))
        return False


def folder_place(path: str, prefs: bool = False) -> Place:
    """Un dossier : ce qu'il faut pour le reconnaître, et le recréer à l'identique s'il disparaît (vidé par une
    fusion, annulation)."""
    s = os.stat(path)
    out = Place(path)
    out.real, out.link = os.path.realpath(path), os.path.islink(path)
    if _trust(out.real) == "firm":
        out.ident = _identity(path, follow=True)
    if out.link:
        return out
    attrs = {}
    try:
        for name in os.listxattr(path):              # ACL comprises
            attrs[name] = os.getxattr(path, name)
    except OSError:
        pass
    if prefs:
        try:
            out.prefs = Gio.File.new_for_path(path).query_info("metadata::*", Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            pass
    out.folder = (st.S_IMODE(s.st_mode), (s.st_atime_ns, s.st_mtime_ns), s.st_gid, attrs)
    return out


def remake_home(path: str) -> None:
    """Le dossier où remettre path (`check_home`), recréé avec ses droits s'il a disparu (0700 d'abord, jamais plus
    ouvert)."""
    check_home(path)
    home, where = getattr(path, "home", None), os.path.dirname(path)
    if os.path.isdir(where):
        return
    if home is None:
        os.makedirs(where, exist_ok=True)
        return
    remake_home(home)
    os.mkdir(where, 0o700)
    renewed(home.ident, where)
    restore_folder(home)


def restore_folder(place: Place) -> None:
    """Droits, attributs et dates d'un dossier recréé (en 0700) par l'annulation, son contenu revenu."""
    mode, times, gid, attrs = place.folder
    if place.prefs is not None and place.prefs.list_attributes("metadata"):
        try:
            Gio.File.new_for_path(place).set_attributes_from_info(place.prefs, Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            pass
    steps = [lambda: os.chown(place, -1, gid)] if os.lstat(place).st_gid != gid else []
    steps += [lambda n=n, v=v: os.setxattr(place, n, v) for n, v in attrs.items()]
    for step in steps + [lambda: os.chmod(place, mode), lambda: os.utime(place, ns=times)]:
        try:
            step()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Noms
# ---------------------------------------------------------------------------

def split_ext(name: str) -> tuple[str, str]:
    """« photo.tar.gz » → (« photo », « .tar.gz ») ; les dossiers et fichiers cachés gardent leur nom."""
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    low = name.lower()
    for double in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz4", ".tar.br", ".tar.lzma"):
        if low.endswith(double) and len(name) > len(double):
            return name[:-len(double)], name[-len(double):]
    base, ext = os.path.splitext(name)
    return (base, ext) if base else (name, "")


def unique_name(folder: str, name: str, is_dir: bool = False, copy_word: bool = False,
                taken: Optional[set] = None) -> str:
    """Nom libre : « nom (copie).ext », « nom (copie 2).ext »… ou « nom (2).ext ». taken : noms déjà pris, pour un
    dossier sans chemin local."""
    def exists(n):
        return n in taken if taken is not None else os.path.lexists(os.path.join(folder, n))
    if not exists(name):
        return name
    base, ext = (name, "") if is_dir else split_ext(name)
    n = 1
    while True:
        if copy_word:
            suffix = tr(" (copie)") if n == 1 else tr(" (copie {0})").format(n)
        else:
            suffix = f" ({n + 1})"
        cand = f"{base}{suffix}{ext}"
        if not exists(cand):
            return cand
        n += 1


def valid_name(name: str) -> str:
    """Message d'erreur si le nom n'est pas utilisable, sinon chaîne vide."""
    if not name or not name.strip():
        return tr("Le nom ne peut pas être vide")
    if "/" in name:
        return tr("Le nom ne peut pas contenir « / »")
    if name in (".", ".."):
        return tr("« {0} » n'est pas un nom valide").format(name)
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        return tr("Le nom est trop long")
    return ""


# ---------------------------------------------------------------------------
# Mesure
# ---------------------------------------------------------------------------

def measure(job: Optional[Job], paths: list[str]) -> tuple[int, int]:
    """(octets, nombre de fichiers) d'une sélection, liens non suivis."""
    total = files = 0
    stack = list(paths)
    last = time.monotonic()
    while stack:
        p = stack.pop()
        try:
            s = os.lstat(p)
        except OSError:
            continue
        if st.S_ISDIR(s.st_mode):
            try:
                with os.scandir(p) as it:
                    stack.extend(e.path for e in it)
            except OSError:
                pass
        else:
            total += s.st_size
            files += 1
        if job is not None:
            job.check_cancel()
            now = time.monotonic()
            if now - last > 0.2:
                last = now
                job.progress(None, tr("Préparation… {0} fichiers, {1}").format(files, human_size(total)))
    return total, files


# ---------------------------------------------------------------------------
# Copie / déplacement
# ---------------------------------------------------------------------------

# État d'un élément : ("dossier",), ("lien", cible) ou ("fichier", taille, date…), selon ce qu'en dit son support.
# Sceau d'une copie : son état en la posant. L'original n'est retiré, ou la copie d'un déplacement annulé, que si les
# deux sont encore identiques. Le sceau évite de tout relire ; il a changé, ou ne prouve pas assez → le contenu décide.
FOLDER = ("dossier",)
OTHER = ("différente",)       # à la place d'un sceau : ce n'est plus la copie de l'original. Peut-être suivi de la taille qu'elle
#                               devrait avoir (`expected`)
DATES = ("time::modified", "time::modified-usec", "etag::value")
LOOK = ",".join(("standard::name", "standard::display-name", "standard::type", "standard::size",
                 "standard::symlink-target", *DATES))
GONE = (Gio.IOErrorEnum.NOT_FOUND, Gio.IOErrorEnum.NOT_DIRECTORY)
LISTED = ("ftp", "ftps", "ftpis", "mtp", "gphoto2", "afc")      # voir `last_look`
VERIFY_S = 20                 # relire des copies : ce temps au plus, en tout
READ_BACK = 0.75              # ce que prend la copie dans la barre ; le reste, à tout relire (`_Copier.read_back`), à attendre
SPOT, SPOTS = 64 * 1024, 100  # ou seulement ces morceaux-là (`probe`)
ASIDE_S = 120                 # ce que met un serveur, largement, à écrire sur son disque ce qu'il a en mémoire (`let_go`)
NO_TRASH = (Gio.IOErrorEnum.NOT_SUPPORTED, Gio.IOErrorEnum.NO_SPACE, Gio.IOErrorEnum.FILENAME_TOO_LONG)
CUT_S = 10                    # opération annulée : laisser finir l'envoi en cours, ce temps au plus
ANSWER_S = 120                # attendre une réponse : un serveur modeste met longtemps à lister un grand dossier
FRESH_S = 1                   # la liste d'un dossier de serveur, pendant qu'on retire des originaux : relue passé ce temps
SMALL = 1024 * 1024


@dataclass
class _Copied:
    """Un élément copié : où est sa copie et, pour un déplacement, ce qu'étaient l'original et elle."""
    dst: str
    src_state: Optional[tuple] = None     # (_trust, _state) de l'original, avant sa lecture ; None : dossier
    seal: tuple = FOLDER                  # état de sa copie, en la posant (`seal`)
    trust: str = ""                       # ce que vaut cet état (`_trust`) ; vide : vu par GIO (téléphone, WebDAV)
    folder: Optional[Place] = None        # dossier fusionné : de quoi le recréer (folder_place)
    ident: Optional[tuple] = None         # identité de la source (_ident), si elle est sûre
    told: bool = False                    # déplacement déjà annoncé à GVfs (couleur, emblèmes)
    bad: bool = False                     # relue, son support ne rend pas ce qu'on lui avait confié (`read_back`)
    over: bool = False                    # a remplacé un élément pour de bon (support sans corbeille)


_trust = fsinfo.trust


def _state(path: str, trust: str, s: Optional[os.stat_result] = None) -> tuple:
    if s is None:
        if trust == "network":
            fsinfo.ask_server(path)
        s = os.lstat(path)
    if st.S_ISLNK(s.st_mode):
        return ("lien", os.readlink(path))
    if st.S_ISDIR(s.st_mode):
        return FOLDER
    state = ("fichier" if st.S_ISREG(s.st_mode) else "spécial", s.st_size, s.st_mtime_ns)
    # liens durs : retirer un nom change le ctime des autres
    return state + (s.st_ino, 0 if s.st_nlink > 1 else s.st_ctime_ns) if trust == "firm" else state


def gio_state(info: Gio.FileInfo) -> tuple:
    """`_state` vu par GIO (attributs LOOK) : un téléphone, un serveur."""
    kind = info.get_file_type()
    if kind == Gio.FileType.DIRECTORY:
        return FOLDER
    if kind == Gio.FileType.SYMBOLIC_LINK:
        return ("lien", info.get_symlink_target())
    # Google Drive ne donne pas toujours de taille, et get_size() d'un attribut absent écrit un CRITICAL
    size = info.get_attribute_uint64("standard::size") if info.has_attribute("standard::size") else 0
    return ("fichier" if kind == Gio.FileType.REGULAR else "spécial", size,
            *(info.get_attribute_as_string(a) for a in DATES))


def same_state(path: str, look: tuple, s: Optional[os.stat_result] = None) -> bool:
    """path est-il encore comme on l'a vu ? look : (_trust, _state) d'alors ; s : son stat, s'il vient d'être fait."""
    trust, state = look
    try:
        now = _state(path, trust, s)
    except OSError:
        return False
    # ctime noté 0 (liens durs) : l'autre nom vient d'être retiré, celui-ci est maintenant seul
    return now == state or (len(state) == 5 and state[4] == 0 and now[:4] == state[:4])


def seal(path: str, trust: str, seen: tuple) -> tuple:
    """Sceau d'une copie qui vient de recevoir son nom. Disque ordinaire, une preuve : relevé sous ce nom, avec son
    ctime, qui change à chaque écriture même si la date est remise ensuite. Ailleurs, un indice : seen, son état juste
    avant (sur un NAS, chaque regard est une requête)."""
    if trust != "firm":
        return seen
    try:
        now = _state(path, trust)
    except OSError:
        return seen
    return now if now[:4] == seen[:4] and now[-1] else seen


def sealed(now: tuple, seal: tuple) -> bool:
    """Est-ce encore l'état du sceau ? Celui d'une copie envoyée par GIO n'a d'abord que sa taille."""
    return now[:len(seal)] == seal


def expected(seal: tuple) -> int:
    """La taille que doit avoir cette copie. À retenir : Google Drive la donne pendant l'envoi, puis ne sait plus, et une copie
    écourtée passait pour bonne (rapport de Codex)."""
    return seal[1] if len(seal) > 1 and seal[0] in ("fichier", *OTHER) else 0


class Sent:
    """Un envoi de GIO : ce qu'il a transmis (last), et la taille que la copie doit avoir (size), la plus grande annoncée ou
    transmise (rapports de Codex). Seulement quand GIO lit d'un service et écrit chez un autre : il compte alors les octets lui-même.
    D'ici, on connaît la taille, et un téléphone ajoute 24 octets d'en-têtes aux siens (libmtp) ; sur un même service, c'est lui qui
    copie, et GVfs peut taire le dernier compte."""

    def __init__(self, src: Gio.File, dst: Gio.File, size: int):
        self.size, self.last = size, None
        self.counts = not src.is_native() and not dst.is_native() and \
            fsinfo.volume_key(fsinfo.location(src)) != fsinfo.volume_key(fsinfo.location(dst))

    def __call__(self, current: int, total: int):
        self.last = current
        if self.counts:
            self.size = max(self.size, current, total)

    @property
    def short(self) -> bool:
        return self.counts and self.last is not None and self.last < self.size      # « 0 sur 1000 » est une réponse

    @property
    def seal(self) -> tuple:
        """Le sceau de la copie. Écourtée : à relire en entier avant que l'original parte, quoi qu'en dise son serveur."""
        return (*OTHER, self.size) if self.short else ("fichier", self.size) if self.size else ("fichier",)


def cut_short(size: int) -> str:
    return tr("Copie d'une autre taille que les {0} annoncés : peut-être incomplète, gardez l'original").format(human_size(size))


def alike(now: tuple, seal: tuple, trust: str) -> bool:
    """Ce n'est plus tout à fait l'état du sceau, et le contenu ne peut pas être relu. Disque ordinaire : seuls ses
    droits ont pu changer. Clé, NAS : la date est la même, à l'arrondi près (FAT : 2 s)."""
    return sealed(now, seal) or trust != "" and now[:2] == seal[:2] and (
        now[:4] == seal[:4] if trust == "firm" else abs(now[2] - seal[2]) <= 2 * 10**9)


class Patience:
    """`with patience as cancel` : un Gio.Cancellable qui se déclenche tout seul au bout de ce temps. Reprise ensuite,
    il n'en reste que ce qui n'a pas servi."""

    def __init__(self, seconds: Optional[float] = None):
        self.left = VERIFY_S if seconds is None else seconds

    def __enter__(self) -> Gio.Cancellable:
        cancel, self._since = Gio.Cancellable(), time.monotonic()
        self._timer = threading.Timer(self.left, cancel.cancel)
        self._timer.daemon = True
        if self.left > 0:
            self._timer.start()
        else:
            cancel.cancel()
        return cancel

    def __exit__(self, *_exc):
        self._timer.cancel()
        self.left -= time.monotonic() - self._since


def interruption(job: Job) -> Gio.Cancellable:
    """De quoi interrompre une copie par GIO d'une opération annulée, si elle n'est pas finie CUT_S plus tard (serveur
    figé : « Annuler » attendait qu'il réponde). Tant qu'il reste à envoyer, c'est le rappel d'avancement qui coupe ;
    les derniers Mo sont déjà dans les tampons du réseau : coupé là, le fichier arrivait quand même, et restait.
    Un seul par tâche, étapes comprises : un lot de 10 000 étiquettes ne doit pas lancer 10 000 minuteurs."""
    for call in job._on_cancel:
        if isinstance(getattr(call, "cancel", None), Gio.Cancellable):
            return call.cancel
    cancel = Gio.Cancellable()

    def later():
        timer = threading.Timer(CUT_S, cancel.cancel)
        timer.daemon = True
        timer.start()
    later.cancel = cancel
    job.on_cancel(later)
    return cancel


def ask_state(f: Gio.File, seconds: Optional[float] = None) -> tuple:
    """`gio_state` d'un élément, demandé à l'instant."""
    with Patience(seconds) as limit:
        return gio_state(f.query_info(LOOK, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, limit))


def children(folder: Gio.File, seconds: float):
    """Ce que contient un dossier de téléphone ou de serveur (attributs LOOK), en une requête : interrogé fichier par
    fichier, GVfs relit chaque fois tout le dossier du téléphone."""
    with Patience(seconds) as limit:             # serveur muet : c'est la première réponse qui ne vient pas
        en = folder.enumerate_children(LOOK, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, limit)
    try:
        while (info := en.next_file(None)) is not None:
            yield info
    finally:
        en.close(None)


class Listing(dict):
    """{nom ou chemin : état}. Un nom absent est cherché écrit autrement : iPhone et Mac décomposent les accents."""

    def __init__(self, states=(), asked: Optional[float] = None):
        super().__init__(states)
        self._plain = {unicodedata.normalize("NFC", name): state for name, state in self.items()}
        # demandée quand (AVANT de la lire : cela prend parfois des minutes), et jusqu'à quand la croire
        now = time.monotonic()
        self.asked = now if asked is None else asked
        self.until = self.asked + max(FRESH_S, 2 * (now - self.asked))

    @classmethod
    def read(cls, folder: str, seconds: float) -> Listing:
        """Tout le dossier : d'un FTP, GVfs redit sinon les tailles qu'il connaissait."""
        return cls.of(_gio(folder + "/"), seconds)

    @classmethod
    def of(cls, folder: Gio.File, seconds: float) -> Listing:
        asked = time.monotonic()
        return cls({info.get_name(): gio_state(info) for info in children(folder, seconds)}, asked)

    @property
    def stale(self) -> bool:
        return time.monotonic() > self.until

    def __missing__(self, name: str) -> tuple:
        state = self._plain.get(unicodedata.normalize("NFC", name))
        if state is None:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
        return state


def last_look(f: Gio.File, lists: dict, seconds: float = ANSWER_S) -> tuple:
    """Un élément de serveur, demandé à l'instant où un original va partir. FTP, téléphone : GVfs redit ce qu'il savait
    d'un fichier, ou relit tout son dossier ; on relit donc le dossier, gardé un instant dans lists (`Listing.stale`)."""
    if f.get_uri_scheme() not in LISTED or (folder := f.get_parent()) is None:
        return ask_state(f, seconds)
    if (known := lists.get(folder.get_uri())) is None or known.stale:
        known = lists[folder.get_uri()] = Listing.of(folder, seconds)
    return known[f.get_basename()]


def latest(paths: Iterable[str], lists: dict) -> dict:
    """{chemin : son état, demandé à l'instant} ; ce qui n'y est plus n'y figure pas. À appeler juste avant de retirer un
    original : relire ses copies a pris du temps, et l'état d'avant ne dit rien de ce qu'un collègue y a fait depuis
    (rapport de Codex). Serveur : une requête par dossier, ou pour le seul fichier qui compte (`last_look`, lists). Lève une
    erreur s'il ne répond plus."""
    out, folders = {}, {}
    for p in paths:
        folders.setdefault(os.path.split(p)[0], []).append(p)
    for folder, items in folders.items():
        there = None
        for p in items:
            try:
                if not fsinfo.is_gvfs(p):
                    fsinfo.ask_server(p)
                    out[p] = _state(p, "")
                elif len(items) == 1:
                    out[p] = last_look(_gio(p), lists)
                else:
                    there = Listing.read(folder, ANSWER_S) if there is None else there
                    out[p] = there[os.path.basename(p)]
            except (OSError, GLib.Error) as e:
                if _io_code(e) not in GONE:
                    raise
    return out


def reads_back(origin: str, copy: str, block: mmap.mmap, told: Callable[[int], None]) -> bool:
    """La copie, telle que son support la rend maintenant (`fsinfo.straight`), est-elle l'original, à l'octet près ?"""
    with fsinfo.reading(origin) as one, open(fsinfo.straight(copy), "rb", buffering=0) as two:
        size, at = os.fstat(one.fileno()).st_size, 0
        if os.fstat(two.fileno()).st_size != size:
            return False
        while at < size:
            # des pages entières, mais pas plus que le fichier : le noyau viderait tout le reste du bloc, à chaque petit fichier
            room = -(-min(CHUNK, size - at) // mmap.PAGESIZE) * mmap.PAGESIZE
            n = two.readinto(memoryview(block)[:room])
            if not n or block[:n] != one.read(n):
                return False
            at += n
            told(n)
    return True


def probe(pairs: list, check: Callable[[], None] = lambda: None) -> list:
    """Ce qu'on vient d'écrire sur un support qui ment peut-être (`fsinfo.may_lie`) : [(fichier, son original, ou lui-même : ce
    que le PC en a encore en mémoire)]. Une centaine de morceaux, pris partout, et toujours la fin, qui dépasse d'une fausse
    clé : en une demi-seconde, elle est démasquée. Renvoie les paires dont un morceau n'est pas le bon."""
    def look(pair) -> list:
        return [(s.st_mode, s.st_size, s.st_mtime_ns) for s in map(os.lstat, pair)]
    files = []
    for pair in pairs:
        with contextlib.suppress(OSError):
            if st.S_ISREG((seen := look(pair))[0][0]):
                files.append((pair, seen, seen[0][1]))
    step, block = max(sum(size for *_rest, size in files) // SPOTS, SPOT), mmap.mmap(-1, SPOT)
    at, bad = 0, []                      # at : le prochain morceau à lire, compté depuis le début de ce fichier-ci
    for i, (pair, seen, size) in enumerate(files):
        check()
        spots = set(range(at, size, step))
        at += len(spots) * step - size
        if i == len(files) - 1 or len(files) <= SPOTS:       # peu de fichiers : la fin de chacun
            spots.add(max(size - 1, 0))
        with contextlib.suppress(OSError):
            if spots and not _same_spots(*pair, sorted({x // SPOT * SPOT for x in spots}), block) and look(pair) == seen:
                bad.append(pair)         # et non pas enregistré à l'instant par quelqu'un
    return bad


def _same_spots(path: str, model: str, spots: list, block: mmap.mmap) -> bool:
    with fsinfo.reading(model) as f:     # d'abord : c'est peut-être le même, et `straight` prie le noyau de l'oublier
        wanted = [os.pread(f.fileno(), SPOT, at) for at in spots]
    with open(fsinfo.straight(path), "rb", buffering=0) as f:
        for at, want in zip(spots, wanted):
            try:
                n = os.preadv(f.fileno(), [block], at)
            except OSError:
                return False             # illisible
            if block[:n] != want:
                return False
    return True


def liar(made: Iterable[str]) -> str:
    """Le nom du support, s'il n'a pas gardé ce qu'on vient d'y écrire (fichiers, dossiers)."""
    made = [p for p in made if os.path.lexists(p)]
    if not made or not fsinfo.may_lie(os.path.dirname(made[0]) + "/"):
        return ""
    return _volume_name(made[0]) if probe([(f, f) for f in _files(made)]) else ""


def written(folder: str, job: Job):
    """Clé, disque externe, NAS monté : « terminé » veut dire que c'est écrit là-bas, noms compris. Avant, débranchée aussitôt,
    une clé n'avait pas l'archive qu'on venait d'y créer, et le dernier fichier copié y était sous un nom caché ; un dessin
    enregistré sur un NAS n'y était plus après une coupure. Une clé lente en a parfois pour des minutes : « Annuler » n'attend
    pas."""
    there = folder + "/"
    if fsinfo.is_gvfs(there) or not (fsinfo.is_removable_or_slow(there) or fsinfo.may_lie(there)):       # USB, dans fstab
        return
    job.progress(None, tr("Écriture des données sur {0}").format(_volume_name(folder)))
    said: list = []

    def flush():
        try:
            flush_to_disk(folder)
        except OSError as e:
            said.append(e)
    work = threading.Thread(target=flush, daemon=True)
    work.start()
    while work.is_alive():
        job.check_cancel()
        work.join(0.1)
    if said:
        raise said[0]


def landed(done: Result, job: Job):
    """Un outil a fini : ce qu'il a posé, remplacé ou réécrit est là-bas (`written`), et son support l'a gardé (`liar`)."""
    folders = {os.path.dirname(p) for p in (*done.new_items, *(p for p, *_ in (*done.replaced, *done.kept)))}
    for folder in {fsinfo.mount_point(f + "/"): f for f in folders}.values():
        written(folder, job)
    done.liar = liar(done.new_items)


def _files(made: Iterable[str]) -> Iterator[str]:
    """Chacun, et tout ce que contiennent les dossiers."""
    for p in made:
        if fsinfo.is_real_folder(p):
            yield from (os.path.join(root, name) for root, _dirs, names in fsinfo.walk(p) for name in names)
        else:
            yield p


def must_hold(made: Iterable[str], job: Optional[Job] = None):
    """Un original va partir, ou être remplacé, parce que made vient d'être écrit par un outil : pas si son support ne l'a pas
    gardé. NAS Windows (SMB) : 7-Zip et les autres n'y mettent rien sur le disque du serveur, qui le fait quand il veut, une
    demi-minute plus tard ; courant coupé là-bas, l'archive était vide, et les originaux supprimés."""
    made = list(made)
    inside = [f for p in made for f in fsinfo.tree(p)[1]]        # un dossier illisible n'est pas vérifié
    if name := liar(inside):
        raise OSError(0, tr("« {0} » ne garde pas ce qu'on lui confie").format(name))
    if made and fsinfo.is_mounted_samba(os.path.dirname(made[0]) + "/"):
        if job is not None:
            job.progress(None, tr("Vérification du support…"))
        for p in inside:
            if job is not None:
                job.check_cancel()
            if st.S_ISREG(os.lstat(p).st_mode):
                fsinfo.fsync(p)
    if said := away(made, job):
        raise OSError(0, said)


def _standing(made: dict) -> Callable[[], None]:
    """De quoi redemander, avant CHAQUE original retiré, si tout ce qu'on en a tiré est encore là : {chemin : son `mark`}. Contrôlées
    ensemble puis retirées ensemble, la deuxième archive changeait pendant le retrait du premier original (rapport de Codex).
    Beaucoup de fichiers : au plus un tiers du temps."""
    until = 0.0

    def still():
        nonlocal until
        asked = time.monotonic()
        if len(made) > 3 and asked < until:
            return
        now = latest(made, {})
        for p, was in made.items():
            if p not in now or (*now[p][:2], _date(now[p])) != was[:3]:
                raise OSError(0, tr("Modifié depuis : laissé tel quel"), p)
        until = asked + max(FRESH_S, 3 * (time.monotonic() - asked))
    return still


def for_good(job: Job, made: Iterable[str], remove: Callable[[Callable[[], None]], None], marks: Optional[dict] = None):
    """remove(still) supprime des originaux là où il n'y a pas de corbeille : il n'en reste que made, qu'un outil vient d'en tirer.
    Sur un NAS de la barre latérale, qui ne l'a peut-être encore qu'en mémoire (`fsinfo.unsure`) : à la fin de la tâche, une
    fois pour toutes ses étapes (`leave`). marks : relevés dès leur arrivée (`laid`). still() : à appeler avant chaque retrait."""
    made = [f for p in made for part in fsinfo.tree(p) for f in part]        # dossiers compris, même vides
    if made and fsinfo.unsure(made[0]):
        job.shared.setdefault("leaving", []).append((marks if marks and fsinfo.is_gvfs(made[0]) else _marks(job, made), remove))
    else:
        # d'ici, `laid` note la date en nanosecondes
        remove(_standing({p: m if m[0] == "dossier" or fsinfo.is_gvfs(p) else (*m[:2], _date(m)) for p, m in marks.items()}
                         if marks else _marks(job, made)))


def leave(job: Job):
    """Un outil a fini : on attend que le serveur ait tout écrit (`outwait`), et ces originaux partent si tout ce qu'on en a
    tiré est toujours là, relu pour de vrai."""
    leaving = job.shared.pop("leaving", ())
    if leaving:
        outwait(job)
        job.progress(None, tr("Vérification des copies…"))
    try:
        kept = all(_marks(job, made) == made for made, _remove in leaving)
        for made, _remove in leaving if kept else ():        # les relire toutes a pris du temps
            _standing(made)()
    except (OSError, GLib.Error):                # disparu, ou le serveur ne répond plus
        kept = False
    missing = tr("Le serveur s'est absenté pendant l'écriture, et n'a peut-être pas tout gardé") + "\n"
    if not kept:
        raise OSError(0, missing + tr("Rien n'a été supprimé."))
    for made, remove in leaving:
        try:
            remove(_standing(made))
        except (OSError, GLib.Error):            # les autres n'y sont pour rien
            kept = False
    if not kept:
        raise OSError(0, missing + tr("Des originaux ont été conservés."))


def _marks(job: Job, paths: Iterable[str]) -> dict:
    """{fichier : sa taille, sa date, et le début et la fin de son contenu}, lus pour de vrai sur le serveur. Absent, ou il ne
    répond plus : OSError."""
    out, lists = {}, {}
    try:
        for p in paths:
            job.check_cancel()
            folder, name = os.path.split(p)
            if folder not in lists:
                lists[folder] = Listing.read(folder, ANSWER_S)
            now = lists[folder][name]
            out[p] = (*now[:2], _date(now))
            if now[0] == "fichier":
                with Patience(ANSWER_S) as cancel:
                    out[p] += _digests(ends(_gio(p), out[p][1], cancel))
    except GLib.Error as e:
        raise OSError(0, why(e)) from None
    return out


def mark(path: str) -> tuple:
    """L'état d'un fichier, début et fin de son contenu compris, demandé à l'instant. Ce qu'un outil pose est relevé dès son
    arrivée (`laid`), et comparé avant qu'un original ne parte, ou avant de le retirer : relevé plus tard, le fichier qu'un autre
    avait mis à cette place passait pour le nôtre (rapport de Codex : archive en volumes inutilisable, originaux partis)."""
    if fsinfo.is_gvfs(path):
        try:
            now = last_look(_gio(path), {})
            seen = (*now[:2], _date(now))
            if now[0] == "fichier":
                with Patience(ANSWER_S) as cancel:
                    seen += _digests(ends(_gio(path), now[1], cancel))
            return seen
        except GLib.Error as e:
            raise OSError(errno.ENOENT if _io_code(e) in GONE else errno.EIO, why(e), path) from None
    fsinfo.ask_server(path)
    state = _state(path, fsinfo.trust(path))
    if state[0] == "fichier":
        with open(path, "rb") as f:
            data = [f.read(SPOT)]
            if state[1] > SPOT:
                f.seek(state[1] - SPOT)
                data.append(f.read(SPOT))
        return state[:3] + _digests(data) + state[3:]
    return state


def _digests(data: Iterable[bytes]) -> tuple:
    return tuple(hashlib.blake2b(d).digest() for d in data)


def laid(was: tuple, path: str) -> tuple:
    """Le `mark` de ce qu'on vient de poser sous ce nom ; was : le sien, avant. OSError si c'est déjà autre chose."""
    settle_date(path)
    now = mark(path)
    same = [[x for x in m if isinstance(x, bytes)] for m in (was, now)]
    # d'un FTP, on ne relit que le début ; sur un même disque ordinaire, renommé : le même inode
    if now[:2] != was[:2] or was[0] != "fichier" or any(a != b for a, b in zip(*same)) or \
            len(now) == len(was) == 5 + len(same[0]) and now[-2] != was[-2]:
        raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)
    return now


def still_laid(made: dict, job: Optional[Job] = None):
    """{chemin : son `mark` en le posant} : tous sont encore là, tels quels. Sinon OSError."""
    fsinfo.look_again()
    for path, was in made.items():
        if job is not None:
            job.check_cancel()
        if mark(path) != was:
            raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)


def take_up(made: dict):
    """Annulé, refusé : retire ce que nous avons posé, et rien d'autre. Un dossier arrivé sous ce nom partait avec tout son
    contenu (rapport de Codex). Le serveur ne répond plus : le reste y est laissé, sans l'attendre pour chacun."""
    for path, was in made.items():
        try:
            if mark(path) == was:
                os.remove(path)
        except FileNotFoundError:
            continue
        except OSError:
            break


def retract(src: Gio.File, there: Gio.File) -> bool:
    """Envoi arrêté ou refusé : retire ce morceau, si c'en est un, le début de src. Sinon, il est à qui a pris ce nom entre-temps
    (rapport de Codex) : False. Lève une erreur si l'on ne peut pas le dire."""
    for _attempt in range(3):
        now = last_look(there, {}, CUT_S)
        if now[0] != "fichier":
            return False
        with Patience(CUT_S) as cancel:
            size, seen = now[1], ends(there, now[1], cancel)
            if size:
                if any(a[:size] != b for a, b in zip(ends(src, size, cancel), seen)):
                    return False
            elif seen[0] and (len(seen[0]) == SPOT or not ends(src, 0, cancel)[0].startswith(seen[0])):
                return False                     # « 0 » veut dire aussi « je ne sais pas » : jamais sans l'avoir lu
            if last_look(there, {}, CUT_S) == now:           # le lire a pris du temps
                there.delete(cancel)
                return True
    return False


def ends(f: Gio.File, size: int, cancel: Gio.Cancellable) -> list:
    """Le début et la fin d'un fichier de cette taille ; le début seulement, là où l'on ne sait pas s'y déplacer (FTP)."""
    stream, out = f.read(cancel), []
    try:
        for at in (0, size - SPOT) if size > SPOT and stream.can_seek() else (0,):
            if at:
                stream.seek(at, GLib.SeekType.SET, cancel)
            data = b""
            while len(data) < SPOT and (more := stream.read_bytes(SPOT - len(data), cancel).get_data()):
                data += more                     # un flux rend ce qu'il a
            out.append(data)
    finally:
        with contextlib.suppress(GLib.Error):
            stream.close(cancel)
    return out


def away(made: list, job: Optional[Job]) -> str:
    """made vient d'être écrit sur un NAS (SMB) par un outil. La connexion a été refaite depuis le début de cette tâche, ou
    depuis la dernière question : son serveur a pu redémarrer, et perdre ce qu'il n'avait pas encore mis sur son disque."""
    if job is None or not made or not fsinfo.is_mounted_samba(os.path.dirname(made[0]) + "/"):
        return ""
    before, job.shared["connections"] = job.shared.get("connections"), fsinfo.connections()
    if before in (None, job.shared["connections"]):
        return ""
    return tr("Le serveur s'est absenté pendant l'écriture, et n'a peut-être pas tout gardé")


def _volume_name(path: str) -> str:
    return os.path.basename(fsinfo.mount_point(path)) or path


def same_bytes(a: Gio.File, b: Gio.File, cancel: Gio.Cancellable, size: int = 0) -> bool:
    """Deux fichiers sont-ils identiques, à l'octet près ? Par GIO : un téléphone, un serveur muet s'interrompent aussi.
    size : ce que l'un d'eux annonce ; lus tous deux moins loin que cela, ils ne prouvent rien (`all_read`)."""
    def blocks(f):
        stream = f.read(cancel)
        try:
            while data := stream.read_bytes(SMALL, cancel).get_data():
                yield data
        finally:
            with contextlib.suppress(GLib.Error):
                stream.close(cancel)             # serveur muet : on n'attend pas non plus sa réponse ici
    one, two, done = b"", b"", 0
    with contextlib.closing(blocks(a)) as left, contextlib.closing(blocks(b)) as right:
        while True:
            one, two = one or next(left, b""), two or next(right, b"")
            n = min(len(one), len(two))          # un flux rend ce qu'il a : pas forcément la même longueur
            if not n or one[:n] != two[:n]:
                return not one and not two and done >= size
            one, two, done = one[n:], two[n:], done + n


# origin, copy : chemins, ou Gio.File. look(fresh) : l'état de la copie, à l'instant si fresh, sinon peut-être d'après
# une liste relevée un peu avant ; lève une erreur si elle a disparu, ou si son support ne répond plus. seal, trust :
# son sceau, et ce qu'il vaut (`_trust` ; vide : téléphone, serveur).

def identical(origin, copy, look: Callable[[bool], tuple], cancel: Gio.Cancellable, last: bool = True,
              size: int = 0) -> Optional[tuple]:
    """Relit la copie en la comparant à l'original. Renvoie son nouveau sceau : son état, ou OTHER si elle n'est plus
    l'original, à l'octet près, ou vient d'être enregistrée (last faux : à l'appelant de la regarder encore, en dernier).
    None : impossible à dire (illisible, plus le temps). size : ce qu'il annonçait pendant la copie (`expected`)."""
    state = look(False)
    origin, copy = (_gio(f) if isinstance(f, str) else f for f in (origin, copy))
    try:
        source = gio_state(origin.query_info(LOOK, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, cancel))
        if state[0] != "fichier" or source[0] != "fichier":
            return state if state[0] == "lien" and state == source else OTHER
        same = same_bytes(origin, copy, cancel, max(size, state[1], source[1]))
    except GLib.Error as e:
        if _io_code(e) in GONE:
            look(True)                           # l'original, ou elle ? Disparue, elle le dit
        return None
    return state if same and (not last or look(True) == state) else OTHER


def arrived(origin, copy, look: Callable[[bool], tuple], seal: tuple, trust: str,
            patience: Patience) -> Optional[tuple]:
    """L'original est sur le point d'être retiré : sa copie est-elle là, et encore lui ? Renvoie son état, sinon None.
    Lève une erreur si son support ne répond plus."""
    try:
        now = look(False)
        if sealed(now, seal):
            return now
        with patience as cancel:
            now = identical(origin, copy, look, cancel, size=expected(seal))
        if now is None:
            now = look(True)
            return now if alike(now, seal, trust) else None
        return now if now != OTHER else None
    except (OSError, GLib.Error) as e:
        if _io_code(e) in GONE:
            return None
        raise


def untouched(origin, copy, look: Callable[[bool], tuple], seal: tuple, trust: str, intact: Callable[[], bool],
              source: Callable[[bool], tuple], far: bool, cancel: Gio.Cancellable) -> Optional[bool]:
    """La copie est sur le point d'être retirée : est-elle encore l'original (None : impossible à dire) ? intact() :
    l'original, lui, n'a pas changé ; source(fresh) : son état, comme look ; far : le relire passe par le réseau."""
    try:
        before = source(False)
    except (OSError, GLib.Error):
        return None                              # disparu, ou muet : cette copie est peut-être la dernière
    was = look(False)
    same = trust != "" and sealed(was, seal) and intact()
    # avant Linux 6.13, le ctime n'avance que toutes les 4 ms : un petit fichier est relu quand même
    if not (same and trust == "firm" and (seal[0] == "lien" or seal[1] > SMALL or far)):
        now = identical(origin, copy, look, cancel, last=False, size=expected(seal))
        if now == OTHER:
            return False
        if now is None and not (same and (trust == "firm" or cancel.is_cancelled())):
            return None                          # illisible, ou plus le temps de tout relire (gros volumes)
        try:                                     # et l'original, enregistré ou disparu pendant qu'on les comparait ?
            if source(now is not None) != before:
                return None
        except (OSError, GLib.Error):
            return None
    return look(True) == was                     # et elle, remplacée pendant qu'on regardait l'original ? En dernier


def _io_code(e: Exception) -> Optional[int]:
    """Gio.IOErrorEnum d'une erreur de GIO ou du système."""
    if isinstance(e, OSError):
        return Gio.io_error_from_errno(e.errno or 0)
    return e.code if isinstance(e, GLib.Error) and e.domain == GLib.quark_to_string(Gio.io_error_quark()) else None


def why(e: Exception) -> str:
    """Une erreur de GIO ou du système, pour l'utilisateur."""
    if _io_code(e) == Gio.IOErrorEnum.CANCELLED:             # `Patience` : elle s'est déclenchée
        return tr("Le support ne répond plus")
    return getattr(e, "strerror", None) or getattr(e, "message", None) or str(e)


def left_alone(f: Gio.File):
    """`fsinfo.alone`, d'un Gio.File : un partage de la barre latérale a un chemin ici, par où passent les programmes. Pas Google
    Drive, qu'il faudrait interroger."""
    path = f.get_path()
    return fsinfo.alone(path) if path and not fsinfo.is_gio_only(path) else contextlib.nullcontext(True)


def take_back(top: str, items: list, same: Callable) -> list:
    """Déplacement arrêté en route : l'original est encore entier, sa copie entamée (top) est retirée — sauf ce qui n'est
    plus identique à l'original : modifié depuis, c'est peut-être le seul exemplaire de ce travail. items : [(copie,
    clé)…], dossier avant son contenu ; clé None : dossier créé par la copie, retiré seulement s'il est vide. same(clé,
    cancel) : la copie est-elle encore l'original (None : impossible à dire) ? Renvoie ce qui est resté [(chemin,
    message)]."""
    kept, full, opened = [], set(), {}
    ours = {copy.get_path() for copy, key in items if key is None}
    io = Gio.IOErrorEnum

    def delete(f: Gio.File, folder: bool):
        if not f.is_native():
            with Patience() as limit:        # serveur muet : on n'attend pas sans fin
                f.delete(limit)              # GIO refuse un dossier qui n'est pas vide (téléphones et WebDAV compris)
            return
        path, act = f.get_path(), fsinfo.rmdir if folder else os.remove
        try:
            act(path)
        except PermissionError:
            up = os.path.dirname(path)
            if up not in ours:
                raise
            # dossier en lecture seule : il a déjà reçu les droits de l'original. Rouvert le temps d'en sortir le contenu
            chmod_nofollow(up, lambda s: opened.setdefault(up, st.S_IMODE(s.st_mode)) | 0o700)
            act(path)
    with Patience() as cancel:
        for copy, key in reversed(items):
            where = fsinfo.location(copy)
            if key is None and where in full:
                continue
            message = ""
            try:
                with left_alone(copy) if key is not None else contextlib.nullcontext(True) as free:
                    verdict = key is None or (same(key, cancel) if free else None)       # un programme peut encore y écrire
                    if verdict:
                        delete(copy, key is None)
                    else:
                        message = tr("Copie différente de l'original : laissée à destination") if verdict is False else \
                            tr("Copie impossible à vérifier : laissée à destination")
            except (OSError, GLib.Error) as e:
                code = _io_code(e)
                if code == io.NOT_FOUND or key is None and code in (io.NOT_EMPTY, io.EXISTS, io.NOT_DIRECTORY):
                    continue                 # rien à retirer, ou quelque chose d'autre s'y trouve
                # Traducteurs : « {0} : copie laissée à destination » : {0} est une erreur du système
                message = tr("{0} : copie laissée à destination").format(why(e))
                if code not in (io.PERMISSION_DENIED, io.BUSY):
                    # clé passée en lecture seule, retirée, serveur parti : inutile d'essayer un par un
                    kept.append((top, message))
                    break
            if message:
                kept.append((where, message))
                full.update(_ancestors(where))
    for folder, mode in opened.items():
        try:
            chmod_nofollow(folder, lambda s: mode)           # encore là : il garde les droits de l'original
        except OSError:
            pass
    return kept[::-1]


@functools.lru_cache(maxsize=1024)          # les mêmes couples reviennent partout : gardés une fois pour tout un dossier
def _rights(mode: int, gid: int) -> tuple[int, int]:
    return mode, gid


def rights_step(path: str, before: os.stat_result, after: os.stat_result) -> Optional[tuple]:
    """Changement de permissions, pour Ctrl+Z : (vrai chemin, droits d'avant, d'après, inode). None : rien n'a changé."""
    was, now = (_rights(st.S_IMODE(s.st_mode), s.st_gid) for s in (before, after))
    return None if was == now else (path, was, now, (before.st_dev, before.st_ino))


def replay_rights(step: tuple, redo: bool) -> tuple:
    """Annuler (ou rétablir) un changement de permissions (`rights_step`), comme Nautilus. Seulement si l'élément a encore
    les droits que nous lui avions laissés. Un autre inode (document enregistré depuis par un éditeur, ramené d'un autre
    disque) est accepté, mais pas au bout d'un lien apparu en chemin."""
    path, before, after, ident = step
    want, left = (after, before) if redo else (before, after)
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        s = os.fstat(fd)
        same, now = ident == (s.st_dev, s.st_ino), (st.S_IMODE(s.st_mode), s.st_gid)
        if now not in ((left, want) if same else (left,)) or not same and os.path.realpath(path) != path:
            raise OSError(0, tr("Modifié depuis : laissé tel quel"))
        if s.st_gid != want[1]:
            os.chown(f"/proc/self/fd/{fd}", -1, want[1])
        os.chmod(f"/proc/self/fd/{fd}", want[0])            # après : changer de groupe retire setuid et setgid
    finally:
        os.close(fd)
    return step


def chmod_nofollow(path: str, mode_of, dir_fd=None) -> Optional[tuple]:
    """chmod SANS JAMAIS suivre un lien, même posé entre la vérification et le changement (audit 2026 : un
    membre du groupe remplaçait un sous-dossier par un lien vers ~/.ssh pendant le parcours, qui en faisait du
    0777). L'élément est ouvert en O_PATH|O_NOFOLLOW, vérifié par fstat, changé par /proc/self/fd (os.chmod
    n'a pas follow_symlinks=False sous Linux). `mode_of(st)` donne le mode voulu, ou None pour ne rien faire.
    Renvoie son état avant et après, ou None si c'est un lien (laissé tel quel)."""
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        s = now = os.fstat(fd)
        if st.S_ISLNK(s.st_mode):
            return None
        mode = mode_of(s)
        if mode is not None and mode != st.S_IMODE(s.st_mode):
            os.chmod(f"/proc/self/fd/{fd}", mode)
            now = os.fstat(fd)
        return s, now
    finally:
        os.close(fd)


def discard(path: str):
    """Retire pour de bon, dossiers en lecture seule compris : une copie cachée abandonnée a déjà reçu les droits de
    l'original, rmtree s'y arrêtait et elle restait à destination, invisible."""
    def reopen(folder):
        chmod_nofollow(folder, lambda s: st.S_IMODE(s.st_mode) | 0o700 if st.S_ISDIR(s.st_mode) else None)
    try:
        _remove(path)
    except PermissionError:
        reopen(path)
        for root, dirs, _files in fsinfo.walk(path):
            for name in dirs:
                reopen(os.path.join(root, name))
        _remove(path)


def take_out(top: str, seen: dict):
    """Retire pour de bon top et ce qu'il contient, tels que `snapshot` vient de les voir (ou une partie : seen), et rien
    d'autre : chaque fichier est regardé à l'instant où il part, un dossier ne part que vide. rmtree emportait ce qu'il
    trouvait, jusqu'au document qu'un collègue venait d'y ranger : vider un dossier de NAS prend parfois des minutes. Le
    premier qui a changé, ou qu'un programme tient ouvert, arrête tout : OSError."""
    trust, opened, inside, fd = _trust(top), {}, None, -1

    def enter(folder: str):
        """Ouvert depuis top sans suivre un seul raccourci : un dossier rangé ailleurs, un lien à sa place, y était vidé."""
        nonlocal inside, fd
        for name in [None] if not folder else [None, *folder.split("/")[1:]]:
            up, fd, inside = fd, os.open(name or top, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                         dir_fd=fd if name else None), None
            if up >= 0:
                os.close(up)
        inside = folder

    def remove(key: str):
        path, state, (folder, name) = top + key, seen[key], key.rpartition("/")[::2]
        if key and folder != inside:
            enter(folder)
        name, at = (name, {"dir_fd": fd}) if key else (top, {})
        if state == FOLDER:
            return fsinfo.rmdir(path, name, **at)
        with fsinfo.alone(path, name, **at) if state[0] == "fichier" else contextlib.nullcontext(True) as free:
            if trust == "network":
                fsinfo.ask_server(path)
            if not same_state(path, (trust, state), os.lstat(name, **at)):
                raise OSError(0, tr("Modifié depuis : laissé tel quel"))
            if not free:
                raise busy()
            os.remove(name, **at)
    for key, state in seen.items():
        if state[0] == "fichier":
            with fsinfo.alone(top + key) as free:
                if not free:
                    raise busy()            # avant d'en avoir retiré un seul
    try:
        for key in sorted(seen, reverse=True):               # le contenu avant son dossier
            try:
                remove(key)
            except PermissionError:
                folder = os.path.dirname(top + key)
                if not key or folder in opened:
                    raise
                with contextlib.suppress(OSError):           # dossier en lecture seule : rouvert le temps de le vider
                    opened[folder] = chmod_nofollow(folder, lambda s: st.S_IMODE(s.st_mode) | 0o700)
                remove(key)
    except OSError as e:
        for folder, was in opened.items():
            with contextlib.suppress(OSError):
                chmod_nofollow(folder, lambda _s, was=was: st.S_IMODE(was[0].st_mode))
        if e.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):            # quelque chose y est arrivé, ou l'a remplacé
            raise OSError(0, tr("Modifié depuis : laissé tel quel")) from None
        raise
    finally:
        if fd >= 0:
            os.close(fd)


def snapshot(path: str) -> dict:
    """{chemin sous path (« » : lui-même, « /a/b ») : état} de tout ce que contient path, comparé avant de
    supprimer un original copié d'un bloc."""
    trust, (folders, files) = _trust(path), fsinfo.tree(path)
    return {p[len(path):]: FOLDER for p in folders} | {p[len(path):]: _state(p, trust) for p in files}


TICK_NS = 10**7                   # 10 ms : le noyau date les fichiers à cela près


class _Copier:
    def __init__(self, job: Job, ask: Asker, total: int, files: int, move: bool):
        self.job = job
        self.ask = ask
        self.total = max(total, 1)
        self.files = files
        self.done = 0
        self.done_files = 0
        self.move = move
        self.sticky: dict = {}       # décision « pour tous » par type de conflit (voir decide)
        self.told: dict = {}         # « Remplacer » pour tous : date de la question ; 0, redit malgré un changement
        self.listed: dict = {}       # … dossier -> ce qu'il contenait alors (`_around`), sur une clé ou un NAS
        self.entered: dict = {}      # … dossier où l'on verse -> quand ; 0, rien n'y avait changé depuis cette date
        self.ours: dict = {}         # … posé par nous -> (son `_state`, sa fiche si c'est un dossier, quand) : homonymes choisis ensemble
        self.waiting: list = []      # éléments choisis ; à la première question, notés dans…
        self.chosen: dict = {}       # … élément choisi -> ce qu'il était alors (`placed`)
        self.stopped: list = []      # (dossier, message) : pourquoi tout s'est arrêté (`decide`)
        self.errors: list = []
        self.started, self.began = time.monotonic(), time.time()
        self._last = 0.0
        self.current = ""
        self.copied: dict = {}       # sources copiées avec succès -> _Copied, dossier avant son contenu
        self._trusts: dict = {}      # périphérique -> _trust
        self._discs: dict = {}       # périphérique -> monté en lecture seule (CD, image ISO)
        self.homes: dict = {}        # voir _home
        self.created_here: set = set()   # destinations créées par cette opération (casefold)
        self.windows = False         # destination FAT / exFAT / NTFS : noms et casse « à la Windows »
        self.nocase = False          # NAS Windows : tous les noms permis, mais « Photo » et « photo » n'en font qu'un
        self.modes: Optional[dict] = None    # déplacement vers un support sans droits : source -> ceux qu'elle avait
        self.back: dict = {}         # et au retour (Ctrl+Z) : voir way_back
        self.fat = False             # FAT32 : 4 Go maximum par fichier
        self.sync = False            # fsync de chaque fichier (remplacement : rien de « vide » après)
        self.staged: Optional[str] = None    # nom caché sous lequel on copie un élément entier (voir copy_file)
        self.filling = False         # dans un dossier noté en entier (`unfinished.fill`)
        self.stream = False          # clé, disque externe, réseau : écrire au rythme du support (_flush_range)
        self.doubt = False           # clé, carte, disque USB : à relire avant de retirer un original (`read_back`)
        self.unsure = False          # serveur qui peut encore tout perdre : les originaux attendent (`set_aside`, `outwait`)
        self.waits = False           # … ici même, dans l'opération : un téléphone, un autre NAS n'ont pas de corbeille
        self.outlived = False        # … et ont attendu : a-t-il toujours les copies ?
        self.aside: list = []        # voir Result.aside
        self.gio_device = False      # téléphone / appareil photo (GVfs) : copie par GIO, d'un coup
        self.tool = False            # rapporte ce qu'un outil a fait ici (`_carrier`) : à contrôler là-bas (`kept_whole`)
        self.late = False            # FTP… : par GIO aussi, mais sous un nom caché (voir fsinfo.answers_late)
        self._names: dict = {}       # FAT… : dossier -> {nom, exact ou sans la casse : nom réel}, voir _existing()
        self.made: dict = {}         # destination créée (chemin exact) -> sa source
        self.roots: list = []        # (source, destination) des créations dont le parent existait
        self.replaced: list = []     # éléments remplacés, mis à la corbeille (voir Result.replaced)
        self.twins: list = []        # copies d'homonymes jetées aussi : rien à en remettre (_twin)
        self.since = _trash_stamp()
        self.settled = self.exposed = 0      # rangs dans copied : déjà réglé ; déjà copié à la dernière question
        self.waited = 0.0                    # durée des questions posées depuis le dernier règlement
        self.patience = Patience()
        self.lists: dict = {}                # téléphone, serveur : dossier -> `Listing`
        self.answer = ANSWER_S               # le temps qu'on lui laisse pour ça
        self.lost: Optional[Exception] = None     # il ne répond plus
        self.cancellable = interruption(job)

    def tick(self, force: bool = False):
        now = time.monotonic()
        if not force and now - self._last < 0.1:
            return
        self._last = now
        elapsed = max(now - self.started, 0.001)
        speed = self.done / elapsed
        verb = tr("Déplacement") if self.move else tr("Copie")
        status = tr("{verb} de « {name} » — {done} sur {total}").format(
            verb=verb, name=self.current, done=human_size(self.done), total=human_size(self.total))
        if self.files > 1:
            status += tr(" · fichier {0} sur {1}").format(min(self.done_files + 1, self.files), self.files)
        if speed > 0 and elapsed > 1:
            status += f" · {human_size(speed)}/s"
        self.job.progress(self.done / self.total * (READ_BACK if self.doubt or self.unsure and self.waits else 1), status)

    def _around(self, dst: str) -> Callable[[], Optional[dict]]:
        """Question sur dst : ce que contient alors son dossier, {nom : (taille, date)}. Clé, NAS : un document qu'on y
        dépose garde sa date d'origine, et rien d'autre ne dit qu'il vient d'arriver. Relevé avant de la poser, ou pendant
        qu'elle attend si c'est long. Pas par GVfs : une requête par fichier."""
        found: dict = {}

        def look():
            with contextlib.suppress(OSError), os.scandir(os.path.dirname(dst)) as entries:
                for e in entries:
                    s = e.stat(follow_symlinks=False)
                    found[e.name] = s.st_size, s.st_mtime_ns
        thread = threading.Thread(target=look, daemon=True)
        if _trust(dst) != "firm" and not fsinfo.is_gvfs(dst):
            thread.start()
            thread.join(0.3)
            return lambda: thread.join(2) or (None if thread.is_alive() else found)
        return lambda: None

    def _later(self, dst: str, told: int, gone: bool = False) -> bool:
        """dst, enregistré ou posé là par un autre programme depuis la question où l'on a dit « Remplacer » pour tous :
        d'après ce que contenait alors le dossier, sinon d'après sa date. FAT la tient à 2 secondes près, un partage à la
        seconde, et l'horloge d'un NAS n'est pas la nôtre : à venir, elle ne dit rien. gone : un dossier va partir, avec tout
        ce qu'il contient."""
        trust, margin = _trust(dst), 2 * 10**9
        if gone and trust == "loose":            # clé : une date à 2 secondes près, pour tout un dossier ; on redemande
            return True
        if dst in self.ours:
            state, who, when = self.ours[dst]
            if state != FOLDER or _state(dst, trust) != FOLDER:
                return state not in (None, _state(dst, trust))
            if who is not None and _ident(dst) != who:   # deux dossiers ont le même état : un autre y passait pour le nôtre (Codex)
                return True
            if when > told:                      # nous l'avons rempli depuis : sa date ne dit rien, et un NAS n'a pas de fiche
                return who is None and gone
        fsinfo.ask_server(dst)
        s = os.lstat(dst)
        if (then := self.listed.get(os.path.dirname(dst))) is not None:
            return then.get(os.path.basename(dst)) != (s.st_size, s.st_mtime_ns)
        changed = s.st_ctime_ns if trust != "loose" else 0       # retirer un autre de ses noms le change aussi : une question de trop
        # sur un disque d'ici, le noyau ne change d'heure que toutes les 4 à 10 ms : enregistré aussitôt, il paraissait d'avant
        since, until = told - (TICK_NS if trust == "firm" else margin), time.time_ns() + margin
        return any(since < date < until for date in (s.st_mtime_ns, changed))

    def decide(self, c: Conflict, answer: tuple = ()) -> tuple:
        """Réponse à un conflit : (choix, l'élément, celui qui est déjà là) ; l'élément est None : décision « pour tous ».
        answer : réponse d'avant, qui n'a pas encore servi. Une question peut rester ouverte longtemps ; elle porte sur
        ces deux éléments-LÀ, pas sur ce qui portera leur nom à la réponse (autre opération, autre programme) :
        - celui qui est déjà là a changé : _Changed, elle est reposée ;
        - un autre a pris le nom du premier, ou il est parti : OSError, il est laissé ;
        - un de leurs dossiers n'est plus le même : tout s'arrête, là où l'on en est."""
        kind, for_all, when = "dir" if (c.src_is_dir and c.dst_is_dir) else "file", False, time.time_ns()
        # « Remplacer » pour tous ne vaut que pour des conflits pareils à celui qu'on a vu. Donné pour deux fichiers : ni
        # pour tout un dossier, ni pour un élément choisi que cette opération vient d'y poser (homonymes)
        alike = c.src_is_dir, c.dst_is_dir, any(p in self.made for p in _ancestors(c.dst))
        told = self.told.get(alike)
        if kind == "dir" and (c.again or c.dst not in self.entered):       # nous n'y avons encore rien mis
            self.entered[c.dst] = when if c.again or any(t and self._later(c.dst, t) for t in self.told.values()) else 0
        if not answer or answer[1] is None:
            choice, there = self.sticky.get(alike) or self.sticky.get(kind), None
            if choice == "replace" and told:
                gone = c.dst_is_dir and not c.src_is_dir
                if c.again or self._later(c.dst, told, gone) or any(self.entered.get(up, 0) > told for up in _ancestors(c.dst)):
                    choice, c.again = None, c.again or 2       # elle ne valait pas pour ce qui n'existait pas encore
                else:
                    there = _seen(c.dst, self.homes)
            answer = (choice, None, there) if choice else ()
        if not answer:
            homes: dict = {}
            me, there = _seen(c.src, homes, c.again), _seen(c.dst, homes, c.again)
            self.chosen.update((s, placed(str(s), homes)) for s in self.waiting)
            self.waiting = []
            around, start = self._around(c.dst), time.monotonic()
            choice, for_all = self.ask(c)
            fsinfo.look_again()
            fsinfo.forget_writers()
            self.waited += time.monotonic() - start
            self.exposed = len(self.copied)
            answer = (choice, me, there)
            self.homes.update(homes)
        choice, me, there = answer
        if choice == "cancel":
            raise Cancelled()
        for place in filter(None, (there, me)):
            try:
                check_home(place)
            except OSError as e:
                self.stopped.append((os.path.dirname(place), e.strerror or str(e)))
                raise Cancelled() from None
        if choice == "merge":                                  # c'est celui-là qu'on remplit, pas un autre du même nom
            if c.again:
                self._another(c.dst)
            _home(os.path.join(c.dst, "."), self.homes)
        if me is None:
            return answer
        changed = _moved_on(there, choice == "replace") if choice in ("replace", "merge") else 0
        if choice != "skip" and me.ident is None:
            changed = changed or _moved_on(me)
        if for_all and not changed:                            # sinon elle répondrait d'avance à la question reposée
            self.sticky.pop(alike, None)                       # la dernière réponse compte
            self.sticky[alike if choice == "replace" else kind] = choice
            # redit : un programme y écrit sans arrêt, une autre copie arrive là aussi. Pas une question par fichier
            self.told[alike] = 0 if c.again and told else when
            if choice == "replace":
                self.listed[os.path.dirname(c.dst)] = around()
        if choice != "skip":
            check_ours(me)
            os.lstat(me)
            if changed:
                raise _Changed(c.dst, changed)
        return answer

    def _existing(self, dst: str) -> Optional[str]:
        """Nom réel de l'élément qui occupe déjà dst sur une destination FAT / exFAT / NTFS / NAS, sans tenir
        compte de la casse. On lit le dossier au lieu de faire confiance à lexists() : le vfat du
        noyau monté en utf8 (clés USB sous Ubuntu) cherche les noms EN tenant compte de la casse, mais
        refuse d'en créer un qui ne diffère que par la casse (« Le fichier existe »)."""
        folder, name = os.path.split(dst)
        names = self._names.get(folder)
        if names is None:
            try:
                found = os.listdir(folder)
            except OSError:
                found = []
            names = self._names[folder] = {n.casefold(): n for n in found} | {n: n for n in found}
        return names.get(name) or names.get(name.casefold())

    def _look(self, path: str, fd: Optional[int] = None) -> Optional[tuple]:
        """(_trust, _state) pour un déplacement ; une copie simple ne supprimera rien : rien à retenir. fd : le fichier
        que nous lisons, quoi que path désigne maintenant."""
        if not self.move:
            return None
        s = os.lstat(path) if fd is None else os.fstat(fd)
        if s.st_dev not in self._trusts:
            self._trusts[s.st_dev] = _trust(path)
        return self._trusts[s.st_dev], _state(path, self._trusts[s.st_dev], s)

    def _now(self, c: _Copied, fresh: bool = False) -> tuple:
        """La copie telle qu'elle est maintenant (voir `identical`). Un dossier disparu, un support qui ne répond plus
        ne sont pas redemandés pour chaque fichier."""
        if not self.gio_device:
            return _state(c.dst, c.trust)
        if self.lost is not None:
            raise self.lost
        folder, name = os.path.split(c.dst)
        try:
            if folder not in self.lists or self.lists[folder].stale:
                self.lists[folder] = Listing()
                self.lists[folder] = Listing.read(folder, self.answer)
            state = self.lists[folder][name]
            return last_look(_gio(c.dst), {}, VERIFY_S) if fresh else state
        except GLib.Error as e:
            if _io_code(e) not in GONE:
                self.lost = e
            raise

    def read_again(self):
        """Une question est restée ouverte : ce qui était déjà copié a pu être retouché pendant ce temps sans que cela
        se voie (téléphone, serveur ; clé ou NAS : même taille, date remise). C'est relu et comparé à l'original, au
        plus aussi longtemps que la question a duré."""
        waited, self.waited = self.waited, 0.0
        exposed = list(itertools.islice(self.copied.items(), self.settled, self.exposed))
        self.settled = len(self.copied)
        # deux disques ordinaires : leurs états prouvent que rien n'a changé (sauf un lien dur, au ctime noté 0)
        todo = [(p, c) for p, c in exposed if c.src_state is not None and
                not (c.trust == c.src_state[0] == "firm" and c.src_state[1][-1])]
        self.lists.clear()
        if todo or self.gio_device:
            self.job.progress(None, tr("Vérification des copies…"))
        with Patience(min(VERIFY_S, max(2, waited))) as cancel:
            for path, c in todo:
                try:
                    # enregistrée pendant qu'on la relit : ce nouveau sceau ne lui ira plus au moment du retrait
                    now = identical(path, c.dst, lambda _fresh: self._now(c), cancel, size=expected(c.seal))
                    c.seal = (*OTHER, expected(c.seal)) if now == OTHER else now or c.seal
                except (OSError, GLib.Error):
                    pass                         # disparue, support parti : dit au moment de retirer l'original
                if cancel.is_cancelled():
                    break
        self.lists.clear()

    def verifying(self, total: int, why: str, start: Optional[float] = None) -> Callable[[int], None]:
        """À appeler avec ce qu'on vient de relire : « Annuler », et de quoi patienter. start : où en est la barre."""
        done, last = 0, 0.0

        def told(n: int):
            nonlocal done, last
            self.job.check_cancel()
            done += n
            if time.monotonic() - last > 0.1:
                last = time.monotonic()
                self.job.progress(None if start is None else start + (1 - start) * min(done / max(total, 1), 1),
                                  tr("Vérification — {0} sur {1}").format(human_size(done), human_size(total)) + "\n" + why)
        return told

    def read_back(self) -> bool:
        """Clé, carte, disque USB : chaque copie est relue sur son support et comparée à l'original, avant d'en retirer un
        seul. À la toute fin : une fausse clé réécrit par-dessus ce qu'elle avait bien gardé jusque-là. Faux : annulé."""
        todo, total, block = [], 0, mmap.mmap(-1, CHUNK)
        for path, c in self.copied.items():
            with contextlib.suppress(OSError):   # parti entre-temps : rien à retirer
                if st.S_ISREG((s := os.lstat(path)).st_mode):
                    todo.append((path, c))
                    total += s.st_size
        told = self.verifying(total, tr("Tout est relu sur le support avant de retirer les originaux"), READ_BACK)
        try:
            told(0)
            for path, c in todo:
                try:
                    fine = reads_back(path, c.dst, block, told)
                except FileNotFoundError:
                    continue                     # rangée ailleurs entre-temps : dit au moment de retirer l'original
                except OSError:
                    fine = False                 # illisible
                if not fine:                     # l'un des deux enregistré depuis ? Ce n'est pas la faute du support
                    with contextlib.suppress(OSError):
                        c.bad = c.src_state is None or \
                            same_state(path, c.src_state) and sealed(self._now(c, True), c.seal)
        except Cancelled:
            return False
        self.doubt = False
        return True

    def sound(self) -> list:
        """Copie simple vers une clé, une carte, un disque USB : les originaux restent, mais on les effacera peut-être, confiant.
        Renvoie ceux dont la copie n'est pas la bonne (`probe`) ; un original modifié depuis ne prouve rien."""
        pairs = []
        for path, c in self.copied.items():
            with contextlib.suppress(OSError):
                s, copy = os.lstat(path), os.lstat(c.dst)
                if st.S_ISREG(s.st_mode) and s.st_size == copy.st_size and s.st_mtime < self.began and \
                        abs(s.st_mtime - copy.st_mtime) <= 2:
                    pairs.append((c.dst, path))
        return [path for _copy, path in probe(pairs, self.job.check_cancel)]

    def arrived(self, path: str) -> Optional[tuple]:
        c = self.copied[path]
        there = arrived(path, c.dst, lambda fresh: self._now(c, fresh), c.seal, c.trust, self.patience)
        if self.outlived and there and there[0] == "fichier":
            size = c.src_state[1][1]
            if there[1] != size or not really_there(c.dst, path, size) or self.gio_device and self._now(c, True) != there:
                return None                      # retouchée pendant qu'on la relisait
        if there and not c.trust:
            c.seal = there[:4]                   # vue par GIO : son sceau n'avait que sa taille, il a maintenant sa date
        return there

    def _note(self, src: str, dst: str, look: Optional[tuple], seal: tuple, trust: str = "", sent: Optional[Sent] = None, **more):
        """Le fichier ou le lien src est copié en dst. sent : par GIO."""
        least = max(look[1][1] if look is not None and look[1][0] == "fichier" else 0, sent.size if sent else 0)
        if seal[0] == "fichier" and seal[1] < least or sent and sent.short:
            seal = *OTHER, least                 # envoyée par GIO, plus courte que lui (`all_read`) : à relire avant qu'il parte
            if not self.move:
                self.errors.append((src, cut_short(least)))
        self.done_files += 1
        self.copied[src] = _Copied(dst, look, seal, trust, **more)
        self._created(dst)
        self._made(src, dst)

    def _made(self, src: str, dst: str):
        up = self.copied.get(os.path.dirname(src))
        # deux dossiers de même nom déplacés ensemble : celui de A est créé, celui de B versé dedans — ce qui
        # vient de B y retourne, même si le dossier d'arrivée est à nous
        if os.path.dirname(dst) not in self.made or (up is not None and up.folder is not None):
            self.roots.append((src, placed(dst, self.homes)))      # l'identité maintenant : une question peut suivre
        self.put(src, dst)

    def put(self, src: str, dst: str):
        """src est posé en dst."""
        self.made[dst] = src
        self._another(dst)
        trust = "" if self.gio_device else _trust(dst)
        asked = any(self.told.values())
        if asked or trust == "firm":                     # juste avant la question aussi : voir TICK_NS
            with contextlib.suppress(OSError):           # téléphone, WebDAV : une requête par fichier, on s'en passe
                state = None if self.gio_device else _state(dst, trust)
                if asked or state != FOLDER:             # jamais isdir : il attendrait le NAS éteint où mène un raccourci
                    self.ours[dst] = state, _ident(dst) if state == FOLDER and trust == "firm" else None, time.time_ns()

    def _another(self, folder: str):
        """Ce dossier n'est plus celui que nous connaissions sous ce nom, ses sous-dossiers non plus."""
        if folder in self.homes:
            self.homes = {up: home for up, home in self.homes.items() if folder not in _ancestors(up)}

    def _created(self, dst: str):
        self.created_here.add(dst.casefold())
        names = self._names.get(os.path.dirname(dst))
        if names is not None:
            name = os.path.basename(dst)
            names.setdefault(name.casefold(), name)
            names[name] = name

    def _free_name(self, folder: str, name: str, is_dir: bool) -> str:
        """« nom (2).ext »… libre, casse comprise sur FAT."""
        if not self.windows:
            return unique_name(folder, name, is_dir)
        base, ext = (name, "") if is_dir else split_ext(name)
        n = 2
        while True:
            cand = f"{base} ({n}){ext}"
            if self._existing(os.path.join(folder, cand)) is None and \
                    not os.path.lexists(os.path.join(folder, cand)):
                return cand
            n += 1

    def way_back(self) -> Optional[dict]:
        """{copie : (nom, droits de l'original)}, pour que Ctrl+Z le rende tel qu'il était : une clé, un NAS Windows
        donnent à tout les mêmes droits (un fichier privé revenait lisible par tous) et changent des noms (« 10:30 »)."""
        return self.modes and {c.dst: (os.path.basename(p), self.modes[p]) for p, c in self.copied.items()
                               if p in self.modes and c.folder is None}

    def _attributes(self, src: str, dst: str, s: os.stat_result):
        """Droits, date et étiquettes de l'original (s). D'un CD ou d'une image ISO, où tout est en lecture seule, des
        droits ordinaires, comme avec Nautilus : sinon on ne pouvait rien renommer dans la copie, ni la jeter."""
        with contextlib.suppress(OSError):
            shutil.copystat(src, dst)
        with contextlib.suppress(OSError):
            if s.st_dev not in self._discs:
                self._discs[s.st_dev] = bool(os.statvfs(src).f_flag & os.ST_RDONLY)
            if self._discs[s.st_dev]:
                plain = 0o777 if st.S_ISDIR(s.st_mode) else 0o666 | s.st_mode & 0o111        # un programme le reste
                fsinfo.chmod(dst, plain & ~UMASK)
            if src in self.back:
                fsinfo.chmod(dst, self.back[src][1])
            if not s.st_mode & st.S_IWUSR:
                fsinfo.keep_date(dst, s)

    def copy_file(self, src: str, dst: str, s: os.stat_result):
        self.current = os.path.basename(src)
        if self.fat and s.st_size > fsinfo.FAT_MAX_FILE:
            # refusé d'avance plutôt qu'après avoir écrit 4 Go
            raise OSError(errno.EFBIG, tr("plus de 4 Go : trop gros pour une clé FAT32 (exFAT ou NTFS le permettent)"))
        # Écrit sous un nom caché puis renommé d'un coup une fois complet : Odysseus tué en pleine
        # copie (SIGKILL, plantage, fin de session) ne laisse jamais un fichier tronqué sous le vrai
        # nom, qu'on croirait copié. Le renommage final n'écrase pas (_rename_new) : un nom pris
        # entre-temps par une autre opération repose le conflit au lieu de mélanger deux fichiers.
        if self.gio_device:
            # GIO refuse un nom déjà pris (pas d'OVERWRITE) : _Taken, sans vérification de plus — sur
            # WebDAV, chaque vérification par FUSE est une requête au serveur
            self._gio_copy(src, dst)
            return
        if os.path.lexists(dst):
            raise _Taken(dst)
        if self.late:
            try:
                return self.by_hidden_name(src, dst)
            except FileExistsError:
                raise _Taken(dst) from None
        # déjà sous notre nom caché : pas un second. Passé d'un nom caché à un autre, Samba le note « caché », et il le
        # restait sous son vrai nom (fichier remplacé sur un NAS : introuvable depuis un PC Windows).
        if dst == self.staged:
            tmp = dst
        elif self.filling and s.st_size <= CHUNK:        # noté avec son dossier
            tmp = _tmp_name(os.path.dirname(dst), unfinished.SMALL)
        else:
            tmp = hidden(dst, "copie")
        held, nas = None, fsinfo.is_mounted_samba(os.path.dirname(tmp) + "/")
        connections = nas and fsinfo.connections()
        try:
            with fsinfo.reading(src) as fin:
                src_state = self._look(src, fin.fileno())      # avant la lecture : modifié pendant ou après, il restera
                size = os.fstat(fin.fileno()).st_size
                fd = fsinfo.create(tmp, st.S_IMODE(s.st_mode) | 0o200)
                try:
                    held = _Held(tmp, fd)
                    held.check(tmp)
                    use_cfr = hasattr(os, "copy_file_range")
                    written = 0
                    flow = {"waited": 0}         # écriture au rythme du support (_flush_range)
                    while True:
                        self.job.check_cancel()
                        n = 0
                        if use_cfr:
                            try:
                                n = os.copy_file_range(fin.fileno(), fd, CHUNK)
                            except OSError:
                                use_cfr = False
                                continue
                        else:
                            data = fin.read(CHUNK)
                            if data:
                                # écriture courte (support presque plein) : on continue jusqu'au bout
                                # du bloc ; ignorer le reste donnait un fichier troué, « déplacé »,
                                # dont l'original était ensuite supprimé
                                view = memoryview(data)
                                while view:
                                    w = os.write(fd, view)
                                    if w <= 0:
                                        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                                    view = view[w:]
                                n = len(data)
                        if not n:
                            break
                        if self.stream:
                            # au rythme du support : ce bloc part vers le disque, au plus 64 Mo en route.
                            # Sans ça, le noyau gardait des centaines de Mo en cache : barre à 96 % d'un
                            # coup puis bloquée, annulation sans effet pendant que la clé écrivait.
                            _flush_range(fd, written, n, flow)
                        written += n
                        self.done += n
                        self.tick()
                    # filet : la copie contient bien tout ce qui a été écrit. Comparé à ce qu'on a écrit,
                    # pas à la taille de l'original : un journal qui grossit pendant la copie ou un
                    # fichier de /proc (taille 0) étaient refusés comme « copie incomplète »
                    if os.fstat(fd).st_size != written:
                        raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))
                    all_read(fin, size, written)
                    if self.sync:
                        os.fsync(fd)       # contenu réellement écrit avant l'échange
                    elif self.stream:
                        os.fdatasync(fd)   # le dernier bloc : « terminé » = sur la clé, pas en cache
                finally:
                    os.close(fd)
            if nas and fsinfo.connections() != connections and not reads_back(
                    src, tmp, mmap.mmap(-1, CHUNK), self.verifying(written, tr("Le serveur s'est absenté un instant"))):
                # il a redémarré, et le début, qui n'était que dans sa mémoire, y est resté : la suite s'est écrite, la
                # taille est la bonne, et le fichier est troué. Personne ne l'a dit
                raise OSError(errno.EIO, tr("Le serveur s'est absenté pendant la copie, et n'a pas tout gardé"))
            held.check(tmp)
            self._attributes(src, tmp, s)
            trust, seen = self._look(tmp) or ("", OTHER)
            held.check(tmp)
            self.job.check_cancel()        # annulé pendant la mise sur disque : rien n'est posé
            try:
                if tmp != dst:
                    _rename_new(tmp, dst)
            except FileExistsError:
                raise _Taken(dst) from None
        except BaseException:
            # annulation, disque plein, nom pris… : pas de fichier à moitié copié. Clé retirée : `unfinished` s'en souvient
            if held is not None:
                try:
                    if held.at(tmp):             # sinon c'est le fichier d'un autre
                        held = None              # NFS ne supprime pas ce que l'on tient, il le cache (« .nfs… »)
                        os.remove(tmp)
                    unfinished.forget(tmp)
                except OSError:
                    if tmp != dst:
                        unfinished.stuck(tmp, os.path.basename(dst))
            elif tmp != dst:
                unfinished.forget(tmp)
            raise
        self._note(src, dst, src_state, seal(dst, trust, seen), trust)

    def send(self, src: str, dst: str, overwrite: bool = False) -> Sent:
        """Envoi d'un fichier par GIO : contrairement au chemin FUSE, il attend la réponse du serveur et la donne."""
        fsrc, fdst = _gio(src), _gio(dst)
        base, size = self.done, os.lstat(src).st_size
        sent = Sent(fsrc, fdst, size)
        self.job.check_cancel()

        def progress(current, total, *_):
            sent(current, total)
            self.done = base + current
            self.tick()
            if self.job.cancelled and current != total:
                self.cancellable.cancel()
        try:
            flags = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS
            if overwrite:
                flags |= Gio.FileCopyFlags.OVERWRITE
            fsrc.copy(fdst, flags, self.cancellable, progress, None)
        except GLib.Error as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                raise _Taken(dst) from None
            # GIO peut échouer sur la source avant de vérifier la destination.
            # Sans octet transféré pour ce fichier, le nom peut appartenir à une autre copie.
            if not overwrite and self.done > base:
                with contextlib.suppress(GLib.Error, OSError):
                    retract(fsrc, fdst)    # envoi interrompu : pas de fichier tronqué sur l'appareil
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED) or self.job.cancelled:
                raise Cancelled() from None
            raise OSError(errno.EIO, e.message) from None
        self.done = base + size
        return sent

    def kept_whole(self, src: str, there: str):
        """Un outil a travaillé ici, sa sortie vient d'être envoyée : le serveur l'a-t-il en entier ? À demander avant que l'original
        cède sa place et que notre copie parte (rapport de Codex : 300 octets gardés sur 1000, sans une erreur, plus rien d'autre).
        Une autre taille : relue, certains la disent mal. Jamais à travers un lien : posé à la place du document, il le faisait
        disparaître, ou bouclait sur lui-même (rapport suivant)."""
        size = os.lstat(src).st_size
        try:
            now = last_look(_gio(there), {})
            if now[:2] == ("fichier", size) and really_there(there, src, size):
                return
            if now[0] != "fichier" or now[1] == size:            # mille X à la place de nos mille B
                raise OSError(0, tr("Modifié depuis : laissé tel quel"), there)
            with Patience(ANSWER_S) as cancel:
                if same_bytes(_gio(src), _gio(there), cancel, size):
                    return
        except GLib.Error as e:
            raise OSError(errno.EIO, why(e)) from None
        raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))

    def lost_there(self) -> list:
        """Extraction envoyée par GIO : ce que le serveur n'a pas en entier [(élément, message)]. Une requête par dossier."""
        self.lists.clear()
        missing = []
        for path, c in self.copied.items():
            if c.seal[0] != "fichier":
                continue
            try:
                if not sealed(self._now(c), c.seal):
                    self.kept_whole(path, c.dst)
            except (OSError, GLib.Error) as e:
                missing.append((path, why(e)))
        return missing

    def by_hidden_name(self, src: str, dst: str, put=None):
        """Envoi par GIO sous un nom caché, puis dst d'un coup, sans écraser (ou par `put`, os.replace)."""
        tmp, src_state = hidden(dst, "envoi"), self._look(src)
        try:
            sent = self.send(src, tmp)
            if self.tool:
                self.kept_whole(src, tmp)
            trust, seen = self._look(tmp) or ("", OTHER)
            if seen[0] in ("lien", "dossier", "spécial"):        # relire a pris du temps
                raise OSError(0, tr("Modifié depuis : laissé tel quel"), dst)
            self.job.check_cancel()
            (put or _rename_new)(tmp, dst)
        except _Taken:                           # ce nom caché est à un autre : nous n'y avons rien écrit
            unfinished.forget(tmp)
            raise
        except BaseException:
            with contextlib.suppress(OSError, GLib.Error):       # muet : `unfinished` s'en souvient
                retract(_gio(src), _gio(tmp))
                unfinished.forget(tmp)
            raise
        self._note(src, dst, src_state, seal(dst, trust, seen), trust, sent)

    def _gio_copy(self, src: str, dst: str, overwrite: bool = False):
        """Téléphone (MTP), appareil photo, iPhone : envoi du fichier par GIO directement sous son nom,
        comme Nautilus (GVfs reconnaît le chemin FUSE et parle à l'appareil). Écrire un nom caché puis le
        renommer échouait à la fin (« Erreur d'entrée/sortie » : le MTP des recovery ne renomme pas)."""
        src_state = self._look(src)
        sent = self.send(src, dst, overwrite)
        if self.tool:
            self.kept_whole(src, dst)
        # son sceau : ce qui a été envoyé. La regarder serait une requête de plus à l'appareil ou au serveur
        self._note(src, dst, src_state, ("fichier", sent.size), sent=sent, over=overwrite)
        # annulé alors que l'envoi s'achevait : ce fichier est arrivé en entier. Un déplacement le retire (`withdraw`),
        # sauf s'il a été retouché depuis ; une copie le garde, avec ceux d'avant
        self.job.check_cancel()

    def copy_tree(self, src: str, dst: str, fresh: bool = False):
        """Copie récursive ; dst n'existe pas, ou est un dossier à fusionner. fresh : dst a été vu
        libre (pas de fusion choisie) — un dossier apparu entre-temps repose le conflit."""
        self.job.check_cancel()
        try:
            s = os.lstat(src)
        except OSError as e:
            self.errors.append((src, e.strerror or str(e)))
            return
        if self.modes is not None and not st.S_ISLNK(s.st_mode):
            self.modes[src] = st.S_IMODE(s.st_mode)
        try:
            if st.S_ISLNK(s.st_mode):
                target = os.readlink(src)
                try:
                    _symlink(target, dst)
                except FileExistsError:
                    raise _Taken(dst) from None
                except OSError as e:
                    if self.windows or self.nocase:
                        raise OSError(e.errno, tr("les liens symboliques ne peuvent pas être copiés sur ce support"))
                    raise
                self._note(src, dst, ("firm", ("lien", target)), ("lien", target), "firm")
            elif st.S_ISDIR(s.st_mode):
                existed = not fresh and fsinfo.is_real_folder(dst)
                if not existed:
                    # création exclusive, comme les fichiers : deux copies lancées en même temps vers
                    # le même nom ne fusionnent plus en silence (annuler l'une jetait l'autre)
                    try:
                        os.mkdir(dst)
                    except FileExistsError:
                        raise _Taken(dst) from None
                merged = existed and self.move
                self.copied[src] = _Copied(placed(dst, self.homes) if merged else dst,
                                           folder=folder_place(src, prefs=True) if merged else None)
                self._created(dst)
                if not existed:
                    self._made(src, dst)
                with os.scandir(src) as it:
                    children = [e.name for e in it]
                top, self.filling = not self.filling, True
                if top:
                    unfinished.fill(dst)
                try:
                    for name in children:
                        child = os.path.join(src, name)
                        if child in self.back:
                            name = self.back[child][0]
                        # dossier créé à l'instant (en exclusif) : rien n'y est encore, sauf une copie lancée en
                        # même temps — sa création exclusive refuse alors le nom (_Taken) et place revérifie
                        self.place(child, os.path.join(dst, fsinfo.safe_name(name) if self.windows else name),
                                   nested=True, known_free=not existed and not self.windows)
                finally:
                    self.filling = not top
                if top:
                    unfinished.filled(dst)
                if not existed:          # fusion : le dossier déjà là garde ses droits et sa date
                    self._attributes(src, dst, s)
            elif st.S_ISREG(s.st_mode):
                self.copy_file(src, dst, s)
            else:
                self.errors.append((src, tr("Fichier spécial ignoré")))
            if self.move and src in self.copied:
                if s.st_dev not in self._trusts:
                    self._trusts[s.st_dev] = _trust(src)
                if self._trusts[s.st_dev] == "firm" and os.path.lexists(src):
                    self.copied[src].ident = _ident(src)
        except Cancelled:
            raise
        except OSError as e:
            self.errors.append((src, e.strerror or str(e)))

    def place(self, src: str, dst: str, nested: bool = False, known_free: bool = False,
              answer: tuple = ()) -> Optional[str]:
        """Copie src vers dst en réglant un éventuel conflit (answer : déjà réglé, voir `decide`) ; renvoie le chemin
        final. Si le nom est pris pendant la copie (création exclusive refusée), le conflit est posé à ce moment-là."""
        again = 0
        for _attempt in range(4):
            try:
                return self._place(src, dst, nested, known_free, answer, again)
            except _Taken as e:
                known_free, answer, again = False, (), e.args[1] if isinstance(e, _Changed) else 0
        # toujours refusé alors que le nom paraît libre (clé FAT : même nom, autre casse) : signalé,
        # rien n'est écrasé ; pour un déplacement, la source reste
        self.errors.append((src, os.strerror(errno.EEXIST)))
        return None

    def _place(self, src: str, dst: str, nested: bool, known_free: bool, answer: tuple, again: int) -> Optional[str]:
        src_is_dir = fsinfo.is_real_folder(src)
        exists = not known_free and os.path.lexists(dst)
        if self.windows or exists and self.nocase:
            folder, name = os.path.split(dst)
            actual = self._existing(dst)
            if actual is not None and dst.casefold() in self.created_here and not answer and \
                    (self.windows or actual != name):
                # « Photo.jpg » et « photo.jpg » (ou « a:b » et « a_b ») dans la même copie vers une
                # clé FAT, un NAS : c'est le même nom là-bas ; le second est renommé au lieu d'écraser le premier
                dst = os.path.join(folder, self._free_name(folder, os.path.basename(dst), src_is_dir))
                exists = False
            elif actual is not None:
                dst = os.path.join(folder, actual)      # conflit avec l'élément tel qu'il est nommé
                exists = True
        if exists and _same_item(src, dst):
            return None          # c'est le même élément (vu à travers un lien) : rien à faire
        if exists:
            dst_is_dir = fsinfo.is_real_folder(dst)
            try:
                choice, _me, there = self.decide(Conflict(src, dst, src_is_dir, dst_is_dir, self.move, again), answer)
            except OSError as e:
                self.errors.append((src, e.strerror or str(e)))
                return None
            if choice == "skip":
                if not nested:
                    return None
                _, files = measure(None, [src]) if src_is_dir else (0, 1)
                self.done_files += files
                return None
            if choice == "rename":
                dst = os.path.join(os.path.dirname(dst),
                                   self._free_name(os.path.dirname(dst), os.path.basename(dst), src_is_dir))
            elif choice == "merge" and src_is_dir and dst_is_dir:
                pass
            else:   # replace
                return self._replace(src, dst, there)
            if choice == "merge":
                self.copy_tree(src, dst)
                return dst
        self.copy_tree(src, dst, fresh=True)
        return dst

    def _replace(self, src: str, dst: str, there: Optional[Place]) -> Optional[str]:
        """Remplacer sans risque : copie complète sous un nom temporaire, puis échange. Si la copie
        échoue ou est annulée, l'élément existant reste intact ; il n'est échangé que si c'est encore there, celui que
        montrait la question, ou qui était là avant la copie (« pour tous ») : elle peut durer."""
        if self.gio_device and not os.path.islink(src) and os.path.isfile(src) and not os.path.isdir(dst):
            # téléphone / appareil photo : ni nom caché ni échange possibles, GIO remplace (comme Nautilus)
            try:
                self._gio_copy(src, dst, overwrite=True)
            except OSError as e:
                self.errors.append((src, e.strerror or str(e)))
                return None
            return dst
        tmp = hidden(dst, "copie")
        before = len(self.errors)
        roots_before = len(self.roots)
        copied_before = len(self.copied)
        done = self.done, self.done_files
        self.sync, self.staged = True, tmp
        try:
            self.copy_tree(src, tmp, fresh=True)
            # Une annulation a pu arriver pendant les dernières métadonnées du dossier.
            # Dernier point d'arrêt avant de retirer ou d'échanger l'ancien élément.
            self.job.check_cancel()
        except BaseException as e:
            self._forget(src, roots_before)
            if isinstance(e, _Taken):            # ce nom caché est à un autre
                unfinished.forget(tmp)
            else:
                self._drop(tmp)
            raise
        finally:
            self.sync, self.staged = False, None
        if len(self.errors) != before or not os.path.lexists(tmp):
            self._drop(tmp)
            self._forget(src, roots_before)
            return None
        try:
            twin = self._twin(dst)
            thrown = self.take_place(tmp, dst, twin is None, there)
            _fsync_dir(os.path.dirname(dst))
            del self.roots[roots_before:]          # ce qui était sous le nom temporaire
            if twin is not None:
                self.roots = [r for r in self.roots if r[1] != dst and not r[1].startswith(dst + "/")]
            for c in itertools.islice(reversed(self.copied.values()), len(self.copied) - copied_before):
                c.over = not thrown if twin is None else twin.over
                if c.dst == tmp:
                    c.dst, c.seal = dst, seal(dst, c.trust, c.seal)
                elif c.dst.startswith(tmp + "/"):
                    c.dst = dst + c.dst[len(tmp):]
            self._made(src, dst)
            # FAT / NTFS : un second élément qui ne diffère que par la casse sera renommé, pas posé
            # par-dessus celui-ci (il écrasait A avec B, puis A était supprimé de la source)
            self._created(dst)
        except (OSError, _Taken) as e:
            self._drop(tmp)
            self._forget(src, roots_before)
            if isinstance(e, _Taken):
                self.done, self.done_files = done
                raise
            self.errors.append((dst, e.strerror or str(e)))
            return None
        return dst

    def take_place(self, new: str, dst: str, keep: bool = True, there: Optional[Place] = None) -> bool:
        """new, complet et à côté, prend la place de dst, qui part à la corbeille (keep : pour que Ctrl+Z l'en sorte), et
        en revient si new est refusé. Faux : ce support n'en a pas, dst est supprimé. there : ce que montrait la question ; seul
        lui part (_Changed). Trouver un nom, essayer la corbeille prennent du temps, et quelqu'un enregistrait (Codex)."""
        if there is not None and (changed := _moved_on(there, True)):
            raise _Changed(dst, changed)
        old = placed(dst, self.homes)
        unfinished.note(new, os.path.basename(dst), unfinished.WHOLE)       # arrêté là, il prend quand même sa place
        if not _retire(old):
            if fsinfo.is_real_folder(dst) and not os.access(dst, os.W_OK, effective_ids=True):
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), dst)     # protégé : la corbeille le refuse
            try:
                if kept := _swap_into(new, dst, there):
                    self.errors.append((dst, kept))
            except _Changed as e:
                if kept := getattr(e, "kept", ""):
                    self.errors.append((dst, kept))
                raise
            return False
        if keep:
            old.came = self.made.get(str(dst))
        (self.replaced if keep else self.twins).append(old)
        try:
            _rename_new(new, dst)
        except FileExistsError:
            raise _Taken(dst) from None          # posé à l'instant par un autre programme : on n'y touche pas
        except OSError:
            self.errors += self._give_back([old]) if keep else []
            raise
        return True

    def _give_back(self, old: list) -> list:
        """Sort de la corbeille ce que cette opération avait remplacé. Renvoie les erreurs : ceux-là y restent."""
        job = Job(self.job.title, None)          # le nôtre est peut-être annulé, il s'arrêterait aussitôt
        errors = restore_trashed_uris(job, dict(zip(old, trashed_uris(job, old, self.since))), partial_ok=True).errors
        left = {str(p) for p, _message in errors}
        self.replaced = [o for o in self.replaced if str(o) in left or not any(o is x for x in old)]
        return errors

    def move_onto(self, src: str, dst: str, there: Optional[Place] = None) -> str:
        """Déplace src à la place de dst, par renommage. Il sort d'abord de chez lui, sous « nom (2) » : refusé (droits,
        autre montage du même disque), rien n'a encore bougé à destination. L'ancien était jeté d'abord, et sa place
        restait vide ; jeté AVEC l'élément, quand celui-ci était rangé dedans (dossier « Film.mkv » contenant
        « Film.mkv », qu'on sort d'un cran). Arrêt brutal au milieu : tout est encore là, à la vue. Renvoie sa place.
        there : voir `take_place`."""
        if fsinfo.is_gvfs_device(dst):
            self.take_place(src, dst, there=there)       # téléphone : rien ne s'y renomme dans un même dossier
            return dst
        folder, name = os.path.split(dst)
        beside = os.path.join(folder, self._free_name(folder, name, fsinfo.is_real_folder(src)))
        _rename_new(src, beside)
        try:
            self.take_place(beside, dst, there=there)
            return dst
        except (OSError, _Taken, _Changed) as e:
            try:
                _rename_new(beside, src)
            except OSError as lost:              # plus de retour possible : il reste ici, « nom (2) »
                if isinstance(lost, FileNotFoundError) and not os.path.lexists(beside):
                    raise OSError(errno.ENOENT, os.strerror(errno.ENOENT), src) from None        # quelqu'un l'a emporté, à peine posé
                if isinstance(e, OSError):
                    self.errors.append((dst, e.strerror or str(e)))
                return beside
            unfinished.forget(beside)
            raise

    def _drop(self, tmp: str):
        """Copie cachée abandonnée. Si elle résiste, elle est au moins signalée, et l'annulation reste une annulation."""
        try:
            if os.path.lexists(tmp):
                discard(tmp)
                unfinished.forget(tmp)
        except OSError as e:
            self.errors.append((tmp, e.strerror or str(e)))

    def _twin(self, dst: str) -> Optional[_Copied]:
        """La copie, posée en dst par cette opération même, d'un homonyme encore à sa place, ou jeté avec le dossier dont
        il sortait : annuler n'a alors rien à remettre."""
        src = self.made.get(dst)
        return self.copied.get(src) if src is not None and (not self.move or os.path.lexists(src)) else None

    def withdraw(self, src: str):
        """Déplacement arrêté au milieu de src : l'original est encore entier, sa copie entamée ne sert plus à rien. Elle
        est retirée (`take_back`), et ce qu'elle avait remplacé revient de la corbeille. Ce qui reste est signalé."""
        prefix = src.rstrip("/") + "/"
        mine = {p: c for p, c in self.copied.items() if p == src or p.startswith(prefix)}
        if not mine:
            return
        self.job.progress(0.0, tr("Retrait de la copie entamée…"))
        self.lists.clear()
        self.answer = VERIFY_S
        items = [(_gio(c.dst), None if c.src_state is None else p) for p, c in mine.items()
                 if c.folder is None and not c.over]

        lists = {}

        def same(p, cancel):
            c = mine[p]

            def source(fresh):
                if fsinfo.is_gvfs(p):                    # par son chemin, le noyau et GVfs répondent de mémoire
                    return last_look(_gio(p), {} if fresh else lists, VERIFY_S)
                return _state(p, c.src_state[0])
            return untouched(p, c.dst, lambda fresh: self._now(c, fresh), c.seal, c.trust,
                             lambda: same_state(p, c.src_state), source, c.src_state[0] == "network", cancel)
        kept = take_back(next(iter(mine.values())).dst, items, same)
        # support sans corbeille : retirée, elle laisserait une place vide — ni l'ancien, ni le nouveau
        kept.extend((c.dst, tr("L'ancien élément ne peut pas revenir : copie laissée à destination"))
                    for p, c in mine.items() if c.over and not getattr(mine.get(os.path.dirname(p)), "over", False))
        # le dernier parti de chaque endroit ; toujours occupé (copie modifiée depuis) : l'ancien reste à la corbeille
        places = {str(c.dst) for c in mine.values()}
        old = {str(o): o for o in self.replaced if o in places}
        kept.extend((o, tr("L'ancien élément reste à la corbeille : sa place est prise"))
                    for o in old if os.path.lexists(o))
        old = [place for o, place in old.items() if not os.path.lexists(o)]
        if old:
            kept += self._give_back(old)
        self.copied = {p: c for p, c in self.copied.items() if p not in mine}
        self.roots = [r for r in self.roots if r[0] not in mine]
        self.errors = [e for e in self.errors if e[0] != src and not e[0].startswith(prefix)] + kept

    def _forget(self, src: str, roots_before: int):
        """Remplacement abandonné : la copie temporaire est jetée, donc rien de src n'a été copié.
        Sans ça, un déplacement supprimerait ensuite de la source des fichiers qui n'existent plus
        nulle part (_prune_moved ne retire que ce qui est dans « copied »)."""
        prefix = src.rstrip("/") + "/"
        self.copied = {p: c for p, c in self.copied.items() if p != src and not p.startswith(prefix)}
        del self.roots[roots_before:]


_serial = itertools.count()


def _tmp_name(folder: str, tag: str, lent: bool = False) -> str:
    """Nom temporaire court et unique dans folder. Il reprenait le nom du fichier : avec un nom
    de 250 octets, il dépassait la limite de 255 (ENAMETOOLONG). lent : prêté un instant à un élément de l'utilisateur ;
    sans point devant sur un partage Windows, où Samba noterait « caché » sur l'élément, même rendu à son vrai nom."""
    dot = "" if lent and fsinfo.is_samba(folder + "/") else "."
    return os.path.join(folder, f"{dot}odysseus-{tag}-{unfinished.RUN}-{next(_serial):x}")


def hidden(dst: str, tag: str, lent: bool = False, other: str = "") -> str:
    """Nom caché à côté de dst, noté AVANT de servir (`unfinished`) : à écrire dst, ou (lent) à le cacher un instant."""
    folder, slash, name = dst.rpartition("/")
    kind = unfinished.WHOLE if lent else unfinished.PIECE
    return unfinished.note(_tmp_name(folder or slash or ".", tag, lent), name, kind, other)


def hidden_folder(dst: str, tag: str) -> str:
    """Dossier caché, lisible de nous seuls, à côté de dst (`hidden`)."""
    tmp = hidden(dst, tag)
    os.mkdir(tmp, 0o700)
    return tmp


_sfr = None


STREAM_WINDOW = 64 * 1024 * 1024     # au plus 64 Mo en route vers le support


def _flush_range(fd: int, off: int, n: int, flow: dict):
    """Écriture au rythme du support : [off, off+n) part tout de suite vers le disque, et on attend que
    ce qui a été écrit plus de STREAM_WINDOW avant y soit arrivé (sync_file_range, le motif recommandé
    pour une écriture en continu). Attendre chaque bloc de 8 Mo laissait la clé sans travail entre deux
    blocs : 1,7 Go en plus de 6 minutes chez Tof. Sans sync_file_range, ou s'il est refusé (FUSE…) :
    fdatasync tous les STREAM_WINDOW. flow : {"waited": octets déjà attendus} propre au fichier."""
    global _sfr
    if _sfr is None:
        try:
            _sfr = ctypes.CDLL(None, use_errno=True).sync_file_range
            _sfr.argtypes = [ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_uint]
        except (OSError, AttributeError):
            _sfr = False
    target = off + n - STREAM_WINDOW
    if _sfr and not flow.get("no_sfr"):
        # 2 = SYNC_FILE_RANGE_WRITE ; 7 = WAIT_BEFORE | WRITE | WAIT_AFTER
        if _sfr(fd, off, n, 2) == 0:
            if target > flow["waited"]:
                _sfr(fd, flow["waited"], target - flow["waited"], 7)
                flow["waited"] = target
            return
        flow["no_sfr"] = True
    if target > flow["waited"]:
        try:
            os.fdatasync(fd)
        except OSError:
            pass
        flow["waited"] = off + n


def _fsync_dir(folder: str):
    """L'échange (renommage) lui-même écrit sur le disque."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


_RENAME_NOREPLACE = 1
_RENAME_EXCHANGE = 2
_renameat2 = None


def _exchange(a: str, b: str) -> bool:
    """Échange atomique de deux chemins (renameat2 RENAME_EXCHANGE, dossiers compris). False si le
    système de fichiers ne sait pas faire (FAT, certains FUSE, NFS…) : rien n'a alors bougé."""
    return _rename2(a, b, _RENAME_EXCHANGE)


def _gio(path: str) -> Gio.File:
    """path (« path/ » : un dossier), pour GIO : il ne reconnaît un partage de GVfs qu'à son vrai chemin, pas par un
    raccourci — il y passait par le chemin FUSE, où un envoi refusé passe sous silence."""
    return Gio.File.new_for_path(fsinfo.place(path)[0])


def _symlink(target: str, dst: str):
    """os.symlink ; par GIO sur un partage de GVfs : par le chemin FUSE, SFTP crée le lien, puis répond par une erreur."""
    if not fsinfo.is_gvfs(dst):
        return os.symlink(target, dst)
    try:
        _gio(dst).make_symbolic_link(target, None)
    except GLib.Error as e:
        if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
            raise FileExistsError(errno.EEXIST, e.message, dst) from None
        raise OSError(errno.EOPNOTSUPP, e.message) from None


def _rename_on_device(src: str, dst: str):
    """`_rename_new` dans un téléphone. Par le chemin FUSE, un renommage devient un « déplacement », qui ne change pas le
    nom et qu'Android refuse dans un même dossier : le nom se change par GIO, comme Nautilus, le dossier ensuite."""
    def call(path: str, name: str) -> str:
        new = os.path.join(os.path.dirname(path), name)
        if new == path:
            return path
        if new != dst and os.path.lexists(new):          # dst : déjà vérifié (chaque question lui fait relire le dossier)
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), new)
        try:
            _gio(path).set_display_name(name, None)
            return new
        except GLib.Error as e:
            raise OSError(errno.EIO, e.message) from None
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
    named = call(src, os.path.basename(dst))
    if os.path.dirname(src) != os.path.dirname(dst):
        try:
            os.rename(named, dst)
        except OSError:
            call(named, os.path.basename(src))
            raise


def _rename_new(src: str, dst: str):
    """os.rename qui n'écrase jamais : FileExistsError si dst existe, même apparu à l'instant (renameat2
    RENAME_NOREPLACE). Là où ce n'est pas géré (NFS, FUSE), vérification juste avant ; et pour un fichier à nous, un
    second nom, que le serveur refuse si celui-ci est pris : deux PC copient au même endroit en même temps."""
    if fsinfo.apart(src, dst):
        raise OSError(errno.EXDEV, os.strerror(errno.EXDEV), src)
    if fsinfo.is_gvfs_device(dst):
        return _rename_on_device(src, dst)
    if not _rename2(src, dst, _RENAME_NOREPLACE) and not (
            os.path.basename(src).startswith(".odysseus-") and _second_name(src, dst)):
        fsinfo.ask_server(dst)
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
        os.rename(src, dst)
    unfinished.forget(src)
    if os.path.basename(src).startswith(".") and not os.path.basename(dst).startswith(".") and \
            fsinfo.fs_type(dst) in ("cifs", "smb3"):
        _unhide(dst)


def _second_name(src: str, dst: str) -> bool:
    """Pose src, une copie cachée à nous, en dst par un lien dur. Faux : dossier, support qui n'en a pas."""
    try:
        os.link(src, dst, follow_symlinks=False)
    except FileExistsError:
        fsinfo.ask_server(dst)                        # la question le montrera : le noyau, lui, croit ce nom libre
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst) from None
    except (OSError, NotImplementedError):
        return False
    with contextlib.suppress(OSError):
        os.unlink(src)
    return True


def _unhide(path: str):
    """NAS monté par fstab : Samba dit « caché » tout nom en point, et le noyau le réécrit avec « lecture seule » quand on
    retire le droit d'écrire. Fichier protégé, copié ou réécrit sous un nom caché : introuvable ensuite sous Windows."""
    attributes, read_only, hidden = "user.cifs.dosattrib", 1, 2
    with contextlib.suppress(OSError, struct.error):
        mode = st.S_IMODE(os.lstat(path).st_mode)
        if mode & 0o222:
            return
        fsinfo.ask_server(path)                           # sinon le noyau répond pour le nom d'avant
        now = struct.unpack("=I", os.getxattr(path, attributes, follow_symlinks=False))[0]
        if now & hidden:
            os.chmod(path, mode | 0o200)                  # un attribut ne se change pas sans le droit d'écrire
            try:
                os.setxattr(path, attributes, struct.pack("=I", now & ~(hidden | read_only)), follow_symlinks=False)
            finally:
                os.chmod(path, mode)


_syncfs = None


def flush_to_disk(path: str):
    """Force sur le disque tout ce qui a été écrit sur le système de fichiers de path (syncfs), à
    appeler AVANT de supprimer un original (déplacement vers un autre disque, « supprimer après »).
    Sans ça, une coupure de courant pouvait laisser la suppression écrite et la copie encore dans
    le cache du noyau : ni l'original ni la copie. Un seul appel par élément, pas par fichier.
    Puis `must_hold` : un support USB l'a-t-il gardé ?"""
    global _syncfs
    if _syncfs is None:
        try:
            _syncfs = ctypes.CDLL(None, use_errno=True).syncfs
            _syncfs.argtypes = [ctypes.c_int]
        except (OSError, AttributeError):
            _syncfs = False
    folder = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    # sync() ne rapporte aucune erreur : ne jamais lui faire masquer un échec du support.
    fd = os.open(folder, os.O_RDONLY)
    try:
        if not _syncfs:
            os.sync()
        elif _syncfs(fd) != 0:
            err = ctypes.get_errno()
            if err == errno.ENOSYS:
                os.sync()
            else:
                raise OSError(err, os.strerror(err), path)
    finally:
        os.close(fd)
    if fsinfo.late_names(folder + "/"):
        beside = os.path.dirname(path.rstrip("/"))       # pas dans le dossier qu'on vient d'y poser : il en perdrait sa date
        if fsinfo.mount_point(beside + "/") == fsinfo.mount_point(folder + "/"):
            with contextlib.suppress(PermissionError):
                return keep_names(beside)
        keep_names(folder)


def keep_names(folder: str):
    """NAS (SMB, sshfs) : le nom qu'un fichier vient d'y recevoir n'est encore que dans la mémoire du serveur. syncfs ne lui
    demande rien, fsync d'un dossier non plus (`cifs_dir_fsync` ne fait rien) : courant coupé là-bas dans les secondes
    suivantes, le dernier déplacé y restait sous son nom caché, l'original déjà parti. Un fichier mis sur le disque, même
    vide, y met tout ce qui l'a précédé."""
    tmp = hidden(os.path.join(folder, "noms"), "noms")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
        os.remove(tmp)
        unfinished.forget(tmp)


WORK_DIR = os.path.join(GLib.get_user_cache_dir(), "odysseus", "travail")


def own_work_dir() -> str:
    os.makedirs(WORK_DIR, 0o700, exist_ok=True)
    return WORK_DIR


def work_dir(folder: str, big: bool = False) -> str:
    """Où un outil écrit ce qui ira dans folder : là, sur le même disque. Sur un partage de GVfs (NAS, WebDAV…) : ICI,
    puis c'est envoyé. Par leur chemin FUSE, les droits et les retouches au milieu d'un fichier sont refusés (étiquettes,
    7-Zip), un outil qui relit sa sortie ne la trouve pas encore (images, PDF), un envoi refusé passe sous silence.
    big (archive qu'on crée) : un NAS la reçoit directement, une sauvegarde de 200 Go n'a pas à tenir ici ; WebDAV non,
    GVfs la garderait en mémoire jusqu'au bout."""
    real = os.path.realpath(folder)
    return own_work_dir() if fsinfo.answers_late(real) or fsinfo.is_gvfs(real) and not big else folder


def work_name(dst: str, tag: str, big: bool = False) -> str:
    """Nom caché où écrire dst, posé ensuite par `place_new`, `pose` ou `swap_in` (voir `work_dir`)."""
    folder = os.path.dirname(os.path.abspath(dst))
    there = work_dir(folder, big)
    return _tmp_name(there, tag) if there == WORK_DIR else hidden(os.path.join(there, os.path.basename(dst)), tag)


@contextlib.contextmanager
def workshop(dst: str, tag: str):
    """Dossier de travail caché, le temps de préparer de quoi faire dst (voir `work_dir`)."""
    tmp = work_name(dst, tag)
    os.mkdir(tmp, 0o700)
    try:
        yield tmp
    finally:
        discard(tmp)


def _carrier(tmp: str, there: str, size: int, job: Optional[Job]) -> Optional[_Copier]:
    """De quoi porter un fichier entre tmp, notre copie de travail, et there, sur un partage. None : tmp est à côté."""
    if os.path.dirname(tmp) != WORK_DIR or os.path.dirname(there) == WORK_DIR:
        return None
    copier = _Copier(job or Job("", None), None, size, 1, False)
    copier.current, copier.tool = os.path.basename(there), True
    return copier


def work_copy(src: str, tag: str, job: Optional[Job] = None) -> str:
    """Copie de travail d'un fichier (même extension), à modifier puis à remettre à sa place par `swap_in`, qui lui donne les
    droits et les étiquettes de l'original. D'ici là, elle est à nous seuls et s'écrit : passée en lecture seule sous un nom
    caché, un NAS Windows la noterait « cachée », et refuserait qu'un outil la vide pour la récrire."""
    tmp = work_name(src, tag) + os.path.splitext(src)[1].lower()
    copier = _carrier(tmp, src, os.stat(src).st_size, job)
    try:
        if copier:
            copier.send(src, tmp)
            if os.stat(tmp).st_size < os.stat(src).st_size:      # lu à moitié : ce morceau remplacerait l'original
                raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))
            os.chmod(tmp, 0o600)
        else:
            copy2(src, tmp, bare=True)
    except (_Taken, FileExistsError):            # ce nom caché est à un autre
        unfinished.forget(tmp)
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), tmp) from None
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    return tmp


def copy2(src: str, tmp: str, bare: bool = False):
    """shutil.copy2 vers un nom caché à nous, dont la date tient (`fsinfo.create`). bare : sans ses droits ni ses étiquettes."""
    with fsinfo.reading(src) as fin, os.fdopen(fsinfo.create(tmp), "wb") as out:
        size = os.fstat(fin.fileno()).st_size
        shutil.copyfileobj(fin, out, CHUNK)
        all_read(fin, size, out.tell())
    if not bare:
        shutil.copystat(src, tmp)
    fsinfo.keep_date(tmp, os.stat(src))


def pose(tmp: str, dst: str, job: Optional[Job] = None):
    """Donne son vrai nom à une sortie de `work_name`, sans rien écraser : FileExistsError si dst existe."""
    copier = _carrier(tmp, dst, os.lstat(tmp).st_size, job)
    if copier is None:
        return _rename_new(tmp, dst)
    try:
        (copier._gio_copy if fsinfo.copies_by_gio(dst) else copier.by_hidden_name)(tmp, dst)
    except _Taken:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst) from None
    except Cancelled:
        if copier.copied:                    # annulé alors que l'envoi s'achevait : arrivé, il n'est plus voulu
            with contextlib.suppress(OSError, GLib.Error):
                retract(_gio(tmp), _gio(dst))
        raise
    os.remove(tmp)


def swap_in(tmp: str, original: Original, path: str, job: Optional[Job] = None):
    """Met une sortie de `work_name` à la place de l'original relevé au début, d'un coup (`_swap_into`). Il reste s'il a
    changé depuis ; contrôlé au dernier moment, par le chemin demandé (path) : l'envoi vers un partage a pu durer. Et si un
    programme l'a encore ouvert pour y écrire (journal, téléchargement) : il continuerait dans l'ancien, déjà supprimé.
    Seul le contenu change : la sortie prend le groupe, les droits et les étiquettes de l'original."""
    dst, device = original.target, fsinfo.is_gvfs_device(original.target)
    if not st.S_ISREG(os.lstat(tmp).st_mode):    # un lien prendrait la place du document
        raise OSError(0, tr("Modifié depuis : laissé tel quel"), tmp)
    if not device:
        must_hold([tmp], job)                # d'abord : un fichier en lecture seule ne se vide plus sur le disque d'un NAS
        normal_mode(tmp, like=dst)
    copier = _carrier(tmp, dst, os.lstat(tmp).st_size, None if device else job)

    def untouched() -> bool:
        """L'original est toujours là, et s'ouvre : condamné par le serveur, il se voit encore mais ne s'ouvre plus."""
        try:
            original.check(path)
            with open(dst, "rb") as f:
                f.read(1)
            return True
        except OSError:
            return False

    def put(new: str, old: str):
        with fsinfo.alone(old) as free:
            there = None if device else _seen(old, {})           # avant le contrôle : c'est lui qui devra sortir
            original.check(path)
            if not free:
                raise busy()
            if job is not None:
                job.check_cancel()
            try:
                # téléphone : GIO retire l'ancien, puis envoie le nouveau. Pas d'« Annuler » entre les deux
                if device:
                    copier._gio_copy(new, old, overwrite=True)
                elif kept := _swap_into(new, old, there):
                    raise OSError(0, kept, old)
            except _Changed as e:
                raise OSError(0, getattr(e, "kept", "") or tr("Modifié depuis : laissé tel quel"), old) from None
            except OSError as e:
                if copier is None or not device and untouched():
                    raise                    # à côté de l'original : `_swap_into` l'a remis, ou dit où il est
                # débranché, coupé au milieu : il ne reste peut-être que notre copie
                kept = place_new(tmp, os.path.join(GLib.get_home_dir(), os.path.basename(old)))
                raise OSError(e.errno, tr("{0}. Le fichier modifié est gardé ici : {1}").format(e.strerror, kept)) from None
    if copier is None or device:
        put(tmp, dst)
    else:
        copier.by_hidden_name(tmp, dst, put)
    if copier is not None:
        os.remove(tmp)


def swap_out(tmp: str, original: Original, path: str, job: Job) -> str:
    """`swap_in` quand le contenu de l'original serait perdu (PDF compressé, image réduite) : il part à la corbeille, et
    Ctrl+Z l'en sort. Support sans corbeille (partage, téléphone) : remplacé pour de bon. Rend path, ou la place
    obtenue à côté si un autre programme y a posé un fichier à cet instant."""
    dst, done = original.target, trail(job)
    if dst in done.new_items:                # choisi aussi par un lien : c'est déjà notre version, l'original est noté
        swap_in(tmp, original, path, job)
        done.new_items[done.new_items.index(dst)] = placed(dst)
        return path
    old = placed(dst)
    if os.path.dirname(tmp) == WORK_DIR:
        swap_in(tmp, original, path, job)
        done.replaced.append((old, None))
    else:
        fsinfo.fsync(tmp)                    # l'ancien ne sera plus là pour le remplacer après une coupure
        must_hold([tmp], job)
        normal_mode(tmp, like=dst)
        there = _seen(dst, {})
        original.check(path)
        job.check_cancel()
        copier = _Copier(job, _refuse, 0, 0, False)
        try:
            if not copier.take_place(tmp, dst, there=there):
                done.replaced.append((old, None))
            for _path, message in copier.errors:             # les deux sont là
                raise OSError(0, message, dst)
        except _Changed as e:
            raise OSError(0, getattr(e, "kept", "") or tr("Modifié depuis : laissé tel quel"), dst) from None
        except _Taken:
            path = dst = place_new(tmp, dst)
        finally:
            done.replaced += copier.replaced     # refusé, et il n'a pas pu revenir : Ctrl+Z l'en sortira
        _fsync_dir(os.path.dirname(dst))
    done.new_items.append(placed(dst))
    return path


def throw(job: Job, paths: list) -> list:
    """Originaux dont on a tiré autre chose (archive, conversion) et que l'utilisateur ne veut plus : à la corbeille, d'où
    Ctrl+Z les sort. Rend ceux dont le support n'en a pas (partage réseau…) : à l'appelant de les supprimer, ou non."""
    left, homes = [], {}
    for path in top_sources(paths):
        job.check_cancel()
        place = placed(str(path), homes)
        try:
            _to_trash(place)
        except GLib.Error as e:
            if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED):
                raise OSError(0, e.message, str(path)) from None
            left.append(path)
            continue
        trail(job).thrown.append(place)
    return left


def find_thrown(job: Job):
    """En fin d'opération, dans son fil : l'adresse de ce qu'elle a mis à la corbeille (`trail`), en une seule lecture."""
    done = job.shared.get("trail")
    if done is None:
        return
    places = [p for p in done.replaced + done.thrown if isinstance(p, str)]
    uris = dict(zip(places, trashed_uris(job, places, time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(job.started)))))
    for items in (done.replaced, done.thrown):
        items[:] = [(p, uris[p]) if isinstance(p, str) else p for p in items]


def place_new(tmp: str, dst: str, job: Optional[Job] = None) -> str:
    """Pose tmp (fichier ou dossier terminé) sous le nom dst sans jamais rien écraser : si le nom
    a été pris entre-temps (autre opération lancée en même temps), « nom (2) ». Renvoie le chemin
    final. Pour les sorties censées être nouvelles (archives, PDF, extraction…)."""
    folder = os.path.dirname(dst) or "."
    for _attempt in range(20):
        try:
            pose(tmp, dst, job)
            return dst
        except FileExistsError:
            dst = os.path.join(folder, unique_name(folder, os.path.basename(dst), os.path.isdir(tmp)))
    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)


def _refuse(_conflict):
    raise OSError(errno.EEXIST, os.strerror(errno.EEXIST))


def _copy_whole(src: str, tmp: str, size: int, files: int, job: Optional[Job], back: Optional[dict]) -> _Copier:
    """Copie d'un bloc, sous un nom caché, par notre moteur : avancement, « Annuler », et GIO sur un partage de GVfs —
    par leur chemin FUSE, shutil se voyait refuser les droits (« Operation not supported ») : rien n'y revenait."""
    copier, there = _Copier(job or Job("", None), _refuse, size, files, False), os.path.realpath(os.path.dirname(tmp))
    copier.gio_device = fsinfo.is_gvfs(there)
    copier.stream = not copier.gio_device and fsinfo.is_removable_or_slow(there)
    copier.staged, copier.back = tmp, back or {}
    copier.windows, copier.nocase = fsinfo.is_windows_like(there), fsinfo.is_samba(there)
    copier.modes = None if fsinfo.keeps_rights(there) else {}
    copier.copy_tree(src, tmp, fresh=True)
    for path, reason in copier.errors:
        raise OSError(0, reason if path == src else f"{os.path.basename(path)} : {reason}")
    return copier


def move_new(src: str, dst: str, job: Optional[Job] = None, back: Optional[dict] = None,
             aside: Optional[list] = None) -> Optional[dict]:
    """Déplace src vers dst (autre disque compris) sans jamais écraser : FileExistsError sinon. back : il revient d'une
    clé, d'un NAS (`_Copier.way_back`) ; renvoie de quoi en revenir, dans l'autre sens. aside : voir Result.aside."""
    try:
        _rename_new(src, dst)
        folder_prefs.moved(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst) from None
        # autre disque (annuler / rétablir un déplacement) : copie complète sous un nom caché, mise
        # sur disque, pose sans écraser, puis seulement l'original retiré. shutil.move écrivait sous
        # le vrai nom (fichier tronqué si le disque est plein) et supprimait sans mise sur disque.
        tmp = hidden(dst, "copie")
        src = src.rstrip("/")
        before = snapshot(src)
        trust, patience = _trust(tmp), Patience()

        def unchanged():
            fsinfo.look_again(listed=False)
            if snapshot(src) != before:
                raise OSError(0, tr("Modifié depuis : laissé tel quel"))

        def there(key: str, state: tuple) -> Optional[tuple]:
            original = source.get(key, src + key)
            return arrived(original, dst + key, lambda _fresh: _state(dst + key, trust), state, trust, patience)
        try:
            sizes = [state[1] for state in before.values() if state[0] == "fichier"]
            copier = _copy_whole(src, tmp, sum(sizes), len(sizes), job, back)
            source = {c.dst[len(tmp):]: path for path, c in copier.copied.items()}      # une clé change des noms
            flush_to_disk(tmp)
            if fsinfo.may_lie(tmp):
                if not copier.read_back():
                    raise Cancelled
                unchanged()
                if any(c.bad for c in copier.copied.values()):
                    raise OSError(0, tr("{0} : original gardé").format(
                        tr("Relue sur le support, sa copie n'est pas la même")))
            unchanged()
            posed = snapshot(tmp)
            _rename_new(tmp, dst)
        except _Taken:                           # ce nom caché est à un autre
            unfinished.forget(tmp)
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), tmp) from None
        except BaseException:
            if os.path.lexists(tmp):
                discard(tmp)
                unfinished.forget(tmp)
            raise
        posed[""] = seal(dst, trust, posed[""])
        flush_to_disk(dst)
        if not source.keys() <= posed.keys() or not all(there(*item) for item in posed.items()):    # un ajout ne gêne pas
            raise OSError(0, tr("Sa copie a changé ou disparu : original gardé"))
        unchanged()              # enregistré à l'instant : les deux restent
        tracked = []
        if _known and _trust(src) == "firm":
            tracked = [(who, dst + key) for key, path in source.items() if (who := _known.get(_ident(path)))]
        kept = aside is not None and fsinfo.unsure(dst) and set_aside(
            aside, src, {dst + key: (path, (_trust(src), before[path[len(src):]]), posed[key]) for key, path in source.items()})
        if not kept:
            take_out(src, before)
        for who, new in tracked:
            renewed(who, new)
        folder_prefs.moved(src, dst)
        return {dst + path[len(tmp):]: was for path, was in (copier.way_back() or {}).items()}


def _rename2(a: str, b: str, flags: int) -> bool:
    global _renameat2
    if _renameat2 is None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            _renameat2 = libc.renameat2
            _renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        except (OSError, AttributeError):
            _renameat2 = False
    if not _renameat2:
        return False
    at_fdcwd = -100
    if _renameat2(at_fdcwd, os.fsencode(a), at_fdcwd, os.fsencode(b), flags) == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
        return False
    raise OSError(err, os.strerror(err), b)


def _retire(place: str) -> bool:
    """Élément remplacé : à la corbeille (récupérable, Ctrl+Z le remet). False si ce support n'en a
    pas (FUSE, réseau, tmpfs…) : l'appelant le remplace alors définitivement, comme Nautilus. Refusé pour une autre raison
    (dossier en lecture seule, disque plein) : OSError, l'ancien reste — il était supprimé pour de bon, sans un mot."""
    try:
        _to_trash(place)
    except GLib.Error as e:
        if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED) or not os.path.lexists(place):
            return False
        raise OSError(0, e.message, str(place)) from None
    return True


def _trash_stamp() -> str:
    """Début d'une opération, au format de trash::deletion-date (heure locale, à la seconde)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def trashed_uris(job: Job, origs: list, since: str = "") -> list:
    """URI trash:/// de chacun de ces éléments qu'on vient de jeter, dans le même ordre (None : introuvable). Annuler
    remet CET élément-là, pas un homonyme jeté avant ou depuis une autre fenêtre : reconnu à son inode ; à défaut
    (FAT, FUSE, NAS), venu de cet endroit depuis `since`, à sa taille et à sa date, sinon le dernier jeté. Jamais le même
    pour deux d'entre eux : « x », « x.2 »… « x.10 », dans l'ordre où ils y sont arrivés."""
    names: dict = {}
    for i, o in enumerate(origs):
        for name in set(_trash_names(o)):
            names.setdefault(name, []).append(i)
    for mount in {fsinfo.mount_point(name) for name in names if fsinfo.dull_dates(name)}:
        for trash in trashwatch.mount_trash_dirs(mount):
            _look_again(trash + "/files")

    out: list = [None] * len(origs)

    def look() -> bool:
        found, taken = [], set()
        for info, f in trash_items(job):
            date = info.get_attribute_string("trash::deletion-date") or ""
            for i in names.get(trash_orig_path(info), ()):
                sure = _same_trashed(info, origs[i])
                if sure or sure is None and date >= since:
                    state = info.get_attribute_uint64("standard::size"), _micro(info, "time::modified")
                    same = sum(a == b for a, b in zip(state, getattr(origs[i], "look", None) or ()))
                    uri = f.get_uri()
                    found.append((bool(sure), same, date, len(uri), uri, i))
        out[:] = [None] * len(origs)
        for *_how, uri, i in sorted(found, reverse=True):
            if out[i] is None and uri not in taken:
                out[i] = uri
                taken.add(uri)
        return None not in out
    if names:
        trashwatch.insist(look)
    return out


def _trash_names(place: str) -> tuple:
    """Chemins d'origine que la corbeille peut donner à cet élément : celui d'où il a été jeté et, sur un autre disque
    ou un NAS atteints par un lien (~/Vidéos -> /mnt/data/Vidéos), son vrai chemin."""
    last = getattr(place, "last", None) or place
    home = getattr(last, "home", None)
    return str(last), os.path.join(home.real, os.path.basename(last)) if home is not None else _real_location(last)


_TRASHED = ("trash::orig-path,unix::inode,time::created,time::created-usec,"
            "standard::size,time::modified,time::modified-usec")


def _micro(info: Gio.FileInfo, date: str) -> int:
    return info.get_attribute_uint64(date) * 10**6 + info.get_attribute_uint32(date + "-usec")


def _same_trashed(info: Gio.FileInfo, place: str) -> Optional[bool]:
    """Est-ce l'élément qu'on avait jeté ? None : pas moyen de le savoir. Son inode, et la date de création (là où elle
    est tenue) : supprimé pour de bon, l'inode est aussitôt redonné au prochain fichier, jeté peut-être à son tour."""
    who, inode = getattr(place, "ident", None), info.get_attribute_uint64("unix::inode")
    if who is None or who.root().now is None or not inode:
        return None
    _disk, ours, _kind, born = who.root().now
    seen = _micro(info, "time::created")
    return inode == ours and (not born or not seen or seen == born // 1000)


def trashed_as(uri: str) -> Optional[tuple]:
    """Ce qui distingue l'élément de la corbeille qui porte cette adresse : GVfs la redonne dès qu'il en est sorti."""
    try:
        info = Gio.File.new_for_uri(uri).query_info("trash::deletion-date," + _TRASHED,
                                                    Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
    except GLib.Error:
        return None
    return tuple(info.get_attribute_as_string(a) for a in ("trash::deletion-date", *_TRASHED.split(",")))


def _swap_into(new: str, dst: str, there: Optional[Place] = None) -> str:
    """Met new à la place de dst, qui est supprimé. Ils échangent leur place d'un coup si possible (le nom visé existe à tout
    instant), sinon l'ancien est d'abord mis de côté. there : ce que montrait la question. C'est ce qui est SORTI que l'on
    regarde avant de le supprimer : un autre, enregistré depuis, ou qu'un programme tient ouvert pour y écrire, tout est remis
    (_Changed, OSError). Et il ne porte jamais le nom de new, que l'appelant retire en cas d'échec : si le retour échouait
    aussi, c'est le document de quelqu'un qui partait (rapport de Codex). Il est alors gardé à côté, à la vue : rend un message."""
    old_is_dir, (folder, name) = fsinfo.is_real_folder(dst), os.path.split(dst)
    seen, held = there if there is not None else _seen(dst, {}), _Held(new)
    with contextlib.nullcontext(True) if old_is_dir else fsinfo.alone(dst) as free:
        if there is not None and (changed := _moved_on(there, True)):
            raise _Changed(dst, changed)
        inside = snapshot(dst) if old_is_dir else {}
        for key, state in inside.items():
            if free and state[0] == "fichier":
                with fsinfo.alone(dst + key) as free:
                    pass
        if not free:
            raise busy(dst)
        if fsinfo.is_gvfs(dst) and not old_is_dir and not fsinfo.is_real_folder(new) and not fsinfo.removes_first(dst):
            os.replace(new, dst)             # WebDAV, FTP : trois requêtes de plus par fichier ; il reste l'instant depuis le contrôle
            unfinished.forget(new)
            return ""
        ready, swapped = new, False          # le nouveau, puis l'ancien dès qu'ils sont échangés
        if _trust(dst) != "network" and not fsinfo.is_gvfs_device(dst):
            ready = unfinished.note(_tmp_name(folder, "ancien"), name, unfinished.WHOLE, sure=True)
            os.rename(new, ready)
        try:
            with contextlib.suppress(FileNotFoundError):
                swapped = ready != new and _exchange(ready, dst)
            out = ready
            if not swapped:
                out = unfinished.note(_tmp_name(folder, "ancien"), name, unfinished.WHOLE, sure=True)
                try:
                    _rename_new(dst, out)
                except FileNotFoundError:    # parti entre-temps
                    _rename_new(ready, dst)
                    unfinished.forget(new)
                    return ""
        except OSError as e:
            if ready != new:
                _rename_new(ready, new)
            raise OSError(e.errno, e.strerror, dst) from None        # sinon l'erreur citait le nom caché
        put, trouble, going = swapped, None, {}
        try:
            if not _came_out(out, seen):
                raise _Changed(dst, 1)
            if not swapped:
                _rename_new(ready, dst)
                put = True
            if old_is_dir:
                going = inside
                take_out(out, inside)
            else:
                with fsinfo.alone(out) as free:              # un programme attend peut-être de l'ouvrir, depuis tout à l'heure
                    if not free:
                        raise busy(dst)
                    if not swapped and not _came_out(out, seen):
                        raise _Changed(dst, 1)               # enregistré pendant que le nouveau prenait sa place
                    discard(out)
        except (OSError, _Changed) as e:
            trouble = e
        if trouble is None:
            unfinished.forget(out)
            unfinished.forget(new)
            return ""
        back = _put_back(out, dst, ready, new, held, put, going)
        kept = name if back else _beside(out, dst)
        if not put and ready != new and os.path.lexists(ready):
            _rename_new(ready, new)
        why_not = getattr(trouble, "strerror", None) or tr("Modifié depuis : laissé tel quel")
        # Traducteurs : l'ancien = le fichier ou le dossier qu'on voulait remplacer ; {0} = l'erreur
        message = tr("{0}. L'ancien est gardé dans le même dossier, sous le nom « {1} »").format(why_not, kept) if kept != name else ""
        if message and put and os.path.lexists(dst):
            return message                   # les deux sont là
        if isinstance(trouble, _Changed):
            trouble.kept = message
            raise trouble
        raise OSError(trouble.errno, message or trouble.strerror, dst)


def _put_back(out: str, dst: str, ready: str, new: str, held: _Held, put: bool, going: dict) -> bool:
    """L'ancien (out) revient en dst, et le nouveau, s'il y était déjà (put), sous le nom que lui donne l'appelant (new). Faux :
    il n'a pas pu, ou il n'est plus entier (going : ce qu'on avait commencé à en retirer)."""
    try:
        if going and not going.keys() <= snapshot(out).keys():
            return False                         # dossier à moitié retiré : le nouveau reste
        if not put:
            _rename_new(out, dst)
            return True
        try:
            if _trust(dst) != "network" and not fsinfo.is_gvfs_device(dst) and _exchange(out, dst):
                ready = out
            else:
                ready = unfinished.note(_tmp_name(os.path.dirname(dst), "copie"), os.path.basename(dst), unfinished.WHOLE)
                _rename_new(dst, ready)
                try:
                    _rename_new(out, dst)
                except OSError:
                    _rename_new(ready, dst)
                    raise
        except FileNotFoundError:                # emporté ailleurs à l'instant : la place est libre
            _rename_new(out, dst)
            return True
    except OSError:
        return False
    if held.like(ready):
        _rename_new(ready, new)
    else:
        _beside(ready, dst)                      # un troisième, arrivé entre les deux
    return True


def _beside(path: str, dst: str) -> str:
    """path, qui n'est pas à nous, sous un nom que l'on voit : celui de dst s'il est libre, sinon « nom (2) ». Rend ce nom."""
    folder, name = os.path.split(dst)
    for _attempt in range(5):
        with contextlib.suppress(FileExistsError):
            try:
                there = unique_name(folder, name, fsinfo.is_real_folder(path))
                _rename_new(path, os.path.join(folder, there))
                return there
            except FileExistsError:
                raise
            except OSError:
                break
    return os.path.basename(path)                # `unfinished` s'en souvient


def is_empty(folder: str) -> bool:
    try:
        return not os.listdir(folder)
    except OSError:
        return False


def _prune_moved(copier: "_Copier", src: str) -> list:
    """Après un déplacement par copie : retire de la source ce qui a été copié, et seulement ça.
    Les éléments ignorés (conflit « ignorer ») ou en erreur restent à la source avec leurs dossiers.
    Une question sur l'élément suivant peut rester ouverte longtemps après la copie : la source enregistrée
    depuis, ou dont la copie a disparu ou changé, reste aussi. Renvoie ces refus [(chemin, message)]."""
    copied, kept = copier.copied, []
    gone: dict = {}              # dossier -> éléments qui viennent d'en partir

    def announce(folder: str):
        """Dossier fusionné, sur le point d'être retiré : prévenir GVfs MAINTENANT de ce qui en est parti. Il ne
        retrouve plus un chemin dont le dossier parent a disparu : couleurs et emblèmes du contenu étaient perdus."""
        if copied[folder].folder is None:
            return
        for path in gone.get(folder, ()):
            c = copied[path]
            if c.folder is None and c.dst in copier.made and not c.told:
                folder_prefs.moved(path, c.dst)
                c.told = True

    def left(path: str):
        """path vient de partir : sa fiche dans l'historique, s'il en a une, suit sa copie."""
        c = copied[path]
        gone.setdefault(os.path.dirname(path), []).append(path)
        who = _known.get(c.ident) if c.ident else None
        if who is not None:
            retired(who) if c.folder is not None else renewed(who, c.dst)

    def remove(path: str):
        look = copied[path].src_state
        there = copier.arrived(path) if look is not None else None
        # l'original en dernier : relire la copie a pu prendre du temps
        with contextlib.nullcontext(True) if copier.unsure else fsinfo.alone(path) as free:
            if look is None or not same_state(path, look):
                kept.append((path, tr("Modifié depuis : laissé tel quel")))
            elif not there:
                kept.append((path, tr("Sa copie a changé ou disparu : original gardé")))
            elif not free:
                kept.append((path, busy().strerror))
            else:
                try:
                    if not copier.unsure:
                        os.remove(path)
                    elif not to_trash([path]):
                        return remove(path)
                except PermissionError as e:         # dossier en lecture seule : les autres partent quand même
                    kept.append((path, e.strerror or str(e)))
                else:
                    left(path)

    def to_trash(items: list) -> bool:
        """items : un élément, et tout ce qu'il contient. Pas de corbeille ici : l'opération attend elle-même, une fois ;
        faux, et tout est à regarder de nouveau."""
        if set_aside(copier.aside, items[0], {(c := copied[p]).dst: (p, c.src_state, c.seal) for p in items}):
            return True
        for path in copied if copier.gio_device else ():
            copier.arrived(path)                 # WebDAV : la date de chaque copie, qu'elle devra encore avoir après
        outwait(copier.job)
        copier.unsure, copier.outlived = False, True
        copier.lists.clear()
        return False

    def at_once(top: str) -> bool:
        """Un dossier dont tout a été copié, vers un nouveau : à la corbeille d'un bloc, pas fichier par fichier."""
        items, closed = [top], []
        for root, dirs, files in fsinfo.walk(top, onerror=closed.append) if copied.get(top) and not copied[top].folder else ():
            items += [os.path.join(root, n) for n in dirs + files]
        for p in items:
            c = copied.get(p)
            if closed or c is None or c.folder is not None or not (
                    fsinfo.is_real_folder(p) or c.src_state and copier.arrived(p) and same_state(p, c.src_state)):
                return False         # illisible, ignoré, en erreur, nouveau, enregistré depuis, fusionné : au cas par cas
        try:
            if not to_trash(items):
                return False
        except PermissionError:                  # il ne peut pas sortir de son dossier ; ce qu'il contient, peut-être
            return False
        for p in reversed(items):
            left(p)
        return True

    def rmdir(path: str):
        """Seulement s'il est vide : rien d'ignoré dedans, rien de nouveau."""
        # rien n'en est parti : aucun fichier n'a témoigné que sa copie est là
        if path not in gone and is_empty(path) and not copier.arrived(path):
            kept.append((path, tr("Sa copie a changé ou disparu : original gardé")))
            return
        try:
            announce(path)
            fsinfo.rmdir(path)
            left(path)
        except PermissionError as e:
            kept.append((path, e.strerror or str(e)))
        except OSError:
            pass
    try:
        if not fsinfo.is_real_folder(src):
            if src in copied and os.path.lexists(src):
                remove(src)
            return kept
        if copier.unsure and at_once(src):
            return kept
        for root, dirs, _files in fsinfo.walk(src) if copier.unsure else ():
            dirs[:] = [d for d in dirs if not (copier.unsure and at_once(os.path.join(root, d)))]
        for root, dirs, files in fsinfo.walk(src, topdown=False):
            for name in files:
                p = os.path.join(root, name)
                if p in copied:
                    remove(p)
            for name in dirs:
                p = os.path.join(root, name)
                if p in copied:
                    rmdir(p)
        if src in copied:
            rmdir(src)
    except (OSError, GLib.Error) as e:           # support parti, serveur muet : inutile d'essayer un par un
        # Traducteurs : « {0} : original gardé » : {0} est une erreur du système
        kept.append((src, tr("{0} : original gardé").format(why(e))))
    return kept


def _follow_copied(copier: "_Copier") -> tuple[list, list, list]:
    """Déplacement par copie : où est vraiment chaque élément parti. Renvoie (moved, tops) — moved : les
    correspondances à suivre (signets, étoiles, réglages), un élément n'y est que si celle de son dossier ne
    suffit pas (dossier resté, élément renommé) ; tops : les plus hauts éléments partis, à ramener par Ctrl+Z ;
    folders : dossiers sources retirés par une fusion (vides compris), à recréer par Ctrl+Z.
    Prévient aussi GVfs (couleur, emblèmes) ; dans une fusion, la destination garde ses réglages."""
    gone: dict = {}              # source partie -> (destination, réglages déjà emportés avec son dossier)
    moved, tops, merged = [], [], []
    for path, c in copier.copied.items():
        up = gone.get(os.path.dirname(path))
        if up is None and os.path.lexists(path):
            continue
        expected = os.path.join(up[0], os.path.basename(path)) if up else None
        if up is None:
            tops.append((path, c.dst))
        if c.dst != expected:
            moved.append((path, c.dst))
        carried = up is not None and up[1] and c.folder is None
        if c.folder is not None:                 # même dans un dossier créé à l'instant par un homonyme
            merged.append(path)
        elif carried:
            if c.dst != expected:
                folder_prefs.moved(expected, c.dst)
        elif c.dst in copier.made:
            if not c.told:
                folder_prefs.moved(path, c.dst)
            carried = True
        else:
            merged.append(path)
        gone[path] = (c.dst, carried)
    for path in reversed(merged):
        folder_prefs.removed(path)
    return moved, tops, [(copier.copied[p].folder, copier.copied[p].dst) for p in merged
                         if copier.copied[p].folder is not None]


def _remove(path: str):
    if fsinfo.is_real_folder(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _real_location(path: str) -> str:
    """Chemin réel du dossier parent + nom (le dernier élément n'est pas suivi : un lien reste un
    lien). Deux chemins égaux ici désignent le même élément, même vu à travers un lien symbolique."""
    path = os.path.abspath(path).rstrip("/") or "/"
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def _is_inside(child: str, parent: str) -> bool:
    child, parent = os.path.realpath(child), os.path.realpath(parent)
    if child == parent or child.startswith(parent.rstrip("/") + "/"):
        return True
    # même dossier vu par un autre chemin (montage « bind ») : realpath ne le voit pas, l'inode si.
    # Sans ça, déplacer ~/data/proj dans /mnt/vue/proj/dedans (/mnt/vue = ~/data) se recopiait sans fin.
    return any(_same_dir(parent, p) for p in _ancestors(child))


def _ancestors(path: str):
    while True:
        yield path
        up = os.path.dirname(path)
        if up == path:
            return
        path = up


def _same_dir(a: str, b: str) -> bool:
    """Même dossier (périphérique + inode). Pas sur FAT / NTFS par FUSE : inodes pas toujours stables."""
    try:
        sa, sb = os.stat(a), os.stat(b)
    except OSError:
        return False
    if (sa.st_dev, sa.st_ino) != (sb.st_dev, sb.st_ino) or not st.S_ISDIR(sa.st_mode):
        return False
    return fsinfo.fs_type(a) not in fsinfo.WINDOWS_LIKE


def _same_item(a: str, b: str) -> bool:
    """Même élément, vu par deux chemins : lien symbolique (`_real_location`) ou montage « bind » (inode)."""
    if _real_location(a) == _real_location(b):
        return True
    try:
        sa, sb = os.lstat(a), os.lstat(b)
    except OSError:
        return False
    if (sa.st_dev, sa.st_ino) != (sb.st_dev, sb.st_ino) or sa.st_nlink > 1 and not st.S_ISDIR(sa.st_mode):
        return False                 # lien dur : deux noms, deux éléments pour l'utilisateur
    return fsinfo.fs_type(a) not in fsinfo.WINDOWS_LIKE


def _move_same_disk(src: str, dst: str, dest_dir: str, name: str, copier: "_Copier", res: Result,
                    direct: list, to_copy: list):
    """Déplacement par simple renommage. Le renommage n'écrase jamais (_rename_new) : si le nom est
    pris entre la vérification et le renommage (autre déplacement lancé en même temps), le conflit
    est posé à nouveau au lieu de remplacer en silence l'élément arrivé entre-temps."""
    again = 0
    for _attempt in range(4):
        answer: tuple = ()
        if os.path.lexists(dst):
            if _same_item(dst, src):
                return
            src_is_dir = fsinfo.is_real_folder(src)
            dst_is_dir = fsinfo.is_real_folder(dst)
            try:
                answer = copier.decide(Conflict(src, dst, src_is_dir, dst_is_dir, True, again))
            except _Changed as e:
                again = e.args[1]
                continue
            except OSError as e:
                res.errors.append((src, e.strerror or str(e)))
                return
            if answer[0] == "skip":
                return
            if answer[0] == "rename":
                dst, answer = os.path.join(dest_dir, unique_name(dest_dir, name, src_is_dir)), ()
            elif answer[0] == "merge" and src_is_dir and dst_is_dir:
                to_copy.append((src, dst, answer))
                return
        try:
            if answer:
                dst = copier.move_onto(src, dst, answer[2])
            else:
                _rename_new(src, dst)
        except _Changed as e:                 # avant _Taken, dont elle est un cas : la question dit pourquoi elle revient
            again = e.args[1]                 # enregistré, échangé depuis la réponse : elle ne valait pas pour lui
            continue
        except (FileExistsError, _Taken):
            again = 0
            continue                          # pris à l'instant : on repose la question
        except OSError as e:
            if e.errno == errno.EXDEV:
                # même st_dev mais deux montages (bind, mergerfs) : copie puis suppression, comme GIO
                to_copy.append((src, dst, answer))
                return
            res.errors.append((src, e.strerror or str(e)))
            return
        folder_prefs.moved(src, dst)
        copier.put(src, dst)
        res.moved.append((src, dst))
        res.created.append(dst)
        direct.append((src, placed(dst, copier.homes)))
        return
    res.errors.append((src, os.strerror(errno.EEXIST)))     # nom refusé sans fin (voir _Copier.place)


class Leaving:
    """Éléments choisis, sur le point de partir (déplacés, jetés, supprimés) : où ils sont vraiment, et ce qu'on
    n'atteindra plus par le même chemin une fois qu'ils seront partis."""

    def __init__(self, paths: list):
        self._real: dict = {}            # dossier -> son chemin réel : rien n'a encore bougé, chacun n'est lu qu'une fois
        self._cut: dict = {}
        self.where = {self.real(p) for p in paths}

    def _folder(self, path: str) -> str:
        if path not in self._real:
            self._real[path] = os.path.realpath(path)
        return self._real[path]

    def real(self, path: str) -> str:
        """`_real_location`."""
        up, name = os.path.split(os.path.abspath(path).rstrip("/") or "/")
        return os.path.join(self._folder(up), name)

    def cut(self, folder: str, depth: int = 0) -> bool:
        """Atteindre ce dossier passe-t-il par un élément qui part : un lien choisi, ou rangé dans un dossier choisi,
        un dossier choisi traversé par la cible d'un autre lien ?"""
        if folder in ("/", "//", ""):
            return False
        if folder not in self._cut:
            up, name = os.path.split(folder)
            self._cut[folder] = False    # liens en boucle
            self._cut[folder] = self.cut(up, depth) or name not in ("", ".", "..") and (
                any(p in self.where for p in _ancestors(os.path.join(self._folder(up), name))) or
                depth < 40 and os.path.islink(folder) and self.cut(os.path.join(up, os.readlink(folder)), depth + 1))
        return self._cut[folder]

    def safe(self, path: str) -> str:
        """path, ou son vrai dossier s'il ne sera plus joignable autrement : parti le premier, le lien emportait le
        seul chemin connu, pour continuer comme pour annuler."""
        return self.real(path) if self.cut(os.path.dirname(os.path.abspath(path))) else path

    def within(self, path: str, folder: str) -> str:
        """Nom (casefold) du sous-dossier de folder, un chemin réel, où path est rangé ; "" s'il ne l'est pas."""
        up, loc = folder.rstrip("/") + "/", os.path.dirname(self.real(path))
        return loc[len(up):].split("/", 1)[0].casefold() if loc.startswith(up) else ""

    def tops(self, paths: list, stays: Callable[[str], bool] = lambda loc: False) -> list:
        """Une fois chacun, sans ceux dont un dossier parent est choisi aussi (résultats de recherche) : ils partent
        avec lui. Traités à part, ils n'existaient plus à leur tour, ou arrivaient en double sur un autre disque.
        stays(chemin réel) : ce dossier-là ne bougera pas, son contenu choisi est traité pour lui-même."""
        tops = {loc for loc in self.where if not stays(loc)}
        out = {}
        for p in paths:
            loc = self.real(p)
            if loc not in out and not any(up in tops for up in _ancestors(os.path.dirname(loc))):
                out[loc] = self.safe(p)
        return list(out.values())


def top_sources(paths: list) -> list:
    return Leaving(paths).tops(paths)


def transfer(job: Job, sources: list[str], dest_dir: str, ask: Asker, move: bool = False, ours: bool = False) -> Result:
    """Copie ou déplace des éléments dans dest_dir. ours : dossier caché à nous, montré une fois complet ; sur un
    partage de GVfs, GIO y envoie chaque fichier sous son vrai nom, trois fois plus vite."""
    res = Result("move" if move else "copy")
    if not os.path.isdir(dest_dir):
        raise ToolError(tr("Le dossier de destination n'existe pas : {0}").format(dest_dir))
    for s in sources:
        # un lien symbolique est copié / déplacé comme lien : le poser dans le dossier qu'il vise est permis
        if fsinfo.is_real_folder(s) and _is_inside(dest_dir, s):
            raise ToolError(tr("Impossible de copier « {0} » dans lui-même").format(os.path.basename(s)))
    here, going, asked = os.path.realpath(dest_dir), Leaving(sources), sources
    names = {p: os.path.basename(p.rstrip("/")).casefold() for p in asked}
    within = {p: going.within(p, here) for p in asked}
    # un élément choisi va peut-être remplacer un dossier d'arrivée d'où d'autres sortent : eux d'abord, et le dernier de
    # tous s'il en sort aussi (« Film.mkv/Film.mkv », avec ses sous-titres). Sinon ils partaient à la corbeille avec ce
    # dossier, ou leur chemin désignait déjà le contenu du nouveau, qui partait à leur place
    left, taken = set(within.values()), set(names.values())
    sources = sorted(asked, key=lambda p: (names[p] in left, within[p] not in taken))
    if move:
        if going.cut(os.path.abspath(dest_dir)):
            dest_dir = here              # déposé derrière un lien qui part aussi
        sources = going.tops(sources, stays=lambda loc: os.path.dirname(loc) == here)
        # choisi sous plusieurs noms (deux liens vers son dossier), ou pris par son vrai chemin : signets, réglages,
        # onglets le connaissent par ceux que montraient les fenêtres
        called: dict = {}
        for p in asked:
            called.setdefault(going.real(p), set()).add(p)
        aliases = {s: others for s in sources if (others := called[going.real(s)] - {s})}
    try:
        dest_dev = os.stat(dest_dir).st_dev
    except OSError as e:
        raise ToolError(e.strerror or str(e))
    direct = []                    # déplacements par simple renommage : (ancien, nouveau)
    copier = _Copier(job, ask, 0, 0, move)
    copier.gio_device = fsinfo.copies_by_gio(here) or ours and fsinfo.is_gvfs(here)
    homes: dict = {}
    origins = {s: vacant(s, homes) for s in sources} if move else {}

    def origin(s: str) -> str:
        """Place quittée par s, avec le dossier où le remettre : tel qu'avant l'opération, même vidé puis retiré."""
        if s in origins:
            return origins[s]
        out = s if isinstance(s, Place) else Place(s)
        up = copier.copied.get(os.path.dirname(s))
        if up is not None and up.folder is not None:
            out.home, out.merged = up.folder, True
        else:
            out.home = _home(s, homes)
        return out
    try:
        _transfer(job, sources, dest_dir, move, res, dest_dev, direct, copier)
        if ours and copier.gio_device:           # l'archive sera peut-être supprimée après
            copier.errors.extend(copier.lost_there())
        if ours:
            res.copies = {src: c.dst for src, c in copier.copied.items()}
    finally:
        parts, tops, folders = _follow_copied(copier) if move else ([], [], [])
        res.moved.extend(parts)
        if move:
            merged = {str(folder) for folder, _d in folders}
            for old, d in list(res.moved) if aliases else ():
                s = next((p for p in _ancestors(old) if p in aliases), None)
                if s and old not in merged:
                    res.moved.extend((p + old[len(s):], d) for p in aliases[s])
        folder_prefs.settle()
        # annulé en cours de route aussi : ce qui a été fait reste annulable (job.partial), sinon
        # Ctrl+Z défaisait l'opération D'AVANT (audit de novembre 2026)
        res.new_items = [d for _s, d in direct] + [d for _s, d in copier.roots]
        if move:
            for folder, _d in folders:
                if folder in origins:
                    folder.home = origins[folder].home
                else:
                    origin(folder)
            res.new_moves = folders + direct
            for s_, d in copier.roots:
                if not os.path.lexists(s_):
                    res.new_moves.append((s_, d))
                elif fsinfo.is_real_folder(s_):
                    # dossier en partie déplacé (un élément refusé est resté) : annuler doit ramener ce qui
                    # est parti, élément par élément — avant, l'annulation devenait celle d'une COPIE et
                    # mettait à la corbeille les seuls exemplaires des fichiers déplacés
                    res.new_moves.extend(t for t in tops if t[0].startswith(s_.rstrip("/") + "/"))
        res.new_moves = [(s if getattr(s, "folder", None) else origin(s), d) for s, d in res.new_moves]
        if way := copier.way_back():
            res.new_moves = [(s, placed(d, copier.homes)) for s, d in res.new_moves]
            for _s, d in res.new_moves:
                d.back = way
        if copier.replaced:
            uris = trashed_uris(job, copier.replaced + copier.twins, copier.since)
            # des homonymes déplacés ensemble au même endroit : posé, puis remplacé à son tour, le premier n'y est plus —
            # de la corbeille, il rentre directement chez lui
            came = {d.ident: s for s, d in res.new_moves if getattr(d, "ident", None) is not None}
            left_from = {str(s): s for s, _d in res.new_moves}       # clé, NAS : pas de fiche, on sait d'où il venait
            twins = set()
            for p, uri in zip(copier.replaced, uris):
                home = came.get(p.ident, p) if p.ident is not None else left_from.get(p.came, p)
                if home is not p:
                    home.ident, home.look, home.last = p.ident, p.look, p
                    twins.add(id(home))
                res.replaced.append((home, uri))
            res.new_moves = [(s, d) for s, d in res.new_moves if id(s) not in twins]
        res.errors.extend(copier.stopped + copier.errors)
        job.partial = res
    _raise_partial(res)
    return res


def _transfer(job: Job, sources: list, dest_dir: str, move: bool, res: Result, dest_dev: int, direct: list,
              copier: "_Copier"):
    # Déplacements sur le même disque : simples renommages, sans mesure préalable.
    to_copy = []
    there = dest_dir + "/"                                # clé, NAS atteints par un raccourci
    copier.windows, copier.fat = fsinfo.is_windows_like(there), fsinfo.is_fat(there)
    copier.nocase, copier.late = fsinfo.is_samba(there), fsinfo.answers_late(there)
    copier.modes = None if not move or fsinfo.keeps_rights(there) else {}
    copier.stream = not copier.gio_device and fsinfo.is_removable_or_slow(there)
    copier.doubt = move and fsinfo.may_lie(there)
    copier.unsure, copier.aside = move and fsinfo.unsure(there), res.aside
    copier.waits = any(map(fsinfo.is_gvfs, sources))
    copier.waiting = sources

    def ours(src: str) -> bool:
        """Est-ce encore l'élément choisi ? Une question sur un autre a pu rester ouverte longtemps."""
        try:
            check_ours(copier.chosen.get(src, src))
            return True
        except OSError as e:
            res.errors.append((src, e.strerror or str(e)))
            return False
    for src in sources:
        job.check_cancel()
        name = os.path.basename(src.rstrip("/"))
        if copier.windows:
            name = fsinfo.safe_name(name)
        dst = os.path.join(dest_dir, name)
        if move:
            if os.path.dirname(_real_location(src)) == os.path.realpath(dest_dir):
                continue                       # déjà là (éventuellement vu à travers un lien)
            if not ours(src):
                continue
            try:
                same = os.lstat(src).st_dev == dest_dev and not fsinfo.apart(src, there)
            except OSError as e:
                res.errors.append((src, e.strerror or str(e)))
                continue
            if same:
                _move_same_disk(src, dst, dest_dir, name, copier, res, direct, to_copy)
                continue
        else:
            if _real_location(dst) == _real_location(src):
                # coller au même endroit : « nom (copie) », comme Nautilus
                is_dir = fsinfo.is_real_folder(src)
                dst = os.path.join(dest_dir, unique_name(dest_dir, name, is_dir, copy_word=True))
        to_copy.append((src, dst, ()))

    if to_copy:
        total, files = measure(job, [s for s, _d, _m in to_copy])
        copier.total, copier.files = max(total, 1), files
        copier.started = time.monotonic()
        # déplacement : une source n'est retirée qu'une fois sa copie forcée sur le disque
        # (flush_to_disk). Par lots de 64 éléments : un syncfs par élément coûtait cher sur une
        # clé ou un disque lent quand on déplace des centaines de fichiers choisis un à un.
        pending: list = []

        def lied(bad: list):
            res.liar = _volume_name(there)
            copier.errors.extend((path, tr("Relue sur le support, sa copie n'est pas la même")) for path in bad)

        def settle():
            if not pending:
                return
            # Une erreur différée peut ne remonter qu'une fois. Ne pas rejouer ce lot
            # dans le finally si la synchronisation échoue.
            batch = pending.copy()
            pending.clear()
            unread = (dest_dir, tr("Annulé avant d'avoir tout vérifié : les originaux sont restés, avec leurs copies"))
            if copier.doubt and job.cancelled:
                copier.errors.append(unread)
                return
            if not copier.gio_device:        # par GIO, tout est déjà parti : rien dans le cache du noyau
                try:
                    flush_to_disk(batch[-1][1])
                except OSError:
                    # NAS plein : l'échec d'un AUTRE fichier, déjà dit, ressort ici. Les nôtres sont sur le support, un
                    # par un (`stream`) ; relancé, syncfs ne rend plus que ce qui les concerne
                    if not (copier.stream and copier.errors):
                        raise
                    flush_to_disk(batch[-1][1])
            copier.read_again()
            if copier.doubt and not copier.read_back():
                copier.errors.append(unread)
                return
            if bad := [path for path, c in copier.copied.items() if c.bad]:
                # il a menti une fois : aucun original ne part. Une fausse clé écrase aussi son propre sommaire, et même ce
                # qu'elle vient de bien rendre ne se retrouverait plus une fois rebranchée
                lied(bad)
                return
            fsinfo.look_again(listed=False)
            try:
                for s_, _final in batch:
                    copier.errors.extend(_prune_moved(copier, s_))
            except Cancelled:                    # pendant `outwait`
                copier.errors.append(unread)
        try:
            for src, dst, answer in to_copy:
                job.check_cancel()
                if not ours(src):
                    continue
                try:
                    final = copier.place(src, dst, answer=answer or ())
                except Cancelled:
                    if move:
                        copier.withdraw(src)
                    raise
                if final is None:
                    continue
                res.created.append(final)
                if move:
                    pending.append((src, final))
                    # téléphone, serveur : tout à la fin, un dossier n'est ainsi relu, et l'attente faite, qu'une fois
                    if len(pending) >= 64 and not (copier.gio_device or copier.doubt or copier.unsure):
                        settle()
        finally:
            settle()          # annulation, erreur : les éléments entièrement copiés sont bien déplacés
            find_aside(job, res)
        if not move and copier.copied:
            try:
                written(dest_dir, job)
                if fsinfo.may_lie(there):
                    job.progress(1.0, tr("Vérification du support…"))
                    if bad := copier.sound():
                        lied(bad)
            except OSError as e:
                if not copier.errors:            # sinon, l'échec déjà dit d'un fichier, qui ressort ici
                    copier.errors.append((dest_dir, why(e)))
        copier.tick(force=True)


def _raise_partial(res: Result):
    if res.errors and not res.created and not res.trashed:
        path, msg = res.errors[0]
        raise ToolError(f"{os.path.basename(path)} : {msg}",
                        "\n".join(f"{p} : {m}" for p, m in res.errors))


# ---------------------------------------------------------------------------
# Corbeille / suppression
# ---------------------------------------------------------------------------

def trash(job: Job, paths: list[str]) -> Result:
    res = Result("trash")
    paths = top_sources(paths)
    since = _trash_stamp()
    homes: dict = {}
    done = 0
    try:
        for p in paths:
            job.check_cancel()
            job.progress(done / len(paths), tr("Mise à la corbeille de « {0} »").format(os.path.basename(p)))
            try:
                place = placed(str(p), homes)   # lui, tel qu'il est maintenant, et le dossier où le remettre
                _to_trash(place)
                res.trashed.append(place)
            except GLib.Error as e:
                if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED):
                    res.no_trash.append(p)      # tmpfs, montage système… : l'interface propose de supprimer
                else:
                    res.errors.append((p, e.message))
            done += 1
    finally:
        res.left = paths[done:]
        res.trash_uris = {p: u for p, u in zip(res.trashed, trashed_uris(job, res.trashed, since)) if u}
        job.partial = res
    if not res.no_trash:
        _raise_partial(res)
    return res


def delete(job: Job, paths: list[str]) -> Result:
    """Suppression définitive. paths : ce que montrait la question (`Place`) ; ce qui a pris leur nom depuis reste. Regardés
    un par un, juste avant : tous d'abord, un NAS mettait des minutes à supprimer les premiers, et ce qu'un collègue
    enregistrait entre-temps sous le nom d'un des suivants partait aussi."""
    res = Result("delete")
    paths = top_sources(paths)
    total, files = measure(job, paths)
    done = 0
    homes: dict = {}
    for p in paths:
        job.check_cancel()
        fsinfo.look_again()                  # NFS : supprimer le précédent a pris du temps
        if not _ours(p, res, exact=True):
            continue
        try:
            place = placed(str(p), homes)
            if fsinfo.is_real_folder(p):
                for root, dirs, fnames in fsinfo.walk(p, topdown=False):
                    for f in fnames:
                        job.check_cancel()
                        os.remove(os.path.join(root, f))
                        done += 1
                        if done % 200 == 0:
                            job.progress(done / max(files, 1), tr("Suppression… {0} sur {1}").format(done, files))
                    for d in dirs:
                        fsinfo.rmdir(os.path.join(root, d))
                fsinfo.rmdir(p)
            else:
                os.remove(p)
                done += 1
            retired(getattr(place, "ident", None))
            folder_prefs.removed(p)
            res.created.append(p)
        except OSError as e:
            res.errors.append((p, e.strerror or str(e)))
    if res.errors and not res.created:
        path, msg = res.errors[0]
        raise ToolError(f"{os.path.basename(path)} : {msg}")
    return res


def trash_items(job: Job) -> list[Gio.File]:
    out = []
    try:
        en = Gio.File.new_for_uri("trash:///").enumerate_children(
            "standard::name,standard::target-uri,trash::deletion-date," + _TRASHED,
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        root = Gio.File.new_for_uri("trash:///")
        while True:
            info = en.next_file(None)
            if info is None:
                break
            out.append((info, root.get_child(info.get_name())))
    except GLib.Error:
        pass
    return out


def _in_trash(info: Optional[Gio.FileInfo], uri: str = "") -> tuple[str, str]:
    """Où cet élément de la corbeille est rangé sur le disque, et sa fiche (« » : pas dans une corbeille à nous)."""
    uri = info and info.get_attribute_string("standard::target-uri") or uri
    real = uri and Gio.File.new_for_uri(uri).get_path() or ""
    folder, name = os.path.split(real)
    note = os.path.join(os.path.dirname(folder), "info", name + ".trashinfo")
    return real, note if os.path.basename(folder) == "files" and os.path.isfile(note) else ""


def _label(info: Gio.FileInfo, uri: str) -> bytes:
    """Sa fiche : d'où il vient, et quand il a été jeté. Lue sur le disque : avec un dock, GVfs redit un moment l'ancienne d'un
    élément sorti de la corbeille, puis jeté de nouveau."""
    with contextlib.suppress(OSError), open(_in_trash(info, uri)[1], "rb") as f:
        return f.read()
    return b""


def _same_there(real: str, info: Gio.FileInfo) -> bool:
    """Faux : un autre, jeté depuis, a pris ce nom dans la corbeille."""
    return fsinfo.trust(real) != "firm" or os.lstat(real).st_ino == info.get_attribute_uint64("unix::inode")


def _unlink_trashed(info: Optional[Gio.FileInfo], seen: Optional[dict] = None) -> bool:
    """Un simple fichier sort directement, et pour de bon : GVfs relit la corbeille entière avant chacun, 4000 demandaient
    50 s (sans dock). Faux : un dossier, ou pas possible d'ici ; c'est à GVfs. Mais pas s'il est parti et qu'un autre, jeté
    depuis, a pris son nom : GVfs supprimait celui-là. seen : tel que `snapshot` vient de le voir, ou pas du tout (`take_out`)."""
    real, note = _in_trash(info)
    if not note and seen is None:
        return False
    if not note or not _same_there(real, info):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), real)
    if seen is not None:
        take_out(real, seen)
    else:
        try:
            if fsinfo.is_real_folder(real):
                return False
            os.remove(real)
        except OSError:
            return False
    with contextlib.suppress(OSError):
        os.remove(note)
    return True


def expunge(job: Job, items: list, check: Callable[[Gio.File], Optional[dict]] = lambda _f: None, status: str = "") -> list:
    """Supprime pour de bon ces éléments de la corbeille [(informations, Gio.File)], chacun d'un bloc : GVfs refuse qu'on
    touche à leur contenu. check : appelé pour chacun juste avant, il lève une erreur s'il ne doit pas partir, ou rend ce qu'il
    contient (`_unlink_trashed`). Rend ceux qui restent [(Gio.File, erreur)]. GVfs ne relit la corbeille que si sa date a
    changé : toutes les 4 ms au mieux (avant Linux 6.13), toutes les 2 s sur une clé. Il gardait un fantôme du dernier parti,
    et le même nom jeté de nouveau restait invisible (page Corbeille, Ctrl+Z) : à la fin, elle en reçoit une nouvelle."""
    folders, left = {os.path.dirname(_in_trash(info)[0]) for info, _f in items}, []
    try:
        for i, (info, f) in enumerate(items):
            job.check_cancel()
            if status:
                job.progress(i / len(items), status)
            try:
                if not _unlink_trashed(info, check(f)):
                    f.delete(None)
            except (OSError, GLib.Error) as e:
                left.append((f, e))
    finally:
        time.sleep(0.005)
        for folder in filter(None, folders):
            with contextlib.suppress(OSError):
                os.utime(folder)
            _look_again(folder)
        trashwatch.settle()
    return left


def empty_trash(job: Job) -> list:
    """Vide la corbeille. Rend ce qui n'a pas pu partir [(nom, message)]."""
    return [(f.get_basename(), why(e)) for f, e in expunge(job, trash_items(job), status=tr("Vidage de la corbeille…"))
            if _io_code(e) != Gio.IOErrorEnum.NOT_FOUND]


def set_aside(aside: list, path: str, copies: dict) -> bool:
    """L'original path, copié sur un serveur qui n'a peut-être encore rien écrit (`fsinfo.unsure`), va à la corbeille, d'où
    `let_go` le sortira. copies : {copie : (fichier, son état quand on l'a lu, celui de la copie quand on l'a posée)}. Faux :
    pas de corbeille ici (`outwait`)."""
    place = Place(path.rstrip("/"))              # sans la fiche de l'original : elle suit sa copie
    try:
        _to_trash(place)
    except GLib.Error as e:
        if any(e.matches(Gio.io_error_quark(), code) for code in NO_TRASH):
            return False
        raise PermissionError(errno.EACCES, why(e)) from None
    aside.append((place, copies))
    return True


def find_aside(job: Job, res: Result):
    """Où sont, dans la corbeille, les originaux que `set_aside` y a mis : en une lecture, à la fin."""
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(job.started))
    uris = trashed_uris(job, [place for place, _copies in res.aside], since)
    infos = {f.get_uri(): info for info, f in (trash_items(job) if res.aside else ())}
    res.aside[:] = [(place, uri, label, copies) for (place, copies), uri in zip(res.aside, uris)
                    if uri in infos and (label := _label(infos[uri], uri))]


def outwait(job: Job):
    """Pas de corbeille où garder les originaux (téléphone, autre NAS, disque plein) : c'est l'opération qui attend que le
    serveur ait tout écrit. « Annuler » : ils restent."""
    # Traducteurs : court, « ≈ 1 min 55 s restantes » suit. Le serveur (NAS) a tout reçu, mais pas encore tout écrit
    start, status = job.fraction, tr("Le serveur finit d'écrire")
    status += "\n" + tr("Les originaux attendent que tout soit sur son disque")
    for left in range(ASIDE_S, 0, -1):
        job.progress(1 - (1 - start) * left / ASIDE_S, status, left)
        if job._cancel.wait(1):
            raise Cancelled


def let_go(job: Job, aside: list) -> list:
    """`ASIDE_S` après un déplacement (`set_aside`) : les originaux dont le serveur a toujours les copies quittent la corbeille,
    ceux que Ctrl+Z a ramenés aussi. Rend les autres : ils y restent. Sorti de là entre-temps, même s'il y est revenu, un
    élément n'est plus à nous. Chacun part dès que ses copies sont relues, et regardé une dernière fois : quand on les relisait
    toutes d'abord, ce qu'un programme enregistrait entre-temps dans un original partait avec lui (rapport de Codex)."""
    infos, lists, silent = look_in_trash(uri for _place, uri, *_rest in aside), {}, None
    ours = {Gio.File.new_for_uri(uri): (place, uri, label, copies) for place, uri, label, copies in aside if uri in infos}

    def there(copy: str, now: Optional[tuple], origin: str, state: tuple, posed: tuple = ()) -> bool:
        """copy (now : son état) est-elle encore ce qu'était origin (state) ? posed : ce qu'elle était en la posant ; elle a
        changé de date depuis, tout son contenu est relu. Lève une erreur si le serveur ne répond plus."""
        if now is None or now[:2] != state[:2] or state[0] != "fichier":     # une autre taille, un autre genre
            return now is not None and now[:2] == state[:2]
        if _date(posed) in (None, _date(now)):
            return really_there(copy, origin, state[1])
        try:
            with Patience(ANSWER_S) as cancel:
                return same_bytes(_gio(copy), _gio(origin), cancel, state[1])
        except GLib.Error as e:
            if _io_code(e) in (*GONE, Gio.IOErrorEnum.CANCELLED):                # trop gros pour tout relire
                return False
            raise

    def ready(f: Gio.File) -> dict:
        """Cet original peut partir : ce qu'il contient, tel qu'on vient de le voir. Sinon, une erreur."""
        nonlocal silent
        place, uri, label, copies = ours[f]

        def still_ours():
            if _label(infos[uri], uri) != label:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), place)
        if silent:                                               # inutile de lui demander les autres, un par un
            raise silent
        still_ours()
        top = _in_trash(infos[uri], uri)[0]
        now, was = snapshot(top), {path[len(place):]: (look[1] if look else FOLDER, copy, path, posed)
                                   for copy, (path, look, posed) in copies.items()}
        # un fichier déposé dans ce dossier à l'instant où il partait, un autre enregistré depuis par un programme qui le tenait
        # ouvert n'ont pas de copie. Pas son ctime : le mettre à la corbeille l'a changé
        safe = now.keys() == was.keys() and all(now[key][:4] == state[:4] for key, (state, *_where) in was.items())
        try:
            seen = latest((copy for _state_, copy, *_rest in was.values()), lists) if safe else {}
            for key, (state, copy, path, posed) in was.items() if safe else ():
                if not there(copy, seen.get(copy), top + key, state, posed):     # ou Ctrl+Z l'a ramené chez lui
                    seen.pop(copy, None)
                    seen.update(latest([path], lists))
                    if not there(path, seen.get(path), top + key, state):
                        safe = False
                        break
            safe = safe and latest(seen, lists) == seen                 # retouchées pendant qu'on relisait les autres
        except (OSError, GLib.Error) as e:
            silent = e
            raise
        still_ours()
        if not safe or snapshot(top) != now:
            raise OSError(0, tr("Modifié depuis : laissé tel quel"))
        return now
    left = expunge(job, [(infos[uri], f) for f, (_place, uri, *_rest) in ours.items()], ready)
    return [ours[f][0] for f, e in left if _io_code(e) not in GONE]


def _date(state: tuple) -> Optional[int]:
    """La date d'un `_state` ou d'un `gio_state`, à la seconde. None : il ne la dit pas."""
    when = state[2] if len(state) > 2 else None
    return int(when) if isinstance(when, str) else when if when is None else when // 10**9


def really_there(copy, origin, size: int) -> bool:
    """La copie d'un fichier (chemins, ou Gio.File), de la même taille (size) d'après son serveur, en a-t-elle le début et la
    fin ? Lue pour de vrai là-bas : le courant coupé avant qu'elle soit sur le disque, elle est vide, ou pleine de zéros. Google
    Drive : l'original n'y est relu que s'il le faut. Lève une erreur si le serveur ne répond plus."""
    copy, origin = (_gio(f) if isinstance(f, str) else f for f in (copy, origin))
    try:
        with Patience(ANSWER_S) as cancel:
            seen = ends(copy, size, cancel)
            if not origin.is_native() and all(map(any, seen)):
                return True
            return all(one == two for one, two in zip(seen, ends(origin, size, cancel)))
    except GLib.Error as e:
        if _io_code(e) in (*GONE, Gio.IOErrorEnum.PERMISSION_DENIED, Gio.IOErrorEnum.IS_DIRECTORY):
            return False
        raise


def look_in_trash(uris) -> dict:
    """{URI trash:/// : ses informations} de ceux qui y sont encore. À lire en une fois, avant d'en sortir un seul : GVfs
    relit toute la corbeille à la première question qui suit un changement (3000 fichiers un par un : 40 s)."""
    out, uris = {}, set(uris)

    def look() -> bool:
        for uri in uris - out.keys():
            with contextlib.suppress(GLib.Error):
                out[uri] = Gio.File.new_for_uri(uri).query_info(_TRASHED + ",standard::target-uri",
                                                                Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        return len(out) == len(uris)
    trashwatch.insist(look)
    return out


def still_thrown(items: list) -> list:
    """Ceux de ces (place, URI trash:///) que la corbeille a toujours."""
    infos = look_in_trash(uri for _place, uri in items if uri)
    return [(place, uri) for place, uri in items if uri in infos and _same_trashed(infos[uri], place) is not False]


def _leave_trash(uri: str, info: Gio.FileInfo, target: str):
    """Sort un élément de la corbeille vers target, sans rien écraser. Directement sur le disque : par GVfs, ses réglages
    (couleur, emblèmes, tri d'un dossier et de ses sous-dossiers) y restaient."""
    real, note = _in_trash(info, uri)
    if note and not _same_there(real, info):
        raise OSError(0, tr("n'est plus dans la corbeille"))
    try:
        if not note:
            raise OSError(errno.ENOENT, os.strerror(errno.ENOENT))
        _rename_new(real, target)
        os.remove(note)
    except FileExistsError:
        raise
    except OSError:                          # autre disque, corbeille en lecture seule : GVfs sait faire, ou dit pourquoi
        if not os.path.lexists(target):
            Gio.File.new_for_uri(uri).move(Gio.File.new_for_path(target), Gio.FileCopyFlags.NOFOLLOW_SYMLINKS,
                                           None, None, None)
    if real:
        _look_again(os.path.dirname(real))
        folder_prefs.moved(real, target)


def restore_from_trash(job: Job, uris: list[str], partial_ok: bool = False, *, expected: Optional[dict[str, str]] = None,
                       settle: bool = True, infos: Optional[dict] = None) -> Result:
    """Remet des éléments de la corbeille à leur emplacement d'origine. expected (annulation) : URI -> l'élément que
    l'opération avait jeté ; c'est lui, et dans le dossier qu'il a quitté (`check_home`), ou rien. infos : voir
    `look_in_trash`."""
    res = job.partial = Result("restore")
    infos = look_in_trash(uris) if infos is None else infos
    res.left = [(expected[u] if expected else u, u) for u in reversed(uris)]
    try:
        while res.left:
            job.check_cancel()
            place, uri = res.left.pop()
            try:
                info = infos.get(uri)
                if info is None:
                    raise OSError(0, tr("n'est plus dans la corbeille"))
                orig = trash_orig_path(info)
                if expected is not None:
                    # Après suppression définitive, GVfs peut réattribuer trash:///nom à un homonyme.
                    sure = _same_trashed(info, place)
                    if sure is False or sure is None and orig not in _trash_names(place):
                        raise OSError(0, tr("n'est plus dans la corbeille"))
                    orig = str(place)
                    remake_home(place)
                if not orig:
                    raise GLib.Error(tr("Emplacement d'origine inconnu"))
                target = orig
                if os.path.lexists(target):
                    target = os.path.join(os.path.dirname(orig),
                                          unique_name(os.path.dirname(orig), os.path.basename(orig)))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _leave_trash(uri, info, target)
                res.created.append(placed(target))
            except (GLib.Error, OSError) as e:
                res.errors.append((place, getattr(e, "message", None) or getattr(e, "strerror", None) or str(e)))
    finally:
        res.left.reverse()
        if settle:
            trashwatch.settle()
            folder_prefs.settle()
    if not partial_ok:
        _raise_partial(res)
    return res


def restore_trashed_uris(job: Job, uris: dict, partial_ok: bool = False, **more) -> Result:
    """Annulation : remet ces éléments précis de la corbeille ({chemin d'origine : URI trash:///}) ;
    disparus entre-temps (corbeille vidée, supprimés depuis la page Corbeille), ou jamais vus (None) → une erreur
    claire au lieu de « 0 élément restauré ». settle=False : l'appelant s'en charge après le dernier."""
    expected = {u: o for o, u in uris.items() if u}
    res = restore_from_trash(job, list(expected), partial_ok=True, expected=expected, **more)
    res.errors += [(o, tr("n'est plus dans la corbeille")) for o, u in uris.items() if not u]
    if not partial_ok:
        _raise_partial(res)
    return res


def restore_trashed_paths(job: Job, originals: list[str]) -> Result:
    """Annulation d'une mise à la corbeille : retrouve les éléments par leur chemin d'origine."""
    return restore_trashed_uris(job, dict(zip(originals, trashed_uris(job, originals))))


# ---------------------------------------------------------------------------
# Création / renommage
# ---------------------------------------------------------------------------

def make_folder(folder: str, name: str) -> str:
    err = valid_name(name)
    if err:
        raise ToolError(err)
    path = os.path.join(folder, name)
    if os.path.lexists(path):
        raise ToolError(tr("« {0} » existe déjà").format(name))
    os.mkdir(path)
    return path


def make_file(folder: str, name: str, template: str = "") -> str:
    err = valid_name(name)
    if err:
        raise ToolError(err)
    path = os.path.join(folder, name)
    if os.path.lexists(path):
        raise ToolError(tr("« {0} » existe déjà").format(name))
    # création exclusive : un nom (ou un lien) apparu depuis la vérification ci-dessus n'est jamais écrit à travers ;
    # shutil.copyfile ouvrait la destination en « wb » et suivait le lien
    try:
        if template:
            with open(template, "rb") as src, open(path, "xb") as dst:
                dst.writelines(blocks(src))
        else:
            with open(path, "x"):
                pass
    except FileExistsError:
        raise ToolError(tr("« {0} » existe déjà").format(name)) from None
    return path


def _rename_case_only(src: str, dst: str):
    """Passer par un nom libre et rendre le nom initial si la deuxième étape échoue."""
    tmp = hidden(src, "casse", lent=True)
    _rename_new(src, tmp)
    try:
        _rename_new(tmp, dst)
    except OSError as error:
        try:
            _rename_new(tmp, src)
        except OSError as rollback:
            msg = tr("Impossible de rétablir le nom initial. Vérifier le chemin temporaire « {0} ».").format(tmp)
            raise OSError(f"{error.strerror or error}\n{msg}") from rollback
        raise


def rename(path: str, new_name: str) -> str:
    err = valid_name(new_name)
    if err:
        raise ToolError(err)
    folder, old = os.path.split(path)
    target = os.path.join(folder, new_name)
    if new_name == old:
        return target
    # on lit le dossier plutôt que de se fier à lexists() : selon le système de fichiers, la recherche
    # d'un nom tient compte de la casse ou pas (vfat utf8 : oui, mais création refusée quand même)
    names = os.listdir(folder or ".")
    folded = [n for n in names if n.casefold() == new_name.casefold() and n != old]
    if new_name in names or (folded and (fsinfo.is_windows_like((folder or ".") + "/") or os.path.lexists(target))):
        raise ToolError(tr("« {0} » existe déjà").format(new_name))
    if new_name.casefold() == old.casefold():
        # seule la casse change : en deux temps (sur FAT, NTFS… c'est le même nom pour le système)
        _rename_case_only(path, target)
        folder_prefs.moved(path, target)
        return target
    if not fsinfo.is_gvfs_device(target) and os.path.lexists(target) \
            and os.path.realpath(target) != os.path.realpath(path):
        raise ToolError(tr("« {0} » existe déjà").format(new_name))
    # le nom a pu être pris depuis les vérifications ci-dessus : _rename_new ne l'écrase jamais
    try:
        _rename_new(path, target)
    except FileExistsError:
        raise ToolError(tr("« {0} » existe déjà").format(new_name)) from None
    folder_prefs.moved(path, target)
    return target


def make_link(job: Job, sources: list[str], dest_dir: str) -> Result:
    res = Result("link")
    job.partial = res
    for s in sources:
        job.check_cancel()
        name = tr("Lien vers {0}").format(os.path.basename(s))
        dst = os.path.join(dest_dir, unique_name(dest_dir, name))
        try:
            _symlink(s, dst)
            res.created.append(dst)
        except OSError as e:
            res.errors.append((s, e.strerror or str(e)))
    _raise_partial(res)
    return res


def describe_result(res: Result) -> str:
    n = len(res.created) or len(res.trashed)
    if res.kind == "trash":
        return ntr("{0} élément mis à la corbeille", "{0} éléments mis à la corbeille", n).format(n)
    if res.kind == "delete":
        return ntr("{0} élément supprimé", "{0} éléments supprimés", n).format(n)
    if res.kind == "move" and (res.new_moves or not res.new_items):      # sinon, aucun original n'a pu partir
        if res.aside:
            # Traducteurs : déplacés vers un NAS, qui n'a peut-être pas encore tout écrit sur son disque
            return ntr("{0} élément déplacé ; son original attend deux minutes à la corbeille",
                       "{0} éléments déplacés ; leurs originaux attendent deux minutes à la corbeille", n).format(n)
        return ntr("{0} élément déplacé", "{0} éléments déplacés", n).format(n)
    if res.kind == "restore":
        return ntr("{0} élément restauré", "{0} éléments restaurés", n).format(n)
    if res.kind == "chmod":
        n = getattr(res, "count", 0)
        return ntr("Permissions de {0} élément changées", "Permissions de {0} éléments changées", n).format(n)
    if res.kind == "kept":
        n = getattr(res, "count", 0)
        if res.back:
            return ntr("{0} fichier remis comme avant", "{0} fichiers remis comme avant", n).format(n)
        return ntr("{0} fichier modifié de nouveau", "{0} fichiers modifiés de nouveau", n).format(n)
    if res.kind == "photo":
        n = getattr(res, "count", 0)
        return ntr("Métadonnées de {0} photo modifiées", "Métadonnées de {0} photos modifiées", n).format(n)
    if res.kind == "tags":
        n = getattr(res, "count", 0)
        return ntr("Étiquettes de {0} fichier modifiées", "Étiquettes de {0} fichiers modifiées", n).format(n)
    if res.kind == "image":
        n = len(res.created)
        return ntr("{0} image enregistrée", "{0} images enregistrées", n).format(n)
    if res.kind == "rename":
        n = len(res.moved)
        return ntr("{0} élément renommé", "{0} éléments renommés", n).format(n)
    if res.kind == "link":
        return ntr("{0} lien créé", "{0} liens créés", n).format(n)
    return ntr("{0} élément copié", "{0} éléments copiés", n).format(n)
