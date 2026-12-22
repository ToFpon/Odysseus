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
from typing import Optional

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


def trash_dirs(uid: int = -1) -> list[str]:
    """Dossiers « files » de toutes les corbeilles visibles : personnelle et disques montés."""
    uid = os.getuid() if uid < 0 else uid
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    out = [os.path.join(data, "Trash", "files")]
    for point, kind in fsinfo.mounts():
        if kind in SKIP_TYPES or kind.startswith("fuse.gvfs"):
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


def count_and_sync() -> int:
    """Compte des corbeilles (le nôtre, juste même quand GVfs se trompe) ; si GVfs en annonce moins,
    gvfsd-trash est relancé (une fois par minute au plus) : le dash et Nautilus revoient les éléments
    des autres disques. À appeler dans un fil (stat des disques)."""
    n = expected_count()
    if n:
        shown = gvfs_count()
        if shown is not None and shown < n:
            restart_gvfs_trash()
    return n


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
