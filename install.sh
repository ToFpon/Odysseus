#!/bin/sh
# Installation d'Odysseus pour l'utilisateur courant (~/.local), sans droits root.
#   ./install.sh             installe
#   ./install.sh --default   installe et fait d'Odysseus le gestionnaire de fichiers par défaut
#   ./install.sh --uninstall désinstalle
#   ./install.sh --help      aide (option inconnue : aide, rien n'est installé)
set -e

PREFIX="${PREFIX:-$HOME/.local}"
SHARE="$PREFIX/share"
APPDIR="$SHARE/odysseus"
SRC="$(cd "$(dirname "$0")" && pwd)"
DESKTOP="io.github.odysseus.Odysseus.desktop"
SERVICE="io.github.odysseus.Odysseus.service"

usage() {
    case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in
    fr*) cat <<'TXT'
Installation d'Odysseus pour l'utilisateur courant (~/.local, sans sudo).

  ./install.sh              installe dans ~/.local
  ./install.sh --default    idem, et fait d'Odysseus le gestionnaire de fichiers par défaut
  ./install.sh --uninstall  désinstalle
  ./install.sh --help       affiche cette aide
TXT
    ;;
    *) cat <<'TXT'
Installs Odysseus for the current user (~/.local, no sudo).

  ./install.sh              installs into ~/.local
  ./install.sh --default    same, and makes Odysseus the default file manager
  ./install.sh --uninstall  uninstalls
  ./install.sh --help       shows this help
TXT
    ;;
    esac
}

case "${1:-}" in
    ""|--default|--uninstall) ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: option inconnue / unknown option: $1" >&2; echo >&2; usage >&2; exit 1 ;;
esac

if [ "$1" = "--uninstall" ]; then
    if [ "$(xdg-mime query default inode/directory 2>/dev/null)" = "$DESKTOP" ]; then
        xdg-mime default org.gnome.Nautilus.desktop inode/directory 2>/dev/null || true
    fi
    rm -rf "$APPDIR" "$PREFIX/bin/odysseus" "$SHARE/applications/$DESKTOP" \
        "$SHARE/dbus-1/services/$SERVICE" \
        "$SHARE/icons/hicolor/scalable/apps/io.github.odysseus.Odysseus.svg"
    # « Afficher dans le dossier » rendu à Nautilus (fichier écrit par Odysseus, marqué en 1re ligne)
    FM1="$SHARE/dbus-1/services/org.freedesktop.FileManager1.service"
    if [ "$(head -n1 "$FM1" 2>/dev/null)" = "# Odysseus" ]; then rm -f "$FM1"; fi
    update-desktop-database "$SHARE/applications" 2>/dev/null || true
    # index des icônes reconstruit sans Odysseus : sinon il annonce encore l'icône supprimée, et
    # GNOME affiche une icône vide au lieu de celle du paquet (/usr/share) s'il est installé
    if [ -f "$SHARE/icons/hicolor/icon-theme.cache" ]; then
        gtk-update-icon-cache -f -t "$SHARE/icons/hicolor" 2>/dev/null || rm -f "$SHARE/icons/hicolor/icon-theme.cache"
    fi
    echo "Odysseus a été désinstallé."
    exit 0
fi

if [ -d /usr/share/odysseus ]; then
    echo "Attention : le paquet odysseus (PPA) est déjà installé. Cette installation dans ~/.local"
    echo "passera devant lui ; pour revenir au paquet : ./install.sh --uninstall"
fi

missing=""
python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); from gi.repository import Adw; assert Adw.MINOR_VERSION >= 5" 2>/dev/null \
    || missing="$missing GTK4/libadwaita>=1.5 (python3-gi gir1.2-gtk-4.0 gir1.2-adw-1)"
if [ -n "$missing" ]; then
    echo "Dépendances manquantes :$missing"
    echo "Debian/Ubuntu/Zorin : sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1"
    echo "Arch/Manjaro : sudo pacman -S python-gobject gtk4 libadwaita"
    exit 1
fi

# Programmes facultatifs : chaque fonctionnalité qui en dépend se désactive d'elle-même s'il manque.
optional=""
for prog in 7z:7zip lbzip2:lbzip2 pigz:pigz gs:ghostscript qpdf:qpdf ffmpeg:ffmpeg ffmpegthumbnailer:ffmpegthumbnailer rg:ripgrep pdftoppm:poppler-utils; do
    command -v "${prog%%:*}" >/dev/null 2>&1 || optional="$optional ${prog#*:}"
done
# décodeur RAR de 7-Zip (retiré du paquet 7zip pour sa licence ; Debian : section non-free)
{ 7zz i || 7z i; } 2>/dev/null | grep -q " 40305 " || optional="$optional 7zip-rar"
python3 -c "import cairo" 2>/dev/null || optional="$optional python3-cairo python3-gi-cairo"
python3 -c "import mutagen" 2>/dev/null || optional="$optional python3-mutagen"     # étiquettes audio
command -v mkvpropedit >/dev/null || optional="$optional mkvtoolnix"                  # étiquettes des MKV, sur place
python3 -c "import gi; gi.require_version('GExiv2','0.10')" 2>/dev/null || python3 -c "import gi; gi.require_version('GExiv2','0.16')" 2>/dev/null || optional="$optional gir1.2-gexiv2-0.10"   # métadonnées des photos
python3 -c "import gi; gi.require_version('Poppler','0.18')" 2>/dev/null || optional="$optional gir1.2-poppler-0.18"
# Favoris partagés avec Nautilus (base TinySPARQL)
python3 -c "import gi; gi.require_version('Tracker','3.0')" 2>/dev/null || \
    python3 -c "import gi; gi.require_version('Tsparql','3.0')" 2>/dev/null || optional="$optional gir1.2-tracker-3.0"

mkdir -p "$APPDIR" "$PREFIX/bin" "$SHARE/applications" "$SHARE/icons/hicolor/scalable/apps" \
    "$SHARE/dbus-1/services"
rm -rf "$APPDIR/odysseus" "$APPDIR/data"
cp -r "$SRC/odysseus" "$SRC/data" "$APPDIR/"
find "$APPDIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
cat > "$PREFIX/bin/odysseus" <<LAUNCH
#!/bin/sh
# -P : pas de dossier courant dans les chemins d'import (un dossier supprimé faisait planter le
# démarrage, et un « gi.py » posé dans le dossier courant aurait été exécuté)
exec python3 -P -c 'import sys; sys.path.insert(0, "$APPDIR"); from odysseus.app import main; sys.exit(main(sys.argv))' "\$@"
LAUNCH
chmod +x "$PREFIX/bin/odysseus"
sed "s|^Exec=odysseus|Exec=$PREFIX/bin/odysseus|" "$SRC/data/$DESKTOP" > "$SHARE/applications/$DESKTOP"
# DBusActivatable=true : GIO (dock, gio open, autres applications) demande l'ouverture au bus de
# session, qui lance Odysseus avec l'environnement de la session graphique
cat > "$SHARE/dbus-1/services/$SERVICE" <<SERVICE
[D-BUS Service]
Name=io.github.odysseus.Odysseus
Exec=$PREFIX/bin/odysseus --gapplication-service
SERVICE
cp "$SRC/data/icons/hicolor/scalable/apps/io.github.odysseus.Odysseus.svg" "$SHARE/icons/hicolor/scalable/apps/"
update-desktop-database "$SHARE/applications" 2>/dev/null || true
gtk-update-icon-cache -f -t "$SHARE/icons/hicolor" 2>/dev/null || true

if [ "$1" = "--default" ]; then
    xdg-mime default "$DESKTOP" inode/directory && echo "Odysseus est maintenant le gestionnaire de fichiers par défaut."
fi

echo "Odysseus est installé. Lancez-le depuis le menu des applications ou avec : odysseus"
if [ -n "$optional" ]; then
    # les noms de paquets de ce système : ceux d'Ubuntu, ou d'Arch et Manjaro (sudo pacman -S …)
    line=$(PYTHONPATH="$APPDIR" PYTHONDONTWRITEBYTECODE=1 python3 -c "import sys
from odysseus.features import install_line
print(install_line(*sys.argv[1:]))" $optional 2>/dev/null) || line="sudo apt install$optional"
    echo "Pour profiter de toutes les fonctionnalités : $line"
fi
case ":$PATH:" in *":$PREFIX/bin:"*) ;; *) echo "Astuce : ajoutez $PREFIX/bin à votre PATH." ;; esac
