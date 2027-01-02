"""Odysseus gestionnaire de fichiers par défaut (Préférences → Général), un seul interrupteur :

- `inode/directory` → io.github.odysseus.Odysseus.desktop dans ~/.config/mimeapps.list, ce que fait
  `xdg-mime default io.github.odysseus.Odysseus.desktop inode/directory` (dossiers ouverts depuis le
  bureau, le dock, les autres applications) ;
- et réponse à org.freedesktop.FileManager1 (« Afficher dans le dossier » de Firefox, des
  téléchargements…, et la Corbeille de dash-to-dock, qui en a besoin : voir dbus.py).

Coupé : Nautilus redevient l'application par défaut (sinon les associations du système) et le nom
FileManager1 est rendu. L'état affiché est celui du système, relu à l'ouverture des Préférences.
Idée reprise de « Mira » (fork d'Odysseus d'un utilisateur)."""

from __future__ import annotations

import os

from gi.repository import Gio, GLib

from . import APP_ID
from .settings import settings

DESKTOP = APP_ID + ".desktop"
NAUTILUS = "org.gnome.Nautilus.desktop"
MIME = "inode/directory"
COMMAND = f"xdg-mime default {DESKTOP} {MIME}"


def installed() -> bool:
    """Le fichier .desktop d'Odysseus est-il installé ? (pas lancé depuis les sources seulement)"""
    return _find(DESKTOP) is not None


def _find(desktop: str):
    """Application installée, sinon None : PyGObject lève TypeError quand le constructeur de GIO rend NULL."""
    try:
        return Gio.DesktopAppInfo.new(desktop)
    except (TypeError, GLib.Error):
        return None


def is_default() -> bool:
    app = Gio.AppInfo.get_default_for_type(MIME, False)
    return app is not None and app.get_id() == DESKTOP


def set_default(on: bool) -> bool:
    """Fait (ou défait) d'Odysseus le gestionnaire de fichiers par défaut. True si c'est fait."""
    try:
        if on:
            app = _find(DESKTOP)
            if app is None:
                return False
            app.set_as_default_for_type(MIME)
        else:
            nautilus = _find(NAUTILUS)
            if nautilus is not None:
                nautilus.set_as_default_for_type(MIME)
            else:
                Gio.AppInfo.reset_type_associations(MIME)
    except GLib.Error as e:
        print("odysseus: gestionnaire par défaut :", e.message)
        return False
    settings["dbus_file_manager"] = on          # « Afficher dans le dossier » et Corbeille du dock
    return True


def reconcile():
    """Au démarrage : Odysseus gestionnaire par défaut (mimeapps.list) mais « Afficher dans le
    dossier » coupé — un vieux settings.json remis en place (vu chez Tof après un Timeshift) : la
    Corbeille du dock et Firefox repartaient chez Nautilus alors que l'interrupteur paraissait actif.
    On remet les deux d'accord. Seulement dans ce sens : un FileManager1 activé à part (ancien
    interrupteur, avant 1.7.6) n'est jamais coupé d'office."""
    if not settings["dbus_file_manager"] and installed() and is_default():
        settings["dbus_file_manager"] = True


def set_default_app(app: Gio.AppInfo, ctype: str):
    """« Toujours utiliser pour ce type de fichiers ». GIO écrit « type=app » dans ~/.config/mimeapps.list
    mais garde les lignes déjà posées pour les ALIAS du même type (audio/x-m4a, audio/m4a pour audio/mp4…),
    qui continuent de gagner : Ithaca choisi pour un .m4a, Rhythmbox restait l'application par défaut (vu
    chez Tof ; Nautilus, qui appelle la même fonction, fait pareil). Les alias trouvés dans les fichiers
    mimeapps de l'utilisateur reçoivent donc le même choix."""
    app.set_as_default_for_type(ctype)
    import configparser
    config = GLib.get_user_config_dir()
    names = ["mimeapps.list"] + [d.lower() + "-mimeapps.list"
                                 for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d]
    aliases = set()
    for name in names:
        parser = configparser.RawConfigParser(strict=False, delimiters=("=",), interpolation=None)
        parser.optionxform = str
        try:
            parser.read(os.path.join(config, name), encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError):
            continue
        if parser.has_section("Default Applications"):
            aliases.update(k for k in parser.options("Default Applications")
                           if k != ctype and Gio.content_type_equals(k, ctype))
    for alias in sorted(aliases):
        try:
            app.set_as_default_for_type(alias)
        except GLib.Error:
            pass
    # « <bureau>-mimeapps.list » (zorin-, gnome-…) passe AVANT mimeapps.list, où GIO écrit : une ligne pour
    # ce type ou un alias y garderait l'ancienne application. Seules ces lignes-là sont retirées, le reste
    # du fichier reste tel quel.
    for name in names[1:]:
        _drop_default_lines(os.path.join(config, name), ctype)


def _drop_default_lines(path: str, ctype: str):
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError):
        return
    out, section, changed = [], "", False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
        elif section == "Default Applications" and "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            if key == ctype or Gio.content_type_equals(key, ctype):
                changed = True
                continue
        out.append(line)
    if changed:
        tmp = path + ".odysseus-tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(out)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
