"""Contournement d'un bug de GVfs : au bout d'un moment (remontage, veille…), gvfsd-trash cesse de
voir les corbeilles des autres disques (.Trash-1000) ; les fichiers y sont bien, mais trash:/// ne
les montre plus. Relancer gvfsd-trash (GVfs le redémarre tout seul) les fait réapparaître.

À l'ouverture de la corbeille, on compte nous-mêmes les éléments des corbeilles (dossier personnel
et disques montés) ; si trash:/// en montre moins, on relance gvfsd-trash. Le jour où GVfs est
corrigé, les comptes sont égaux et rien ne se passe.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Callable, Optional

from . import fsinfo

# systèmes de fichiers sans corbeille, ou qu'un stat pourrait bloquer (réseau)
SKIP_TYPES = {"proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2", "securityfs", "pstore",
              "bpf", "tracefs", "debugfs", "mqueue", "hugetlbfs", "configfs", "fusectl", "autofs", "efivarfs",
              "binfmt_misc", "squashfs", "overlay", "nsfs", "ramfs", "rpc_pipefs", "nfs", "nfs4", "cifs", "smb3",
              "smbfs", "9p", "fuse.sshfs", "fuse.gvfsd-fuse", "fuse.portal", "fuse.rclone", "davfs"}
MIN_INTERVAL = 60.0          # jamais plus d'une relance par minute
_last_restart = float("-inf")   # jamais relancé : monotonic() vaut moins de 60 dans la 1re minute après le démarrage


def _count(folder: str) -> int:
    """Éléments de « files » qui ont leur fiche info/NOM.trashinfo (les orphelins, sans fiche, ne
    sont pas montrés par GVfs : ils fausseraient le compte)."""
    info = os.path.join(os.path.dirname(folder), "info")
    try:
        with os.scandir(folder) as it:
            names = [e.name for e in it]
        with os.scandir(info) as it:
            infos = {e.name for e in it}
    except OSError:
        return 0
    return sum(1 for n in names if n + ".trashinfo" in infos)


def _ignored() -> set[str]:
    """Disques dont GVfs ne montre pas la corbeille, exprès : montés à une place du système (/, /srv, /mnt lui-même),
    sous-volumes btrfs, « x-gvfs-notrash ». Comptés, GVfs passait pour en retard, et relancé pour rien chaque minute."""
    try:
        from gi.repository import Gio
        return {Gio.unix_mount_get_mount_path(m) for m in Gio.unix_mounts_get()[0]
                if Gio.unix_mount_is_system_internal(m) or "x-gvfs-notrash" in (Gio.unix_mount_get_options(m) or "")}
    except Exception:  # noqa: BLE001 — ces fonctions ont changé de nom dans GLib 2.84
        return set()


def trash_dirs(uid: int = -1) -> list[str]:
    """Dossiers « files » de toutes les corbeilles visibles : personnelle et disques montés."""
    uid = os.getuid() if uid < 0 else uid
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    out, ignored = [os.path.join(data, "Trash", "files")], _ignored()
    for point, kind in fsinfo.mounts():
        if kind in SKIP_TYPES or kind.startswith("fuse.gvfs") or point in ignored:
            continue
        for d in (os.path.join(point, f".Trash-{uid}", "files"), os.path.join(point, ".Trash", str(uid), "files")):
            if d not in out:
                out.append(d)
    return out


def expected_count() -> int:
    return sum(_count(d) for d in trash_dirs())


def restart_gvfs_trash() -> bool:
    """Relance gvfsd-trash (une fois par minute au plus). True si une relance a eu lieu."""
    global _last_restart
    now = time.monotonic()
    if now - _last_restart < MIN_INTERVAL:
        return False
    _last_restart = now
    try:
        subprocess.run(["pkill", "-u", str(os.getuid()), "-x", "gvfsd-trash"], capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def gvfs_count() -> Optional[int]:
    """Nombre d'éléments que GVfs annonce pour trash:/// (celui que lisent le dash, Nautilus…)."""
    try:
        from gi.repository import Gio
        info = Gio.File.new_for_uri("trash:///").query_info("trash::item-count", Gio.FileQueryInfoFlags.NONE, None)
        return info.get_attribute_uint32("trash::item-count")
    except Exception:  # noqa: BLE001 — GVfs absent, bus indisponible…
        return None


def settle():
    """Après avoir sorti ou supprimé des éléments de la corbeille : GVfs ne remarque leur départ qu'à sa prochaine
    lecture. Sans elle, le même nom jeté de nouveau restait invisible (page Corbeille, Ctrl+Z) tant que gvfsd-trash
    n'était pas relancé ; sauf si le dock surveille la corbeille."""
    gvfs_count()


def compare() -> tuple[int, bool]:
    """(éléments des corbeilles, GVfs en montre moins). Son compte est pris avant ET après le nôtre, deux fois plutôt
    qu'une : pendant qu'on y jette ou qu'on la vide, ils bougent tous, et le relancer à ce moment-là faisait échouer
    l'opération en cours (« Vider la corbeille » : un ou deux fichiers restaient, avec une erreur)."""
    seen = None
    for _i in range(2):
        before, n, after = gvfs_count(), expected_count(), gvfs_count()
        if None in (before, after) or max(before, after) >= n:
            return n, False
        if seen is None:
            seen = after
            time.sleep(0.3)
    return n, after == seen              # son compte bouge : il n'a rien perdu, il est en train de les apprendre


def count_and_sync() -> int:
    """Compte des corbeilles (le nôtre, juste même quand GVfs se trompe) ; si GVfs en annonce moins,
    gvfsd-trash est relancé (une fois par minute au plus) : le dash et Nautilus revoient les éléments
    des autres disques. À appeler dans un fil (stat des disques)."""
    n, blind = compare()
    if blind:
        restart_gvfs_trash()
    return n


def wake() -> bool:
    """GVfs montre moins d'éléments que les corbeilles n'en ont : relancé, et attendu (2 s au plus). False : il les
    montrait tous, ou il l'a déjà été depuis moins d'une minute."""
    n, blind = compare()
    if not blind or not restart_gvfs_trash():
        return False
    for _i in range(20):
        time.sleep(0.1)
        if (gvfs_count() or 0) >= n:
            break
    return True


def insist(look: Callable[[], bool]):
    """Cherche dans la corbeille (look : « tout y est ») ce qu'on vient d'y jeter ou d'y noter. Surveillée par un dock,
    GVfs n'apprend une arrivée que par inotify, jusqu'à 0,1 s après, plus sur une machine chargée ; sinon il la relit à
    chaque question, mais il lui arrive d'en perdre (fantôme, disque). Ctrl+Z disait « n'est plus dans la corbeille »."""
    for pause in (0.02, 0.05, 0.1, 0.2, 0.3):
        if look():
            return
        time.sleep(pause)
    if not look() and wake():
        look()


# -- corbeille d'un support qu'on démonte (comme Nautilus) -------------------------------------
def mount_trash_dirs(root: str, uid: int = -1) -> list[str]:
    """Corbeilles de l'utilisateur sur ce support : .Trash-UID et .Trash/UID (norme freedesktop)."""
    uid = os.getuid() if uid < 0 else uid
    out = []
    for d in (os.path.join(root, f".Trash-{uid}"), os.path.join(root, ".Trash", str(uid))):
        if os.path.isdir(d) and not os.path.islink(d):
            out.append(d)
    return out


def has_trash_files(root: str) -> bool:
    """Le support a-t-il des éléments dans sa corbeille ? (nautilus : has_trash_files)"""
    for d in mount_trash_dirs(root):
        for sub in ("files", "info"):
            try:
                with os.scandir(os.path.join(d, sub)) as it:
                    if any(True for _ in it):
                        return True
            except OSError:
                continue
    return False


def empty_mount_trash(root: str) -> list[tuple[str, str]]:
    """Vide la corbeille de ce support seulement (le contenu de files/, info/, expunged/ ; les
    dossiers restent). Aucun lien n'est suivi. Renvoie les erreurs (chemin, message)."""
    errors = []
    for d in mount_trash_dirs(root):
        for sub in ("files", "info", "expunged"):
            folder = os.path.join(d, sub)
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        shutil.rmtree(e.path)
                    else:
                        os.unlink(e.path)
                except OSError as err:
                    errors.append((e.path, err.strerror or str(err)))
    return errors
