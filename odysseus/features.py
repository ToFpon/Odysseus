"""Fonctionnalités intégrées, issues des extensions Nautilus de Tof, toutes désactivables.

Remplace le gestionnaire d'extensions : chaque fonctionnalité s'active ou se désactive dans
Préférences → Fonctionnalités, sans redémarrage. Les doublons des extensions d'origine sont
fusionnés (Archive Browser + Extract Here, Hidden Dim icon/all…).
"""

from __future__ import annotations

import glob
import shutil
from dataclasses import dataclass, field

from gi.repository import Gio

from .i18n import tr
from .settings import settings


@dataclass(frozen=True)
class Feature:
    id: str
    title: str
    description: str
    icon: str
    category: str
    shortcut: str = ""
    # Programmes nécessaires : chaque groupe est une liste d'alternatives (l'un d'eux suffit).
    tools: tuple = field(default_factory=tuple)
    packages: str = ""          # paquets Debian/Ubuntu à installer si un programme manque
    python: tuple = field(default_factory=tuple)   # modules Python facultatifs
    uri_scheme: str = ""        # schéma GVfs nécessaire (admin…)
    default: bool = True


CATEGORIES = [
    ("view", tr("Affichage")),
    ("files", tr("Fichiers")),
    ("pdf", tr("PDF")),
    ("media", tr("Multimédia")),
    ("system", tr("Système")),
]

FEATURES = [
    Feature("dual_panel", tr("Double panneau"),
            tr("Deux emplacements côte à côte, copie et déplacement d'un panneau à l'autre"),
            "view-dual-symbolic", "view", "F3"),
    Feature("column_view", tr("Vue en colonnes"),
            tr("Colonnes enchaînées à la manière du Finder pour descendre rapidement dans l'arborescence"),
            "odysseus-view-columns-symbolic", "view", "F9 / Ctrl+3"),
    Feature("preview", tr("Panneau d'aperçu"),
            tr("Aperçu du fichier sélectionné : images, vidéos, PDF, textes, informations détaillées"),
            "view-reveal-symbolic", "view", "F4",
            tools=(("ffmpegthumbnailer", "ffmpeg"),), packages="ffmpegthumbnailer"),
    Feature("thumbnails", tr("Miniatures"),
            tr("Miniatures des images, vidéos et PDF, partagées avec Nautilus"),
            "image-x-generic-symbolic", "view"),
    Feature("hidden_dim", tr("Atténuer les fichiers cachés"),
            tr("Les fichiers cachés sont estompés quand ils sont affichés"),
            "view-conceal-symbolic", "view"),
    Feature("cut_dim", tr("Atténuer les éléments coupés"),
            tr("Les éléments coupés (Ctrl+X) sont estompés jusqu'au collage"),
            "edit-cut-symbolic", "view"),
    Feature("copy_mark", tr("Marquer les éléments copiés"),
            tr("Une barre colorée devant les éléments copiés (Ctrl+C), tant qu'ils sont dans le presse-papiers"),
            "edit-copy-symbolic", "view"),
    Feature("folder_colors", tr("Couleurs et emblèmes"),
            tr("Colorer les dossiers et poser des emblèmes, compatible avec Folder Color de Nautilus"),
            "color-select-symbolic", "view"),
    Feature("duration_column", tr("Colonne Durée"),
            tr("Durée des fichiers audio et vidéo (ffprobe), avec cache"),
            "media-playback-start-symbolic", "view",
            tools=(("ffprobe",),), packages="ffmpeg"),
    Feature("archives", tr("Archives"),
            tr("Parcourir les archives comme des dossiers, extraire ici, compresser"),
            "package-x-generic-symbolic", "files", "F7",
            tools=(("7zz", "7z", "7za"),), packages="7zip"),
    Feature("content_search", tr("Recherche dans le contenu"),
            tr("Rechercher et remplacer du texte dans les fichiers avec ripgrep ou grep"),
            "edit-find-replace-symbolic", "files", "F8",
            tools=(("rg", "grep"),), packages="ripgrep"),
    Feature("text_editor", tr("Ouvrir avec l'éditeur de texte"),
            tr("Ouvrir directement les fichiers texte sélectionnés dans l'éditeur choisi"),
            "accessories-text-editor-symbolic", "files"),
    Feature("terminal", tr("Terminal ici"),
            tr("Ouvrir un terminal dans le dossier courant"),
            "utilities-terminal-symbolic", "files"),
    Feature("gsconnect", tr("Envoyer vers un téléphone"),
            tr("Envoyer des fichiers vers un appareil connecté avec GSConnect, comme dans Nautilus"),
            "phone-symbolic", "files"),
    Feature("checksums", tr("Sommes de contrôle"),
            tr("Calculer l'empreinte d'un fichier et la comparer à celle publiée, vérifier les "
               "fichiers .sha256 / .md5 / .sfv (menu du clic droit)"),
            "security-high-symbolic", "files"),
    Feature("progress_window", tr("Fenêtre de progression"),
            tr("Une fenêtre suit les copies et déplacements longs ; les opérations courtes restent discrètes"),
            "view-refresh-symbolic", "files"),
    Feature("pdf_compress", tr("Compresser un PDF"),
            tr("Réduire la taille des PDF avec Ghostscript, comparaison avant / après"),
            "x-office-document-symbolic", "pdf",
            tools=(("gs", "ghostscript"),), packages="ghostscript"),
    Feature("pdf_merge", tr("Fusionner des PDF"),
            tr("Assembler plusieurs PDF dans l'ordre voulu, avec choix des pages"),
            "list-add-symbolic", "pdf",
            tools=(("qpdf", "gs", "ghostscript"),), packages="qpdf"),
    Feature("pdf_watermark", tr("Filigrane PDF"),
            tr("Texte ou image en filigrane, position, pages, aplatissement de sécurité"),
            "security-high-symbolic", "pdf",
            tools=(("qpdf",),), packages="qpdf python3-cairo", python=("cairo",)),
    Feature("pdf_pages", tr("Pages PDF"),
            tr("Extraire, supprimer, faire pivoter ou éclater les pages d'un PDF"),
            "view-paged-symbolic", "pdf",
            tools=(("qpdf",),), packages="qpdf"),
    Feature("video_to_audio", tr("Vidéo vers audio"),
            tr("Extraire la piste audio des vidéos : MP3, M4A, OGG, OPUS, FLAC, WAV"),
            "audio-x-generic-symbolic", "media",
            tools=(("ffmpeg",),), packages="ffmpeg"),
    Feature("playlists", tr("Listes de lecture"),
            tr("Créer une liste de lecture (.m3u) à partir de morceaux ou de dossiers, puis y ajouter d'autres "
               "morceaux pris dans d'autres dossiers (un medley)"),
            "audio-x-generic-symbolic", "media"),
    Feature("ithaca_queue", tr("Ajouter à la file d'Ithaca"),
            tr("Envoyer les morceaux ou dossiers choisis au bout de la file du lecteur de musique Ithaca, sans "
               "couper la musique en cours et sans créer de liste de lecture (menu du clic droit)"),
            "audio-x-generic-symbolic", "media", tools=(("ithaca",),), packages="ithaca"),
    Feature("nausicaa_queue", tr("Ajouter à la file de Nausicaa"),
            tr("Envoyer les vidéos ou dossiers choisis au bout de la file du lecteur vidéo Nausicaa, sans "
               "couper la vidéo en cours (menu du clic droit)"),
            "video-x-generic-symbolic", "media", tools=(("nausicaa",),), packages="nausicaa"),
    Feature("tag_editor", tr("Étiquettes audio et vidéo"),
            tr("Modifier titre, artiste, album, année, numéros de piste et pochette des fichiers audio (MP3, "
               "FLAC, Ogg, Opus, M4A…), titre, année, genre et affiche des vidéos (MP4, MKV), plusieurs à la "
               "fois"),
            "audio-x-generic-symbolic", "media", python=("mutagen",)),
    Feature("quick_look", tr("Aperçu rapide (Espace)"),
            tr("La barre d'espace ouvre l'aperçu de GNOME (Sushi) comme dans Nautilus ; les flèches passent "
               "au fichier suivant"),
            "view-reveal-symbolic", "files",
            tools=(("lib:sushi",),), packages="gnome-sushi"),
    Feature("starred", tr("Favoris"),
            tr("Marquer des fichiers d'une étoile et les retrouver dans « Favoris », avec les mêmes favoris "
               "que Nautilus"),
            "starred-symbolic", "files",
            tools=(("gir:Tsparql", "gir:Tracker"),), packages="gir1.2-tracker-3.0",
            default=False),                  # coupé par défaut (choix de Tof) : activable dans les Préférences
    Feature("samba_share", tr("Partage réseau (Samba)"),
            tr("Partager un dossier sur le réseau local, comme nautilus-share : clic droit → « Options de "
               "partage… »"),
            "folder-remote-symbolic", "files",
            # « net » seul ne suffit pas : il vient de samba-common-bin, souvent installé sans le serveur
            tools=(("net",), ("lib:smbd",)), packages="samba"),
    Feature("image_tools", tr("Outils image"),
            tr("Redimensionner, pivoter et convertir des images (JPEG, PNG, WebP, HEIC…), plusieurs à la fois"),
            "image-x-generic-symbolic", "media",
            tools=(("magick", "convert"),), packages="imagemagick"),
    Feature("photo_metadata", tr("Métadonnées des photos"),
            tr("Retirer la position GPS ou toutes les métadonnées des photos, modifier auteur, copyright et "
               "description, corriger l'heure de prise de vue — sans retoucher l'image"),
            "mark-location-symbolic", "media",
            tools=(("gir:GExiv2",),), packages="gir1.2-gexiv2-0.10"),
    Feature("annotate", tr("Annoter une image"),
            tr("Flèches, cadres, texte, surligneur et dessin à main levée sur une image"),
            "applications-graphics-symbolic", "media", python=("cairo",)),
    Feature("admin", tr("Ouvrir en tant qu'administrateur"),
            tr("Ouvrir un dossier dans une fenêtre administrateur, ou un fichier avec les droits root "
               "(emplacement admin:// de GVfs, mot de passe demandé par polkit)"),
            "dialog-password-symbolic", "system", packages="gvfs-backends", uri_scheme="admin"),
    Feature("moly_scan", tr("Analyser avec Moly"),
            tr("Rechercher les virus dans les fichiers et dossiers choisis avec Moly (ClamAV), comme l'extension "
               "clamtk-gnome de Nautilus (menu du clic droit)"),
            "security-medium-symbolic", "system", tools=(("moly",),), packages="moly"),
    Feature("deb_installer", tr("Installateur de paquets .deb"),
            tr("Installer un paquet .deb avec contrôle des dépendances et suivi en direct"),
            "system-software-install-symbolic", "system",
            tools=(("dpkg-deb",), ("apt-get",), ("pkexec",)), packages="policykit-1"),
]

BY_ID = {f.id: f for f in FEATURES}


def enabled(fid: str) -> bool:
    f = BY_ID.get(fid)
    if f is None:
        return False
    v = settings["features"].get(fid, f.default)
    return v if isinstance(v, bool) else bool(f.default)      # « "false" » retouché à la main ≠ activé


def set_enabled(fid: str, value: bool):
    feats = dict(settings["features"])
    feats[fid] = bool(value)
    settings["features"] = feats


# Programme ou module Python → paquet Ubuntu 24.04 qui le fournit
PACKAGE_OF = {"7zz": "7zip", "7z": "7zip", "7za": "7zip", "gs": "ghostscript", "ghostscript": "ghostscript",
              "qpdf": "qpdf", "ffmpeg": "ffmpeg", "magick": "imagemagick", "convert": "imagemagick",
              "lib:heif-libde265": "libheif-plugin-libde265", "lib:sushi": "gnome-sushi", "net": "samba", "lib:smbd": "samba", "lib:7zip-rar": "7zip-rar", "ffprobe": "ffmpeg", "ffmpegthumbnailer": "ffmpegthumbnailer",
              "rg": "ripgrep", "grep": "grep", "pdftoppm": "poppler-utils", "zstd": "zstd", "brotli": "brotli",
              "lz4": "lz4", "dpkg-deb": "dpkg", "apt-get": "apt", "pkexec": "pkexec", "py:pypdf": "python3-pypdf",
              "py:cairo": "python3-cairo python3-gi-cairo", "py:mutagen": "python3-mutagen", "gir:Poppler": "gir1.2-poppler-0.18",
              "gir:Tracker": "gir1.2-tracker-3.0", "gir:Tsparql": "gir1.2-tracker-3.0",
              "gir:GExiv2": "gir1.2-gexiv2-0.10",
              "moly": "moly", "ithaca": "ithaca", "nausicaa": "nausicaa"}


# Arch et Manjaro : le même, sous un autre nom ; vide : pas dans leurs dépôts
ARCH_NAMES = {"7zip-rar": "7zip", "poppler-utils": "poppler", "gir1.2-poppler-0.18": "poppler-glib", "gnome-sushi": "sushi",
              "libheif-plugin-libde265": "libheif", "gir1.2-gexiv2-0.10": "libgexiv2", "gir1.2-tracker-3.0": "tinysparql",
              "python3-cairo": "python-cairo", "python3-gi-cairo": "python-gobject", "python3-mutagen": "python-mutagen",
              "python3-pypdf": "python-pypdf", "mkvtoolnix": "mkvtoolnix-cli", "gvfs-backends": "gvfs", "pkexec": "polkit", "policykit-1": "polkit",
              "dpkg": "", "apt": "", "moly": "", "ithaca": "", "nausicaa": ""}


# greffons de bibliothèques (pas de programme à chercher dans le PATH) : fichier installé par le paquet. Arch : libheif est
# lié à libde265, sans greffon à part
LIBS = {"lib:heif-libde265": "/usr/lib/*/libheif/plugins/libheif-libde265.so /usr/lib/libde265.so.0",
        "lib:sushi": "/usr/share/dbus-1/services/org.gnome.NautilusPreviewer.service",
        "lib:smbd": "/usr/sbin/smbd",           # serveur Samba (paquet samba), pas seulement « net »
        # décodeur RAR de 7-Zip : retiré du paquet 7zip de Debian / Ubuntu (licence non libre), fourni par
        # 7zip-rar (multiverse) ou p7zip-rar ; sans lui, liste lisible mais « Unsupported Method » à
        # l'extraction des fichiers compressés. 7-Zip officiel et celui d'Arch l'ont déjà (`engine.rar_codec`).
        "lib:7zip-rar": "/usr/lib/*7zip/Codecs/Rar.so"}


def _lib_path(name: str) -> str:
    found = [path for pattern in LIBS.get(name, "").split() for path in glob.glob(pattern)]
    if not found and name == "lib:7zip-rar":
        from .backend.engine import rar_codec, sevenzip_path
        return (sevenzip_path() or "") if rar_codec() else ""
    return found[0] if found else ""


def present(name: str) -> bool:
    """Programme dans le PATH, module Python (« py:cairo ») ou bibliothèque GObject (« gir:Poppler »)."""
    if name.startswith("py:"):
        import importlib.util
        return importlib.util.find_spec(name[3:]) is not None
    if name.startswith("lib:"):
        return bool(_lib_path(name))
    if name.startswith("gir:"):
        if name == "gir:GExiv2":                # 0.10, ou 0.16 depuis Ubuntu 26.10
            from .backend import photometa
            return photometa.available()
        import gi
        try:
            gi.require_version(name[4:], {"Poppler": "0.18", "Tracker": "3.0", "Tsparql": "3.0"}.get(name[4:], "1.0"))
            return True
        except ValueError:
            return False
    return shutil.which(name) is not None


def _missing(fid: str) -> list[tuple[str, str]]:
    """(élément manquant, paquet qui l'apporte), un par groupe d'alternatives non satisfait."""
    f = BY_ID[fid]
    out = []
    for group in f.tools:
        if not any(present(t) for t in group):
            out.append((" / ".join(group), PACKAGE_OF.get(group[0], f.packages)))
    if f.uri_scheme and f.uri_scheme not in Gio.Vfs.get_default().get_supported_uri_schemes():
        out.append(("gvfs-backends", "gvfs-backends"))
    for mod in f.python:
        if not present("py:" + mod):
            out.append(("python3-" + mod, PACKAGE_OF.get("py:" + mod, "python3-" + mod)))
    return out


def missing_tools(fid: str) -> list[str]:
    """Programmes manquants (un par groupe d'alternatives non satisfait)."""
    return [name for name, _pkg in _missing(fid)]


def install_command(fid: str) -> str:
    """La commande pour ce qui manque à cette fonctionnalité (vide si rien ne manque)."""
    return install_line(*(pkg for _name, pkg in _missing(fid)))


def on_arch() -> bool:
    return bool(shutil.which("pacman")) and not shutil.which("apt-get")


def packages_here(*packages) -> str:
    """Ces paquets (noms d'Ubuntu) tels qu'ils s'appellent ici, sans doublon."""
    arch = on_arch()
    names = [ARCH_NAMES.get(p, p) if arch else p for group in packages for p in group.split()]
    if glob.glob("/usr/lib/*/libgexiv2-0.16.so*"):      # Ubuntu 26.10 et suivantes (Nautilus l'apporte)
        names = [n.replace("gir1.2-gexiv2-0.10", "gir1.2-gexiv2-0.16") for n in names]
    return " ".join(dict.fromkeys(name for name in names if name))


def install_line(*packages) -> str:
    """« sudo apt install … », ou « sudo pacman -S … » sous Arch et Manjaro."""
    names = packages_here(*packages)
    return ("sudo pacman -S " if on_arch() else "sudo apt install ") + names if names else ""


# Onglet « Composants » des préférences : programmes externes, groupés par usage.
# (nom affiché, alternatives — l'une suffit —, à quoi il sert)
COMPONENTS = [
    (tr("Archives"), [
        ("7-Zip", ("7zz", "7z", "7za"), tr("Compresser, extraire et parcourir les archives (indispensable)")),
        ("RAR", ("lib:7zip-rar",), tr("Extraire les archives RAR")),
        ("Zstandard", ("zstd",), tr("Archives .tar.zst")),
        ("Brotli", ("brotli",), tr("Archives .tar.br")),
        ("LZ4", ("lz4",), tr("Archives .tar.lz4")),
    ]),
    (tr("PDF"), [
        ("Ghostscript", ("gs",), tr("Compresser un PDF ; fusion en secours")),
        ("qpdf", ("qpdf",), tr("Fusionner, filigrane, pages d'un PDF")),
        ("Poppler", ("gir:Poppler", "pdftoppm"), tr("Aperçu et miniatures des PDF")),
    ]),
    (tr("Multimédia"), [
        ("FFmpeg", ("ffmpeg",), tr("Vidéo vers audio, miniatures des vidéos")),
        ("ffprobe", ("ffprobe",), tr("Colonne Durée")),
        ("ffmpegthumbnailer", ("ffmpegthumbnailer",), tr("Miniatures des vidéos, plus rapides qu'avec FFmpeg seul")),
        ("ImageMagick", ("magick", "convert"), tr("Redimensionner, pivoter et convertir des images")),
        ("libde265 (HEIC)", ("lib:heif-libde265",), tr("Lire les photos HEIC des iPhone (outils image, miniatures)")),
        ("Cairo (Python)", ("py:cairo",), tr("Annoter une image, filigrane PDF")),
        ("Mutagen", ("py:mutagen",), tr("Modifier les étiquettes des fichiers audio")),
        ("GExiv2", ("gir:GExiv2",), tr("Métadonnées des photos : retirer la position, modifier l'auteur")),
    ]),
    (tr("Fichiers"), [
        ("Sushi", ("lib:sushi",), tr("Aperçu rapide avec la barre d'espace, comme dans Nautilus")),
        ("Samba", ("lib:smbd",), tr("Partager un dossier sur le réseau local")),
        ("TinySPARQL", ("gir:Tsparql", "gir:Tracker"), tr("Favoris partagés avec Nautilus")),
    ]),
    (tr("Recherche"), [
        ("ripgrep", ("rg",), tr("Recherche rapide dans le contenu des fichiers (sinon grep, plus lent)")),
    ]),
]


def component_path(alternatives) -> str:
    """Chemin (ou nom) de la première alternative présente, vide si aucune."""
    for a in alternatives:
        if present(a):
            if a.startswith("py:"):
                return "Python : " + a[3:]
            if a.startswith("gir:"):
                return a[4:] + " (GObject Introspection)"
            if a.startswith("lib:"):
                return _lib_path(a)
            return shutil.which(a)
    return ""


# outils facultatifs : la fonctionnalité marche sans eux, en moins bien (dégradation gracieuse)
GRACEFUL = ("preview", "pdf_merge")


def blocked(fid: str) -> bool:
    """Impossible à utiliser : un programme indispensable manque (Préférences : interrupteur grisé)."""
    return fid not in GRACEFUL and bool(missing_tools(fid))


def available(fid: str) -> bool:
    """Activée et utilisable (programmes indispensables présents)."""
    if not enabled(fid):
        return False
    if fid in GRACEFUL:
        return True
    return not missing_tools(fid)
