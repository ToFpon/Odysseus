"""Vue (liste ou grille) propre à chaque dossier — réglage « folder_view », coupé par défaut (issue #50).

Un dossier où l'utilisateur a choisi une vue la retrouve à sa prochaine ouverture ; un dossier sans choix
prend la vue par défaut des Préférences. Seulement liste / grille : la vue en colonnes est une façon de
naviguer, pas l'affichage d'un dossier. Rien dans les métadonnées GVfs (Nautilus 46 ne les lit pas ici) :
un fichier views.json, aucun appel système sur le dossier lui-même (un partage réseau mort ne bloque rien).
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Optional

from . import folder_prefs
from ..settings import CONFIG_DIR

PATH = os.path.join(CONFIG_DIR, "views.json")
MODES = ("list", "grid")
LIMIT = 2000                 # au-delà, les plus anciens choix sont oubliés

_cache: Optional[dict] = None


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            with open(PATH, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        # fichier abîmé ou retouché à la main : seules les entrées valides comptent
        _cache = {k: v for k, v in data.items() if isinstance(k, str) and v in MODES} \
            if isinstance(data, dict) else {}
    return _cache


def get(folder: str) -> Optional[str]:
    """Vue choisie pour ce dossier, ou None : vue par défaut."""
    return _load().get(folder)


def save(folder: str, mode: str):
    if mode not in MODES or not folder.startswith("/"):
        return
    data = _load()
    if data.get(folder) == mode:
        return
    data.pop(folder, None)          # remis en dernier : le plus récent
    data[folder] = mode
    while len(data) > LIMIT:
        data.pop(next(iter(data)))
    _write(data)


def moved(pairs: list):
    """Dossiers renommés / déplacés : leur vue suit (folder_prefs)."""
    if folder_prefs.rekey(_load(), pairs):
        _write(_load())


def _write(data: dict):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".views-", suffix=".tmp", dir=CONFIG_DIR)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=True)    # un chemin non UTF-8 ne bloque pas l'écriture
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, PATH)
        finally:
            if os.path.lexists(tmp):
                os.remove(tmp)
    except OSError:
        pass


def forget_cache():
    """Tests : relire le fichier."""
    global _cache
    _cache = None
