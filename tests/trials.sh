# Épreuves jouées dans la machine de kernel_vm.sh (« epreuve ») : un support ment, un NAS perd le courant. Que reste-t-il des
# fichiers déplacés ? Programmes : mv, nautilus, odysseus, ancien (ANCIEN=/le/code d'une autre version) ; cp, nautilus-copie,
# copie, ancienne-copie : copiés seulement ; archive, ancienne-archive : compressés, puis supprimés (archive-seule : gardés) ;
# smb, nautilus-smb : le même NAS, ouvert par la barre latérale (GVfs) au lieu de fstab ; smb-archive, avec
# ICI=/srv/nas/originaux : les originaux y sont déjà, compressés là-bas puis supprimés. SMB="smb2 leases = no" : un réglage
# de Samba.
export DM_DISABLE_UDEV=1 GSK_RENDERER=cairo GDK_BACKEND=x11 LANGUAGE=fr
trial="python3.12 -W ignore $CODE/tests/trial.py"

through() {      # through OÙ PROGRAMME : tout /srv/ici/essai (ICI, autrement) y va
  local bus="timeout 170 xvfb-run -a dbus-run-session --" quiet=~/.local/share/dbus-1/services
  mkdir -p $quiet; for s in Tracker3.Miner.Files Tracker3.Miner.Extract LocalSearch3; do      # Nautilus les réveille
    printf '[D-BUS Service]\nName=org.freedesktop.%s\nExec=/bin/false\n' $s > $quiet/org.freedesktop.$s.service; done
  case $2 in
    mv) mv "${ICI:-/srv/ici/essai}"/* "$1/" && echo "  mv : terminé";;
    cp) cp -r "${ICI:-/srv/ici/essai}"/* "$1/" && echo "  cp : terminé";;
    nautilus) $bus $trial nautilus "$1";;
    nautilus-copie) $bus $trial nautilus "$1" copie;;
    odysseus) $bus $trial move "$CODE" "$1";;
    copie) $bus $trial move "$CODE" "$1" copie;;
    ancien) $bus $trial move "$ANCIEN" "$1";;
    ancienne-copie) $bus $trial move "$ANCIEN" "$1" copie;;
    archive) $bus $trial pack "$CODE" "$1";;
    archive-seule) $bus $trial pack "$CODE" "$1" garder;;
    ancienne-archive) $bus $trial pack "$ANCIEN" "$1";;
    ancienne-archive-seule) $bus $trial pack "$ANCIEN" "$1" garder;;
    smb) $bus bash -c "$gvfs $trial move $CODE \"\$there\"" _ "$1";;
    smb-archive) $bus bash -c "$gvfs ICI=\"\${there%/*}/${ICI##*/}\" $trial pack $CODE \"\$there\"" _ "$1";;
    nautilus-smb) $bus bash -c "$gvfs $trial nautilus \"\$there\"" _ "$1";;
  esac 2>&1 | grep -E '^  |^mv:'
}
gvfs='export XDG_RUNTIME_DIR=$(mktemp -d); mkdir $XDG_RUNTIME_DIR/gvfs; modprobe fuse; /usr/libexec/gvfsd --no-fuse & sleep 1
  /usr/libexec/gvfsd-fuse $XDG_RUNTIME_DIR/gvfs -f & sleep 1; gio mount -a smb://127.0.0.1/nas < /dev/null
  there="$XDG_RUNTIME_DIR/gvfs/smb-share:server=127.0.0.1,share=nas/${1##*/}"; until [ -d "$there" ]; do sleep 0.2; done;'

to=/media/tof/CLE; mkdir -p $to
blank() {        # blank TYPE DISQUE
  case $1 in
    vfat) mkfs.vfat -F 32 $2;; exfat) mkfs.exfat $2;; ntfs*) mkfs.ntfs -Q -F $2;; *) mkfs.$1 -F $2;;
  esac > /dev/null 2>&1
}
plug() {         # plug TYPE DISQUE : comme udisks
  local o=uid=0,gid=0; modprobe -a $1 2> /dev/null
  case $1 in
    vfat) o+=,fmask=0022,dmask=0022,codepage=437,iocharset=iso8859-1,shortname=mixed,showexec,utf8,flush;;
    exfat) o+=,fmask=0022,dmask=0022,iocharset=utf8;; ntfs3) o+=,windows_names,iocharset=utf8;;
    ntfs-3g) ntfs-3g -o $o,windows_names $2 $to; return;; *) o=relatime;;
  esac
  mount -t $1 -o $o $2 $to
}

cle() {          # cle GENRE TYPE PROGRAMME… : la clé de fake_key.py (CLE=1 devant start), qui ne tient que 100 Mo
  local kind=$1 fs=$2 prog dev=/dev/sda; shift 2
  modprobe -a xhci-pci usb-storage; until [ "$(cat /sys/block/sda/size 2> /dev/null || echo 0)" != 0 ]; do sleep 0.5; done
  unplug() { sync; umount $to 2> /dev/null || umount -l $to; echo 3 > /proc/sys/vm/drop_caches; blockdev --flushbufs $dev; }
  for prog in "$@"; do
    echo "saine 2048" > /partage/ordre; blockdev --flushbufs $dev
    blank $fs $dev; plug $fs $dev; $trial prepare 40 1000000 3 41943040; sync
    case $kind in saine) ;; usée | abîmée) echo "$kind 2048";; *) echo "$kind 100";; esac > /partage/ordre; sleep 0.5
    echo "== clé $kind, $fs, $prog"; through $to $prog; unplug; plug $fs $dev 2> /dev/null; $trial count $to; umount -l $to 2> /dev/null
  done
}

arrache() {      # arrache TYPE SECONDES PROGRAMME… : disque débranché (ou courant du PC coupé) tant de secondes après la fin
  local fs=$1 after=$2 prog dev=/dev/mapper/arrache; shift 2; modprobe dm-mod
  for prog in "$@"; do
    rm -f /dev/shm/arrache.img; truncate -s 400M /dev/shm/arrache.img; L=$(losetup -f --show /dev/shm/arrache.img)
    N=$(blockdev --getsz "$L"); echo "0 $N linear $L 0" | dmsetup create arrache; blank $fs $dev; plug $fs $dev
    $trial prepare 40 1000000 1 62914560; sleep 6; echo "== $fs, $prog : débranché $after s après la fin"; through $to $prog; sleep "$after"
    turn arrache error; pkill -9 -x ntfs-3g; for _i in $(seq 60); do umount $to 2> /dev/null; mountpoint -q $to || break; sleep 0.1; done
    echo 3 > /proc/sys/vm/drop_caches; sleep 1; dmsetup remove --retry arrache      # un disque neuf pour le noyau, sans ses erreurs
    echo "0 $N linear $L 0" | dmsetup create arrache
    plug $fs $dev 2> /dev/null || { echo "  la clé ne se remonte pas ; réparée, elle rend :"; ntfsfix -d $dev 2>&1 | sed 's/^/    /'; plug $fs $dev; }
    $trial count $to; umount $to; dmsetup remove arrache; losetup -d "$L"
  done
}
turn() { dmsetup suspend --noflush --nolockfs $1; echo "0 $N $2" | dmsetup reload $1; dmsetup resume $1; }

# Le courant du NAS : son disque refuse tout d'un coup, plus un paquet ne passe, puis il redémarre. Ce qui n'était que dans sa
# mémoire est perdu.
server() {       # server TYPE SYSTÈME : un serveur neuf, dont le disque peut disparaître
  T=$1 D=/srv/${1/cifs/nas} L=; disk() { :; }; modprobe -a dm-mod sch_netem btrfs
  off; rm -f /dev/shm/serveur.img; truncate -s 1500M /dev/shm/serveur.img; L=$(losetup -f --show /dev/shm/serveur.img)
  N=$(blockdev --getsz "$L"); echo "0 $N linear $L 0" | dmsetup create serveur; mkdir -p $D
  mkfs.${2:-ext4} -q /dev/mapper/serveur; mount /dev/mapper/serveur $D
  if [ $T = sshfs ]; then
    mkdir -p $D/coup /mnt/coup; printf '#!/bin/sh\nexec /usr/lib/openssh/sftp-server\n' > /tmp/ssh; chmod +x /tmp/ssh
    modprobe fuse; sshfs -o ssh_command=/tmp/ssh nas:$D/coup /mnt/coup
  else support $T coup; fi
  tc qdisc replace dev lo root netem delay 0.25ms rate 1gbit limit 100000
}
off() {          # tout s'arrête, le banc est rendu propre
  umount -l /mnt/coup /autre/coup 2> /dev/null; stop_service; umount $D 2> /dev/null; tc qdisc del dev lo root 2> /dev/null
  dmsetup remove -f serveur 2> /dev/null; losetup -D
}
stop_service() { case $T in cifs) pkill -9 smbd;; sshfs) pkill -9 sftp-server;; nfs) [ -e /proc/fs/nfsd/threads ] && { exportfs -ua; rpc.nfsd 0; };; esac; }
power_cut() {
  [ $T = cifs ] && tc qdisc replace dev lo root netem loss 100%       # nfsd, lui, dit au revoir à rpcbind
  turn serveur error; stop_service; for _i in $(seq 60); do umount $D 2> /dev/null; mountpoint -q $D || break; sleep 0.1; done
  sleep 2; turn serveur "linear $L 0"; mount /dev/mapper/serveur $D
  tc qdisc replace dev lo root netem delay 0.25ms rate 1gbit limit 100000
  case $T in cifs) smbd -D -s /srv/smb.conf;; nfs) umount /proc/fs/nfsd; nfs_again;; esac
}
nfs_again() {
  mount -t nfsd nfsd /proc/fs/nfsd; exportfs -i -o rw,no_root_squash,insecure,no_subtree_check,fsid=0,sync 127.0.0.1:/srv/nfs
  echo 10 > /proc/fs/nfsd/nfsv4leasetime; echo 10 > /proc/fs/nfsd/nfsv4gracetime; rpc.nfsd -N 3 -V 4 -V 4.2 8
}
kept() { umount /mnt/coup 2> /dev/null || umount -l /mnt/coup; echo 3 > /proc/sys/vm/drop_caches; $trial count $D/coup; }

pendant() {      # pendant TYPE Mo PROGRAMME… : le courant saute quand tant de Mo d'un film de 600 Mo sont arrivés
  local type=$1 after=$2 prog; shift 2
  for prog in "$@"; do
    server $type; $trial prepare 0 0 1 629145600; rm -f /tmp/fini; (through /mnt/coup $prog > /tmp/dit; touch /tmp/fini) &
    until [ "$(du -sm $D/coup | cut -f1)" -ge "$after" ] || [ -e /tmp/fini ]; do sleep 0.1; done
    echo "== $type, $prog : courant du NAS coupé, $(du -sm $D/coup | cut -f1) Mo arrivés"; power_cut
    until [ -e /tmp/fini ]; do sleep 0.2; done; cat /tmp/dit; kept
  done; off
}
apres() {        # apres TYPE SECONDES [ext4|btrfs] PROGRAMME… : le courant saute après la fin. QUOI : photos, taille, films, taille
  local type=$1 after=$2 fs=ext4 prog; shift 2; case $1 in ext4 | btrfs) fs=$1; shift;; esac
  for prog in "$@"; do
    server $type $fs; $trial prepare ${QUOI:-40 1000000 1 62914560}; sleep 6; rm -f /tmp/{deplace,revenu,fini}
    (through /mnt/coup $prog > /tmp/dit; touch /tmp/fini) & until [ -e /tmp/deplace ] || [ -e /tmp/fini ]; do sleep 0.1; done
    sleep "$after"; echo "== $type ($fs), $prog : courant du NAS coupé $after s après la fin"; power_cut; touch /tmp/revenu
    until [ -e /tmp/fini ]; do sleep 0.2; done; cat /tmp/dit; kept
  done; off
}
echange() {      # echange PROGRAMME… : NFS ; on déplace vers ici un film, huit documents, un film. Pendant le premier film, un
  local prog n lost far=/srv/nfs/echange to=/srv/ici/recus      # collègue met sa version à la place des huit, et range
  export ICI=/mnt/echange/essai; modprobe sch_netem             # l'ancienne ailleurs
  tc qdisc replace dev lo root netem rate 100mbit limit 100000
  for prog in "$@"; do
    support nfs echange; mkdir $far/{essai,rangees,neuves}; rm -rf $to; mkdir $to; lost=0
    head -c 60M /dev/urandom | tee "$far/essai/0 film.mkv" > "$far/essai/z film.mkv"
    for n in $(seq 8); do echo "version $n" > $far/essai/note$n; echo "nouvelle version $n" > $far/neuves/$n; done
    sync; ls -l $ICI > /dev/null; echo "== nfs, $prog : huit documents échangés par un collègue"
    rm -f /tmp/pret; $trial colleague $far $to & until [ -e /tmp/pret ]; do sleep 0.1; done
    through $to $prog > /tmp/dit; wait; cat /tmp/dit
    find $far $to ~/.local/share/Trash -type f -size -2 -exec cat {} + > /tmp/reste
    for n in $(seq 8); do grep -qx "nouvelle version $n" /tmp/reste || lost=$((lost + 1)); done
    echo "  ses versions : $(cat $to/note* 2> /dev/null | grep -c nouvelle) arrivées ici, PERDUES : $lost"
  done; tc qdisc del dev lo root
}
