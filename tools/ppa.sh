#!/bin/sh
# Publie sur le PPA la version indiquée en tête de debian/changelog, pour chaque version d'Ubuntu :
# noble (24.04, Zorin OS 18) telle qu'écrite dans le changelog, puis resolute (26.04) et stonking
# (26.10), même entrée renommée « X~resolute1 », « X~stonking1 » (le paquet est le même : Python, architecture « all »).
#   tools/ppa.sh           construit les paquets source, les signe et les envoie sur ppa:nourpon/odysseus
#   tools/ppa.sh --build   construit et signe seulement (rien n'est envoyé)
#
# Une fois : sudo apt install devscripts debhelper dh-python dput lintian lftp
#            + une clé GPG enregistrée sur Launchpad, pour l'adresse du changelog.
#            + si son nom n'est pas « Tof » (celui du changelog), debsign ne la trouve pas :
#              echo 'DEBSIGN_KEYID=EMPREINTE_DE_LA_CLÉ' >> ~/.devscripts   (gpg --list-secret-keys)
# Nouvelle version : dch -v 1.0.1~noble1 "…" (puis dch -r), commit, tools/ppa.sh
# Le .deb de GitHub (« Releases », Debian & co) : publié par l'Action au commit « Version X ».
# Puis le site (tools/site.sh, pages perso Free par FTP, identifiants dans ~/.netrc).
set -e
PPA="ppa:nourpon/odysseus"
SERIES="noble resolute stonking"            # la première est celle du changelog
cd "$(dirname "$0")/.."
if [ -n "$(git status --porcelain)" ]; then
    echo "Des modifications ne sont pas commitées : le paquet doit correspondre au dépôt."
    exit 1
fi
# Un « à » (octets C3 A0) en FIN de ligne du changelog : sur resolute, l'octet A0 est pris pour une espace
# et coupé, le champ « Changes » devient de l'UTF-8 invalide et Launchpad plante à la réception
# (« Failed to upload », OOPS — vu sur Odysseus 2.0.1). Remettre « à » au début de la ligne suivante.
if LC_ALL=C grep -n "$(printf '\240')\$" debian/changelog; then
    echo "debian/changelog : ligne(s) ci-dessus finissant par « à » (ou un autre caractère en ...A0) :"
    echo "passer ce caractère au début de la ligne suivante, sinon Launchpad refuse le paquet resolute."
    exit 1
fi
VERSION=$(dpkg-parsechangelog -S Version)
DIST=$(dpkg-parsechangelog -S Distribution)
if [ "$DIST" = "UNRELEASED" ]; then
    echo "debian/changelog est encore en UNRELEASED : terminer l'entrée avec « dch -r »."
    exit 1
fi
FIRST=${SERIES%% *}
if [ "$DIST" != "$FIRST" ]; then
    echo "debian/changelog vise « $DIST » : la première entrée doit viser « $FIRST »."
    exit 1
fi
OUT=$(mktemp -d)
for S in $SERIES; do
    V=$(echo "$VERSION" | sed "s/~$FIRST/~$S/")
    DIR="$OUT/$S/odysseus-$V"
    mkdir -p "$DIR"
    git archive HEAD | tar -x -C "$DIR"
    # même entrée, autre version d'Ubuntu (« 1.5.2~noble1) noble; » → « 1.5.2~resolute1) resolute; »)
    sed -i "1s/($VERSION) $FIRST;/($V) $S;/" "$DIR/debian/changelog"
    (cd "$DIR" && debuild -S -d)       # signé avec la clé GPG du changelog
    lintian "$OUT/$S/odysseus_${V}_source.changes" || true
done
if [ "$1" = "--build" ]; then
    echo "Paquets source signés dans $OUT (rien n'a été envoyé)."
    exit 0
fi
for S in $SERIES; do
    V=$(echo "$VERSION" | sed "s/~$FIRST/~$S/")
    dput "$PPA" "$OUT/$S/odysseus_${V}_source.changes"
done
echo "Envoyé ($SERIES). Launchpad les construit en quelques minutes : https://launchpad.net/~nourpon/+archive/ubuntu/odysseus/+packages"

echo "Le .deb pour GitHub (Releases) est publié par l'Action dès le commit « Version X » : rien à faire ici."

# Site de présentation (pages perso Free, FTP) : envoyé à chaque publication pour ne pas l'oublier.
# Un échec n'annule rien de ce qui précède (le PPA est déjà parti).
tools/site.sh || echo "Le site pourra être envoyé plus tard : tools/site.sh"
