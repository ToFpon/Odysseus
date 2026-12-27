#!/bin/bash
# Odysseus dans un Arch Linux à jour : le GTK, le GNOME, le Python, le 7-Zip que les autres distributions auront demain.
# Une racine à part, jetable ; rien n'est installé ici. Root.
#
#   export BANC=/un/dossier            4 Go ; sur un disque, pas en mémoire (il n'y aurait pas de corbeille)
#   tests/arch.sh prepare              télécharge Arch (empreinte vérifiée) et ce qu'il faut aux essais : 3 minutes
#   tests/arch.sh moteur [MODULE…]     les essais du moteur, en simple utilisateur, quatre modules à la fois
#   tests/arch.sh ui [ÉTAPE…]          l'interface (ui_smoke), sous X11
#   tests/arch.sh wayland [ÉTAPE…]     l'interface sous le Mutter d'Arch, en Wayland, comme sur tout GNOME depuis la 50
#   tests/arch.sh paquet               le paquet construit comme par GitHub, installé par pacman dans un Arch vierge avec
#                                      ses seules dépendances obligatoires, puis le tour de l'application (tour.py)
#   tests/arch.sh run [-u] COMMANDE…   n'importe quoi là-dedans ; -u : en simple utilisateur
#
# Sorties dans BANC/echange (/echange là-bas) ; le dépôt y est /depot, en lecture seule. Pas joués là-bas : Google Drive
# (Arch n'a pas gvfs-google), le partage gelé (pas de fusefat), le partage Samba.
set -e
HERE=$(dirname "$(dirname "$(realpath "$0")")")
: "${BANC:?export BANC=/un/dossier}"
MIROIR=${MIROIR:-https://geo.mirror.pkgbuild.com}
FACULTATIF="appstream desktop-file-utils dosfstools exiv2 ffmpeg ffmpegthumbnailer fuse2 ghostscript gvfs-dnssd gvfs-goa
  gvfs-mtp gvfs-onedrive gvfs-smb imagemagick lbzip2 libgexiv2 libheif librsvg mkvtoolnix-cli mutter namcap nautilus noto-fonts openbox
  openssh pigz poppler poppler-glib python-mutagen python-pypdf qpdf ripgrep samba sshfs strace sushi tinysparql ttf-dejavu unzip
  webp-pixbuf-loader xdg-utils xdotool xorg-server-xvfb xorg-setxkbmap xorg-xauth xorg-xprop zip"

# dedans RACINE [-u] COMMANDE… : la racine est vraiment la sienne (pivot_root), les bacs à sable de GNOME y marchent
dedans() {
  export R=$1 DEPOT=$HERE ECHANGE=$BANC/echange QUI=root; shift
  if [ "$1" = -u ]; then QUI=essai; shift; fi
  unshare --mount --pid --fork --kill-child bash -c '
    mount --make-rprivate /; mount --bind "$R" "$R"
    mount -t proc proc "$R/proc"; mount -t sysfs -o ro sysfs "$R/sys" 2> /dev/null; mount --rbind /dev "$R/dev"
    mount -t tmpfs tmpfs "$R/run"; chmod 1777 "$R/tmp"; mkdir -p "$R/depot" "$R/echange" "$R/ancien"
    mount --bind -o ro "$DEPOT" "$R/depot"; mount --bind "$ECHANGE" "$R/echange"
    relais=(https_proxy="$HTTPS_PROXY" HTTPS_PROXY="$HTTPS_PROXY" no_proxy=127.0.0.1); q=$QUI
    cd "$R"; pivot_root . ancien; cd /; umount -l /ancien
    commun=(TERM=dumb LANG=C.UTF-8 LANGUAGE="${LANGUAGE:-fr}" PYTHONDONTWRITEBYTECODE=1)
    if [ $q = root ]; then exec env -i PATH=/usr/bin HOME=/root "${commun[@]}" "${relais[@]}" "$@"; fi
    exec setpriv --reuid=1000 --regid=1000 --init-groups env -i PATH=/usr/bin USER=$q HOME=/home/$q "${commun[@]}" "$@"' arch "$@"
}

# racine NOM PAQUET… : un Arch neuf, avec ces paquets
racine() {
  local d=$BANC/$1; shift
  mkdir -p "$BANC/echange" "$d"; chmod 755 "$BANC" "$d"; chmod 1777 "$BANC/echange"
  if [ ! -f "$BANC/arch.tar.zst" ]; then
    curl -fsSL -o "$BANC/sommes.txt" "$MIROIR/iso/latest/sha256sums.txt"
    curl -fsSL -o "$BANC/archlinux-bootstrap-x86_64.tar.zst" "$MIROIR/iso/latest/archlinux-bootstrap-x86_64.tar.zst"
    (cd "$BANC" && grep ' archlinux-bootstrap-x86_64.tar.zst$' sommes.txt | sha256sum -c -)
    mv "$BANC/archlinux-bootstrap-x86_64.tar.zst" "$BANC/arch.tar.zst"
  fi
  tar --zstd -xf "$BANC/arch.tar.zst" -C "$d" --strip-components=1 --numeric-owner root.x86_64 2> /dev/null
  echo "Server = $MIROIR/\$repo/os/\$arch" > "$d/etc/pacman.d/mirrorlist"
  sed -i 's/^\[options\]/&\nDisableSandbox/' "$d/etc/pacman.conf"
  cp "${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}" "$d/etc/ca-certificates/trust-source/anchors/ici.crt"
  ln -s lib "$d/usr/libexec"                    # les essais y cherchent gvfsd, comme chez Debian
  dedans "$d" bash -c 'update-ca-trust; pacman-key --init; pacman-key --populate; useradd -m -u 1000 essai
    pacman -Syu --noconfirm --noprogressbar --needed "$@"' arch "$@" > "$BANC/echange/racine.txt" 2>&1 ||
    { tail -5 "$BANC/echange/racine.txt"; return 1; }
}

# code [ÉTAPE…] : une copie du dépôt où écrire ; seulement ces étapes d'ui_smoke, s'il y en a
code='C=$(mktemp -d /tmp/code-XXXX); tar -C /depot --exclude=.git -c . | tar -C $C -x; cd $C
  export XDG_RUNTIME_DIR=$(mktemp -d /tmp/s-XXXX); chmod 700 $XDG_RUNTIME_DIR
  if [ $# -gt 0 ]; then python3 -I -c "import sys
p, w = \"tests/ui_smoke.py\", [\"ouverture\"] + sys.argv[1:]
s = open(p, encoding=\"utf-8\").read(); a = \"        for fn in steps:\n\"
assert a in s; open(p, \"w\", encoding=\"utf-8\").write(s.replace(a, f\"        for fn in [f for f in steps if f.__name__ in {w!r}]:\n\"))" "$@"; fi'

bilan() {
  f=$BANC/echange/$1.txt
  echo "$1 : ✓ $(grep -c '^✓' "$f")  ✗ $(grep -c '^✗' "$f")  $(tail -n 1 "$f")"
  grep -E '^✗|Traceback|CRITICAL' "$f" | cut -c1-200 || true
}

case $1 in
prepare)
  [ -e "$BANC/arch" ] && { echo "$BANC/arch est déjà là"; exit 1; }
  # shellcheck disable=SC2086
  racine arch 7zip base-devel gtk4 gvfs libadwaita python-cairo python-gobject $FACULTATIF
  dedans "$BANC/arch" pacman -Q gtk4 libadwaita nautilus mutter python python-gobject gvfs 7zip ;;
moteur) shift
  dedans "$BANC/arch" -u bash -c "set --; $code; "'export -n XDG_RUNTIME_DIR; mkdir -p /echange/moteur
    un() { d=$(mktemp -d /tmp/s-XXXX); chmod 700 $d; f=/echange/moteur/$1.txt
      XDG_RUNTIME_DIR=$d timeout 280 dbus-run-session -- python3 -W ignore -m unittest discover -s tests -p "$1.py" > $f 2>&1
      echo "$1 : $(grep -E "^Ran" $f | tail -1) $(grep -E "^(OK|FAILED)" $f | tail -1)"; grep -hE "^(ERROR|FAIL):" $f | cut -c1-150; }
    export -f un; xargs -P 4 -I{} bash -c "un {}"' < <(shift 0; if [ $# -gt 0 ]; then printf '%s\n' "$@"; else
      ls "$HERE"/tests/test_*.py | sed 's|.*/||; s|\.py$||'; fi) ;;
ui) shift
  dedans "$BANC/arch" -u bash -c "$code; "'ODYSSEUS_UI_GVFS=1 timeout 1500 dbus-run-session -- xvfb-run -a -s \
    "-screen 0 1280x1024x24" python3 -u -W ignore tests/ui_smoke.py > /echange/ui.txt 2>&1; echo "code $?" >> /echange/ui.txt' arch "$@"
  bilan ui ;;
wayland) shift
  # GIO_USE_VFS=local pour Mutter seul : sinon il lance gvfsd avec le vrai dossier personnel, et l'essai voit une autre corbeille
  dedans "$BANC/arch" -u bash -c "$code; "'export ODYSSEUS_UI_GVFS=1 LIBGL_ALWAYS_SOFTWARE=1
    timeout 1500 dbus-run-session -- env GIO_USE_VFS=local mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
    env -u GIO_USE_VFS GDK_BACKEND=wayland python3 -u -W ignore tests/ui_smoke.py > /echange/wayland.txt 2>&1
    echo "code $?" >> /echange/wayland.txt' arch "$@"
  bilan wayland ;;
paquet)
  [ -e "$BANC/vierge" ] && { echo "$BANC/vierge est déjà là (d'un essai précédent)"; exit 1; }
  base=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$HERE/odysseus/__init__.py")
  d=$(mktemp -d "$BANC/echange/paquet-XXXX"); chmod 755 "$d"
  (cd "$HERE" && git ls-files -co --exclude-standard | grep -v '^tests/\|^docs/' |
    tar -czf "$d/Odysseus-$base.tar.gz" --transform "s|^|Odysseus-$base/|" -T -)
  sed "s/^pkgver=.*/pkgver=$base/" "$HERE/packaging/arch/PKGBUILD" > "$d/PKGBUILD"
  dedans "$BANC/arch" bash -c 'cd "/echange/$1" && sh /depot/packaging/arch/build.sh' arch "${d##*/}" 2>&1 | tail -n 1
  dedans "$BANC/arch" bash -c 'namcap "/echange/$1/PKGBUILD" "/echange/$1"/*-any.pkg.tar.zst | grep " E: " || true' arch "${d##*/}"
  dedans "$BANC/arch" python3 /depot/tools/demo-home.py "/echange/${d##*/}/maison" > /dev/null
  chmod -R a+rX "$d"
  racine vierge xorg-server-xvfb xorg-xauth
  # par pacman, depuis un dépôt qui a la forme de celui de GitHub (packaging/arch/build.sh)
  printf '\n[odysseus]\nSigLevel = Optional TrustAll\nServer = file:///echange/%s\n' "${d##*/}" >> "$BANC/vierge/etc/pacman.conf"
  dedans "$BANC/vierge" pacman -Syu --noconfirm --noprogressbar odysseus-file-manager > "$d/pacman.txt" 2>&1 || tail -5 "$d/pacman.txt"
  dedans "$BANC/vierge" -u bash -c 'odysseus --version; export XDG_RUNTIME_DIR=$(mktemp -d /tmp/s-XXXX) HOME=$(mktemp -d /tmp/m-XXXX)
    chmod 700 $XDG_RUNTIME_DIR; cp -r "/echange/$1/maison/." $HOME/
    timeout 100 dbus-run-session -- xvfb-run -a -s "-screen 0 1400x1000x24" python3 /depot/tests/tour.py /usr/share/odysseus \
      2> /tmp/erreurs.txt; grep -E "Traceback|CRITICAL" /tmp/erreurs.txt || true' arch "${d##*/}" ;;
run) shift; dedans "$BANC/arch" "$@" ;;
*) sed -n '2,/^set -e/p' "$0" | sed '$d'; exit 1 ;;
esac
