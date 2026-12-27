#!/bin/sh
# Dans un Arch (conteneur archlinux:base-devel sur GitHub, voir .github/workflows/release-deb.yml), en root, dans un
# dossier qui contient PKGBUILD et Odysseus-X.tar.gz : le paquet, et le sommaire qui fait de la Release un dépôt pacman.
set -e
pacman -Syu --noconfirm --noprogressbar --needed python
chown nobody .
PACKAGER='Tof, with GitHub Actions <https://github.com/ToFpon/Odysseus>' runuser -u nobody -- makepkg --nodeps --noconfirm
repo-add odysseus.db.tar.gz odysseus-file-manager-*-any.pkg.tar.zst
