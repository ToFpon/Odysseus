#!/bin/bash
# Odysseus sur le VRAI noyau d'Ubuntu 24.04, dans QEMU : NAS montés par fstab (cifs, nfs), clés USB (vfat, exfat, ntfs3,
# ntfs-3g), que le bac à sable ne sait pas monter. La machine voit le disque d'ici en lecture seule ; ce qu'elle écrit
# reste dans sa mémoire. Root ; apt install qemu-system-x86 busybox-static cpio zstd samba cifs-utils nfs-kernel-server
# dosfstools exfatprogs ntfs-3g
#
#   export BANC=/un/dossier              le noyau (170 Mo, téléchargé une fois) et la machine
#   export NOYAU=linux-image-generic-hwe-24.04     un plus récent, celui des systèmes à jour ; dans un BANC à lui
#   tests/kernel_vm.sh start             une minute ; stop pour finir
#   tests/kernel_vm.sh test cifs question_cases.ToolTest question_cases.QuestionTest
#   tests/kernel_vm.sh marathon vfat 1000 60 [--seul] [--pertes] [--sans-corbeille] [--coupures]     graine, secondes
#       [--collegue : l'autre programme est sur un autre PC] [--lien : par un raccourci]
#   tests/kernel_vm.sh run '. /partage/support.sh; support exfat cle; ls -la /mnt/cle' [secondes]
#   PLUS='-drive file=disque.img,format=raw,if=virtio' devant start : un disque de plus, qui dure (couper le courant…)
#   MEMOIRE=6000 devant start : en Mo ; deux machines à la fois n'en demandent pas plus
#   tests/kernel_vm.sh epreuve … (trials.sh) : que reste-t-il des fichiers déplacés, par mv, nautilus, odysseus…
#       cle boucle exfat mv nautilus odysseus     vers une clé qui ment (fake_key.py) ; CLE=1 devant start
#       arrache ntfs-3g 1 mv odysseus             un disque débranché une seconde après la fin
#       pendant cifs 420 mv odysseus              le NAS perd le courant quand 420 Mo sont arrivés, et redémarre
#       apres cifs 1 btrfs odysseus archive smb   une seconde après la fin ; son disque est en btrfs (cifs, nfs, sshfs)
#       echange mv odysseus                       en NFS, un collègue met les siens à la place de ceux qu'on déplace
#   SIMPLE=1 devant test ou marathon : en simple utilisateur, comme sur un vrai bureau, au lieu de root
#   LIEN=1 devant test : le support est atteint par un raccourci (« ~/Vidéos » → /mnt/nas/Vidéos)
#
# Un NAS, une clé ne reconnaissent un fichier qu'à sa taille et à sa date : QuestionTest et UndoAuditTest y ont des
# échecs connus, AllTest sur une clé aussi (CLAUDE.md, « Vrai noyau »). ToolTest et ExtractionTest doivent passer,
# ColleagueTest sur un NAS. SupportTest imite ces supports dans le bac à sable : sans objet ici, sauf
# test_ghosts_in_the_trash.
set -e
HERE=$(dirname "$(realpath "$0")")
: "${BANC:?export BANC=/un/dossier}"
P=$BANC/partage

prepare() {
  mkdir -p "$BANC"/{deb,noyau,initrd/{bin,mod,proc,sys,dev,host,rw,racine}} "$P"/{a_faire,sorties}
  V=$(ls "$BANC/noyau/lib/modules" 2> /dev/null || true)
  if [ -z "$V" ]; then
    V=$(apt-cache depends "${NOYAU:-linux-image-generic}" | sed -n 's/.*Depends: linux-image-\([0-9].*\)/\1/p' | head -n 1)
    (cd "$BANC/deb" && apt-get download "linux-image-$V" "linux-modules-$V" $(apt-cache pkgnames "linux-modules-extra-$V"))
    for deb in "$BANC"/deb/*.deb; do dpkg -x "$deb" "$BANC/noyau"; done
    rm -f "$BANC"/deb/*.deb
    depmod -b "$BANC/noyau" "$V"
  fi
  : > "$BANC/initrd/mod/ordre"
  for m in fs/netfs/netfs net/9p/9pnet fs/9p/9p net/9p/9pnet_virtio fs/overlayfs/overlay; do
    zstd -qdf "$BANC/noyau/lib/modules/$V/kernel/$m.ko.zst" -o "$BANC/initrd/mod/${m##*/}.ko"
    echo "${m##*/}.ko" >> "$BANC/initrd/mod/ordre"
  done
  cp /bin/busybox "$BANC/initrd/bin/"
  cat > "$BANC/initrd/init" << EOF
#!/bin/busybox sh
B=/bin/busybox
\$B mount -t proc proc /proc; \$B mount -t sysfs sys /sys; \$B mount -t devtmpfs dev /dev
for m in \$(\$B cat /mod/ordre); do \$B insmod /mod/\$m; done
\$B mount -t 9p -o trans=virtio,version=9p2000.L,msize=512000,cache=loose,ro hote /host
\$B mount -t tmpfs -o size=8g,mode=755 rw /rw; \$B mkdir /rw/haut /rw/travail
\$B mount -t overlay -o lowerdir=/host,upperdir=/rw/haut,workdir=/rw/travail overlay /racine
for d in proc sys dev; do \$B mount --move /\$d /racine/\$d; done
exec \$B switch_root /racine /bin/bash $P/init.sh
EOF
  chmod +x "$BANC/initrd/init"
  (cd "$BANC/initrd" && find . | cpio -o -H newc --quiet | gzip -1 > "$BANC/initrd.img")

  # dans la machine : la racine est faite ; un vrai ext4 pour « ici », puis les commandes déposées dans a_faire
  cat > "$P/init.sh" << EOF
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 TMPDIR=/srv/ici
mount -t tmpfs -o mode=755 run /run; mkdir -p /run/lock /dev/pts /dev/shm /partage /lib/modules /srv/ici
mount -t devpts devpts /dev/pts; mount -t tmpfs -o mode=1777,size=5g shm /dev/shm; ln -sf /proc/self/fd /dev/fd
mount --bind $BANC/noyau/lib/modules /lib/modules; ip link set lo up; hostname vm
mount -t 9p -o trans=virtio,version=9p2000.L,msize=512000,cache=none partage /partage
truncate -s 3G /dev/shm/ici.img; mkfs.ext4 -q /dev/shm/ici.img
mount -o loop /dev/shm/ici.img /srv/ici; chmod 1777 /srv/ici
uname -r > /partage/pret
cd /partage/sorties
while sleep 0.3; do
  for c in ../a_faire/*.sh; do
    [ -e "\$c" ] || continue
    n=\$(basename "\$c" .sh); mv "\$c" .
    (setsid bash \$n.sh > \$n.txt 2>&1 < /dev/null; echo \$? > \$n.rc) &
  done
done
EOF
  cat > "$P/support.sh" << 'EOF'
# support TYPE NOM [taille] : un support neuf, vide, monté en /mnt/NOM (clés : options d'udisks sous Ubuntu 24.04)
disk() {         # disk DOSSIER : un vrai disque ext4, dont les numéros d'inodes durent (pas ceux de la racine, un overlay)
  mountpoint -q "$1" && return
  mkdir -p "$1"; truncate -s 900M "/dev/shm/${1##*/}.img"; mkfs.ext4 -q "/dev/shm/${1##*/}.img"
  mount -o loop "/dev/shm/${1##*/}.img" "$1"
}
nas() {          # un vrai serveur Samba ; /srv/nas : ce qu'il a vraiment sur son disque
  disk /srv/nas; mkdir -p /srv/etat; chmod 777 /srv/nas
  cat > /srv/smb.conf << C
[global]
map to guest = Bad User
smb ports = 445
load printers = no
disable spoolss = yes
private dir = /srv/etat
lock directory = /srv/etat
state directory = /srv/etat
cache directory = /srv/etat
pid directory = /srv/etat
ncalrpc dir = /srv/etat
log file = /srv/etat/log
$SMB
[nas]
path = /srv/nas
guest ok = yes
read only = no
force user = root
C
  pgrep -x smbd > /dev/null || smbd -D -s /srv/smb.conf
  for _i in $(seq 20); do ss -ltn | grep -q ':445 ' && return; sleep 0.5; done
}
nfs() {          # un vrai serveur NFS 4.2 ; /srv/nfs : ce qu'il a vraiment
  [ "$(cat /proc/fs/nfsd/threads 2> /dev/null || echo 0)" = 0 ] || return 0
  modprobe nfsd; mkdir -p /proc/fs/nfsd /var/lib/nfs/{rpc_pipefs,v4recovery} /run/rpcbind
  mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd
  mountpoint -q /var/lib/nfs/rpc_pipefs || mount -t rpc_pipefs sunrpc /var/lib/nfs/rpc_pipefs
  disk /srv/nfs
  touch /var/lib/nfs/{etab,rmtab}
  exportfs -i -o rw,no_root_squash,insecure,no_subtree_check,fsid=0,sync 127.0.0.1:/srv/nfs
  echo 10 > /proc/fs/nfsd/nfsv4leasetime; echo 10 > /proc/fs/nfsd/nfsv4gracetime       # au lieu de 90 s
  rpc.nfsd -N 3 -V 4 -V 4.2 8; pgrep -x rpc.mountd > /dev/null || rpc.mountd -N 3
}
serve() { case $1 in cifs) nas;; nfs) nfs;; esac; }
simple() {       # simple CODE commande… : en simple utilisateur, dans une copie du code. as_root lui rend root pour monter
  [ -e /srv/ici/racine ] || { cp /bin/bash /srv/ici/racine; chmod 4755 /srv/ici/racine; }
  local u; u=$(mktemp -d /srv/ici/u-XXXX); mkdir -m 700 "$u"/{h,r,t}; cp -r "$1" "$u/code"; shift
  chown -R 1000:1000 "$u"; chmod 755 "$u" "$u/code"; cd "$u/code/tests"
  setpriv --reuid=1000 --regid=1000 --clear-groups env HOME="$u/h" XDG_RUNTIME_DIR="$u/r" TMPDIR="$u/t" "$@"
}
support() {
  local who=${SIMPLE:+1000}; who=${who:-0}
  local img=/dev/shm/$2.img to=/mnt/$2 o=uid=$who,gid=$who rights=fmask=0022,dmask=0022
  serve "$1"; mkdir -p "$to"; umount -l "$to" 2> /dev/null
  case $1 in
    cifs | nfs) rm -rf "/srv/${1/cifs/nas}/$2"; mkdir -m 777 "/srv/${1/cifs/nas}/$2";;&
    cifs) for _i in $(seq 40); do          # serveur coupé au hasard (--coupures) : encore
        mount -t cifs "//127.0.0.1/nas/$2" "$to" -o guest,$o,iocharset=utf8 && break; sleep 0.5; done
      mkdir -p "/autre/$2"                 # le même, vu d'un autre PC : une connexion à lui, à qui Samba parle à part
      mount -t cifs "//127.0.0.1/nas/$2" "/autre/$2" -o guest,$o,iocharset=utf8,nosharesock,actimeo=0;;
    nfs) for _i in $(seq 40); do mount -t nfs -o vers=4.2 "127.0.0.1:/$2" "$to" 2> /dev/null && break; sleep 0.5; done;;
    *) rm -f "$img"; truncate -s "${3:-300M}" "$img";;&
    vfat) mkfs.vfat -F 32 "$img" > /dev/null
      o+=,$rights,codepage=437,iocharset=iso8859-1,shortname=mixed,showexec,utf8,flush
      mount -t vfat -o "loop,$o" "$img" "$to";;
    exfat) mkfs.exfat "$img" > /dev/null; mount -t exfat -o "loop,$o,$rights,iocharset=utf8" "$img" "$to";;
    ntfs*) mkfs.ntfs -Q -F "$img" > /dev/null 2>&1;;&
    ntfs3) mount -t ntfs3 -o "loop,$o,windows_names,iocharset=utf8,prealloc" "$img" "$to";;
    ntfs-3g) ntfs-3g -o "$o,windows_names" "$(losetup -f --show "$img")" "$to";;
    ext4) mkfs.ext4 -q "$img"; mount -o loop "$img" "$to";;
  esac
  case $1 in nfs | ext4) chown "$who:$who" "$to";; esac
}
EOF
}

run() {          # une commande dans la machine : attend, montre ce qu'elle a dit
  local n; n=$(date +%s%N); printf '%s\n' "$1" > "$P/.$n"; mv "$P/.$n" "$P/a_faire/$n.sh"
  for _i in $(seq $((${2:-90} * 4))); do [ -s "$P/sorties/$n.rc" ] && break; sleep 0.25; done
  cat "$P/sorties/$n.txt"
  [ -s "$P/sorties/$n.rc" ] || { echo "pas fini : $n"; return 1; }
}

here() {         # une copie neuve à chaque fois : la machine garde en mémoire ce qu'elle a déjà lu
  local c; c=$(mktemp -d "$BANC/code-XXXX"); cp -r "$HERE"/../{odysseus,data,tests} "$c"; echo "$c"
}

as=". /partage/support.sh; export SIMPLE=$SIMPLE LIEN=$LIEN"
player() {       # la commande qui joue les essais de ce code, tel délai au plus
  local py="timeout $2 dbus-run-session -- python3.12 -u -W ignore"
  [ "$SIMPLE" ] && echo "simple $1 $py on_support.py" || echo "$py $1/tests/on_support.py"
}

case $1 in
  start)
    [ -e "$BANC/vm.pid" ] && kill -0 "$(cat "$BANC/vm.pid")" 2> /dev/null && { echo "déjà en marche"; exit; }
    prepare; rm -f "$P/pret"
    if [ "$CLE" ]; then
      rm -f "$BANC/cle.sock"; setsid python3 "$HERE/fake_key.py" "$BANC/cle.sock" "$P/ordre" > "$BANC/cle.txt" 2>&1 < /dev/null & echo $! > "$BANC/cle.pid"
      until [ -S "$BANC/cle.sock" ]; do sleep 0.1; done
      PLUS+=" -device qemu-xhci -drive if=none,id=cle,file=nbd:unix:$BANC/cle.sock,format=raw,cache=none"
      PLUS+=" -device usb-storage,drive=cle,removable=on"
    fi
    setsid qemu-system-x86_64 -accel tcg,thread=multi -cpu max,la57=off -smp 4 -m "${MEMOIRE:-9216}" -nographic -no-reboot -net none \
      -kernel "$BANC"/noyau/boot/vmlinuz-* -initrd "$BANC/initrd.img" \
      -append "console=ttyS0 loglevel=4 panic=5 mitigations=off" \
      -virtfs local,path=/,mount_tag=hote,security_model=passthrough,readonly=on,multidevs=remap \
      -virtfs "local,path=$P,mount_tag=partage,security_model=none" -pidfile "$BANC/vm.pid" $PLUS \
      > "$BANC/console.txt" 2>&1 < /dev/null &
    for _i in $(seq 180); do [ -s "$P/pret" ] && break; sleep 1; done
    [ -s "$P/pret" ] && echo "noyau $(cat "$P/pret")" || { tail -n 20 "$BANC/console.txt"; exit 1; };;
  stop)
    kill "$(cat "$BANC/vm.pid")"
    [ -e "$BANC/cle.pid" ] && { kill "$(cat "$BANC/cle.pid")"; rm "$BANC/cle.pid"; };;
  run) run "$2" "$3";;
  test)          # chaque classe dans son processus, sur son support à elle
    c=$(here); trap 'rm -rf "$c"' EXIT; kind=$2 n=0 jobs=; shift 2
    for class in "$@"; do
      n=$((n + 1)) name=t$$-$n
      py="$(player "$c" 900)"
      jobs+="(support $kind $name; $py test $kind /mnt/$name $class; umount -l /mnt/$name /autre/$name; rm -f /dev/shm/$name.img) & "
    done
    run "$as; serve $kind; $jobs wait" 930;;
  epreuve)
    c=$(here); trap 'rm -rf "$c"' EXIT; shift
    run "$as; export CODE=$c ANCIEN=$ANCIEN; . $c/tests/trials.sh; $*" 1200;;
  marathon)
    c=$(here); trap 'rm -rf "$c"' EXIT; shift
    run "$as; $(player "$c" $(($3 + 60))) marathon $*" $(($3 + 60));;
  *) sed -n '2,/^set -e/{/^#/p}' "$0";;
esac
