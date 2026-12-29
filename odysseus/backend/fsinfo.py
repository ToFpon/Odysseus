"""Système de fichiers d'un chemin, d'après /proc/self/mountinfo (sans toucher au dossier visé).

Les supports amovibles (FAT, exFAT, NTFS) réservent des surprises : noms insensibles à la casse,
caractères interdits (: ? * " < > | \\), pas de liens symboliques, fichiers limités à 4 Go en FAT32.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import os
import re
import select
import signal
import stat
import struct
import threading
import time
import unicodedata
from typing import Callable, Optional

from gi.repository import Gio

# Types de systèmes de fichiers « à la Windows »
FAT = {"vfat", "msdos", "fuse.fusefat"}
WINDOWS_LIKE = FAT | {"exfat", "fuse.exfat", "ntfs", "ntfs3", "fuseblk"}   # fuseblk : ntfs-3g, exfat-fuse
FAT_MAX_FILE = 4 * 1024 ** 3 - 1
_INVALID = re.compile(r'[\\:*?"<>|\x00-\x1f]')


def _unescape(s: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


class _Mounts:
    """La table des montages, relue quand le noyau dit qu'elle a changé (poll), et chaque seconde au cas où. Reconnaître
    un élément la consulte une dizaine de fois : relue à chaque fois, c'était la moitié du temps d'un Ctrl+Z."""

    def __init__(self):
        self.lock, self.table, self.file, self.poll, self.read_at = threading.Lock(), [], None, select.poll(), 0.0

    def get(self) -> list[tuple[str, str]]:
        with self.lock:
            try:
                if self.file is None:
                    self.file = open("/proc/self/mountinfo", encoding="utf-8", errors="replace")
                    self.poll.register(self.file, select.POLLPRI)
                now = time.monotonic()
                if any(event & (select.POLLPRI | select.POLLERR) for _fd, event in self.poll.poll(0)) or \
                        not self.table or now - self.read_at > 1.0:
                    self.file.seek(0)
                    self.table, self.read_at = self.parse(self.file), now
            except OSError:
                pass
            return self.table

    @staticmethod
    def parse(lines) -> list[tuple[str, str]]:
        out = []
        for line in lines:
            left, _, right = line.partition(" - ")
            fields = left.split()
            if len(fields) >= 5 and right:
                out.append((_unescape(fields[4]), right.split()[0]))
        # même point de montage plusieurs fois (automontage systemd : « autofs » puis le cifs / nfs monté
        # par-dessus) : la DERNIÈRE ligne est celle du dessus de la pile, elle passe en premier — sinon un NAS
        # en x-systemd.automount n'était pas reconnu comme réseau (plus aucune protection : fenêtre figée
        # NAS éteint ; audit de novembre 2026)
        order = {id(m): i for i, m in enumerate(out)}
        out.sort(key=lambda m: (len(m[0]), order[id(m)]), reverse=True)
        return out


_mounts = _Mounts()


def mounts() -> list[tuple[str, str]]:
    """[(point de montage, type)], du plus long au plus court."""
    return _mounts.get()


_places: tuple = (None, {}, {})       # la table des montages, {point : type}, {dossier : ce que rend `place`}


def place(path: str) -> tuple[str, str, Optional[str]]:
    """(où est vraiment path, point de montage, type du support), raccourcis suivis : « ~/Vidéos/x » est sur le NAS, si
    « ~/Vidéos » y mène. Seul comptait le chemin écrit : par là, un NAS ou une clé passaient pour un disque ordinaire,
    sans aucune des précautions qu'ils demandent. path : cet élément, qui peut être un raccourci ; « path/ » : où il
    mène. On s'arrête à la porte d'un partage réseau : rien ne lui est demandé, il bloquerait s'il ne répond plus."""
    global _places
    table = mounts()
    if _places[0] is not table:                  # relue chaque seconde : ce qu'on a retenu ne dure pas plus
        _places = table, dict(reversed(table)), {}
    _table, points, known = _places
    hops = 0

    def find(path: str, follow: bool) -> tuple:
        nonlocal hops
        if follow and path in known:
            return known[path]
        folder, name = os.path.split(path)
        where, point, kind = find(folder, True) if name else ("/", "/", None)
        where = os.path.join(where, name)
        if where in points:
            point, kind = where, points[where]
        if not follow:
            return where, point, kind
        out = where, point, kind
        if kind not in NETWORK and hops < 40:    # 40 : comme le noyau, pour ceux qui tournent en rond
            try:
                target = os.path.join(os.path.dirname(where), os.readlink(where))
                hops += 1
                out = find(os.path.normpath(target), True)
            except FileNotFoundError:
                return out                       # pas retenu : un raccourci arrive peut-être sous ce nom
            except OSError:
                pass
        known[path] = out
        return out
    follow, path = path.endswith("/"), "/" + os.path.abspath(path).lstrip("/")
    known.pop(path, None)                        # lui, toujours regardé : seuls ses dossiers sont retenus
    return find(path, follow)


def fs_type(path: str) -> Optional[str]:
    """Type du système de fichiers où se trouve path (voir `place`), sans stat()."""
    return place(path)[2]


# Systèmes de fichiers réseau : un serveur qui ne répond plus (NAS éteint, Wi-Fi coupé) bloque tout
# appel système sur leurs chemins — stat, statvfs, inotify — de quelques secondes à plusieurs
# minutes. Jamais sur le fil principal (Nautilus se fige dans ce cas). gvfsd-fuse : les partages
# smb://, sftp://… de GVfs vus par leur chemin /run/user/UID/gvfs/…
NETWORK = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "9p", "afs", "ceph", "glusterfs", "davfs", "ncpfs",
           "fuse.sshfs", "fuse.gvfsd-fuse", "fuse.rclone", "fuse.s3fs", "fuse.curlftpfs", "fuse.glusterfs",
           "fuse.davfs2", "fuse.smbnetfs", "fuse.cryfs",
           # point d'automontage pas encore monté : y toucher (stat, isdir) déclenche le montage, qui peut
           # attendre le serveur jusqu'à son délai (90 s) — traité avec les mêmes précautions
           "autofs"}


# Montés par fstab : le noyau, ou sshfs, se souvient de ce que le serveur lui a dit
REMEMBERED = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "9p", "afs", "ceph", "fuse.sshfs"}
FORCE_SYNC, NOFOLLOW, BASIC = 0x2000, 0x100, 0x7ff       # statx
_statx, _asked = None, ("", 0.0)       # le dossier redemandé en dernier, et quand


def full_stat(path: str, flags: int, mask: int) -> Optional[ctypes.Array]:
    """struct statx : ce qu'os.stat ne sait ni donner ni demander. None : indisponible."""
    global _statx
    if _statx is None:
        try:
            _statx = ctypes.CDLL(None).statx
            _statx.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_char_p]
        except (OSError, AttributeError):
            _statx = False
    at_fdcwd, buf = -100, ctypes.create_string_buffer(256)
    return buf if _statx and _statx(at_fdcwd, os.fsencode(path), flags, mask, buf) == 0 else None


def ask_server(path: str) -> None:
    """À appeler avant tout contrôle « est-ce encore lui ? », « ce nom est-il libre ? ». Sur un NAS monté par fstab, le
    noyau y répond de mémoire : une seconde en SMB, jusqu'à une minute en NFS. Ce qu'un collègue venait d'enregistrer
    ou de ranger depuis un autre PC ne se voyait pas, et partait avec la réponse à « Remplacer ? ». Il redemande donc au
    serveur, pour ce fichier ; en NFS, pour tous ses dossiers aussi, une fois par rafale : un dossier y est désigné par un
    numéro, qu'il garde quand on le range ailleurs, et l'on vidait celui-là en croyant agir ici.
    NFS, un fichier : redemander ne suffit pas toujours. Rangé ailleurs par un collègue, un autre à sa place, puis ouvert
    d'ici, de mémoire : le noyau ouvre l'ancien, par son numéro ; et si le serveur le lui confie (`unentrusted`), il tient
    désormais ce nom pour garanti, quoi qu'on lui demande. On copiait l'ancien, on effaçait le nouveau. (Linux 6.19, et les
    noyaux d'Ubuntu depuis : commit 0f900f11002f.) Seule la lecture du dossier le détrompe. OSError : même pas elle."""
    global _asked
    where, point, kind = place(path)
    if kind not in REMEMBERED:
        return
    folder, now = os.path.dirname(where), time.monotonic()
    if not kind.startswith(("cifs", "smb")) and (folder != _asked[0] or now - _asked[1] > 0.1):
        _asked = folder, now
        for name in folder[len(point):].split("/"):
            point = os.path.join(point, name)
            full_stat(point, FORCE_SYNC, BASIC)
    if kind == "fuse.sshfs":                 # ses réponses durent vingt secondes ; ouvrir le fichier les renouvelle
        with contextlib.suppress(OSError):
            os.close(os.open(where, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW))
    seen, mode = full_stat(where, FORCE_SYNC | NOFOLLOW, BASIC), 28             # stx_mode
    if kind == "nfs4" and seen and stat.S_ISREG(struct.unpack_from("H", seen, mode)[0]):
        _check_name(folder, os.path.basename(where))


def look_again(listed: bool = True) -> None:
    """Nous venons d'ouvrir des fichiers, ou de laisser du temps à un collègue (question, outil) : fin de la rafale.
    listed : un dossier déjà lu sera relu aussi, s'il a changé depuis."""
    global _asked, _doubt
    _asked = "", 0.0
    if listed:
        _doubt = time.monotonic()


def delegates(kind: Optional[str]) -> bool:
    """NFS, depuis Linux 6.19 : le serveur confie des dossiers à ce PC (« directory delegations »)."""
    if kind == "nfs4":
        with contextlib.suppress(OSError), open("/sys/module/nfsv4/parameters/directory_delegations") as f:
            return f.read(1) == "Y"
    return False


def dull_dates(path: str) -> bool:
    """La date d'un dossier n'y dit pas ce que nous venons d'y faire : FAT la tient à 2 secondes près ; d'un dossier confié
    (`delegates`), le noyau garde celle d'avant, tant qu'un autre PC n'y touche pas."""
    kind = fs_type(path)
    return kind in WINDOWS_LIKE or delegates(kind)


def check_names(path: str) -> None:
    """À la réponse d'une question, là où un collègue a eu le temps d'agir. Redemande au serveur (`ask_server`) ; et d'un
    dossier confié (`delegates`), dont le noyau tient le NOM pour bon quoi qu'on exige de lui, même rangé ailleurs, un
    autre à sa place : on lui montrait celui-ci, et l'on vidait le premier. OSError : ce nom ne désigne plus celui que le
    noyau croit. Pas à chaque fichier : une copie demanderait deux fois plus au serveur.
    Le défaut de Linux, signalé : https://bugs.launchpad.net/bugs/2194227"""
    ask_server(path)
    where, point, kind = place(path)
    if delegates(kind):
        for name in filter(None, where[len(point):].split("/")):
            up, point = point, os.path.join(point, name)
            if point != where or is_real_folder(where):
                _check_name(up, name)


def rmdir(path: str, name: str = "", **at) -> None:
    """os.rmdir, pour tout dossier de l'utilisateur. En NFS, le serveur retire ce qui porte ce nom, FICHIER compris. Le
    noyau, qui répond de mémoire, y voyait encore le dossier : le document qu'un collègue venait de mettre à sa place était
    supprimé pour de bon. name, dir_fd : le même, vu de son dossier déjà ouvert."""
    where, _point, kind = place(path)
    if kind == "nfs4":
        up, last = os.path.split(where)
        full_stat(up, FORCE_SYNC, BASIC)
        full_stat(where, FORCE_SYNC | NOFOLLOW, BASIC)
        if delegates(kind):
            _check_name(up, last)
    os.rmdir(name or path, **at)


def unentrusted(path: str, flags: int, mode: int = 0o600) -> int:
    """os.open. En NFS, le serveur confie volontiers à ce PC le fichier qu'il ouvre (« délégation »), et le noyau en tient
    alors le nom et les dates pour siens. O_DIRECT, retiré aussitôt : rien n'est confié."""
    if fs_type(path) == "nfs4":
        try:
            fd = os.open(path, flags | os.O_DIRECT, mode)
            fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) & ~os.O_DIRECT)
            return fd
        except OSError as e:
            if e.errno != errno.EINVAL:
                raise
            if flags & os.O_CREAT:                   # un noyau qui n'en veut pas, le fichier déjà créé : copié sans lui
                with contextlib.suppress(OSError):
                    os.unlink(path)
    return os.open(path, flags, mode)


def reading(path: str):
    """open(path, "rb") pour un original, qui partira peut-être ensuite (`ask_server`)."""
    return open(path, "rb", opener=unentrusted)


def create(path: str, mode: int = 0o600) -> int:
    """Notre copie d'un fichier, ouverte en écriture ; elle recevra la date de l'original. En NFS (PC et serveur récents),
    une date ancienne restait sur ce PC, et le serveur l'oubliait : des photos copiées finissaient toutes à la date du
    jour. Avec cp -p et Nautilus aussi (`unentrusted`)."""
    return unentrusted(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)


@contextlib.contextmanager
def alone(path: str, name: str = "", **at):
    """« with alone(original) as free », le temps de le retirer. free : aucun programme d'ici ne l'a ouvert pour y écrire, et
    aucun ne le peut avant la fin (un « bail » du noyau, qui fait attendre les autres). Contrôlé puis retiré, un original
    emportait ce qu'on y enregistrait entre les deux, ou ensuite : téléchargement, enregistrement, machine virtuelle. Vrai
    aussi quand personne n'en sait rien. NAS, fichier d'un autre utilisateur : pas de bail, mais on regarde quand même
    (`_written_here`). name, dir_fd : voir `rmdir`."""
    fd, free = -1, True
    try:
        if trust(path) == "network":
            free = not _written_here(path, name, **at)
        else:
            try:
                fd = os.open(name or path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, **at)
                fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)       # un autre l'attend : dit par SIGIO, qui nous arrêterait
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
            except OSError as e:
                free = e.errno != errno.EAGAIN and not _written_here(path, name, **at)
        yield free
    finally:
        if fd >= 0:
            os.close(fd)


SOLE_S = 0.5


def sole(path: str, fd: int) -> Optional[int]:
    """fd : notre copie, que nous venons de créer. Le noyau nous dira si un programme l'ouvre aussi (un « bail » d'écriture, le
    même qu'`alone`) : ce qu'il y écrivait pendant l'envoi passait pour la copie, et l'original partait. Il attend alors que
    nous ayons fini, 45 secondes au plus. Rend le descripteur à garder ouvert pour cela ; None : ce support n'en a pas (NAS) ; -1 :
    un programme l'a déjà ouverte, et ne la lâche pas. Rien n'y est encore écrit : tout ce qu'il y a mis avant sera recouvert."""
    if trust(path) == "network":
        return None
    until = time.monotonic() + SOLE_S            # un antivirus la regarde passer : quelques millièmes
    while True:
        try:
            fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            return os.dup(fd)
        except OSError as e:
            if e.errno != errno.EAGAIN:
                return None
        if time.monotonic() > until:
            return -1
        time.sleep(0.005)


def shared(lease: int) -> bool:
    """Un programme a ouvert cette copie pour y écrire, ou attend de le faire (`sole`). Pour la lire : ce n'est rien. -1 : avant
    nous, on ne sait pas pour quoi faire."""
    return lease < 0 or fcntl.fcntl(lease, fcntl.F_GETLEASE) == fcntl.F_UNLCK


# quand, en combien de temps, {disque : numéros des fichiers ouverts en écriture}, {point de montage : disque}
_writers: tuple = (0.0, 0.0, {}, {})


def forget_writers():
    """Une question est restée ouverte : qui écrit où sera redemandé, même dans la rafale (`_written_here`)."""
    global _writers
    _writers = (0.0, 0.0, {}, {})


def _written_here(path: str, name: str = "", **at) -> bool:
    """Un programme de cette session a-t-il ce fichier ouvert pour y écrire, d'après /proc ? Pour un NAS, où le noyau n'accorde
    aucun bail : un téléchargement qu'on déplaçait de là vers ici continuait dans un fichier supprimé (idée de Codex). Un
    indice, pas une garantie : ni un autre PC, ni un autre utilisateur ne s'y voient, et tout relire prend parfois 0,2 s,
    donc une fois par rafale, et sans y passer plus d'un dixième du temps. Un oui, lui, est toujours revérifié : fermé depuis, un
    fichier a pu laisser son numéro à celui-ci. Rien n'est demandé au serveur, sauf si l'un de ses fichiers est ouvert ainsi."""
    global _writers
    while True:
        asked = time.monotonic()
        if fresh := asked - _writers[0] > 10 * _writers[1]:
            ours = _disks("self")
            found, disks = _open_for_writing(ours), {point: disk for disk, point in ours.values()}
            _writers = time.monotonic(), time.monotonic() - asked, found, disks
        _when, _took, found, disks = _writers
        disk = disks.get(mount_point(path))
        if not found or disk is not None and disk not in found:
            return False
        try:
            s = os.lstat(name or path, **at)
        except OSError:
            return False
        if s.st_ino not in found.get(f"{os.major(s.st_dev)}:{os.minor(s.st_dev)}", ()):
            return False
        if fresh:
            return True
        _writers = (0.0, 0.0, {}, {})


_SHARED = re.compile(rb"^\S+ .w.s \S+ (\w+):(\w+) (\d+)", re.M)


def _open_for_writing(ours: dict) -> dict:
    """{disque : numéros}, descripteurs ouverts en écriture et fichiers partagés en mémoire (mmap) : on peut refermer ceux-là,
    et y écrire encore (rapport de Codex). Le bail, lui, voit les deux."""
    found = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        disks = ours
        with contextlib.suppress(OSError):           # parti, ou à un autre utilisateur
            for fd in os.listdir(f"/proc/{pid}/fdinfo"):
                with contextlib.suppress(OSError, KeyError, ValueError):
                    with open(f"/proc/{pid}/fdinfo/{fd}", "rb") as f:
                        info = dict(line.split(b":", 1) for line in f.read(400).split(b"\n")[:4] if b":" in line)
                    if not int(info[b"flags"], 8) & os.O_ACCMODE:
                        continue
                    mount = info[b"mnt_id"].strip().decode()
                    if mount not in disks and disks is ours:         # un Flatpak a ses propres montages
                        disks = _disks(pid)
                    found.setdefault(disks[mount][0], set()).add(int(info[b"ino"]))
            with open(f"/proc/{pid}/maps", "rb") as f:
                for major, minor, number in _SHARED.findall(f.read()):
                    found.setdefault(f"{int(major, 16)}:{int(minor, 16)}", set()).add(int(number))
    return found


def _disks(pid: str) -> dict:
    """{numéro de montage : (disque, point de montage)}, tels que ce programme les voit."""
    with open(f"/proc/{pid}/mountinfo", encoding="utf-8", errors="replace") as f:
        return {fields[0]: (fields[2], _unescape(fields[4])) for fields in map(str.split, f) if len(fields) > 4}


_listed: dict = {}       # dossier d'un NAS -> (son état, lu quand, en combien de temps, son disque, {nom : numéro})
_doubt = 0.0             # ce qui a été lu avant ne suffit plus (`look_again`)


def _check_name(up: str, name: str) -> None:
    """Relire up remet le noyau d'accord avec le serveur ; OSError : même ainsi, il n'en démord pas."""
    try:
        if _named(up, name) or _named(up, name, again=True):
            return
    except OSError:
        return                   # absent, ou pas le droit de lister : comme avant
    raise OSError(errno.ESTALE, os.strerror(errno.ESTALE), os.path.join(up, name))


def _named(up: str, name: str, again: bool = False) -> bool:
    """L'élément que le noyau connaît sous ce nom est-il celui que le serveur y range ? Relu si up a changé, mais une fois
    par rafale, et sans y passer plus d'un dixième du temps ; un tiers après `look_again`, qu'un outil appelle pour chaque
    fichier : F8 dans dix mille fichiers d'un même dossier le relisait dix mille fois. again : même s'il paraît inchangé, sa
    date reste en retard sur ce que nous venons d'y faire nous-mêmes."""
    now, known = time.monotonic(), _listed.get(up)
    if again or known is None or now - known[1] > (3 * known[2] if known[1] < _doubt else 11 * known[2] + 0.1):
        s = os.stat(up)
        state, numbers = (s.st_ino, s.st_mtime_ns, s.st_ctime_ns), known and known[4]
        if again or known is None or known[0] != state:
            with os.scandir(up) as entries:
                numbers = {e.name: e.inode() for e in entries}
            if len(_listed) > 20 or sum(len(k[4]) for k in list(_listed.values())) > 50_000:
                _listed.clear()
        known = _listed[up] = state, now, time.monotonic() - now, s.st_dev, numbers
    here, number = os.lstat(os.path.join(up, name)), known[4].get(name)
    if number is None and name.startswith("."):      # le nôtre ; ou que le serveur cache exprès (« .zfs », « .snapshot »)
        return True
    if number is None:       # un serveur qui ne distingue ni les majuscules, ni les deux façons d'écrire un accent
        number = next((i for n, i in known[4].items() if _plain(n) == _plain(name)), None)
    return number == here.st_ino or here.st_dev != known[3]         # un autre partage est monté là


def _plain(name: str) -> str:
    return unicodedata.normalize("NFC", name.casefold())


def is_network(path: str) -> bool:
    """Chemin qui mène à un système de fichiers réseau (d'après mountinfo : aucun appel qui bloquerait)."""
    return bool(path) and "://" not in path and place(path + "/")[2] in NETWORK


def trust(path: str) -> str:
    """Ce que valent les métadonnées de ce support. « firm » : inode et dates sûrs. « loose » : FAT, NTFS, FUSE
    (inodes instables, dates arrondies). « network » : la taille même peut être en retard."""
    kind = fs_type(path)
    if kind in NETWORK:
        return "network"
    return "loose" if not kind or kind in WINDOWS_LIKE or kind.startswith("fuse") else "firm"


def identity(path: str, s: os.stat_result):
    """De quoi reconnaître plus tard le fichier de ce chemin : son inode, sur un disque ordinaire. Ailleurs, son vrai
    chemin : dès que le noyau l'a oublié (2 ou 3 secondes sous GVfs), le même fichier y prend un autre inode."""
    return (s.st_dev, s.st_ino) if trust(path + "/") == "firm" else os.path.realpath(path)


def exists(path: str) -> bool:
    """os.path.lexists, sauf qu'une erreur de lecture en est une : prise pour une absence, elle amputait une archive de ses
    volumes (rapport de Codex)."""
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def mount_point(path: str) -> str:
    """Point de montage qui contient path (sans stat) ; pour une URI, son service (« google-drive://moi@example.com »)."""
    return "/".join(path.split("/", 3)[:3]) if "://" in path else place(path)[1]


def volume_key(path: str) -> str:
    """Le « disque » d'un chemin, pour choisir entre déplacer et copier : son point de montage — sauf sous
    gvfsd-fuse (/run/user/UID/gvfs), UN montage pour TOUS les partages et appareils de GVfs : là, c'est le
    partage lui-même (« mtp:host=Pixel_7 », « smb-share:server=nas,share=photos »). Avant (audit 2026) : glisser
    des photos du téléphone vers le NAS les DÉPLAÇAIT (« même disque »), supprimées du téléphone."""
    if "://" in path:
        return mount_point(path)
    where, point, _kind = place(path)
    rest = where[len(point.rstrip("/")) + 1:]
    if os.path.basename(point.rstrip("/")) == "gvfs" and rest:
        return point.rstrip("/") + "/" + rest.split("/", 1)[0]
    return point


def apart(a: str, b: str) -> bool:
    """Deux partages, un téléphone et un NAS : un seul « disque » pour le noyau (st_dev de gvfsd-fuse). Renommer un fichier de
    l'un à l'autre, GVfs le fait en copiant, puis en supprimant aussitôt l'original : sans rien vérifier ni attendre, sans
    avancement ni « Annuler »."""
    return is_gvfs(b) and volume_key(a) != volume_key(b)


_stalled: dict[str, threading.Thread] = {}     # point de montage → fil resté bloqué dessus


def bounded(fn: Callable, path: str, *args, timeout: float = 0.3, default=None):
    """fn(path, *args) ; `default` en cas d'erreur. Sur un partage réseau, même au bout d'un raccourci : dans un fil,
    attendu au plus `timeout` secondes, sinon `default` (le fil reste bloqué dans le noyau tant que le serveur ne répond
    pas, sans retenir l'appelant). Tant que ce fil n'est pas revenu, le montage est tenu pour muet : les appels suivants
    dessus rendent `default` sans attendre (ouvrir un dossier en enchaînait quatre, 1,2 s figées)."""
    if "://" not in path and not is_network(path):
        try:
            return fn(path, *args)
        except OSError:
            return default
    point = mount_point(path if "://" in path else path + "/")
    stuck = _stalled.get(point)
    if stuck is not None:
        if stuck.is_alive():
            return default
        _stalled.pop(point, None)
    box = []

    def run():
        try:
            box.append(fn(path, *args))
        except OSError:
            pass                  # erreur du serveur (déconnecté…) : `default`, sans trace dans la console
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if box:
        return box[0]
    if t.is_alive():
        _stalled[point] = t
    return default


def is_folder(path: str) -> bool:
    """os.path.isdir, sans attendre un NAS éteint : muet, il est supposé présent, la lecture (dans un fil) le dira."""
    return bounded(os.path.isdir, path, default=True)


def shows_folder(entry: os.DirEntry) -> bool:
    """entry.is_dir(), de même : un seul raccourci vers un NAS éteint retenait la lecture de tout le dossier."""
    return entry.is_dir(follow_symlinks=False) or entry.is_symlink() and is_folder(entry.path)


def is_real_folder(path: str) -> bool:
    """Un dossier, pas un raccourci vers un dossier ; où mène celui-ci n'est pas demandé."""
    with contextlib.suppress(OSError):
        return stat.S_ISDIR(os.lstat(path).st_mode)
    return False


def walk(top: str, topdown: bool = True, onerror: Optional[Callable] = None):
    """os.walk, où un raccourci est toujours un fichier. os.walk demande à chacun s'il mène à un dossier : la recherche,
    la copie n'en finissaient plus dès qu'un seul menait à un NAS éteint."""
    todo: list = [(top, None)]
    while todo:
        folder, found = todo.pop()
        if found is not None:                      # topdown=False : tout son contenu est passé
            yield folder, *found
            continue
        if folder != top and os.path.islink(folder):      # échangé contre un raccourci depuis : os.walk s'en garde aussi
            continue
        found = dirs, files = [], []
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    (dirs if e.is_dir(follow_symlinks=False) else files).append(e.name)
        except OSError as e:
            if onerror is not None:
                onerror(e)
            continue
        if topdown:
            yield folder, dirs, files              # comme os.walk : ce qu'on retire de dirs n'est pas parcouru
        else:
            todo.append((folder, found))
        todo += [(os.path.join(folder, name), None) for name in reversed(dirs)]


def tree(top: str) -> tuple[list, list]:
    """(dossiers, tout le reste) de top, lui compris, pour dire plus tard « rien n'a changé ». Un dossier illisible est une erreur :
    oublié de l'inventaire, il pouvait se vider sans que personne le voie, et l'archive partait (rapport de Codex)."""
    if not stat.S_ISDIR(os.lstat(top).st_mode):
        return [], [top]

    def unreadable(e):
        raise e
    folders, files, due = [], [], {top}
    for root, dirs, names in walk(top, onerror=unreadable):
        folders.append(root)
        due.update(os.path.join(root, name) for name in dirs)
        files += [os.path.join(root, name) for name in names]
    if lost := due.difference(folders):              # échangé contre un raccourci pendant ce temps
        raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), min(lost))
    return folders, files


GVFS_DEVICES = ("mtp:", "gphoto2:", "afc:")     # téléphones (MTP), appareils photo (PTP), iPhone


# WebDAV (Nextcloud, Murena… par les comptes en ligne de GNOME) : par FUSE, chaque vérification d'un nom
# est une requête PROPFIND et le nom caché un PUT + MOVE ; GIO envoie un PUT, comme Nautilus
GVFS_GIO_COPY = GVFS_DEVICES + ("dav:", "davs:")


def _gvfs_share(path: str, prefixes: tuple) -> bool:
    if not path or "://" in path:
        return False
    where, point, kind = place(path)
    return kind == "fuse.gvfsd-fuse" and where != point and where[len(point) + 1:].startswith(prefixes)


def is_gvfs(path: str) -> bool:
    """Partage ou appareil vu par le chemin FUSE de GVfs : NAS, WebDAV, SFTP, téléphone…"""
    return _gvfs_share(path, ("",))


def unsure(path: str) -> bool:
    """Serveur ouvert par la barre latérale (GVfs : smb://, sftp://, ftp://…). Il garde jusqu'à une minute en mémoire ce qu'on
    lui envoie, et rien ne peut lui demander de le mettre sur son disque : ni GVfs, ni les bibliothèques qu'il emploie.
    Courant coupé là-bas dans la minute, il n'en reste rien."""
    if "://" in path:
        return path.partition(":")[0] in ("smb", "sftp", "ftp", "ftps", "dav", "davs", "afp", "nfs")
    return is_gvfs(path) and not is_gvfs_device(path) and not is_gio_only(path)


def answers_late(path: str) -> bool:
    """Partage de GVfs qui n'accepte ou ne refuse un fichier qu'à la fin de l'envoi (WebDAV, FTP, téléphone…). Le chemin
    FUSE n'en dit rien : disque plein ou quota atteint, une copie tronquée ou absente était « réussie ». SMB et SFTP
    répondent à chaque écriture."""
    return is_gvfs(path) and not _gvfs_share(path, ("smb-share:", "sftp:"))


def is_samba(path: str) -> bool:
    """Partage Windows (SMB), monté par le noyau (fstab) ou vu par GVfs."""
    return fs_type(path) in ("cifs", "smb3") or _gvfs_share(path, ("smb-share:",))


def is_mounted_samba(path: str) -> bool:
    """NAS Windows (SMB) monté par le noyau : fstab. Pas les smb:// de GVfs."""
    return fs_type(path) in ("cifs", "smb3")


def late_names(path: str) -> bool:
    """NAS dont le serveur garde un moment en mémoire les noms qu'on y donne, et à qui le noyau ne demande jamais de les mettre
    sur son disque (`fileops.keep_names` s'en charge). NFS, lui, ne répond qu'une fois que c'est fait."""
    return fs_type(path) in ("cifs", "smb3", "fuse.sshfs")


def connections() -> str:
    """Change quand le noyau a refait une connexion avec un NAS (SMB). Le serveur a peut-être redémarré, et perdu ce qu'il
    n'avait pas encore mis sur son disque : le noyau reprend où il en était, et ne le dit à personne. Sans NAS monté : ""."""
    if any(kind in ("cifs", "smb3") for _point, kind in mounts()):
        with contextlib.suppress(OSError), open("/proc/fs/cifs/Stats", encoding="ascii", errors="replace") as f:
            return "".join(line for line in f if "reconnects" in line)
    return ""


def keeps_rights(path: str) -> bool:
    """Les droits des fichiers y sont-ils gardés ? Clé (FAT, exFAT, NTFS), NAS Windows, partage de GVfs : tous pareils."""
    return not (is_windows_like(path) or is_samba(path) or is_gvfs(path))


def fsync(path: str):
    """Ce fichier que nous venons d'écrire, sur son disque. NAS Windows (SMB) : ouvert en ÉCRITURE, sinon le noyau répond
    « c'est fait » sans rien demander au serveur (`cifs_strict_fsync`) : courant coupé là-bas, il n'en restait rien."""
    if there := is_mounted_samba(os.path.dirname(path) + "/"):
        ask_server(path)         # le noyau croit encore la date et les droits d'il y a une seconde
    s = os.lstat(path)
    if closed := there and not s.st_mode & stat.S_IWUSR:
        chmod(path, s.st_mode | stat.S_IWUSR)
    try:
        fd = os.open(path, (os.O_WRONLY if there else os.O_RDONLY) | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if closed:
            chmod(path, s.st_mode)
    if there:
        keep_date(path, s)


def chmod(path: str, mode: int):
    """Les droits d'un fichier à nous. NAS Windows : le noyau ne transmet rien s'il croit qu'ils y sont déjà, et ce qu'il
    croit date d'une seconde : rouvert en écriture juste après avoir été protégé, il restait protégé, sans une erreur."""
    ask_server(path)
    os.chmod(path, stat.S_IMODE(mode))


def keep_date(path: str, s: os.stat_result):
    """Sa date, donnée EN DERNIER. Un fichier que l'on vient d'écrire sur un NAS Windows la perdait, et prenait celle du jour,
    quand la lecture seule était posée après elle (tout document protégé copié là-bas, avec shutil.copy2 aussi), ou quand le
    serveur était prié de le mettre sur son disque."""
    os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))


def removes_first(path: str) -> bool:
    """Partage où « remplacer » se fait en DEUX temps : la bibliothèque de Samba (SMB), GVfs lui-même (SFTP, AFP) y
    suppriment l'ancien fichier, puis renomment le nouveau ; le noyau aussi (NAS monté par fstab, cifs_rename2), dès que
    le serveur refuse. Connexion coupée entre les deux, fichier ouvert sur un autre PC : le renommage échoue, et
    l'ancien est perdu. Ailleurs (WebDAV, FTP, NFS, disque), c'est d'un bloc."""
    return is_samba(path) or _gvfs_share(path, ("sftp:", "afp-volume:"))


def is_gvfs_device(path: str) -> bool:
    """Téléphone / appareil photo vu par le chemin FUSE de GVfs (/run/user/UID/gvfs/mtp:host=…/…).
    Leur protocole n'a ni écriture partielle fiable ni renommage (le MTP des recovery TWRP / OrangeFox
    répond « Erreur d'entrée/sortie » au renommage d'un nom caché) : on y copie par GIO, d'un coup."""
    return _gvfs_share(path, GVFS_DEVICES)


def copies_by_gio(path: str) -> bool:
    """Destination où l'on copie par GIO sous le vrai nom : appareils de GVfs et partages WebDAV. Sur
    WebDAV, 20 petits fichiers à 30 ms de latence : 19 s par FUSE, 3 s par GIO (banc wsgidav + gvfsd-fuse)."""
    return _gvfs_share(path, GVFS_GIO_COPY)


GIO_ONLY = ("google-drive:", "onedrive:")      # nommés par identifiants (« 0ALd6LEox2… »)
GIO_ONLY_SCHEMES = ("google-drive", "onedrive")


def is_gio_only(path: str) -> bool:
    """Google Drive / OneDrive vus par le chemin FUSE de GVfs : les noms y sont les identifiants du
    service (« 0ALd6LEox2-EBUk9PVA », « GVfsSharedWithMe »), et chaque stat interroge le service — la
    lecture n'en finissait pas. Comme Nautilus, on les parcourt par GIO (google-drive://…), qui donne
    les vrais noms (standard::display-name)."""
    return _gvfs_share(path, GIO_ONLY)


def is_gio_only_uri(uri: str) -> bool:
    return uri.split(":", 1)[0] in GIO_ONLY_SCHEMES if "://" in uri else False


def by_uri(path: str) -> str:
    """Ce chemin (ou cette URI), tel quel. Google Drive / OneDrive : l'URI, leur chemin FUSE n'a que des identifiants
    (« 1AbC… ») — copié par lui, chaque élément prenait son identifiant pour nom, un couper-coller supprimait les
    originaux, et tout envoi échouait (« copie incomplète »). Un raccourci vers Drive reste un raccourci : le déplacer
    n'emporte pas ce qui est là-bas (« path/ » : où il mène)."""
    return Gio.File.new_for_path(place(path)[0]).get_uri() if is_gio_only(path) else path


def location(f: Gio.File) -> Optional[str]:
    """Emplacement d'un fichier : son chemin, ou son URI s'il n'en a pas (voir `by_uri`)."""
    uri, path = f.get_uri(), f.get_path()
    if path and not is_gio_only_uri(uri):
        return by_uri(path)
    return uri if "://" in uri else None


def is_removable_or_slow(path: str) -> bool:
    """Clé USB, disque externe, carte SD, partage réseau : écrire au rythme du support (voir
    fileops._Copier.stream), sinon le noyau avale des centaines de Mo en cache — barre à 96 % d'un coup,
    puis bloquée, annulation sans effet."""
    where, _point, kind = place(path)
    return where.startswith(("/media/", "/run/media/")) or kind in WINDOWS_LIKE or kind in NETWORK


def may_lie(path: str) -> bool:
    """Clé USB, carte SD, disque branché en USB. Il en est de faux, vendus pour 64 Go qui en tiennent 8 (le reste est jeté, ou
    réécrit par-dessus le début), et d'usés : tous répondent « écrit ». Un disque interne est cru sur parole, comme le
    système qui tourne dessus ; un NAS aussi : relu, c'est sa mémoire qui répondrait. Et un disque NTFS ouvert par ntfs-3g,
    c'est encore la nôtre (essayé : « identique », et tout perdu) ; ntfs3, le pilote du noyau, relit pour de vrai."""
    _where, point, kind = place(path)
    source = ""
    if kind not in NETWORK and not kind.startswith("fuse"):
        with contextlib.suppress(OSError), open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            for left, _, right in (line.partition(" - ") for line in f):
                if _unescape(left.split()[4]) == point:
                    source = _unescape(right.split()[1])         # le dernier monté là est au-dessus
    try:
        number = os.stat(source).st_rdev if source.startswith("/dev/") else 0
    except OSError:
        return False
    return bool(number) and _plugged_in(f"/sys/dev/block/{os.major(number)}:{os.minor(number)}")


def _plugged_in(block: str) -> bool:
    here = os.path.realpath(block)
    if card := re.match(r"(.+/mmc\d+:\w+)/block/", here):       # lecteur de cartes ; « MMC » : le disque d'un petit portable
        with contextlib.suppress(OSError), open(card[1] + "/type", encoding="ascii") as f:
            return f.read().strip() == "SD"
    if "/usb" in here:
        return True
    with contextlib.suppress(OSError):                           # clé chiffrée : ce qu'il y a dessous
        return any(_plugged_in(f"{here}/slaves/{name}") for name in os.listdir(here + "/slaves"))
    return False


def straight(path: str) -> int:
    """path, ouvert en lecture sans passer par la mémoire du PC : c'est le support qui répond. Là où cela ne se fait pas, le
    noyau est au moins prié d'oublier ce qu'il en a retenu. Dès l'ouverture : posé après, SMB refuse ensuite de lire."""
    try:
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECT)
    except OSError as e:
        if e.errno != errno.EINVAL:
            raise
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with contextlib.suppress(OSError):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    return fd


def is_windows_like(path: str) -> bool:
    return fs_type(path) in WINDOWS_LIKE


def is_fat(path: str) -> bool:
    return fs_type(path) in FAT


def safe_name(name: str) -> str:
    """Nom accepté par FAT / exFAT / NTFS : caractères interdits remplacés par « _ », points et
    espaces finaux retirés (Windows les ignore et deux noms finiraient par se confondre), comme
    Nautilus."""
    out = _INVALID.sub("_", name).rstrip(" .")
    return out or "_"
