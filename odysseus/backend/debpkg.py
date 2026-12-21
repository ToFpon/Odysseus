"""Paquets .deb (reprise de Deb Installer) : informations, dépendances à installer, installation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Optional


@dataclass
class DebInfo:
    name: str
    version: str = ""
    arch: str = ""
    description: str = ""
    maintainer: str = ""
    size: str = ""
    installed: str = ""     # version déjà installée


def info(path: str) -> DebInfo:
    fields = {}
    try:
        out = subprocess.run(["dpkg-deb", "-f", path, "Package", "Version", "Architecture", "Description",
                              "Maintainer", "Installed-Size"], capture_output=True, text=True,
                             errors="replace", timeout=15).stdout
        key = None
        for line in out.splitlines():
            if line.startswith(" ") and key:
                t = line.strip()
                fields[key] += "\n" + ("" if t == "." else t)
            elif ":" in line:
                key, _, v = line.partition(":")
                fields[key.strip()] = v.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    d = DebInfo(fields.get("Package") or os.path.basename(path), fields.get("Version", ""),
                fields.get("Architecture", ""), fields.get("Description", ""), fields.get("Maintainer", ""),
                fields.get("Installed-Size", ""))
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f=${Status}|${Version}", d.name], capture_output=True, text=True,
                           timeout=10)
        status, _, ver = r.stdout.partition("|")
        if "install ok installed" in status:
            d.installed = ver
    except (OSError, subprocess.SubprocessError):
        pass
    return d


def safe_copy(path: str) -> str:
    """Copie du paquet sous un nom sûr, dans un dossier lisible par root : apt-get prend un chemin qui
    contient « : » (partage GVfs « smb-share:server=… », téléphone, dossier « Logiciels: pilotes »)
    pour « paquet:architecture », ne fait RIEN et répond 0 — « ✓ Paquet installé » sans rien
    d'installé (audit de novembre 2026). Le chemin FUSE de GVfs n'est d'ailleurs pas lisible par root.
    À retirer par discard_copy."""
    folder = tempfile.mkdtemp(prefix="odysseus-deb-")
    os.chmod(folder, 0o755)                      # apt lit en tant qu'utilisateur _apt quand il peut
    dst = os.path.join(folder, "paquet.deb")
    shutil.copyfile(path, dst)
    # lecture seule : le paquet montré (infos lues sur CETTE copie) est celui qu'apt installera ; un programme
    # qui voudrait le remplacer pendant la demande de mot de passe doit d'abord changer ses droits (audit 2026)
    os.chmod(dst, 0o444)
    return dst


def sweep_copies(max_age_s: float = 3600):
    """Copies oubliées (dialogue fermé pendant la préparation), balayées au démarrage."""
    import time
    base = tempfile.gettempdir()
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        p = os.path.join(base, name)
        if name.startswith("odysseus-deb-") and not os.path.islink(p):
            try:
                if time.time() - os.lstat(p).st_mtime > max_age_s and os.lstat(p).st_uid == os.getuid():
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass


def discard_copy(copy: str):
    if copy and os.path.basename(os.path.dirname(copy)).startswith("odysseus-deb-"):
        shutil.rmtree(os.path.dirname(copy), ignore_errors=True)


def installed_version(name: str) -> str:
    """Version installée (vide si le paquet n'est pas installé)."""
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f=${Status}|${Version}", name], capture_output=True,
                           text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    status, _, ver = r.stdout.partition("|")
    return ver if "install ok installed" in status else ""


def missing_dependencies(path: str) -> Optional[list[str]]:
    """Paquets que apt ajouterait (simulation). None si la simulation est impossible."""
    try:
        r = subprocess.run(["apt-get", "install", "--simulate", "--no-install-recommends", os.path.abspath(path)],
                           capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    name = info(path).name
    deps = []
    seen = False                                 # le paquet lui-même doit apparaître (filet : rien pris)
    for line in (r.stdout + r.stderr).splitlines():
        if line.startswith("Inst "):
            parts = line.split()
            if parts[1] != name:
                deps.append(parts[1] + (" " + parts[2] if len(parts) > 2 else ""))
            else:
                seen = True
    if r.returncode != 0 and not deps:
        return None
    if not seen and not deps and not info(path).installed:
        return None
    return deps


def install_command(path: str) -> list[str]:
    """Installation sans terminal : debconf en mode non interactif (réponses par défaut, comme
    l'Installation de logiciels de GNOME). Sinon il cherchait une interface « Dialog », puis
    « Readline », puis « Teletype », et l'affichait en messages d'erreur (bénins, mais inquiétants).
    pkexec ne transmet pas l'environnement : la variable passe par env."""
    return ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y",
            "--no-install-recommends", os.path.abspath(path)]


_PROGRESS = re.compile(r"^\(.*\d+\s*%\s*$")


def is_progress_line(line: str) -> bool:
    """« (Lecture de la base de données... 45%» : étapes d'avancement de dpkg (écrites avec \r, une
    ligne par étape une fois lues) ; seule la ligne finale « … fichiers et répertoires … » compte."""
    return bool(_PROGRESS.match(line.strip()))
