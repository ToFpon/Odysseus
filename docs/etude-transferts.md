# « J'admets un défaut, jamais une perte. »

Étude demandée par Tof et Codex, décembre 2026. On déplace des fichiers, une panne arrive, puis on compte à l'octet près ce qui
reste. Odysseus « 3.0.0 » est la version d'avant cette étude ; « maintenant », la 3.0.1, qui en est sortie.

**La méthode.** Le vrai noyau d'Ubuntu 24.04 (6.8) et celui des systèmes à jour (7.0), dans une machine virtuelle : vrai Samba, vrai
NFS, vrai Nautilus 46, et une clé USB simulée que Linux prend pour une vraie. 40 photos de 1 Mo et un à trois films. « Perdu » = plus
nulle part : ni ici, ni à la corbeille, ni là-bas, même sous un autre nom.

## Ce qui se perd

### Une clé USB qui ment

Fausse clé, vendue pour bien plus qu'elle ne tient (ici, 2 Go annoncés, 100 Mo tenus : le reste est jeté, ou réécrit par-dessus le
début) ; clé en fin de vie. Elle répond « écrit », et ne garde rien. 43 fichiers déplacés, en exFAT :

| Perdus sur 43 | mv | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| le trop-plein est jeté | 2 | 41 | 2 | **0** |
| le trop-plein écrase le début | 43 | 43 | 43 | **0** |
| elle n'écrit plus rien | 43 | 43 | 43 | **0** |

### Une clé retirée une seconde après « terminé », sans l'éjecter

41 fichiers **déplacés** : ceux qui sont perdus.

| | mv | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| FAT32 | 0 | 0 | 0 | **0** |
| exFAT | 39 | 41 | 0 | **0** |
| NTFS | 41 | 41 | 0 | **0** |
| ext4 | 41 | 41 | 0 | **0** |

41 fichiers **copiés** : ceux qui manquent sur la clé (les originaux sont toujours ici). « 1 » : il y est, sous un nom caché.

| | cp | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| FAT32 | 0 | 0 | 41 | **0** |
| exFAT | 41 | 41 | 1 | **0** |
| NTFS | 41 | 41 | 1, une fois réparé | **0** |
| ext4 | 41 | 41 | 1 | **0** |

NTFS : avec `mv`, `cp`, Nautilus, et une copie par la 3.0.0, le disque ne se remonte même plus ; il faut le réparer, et tout ce
qu'il contenait d'autre attend jusque-là. Une archive créée sur la clé par la 3.0.0 y manquait aussi (FAT32, exFAT, ext4) ;
maintenant, elle y est, entière.

Ces défauts de la 3.0.0 (rien de perdu, mais une clé vide) venaient d'un oubli : mettre sur la clé le contenu d'un fichier n'y met
pas le nom qu'on lui donne ensuite. Sur FAT32, `cp` et Nautilus faisaient mieux qu'Odysseus.

### Un NAS qui perd le courant, puis redémarre

NAS monté par fstab :

| | mv | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| SMB (Windows, Samba), au milieu d'un film : film perdu | 2 fois sur 4 | 2 fois sur 2 | 1 fois sur 8 | **0 fois sur 7** |
| SMB, une seconde après la fin, 41 fichiers | 41 là-bas | 41 là-bas | 40, et un sous un nom caché | **41 là-bas** |
| NFS, dans les deux cas | rien de perdu | rien de perdu | rien de perdu | rien de perdu |

Au milieu du film, le noyau refait la connexion et écrit la suite sans rien dire à personne : le film est là-bas, de la bonne
taille, avec un trou ; l'original est parti. Maintenant : « Le serveur s'est absenté pendant la copie, et n'a pas tout gardé »,
et l'original reste.

Après un outil d'Odysseus, sur un NAS SMB, courant coupé une seconde après « terminé » : avec la 3.0.0, l'archive était vide et les
photos à la corbeille ; les fichiers extraits étaient vides et l'archive à la corbeille. Maintenant, tout est là-bas.

NAS ouvert par la barre latérale (« smb:// », par GVfs), 41 fichiers déplacés :

| Courant coupé là-bas… : perdus sur 41 | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|
| une seconde après « terminé » | 40 | 41 | **0** (disque en ext4 et en btrfs) |
| 10 secondes après | | 40 | **0** |
| 40 secondes après (45 pour « maintenant ») | | 0 | **0** |

Le NAS répond « reçu » dès que c'est dans sa mémoire, et l'écrit sur son disque dans la demi-minute. Monté par fstab, on peut lui
demander de l'écrire tout de suite ; ouvert par la barre latérale, non : ni GVfs ni la bibliothèque de Samba ne savent le faire.
Choix de Tof, **« corbeille deux minutes »** : les originaux d'un déplacement vers un tel NAS vont à la corbeille au lieu d'être
supprimés. Deux minutes plus tard, ils en sortent tout seuls, un par un, chacun dès que sa copie a été relue là-bas (sa taille, son
début et sa fin ; tout son contenu si elle a changé de date depuis) et s'il n'y a rien de plus dans l'original. Sinon il y reste, et
c'est dit. (Dans la 3.0.2, tout était contrôlé, puis tout retiré : Codex a vu que ce qu'un programme enregistrait entre les deux dans
un original partait avec lui.)

- Fermer la fenêtre n'y change rien, Odysseus reste jusque-là ; session fermée ou PC éteint, ils restent à la corbeille.
- Là où il n'y a pas de corbeille (un téléphone, un autre NAS, un disque plein), et depuis Google Drive, où « supprimé » veut dire
  pour de bon, c'est l'opération elle-même qui attend les deux minutes avant de vérifier et de retirer ; « Annuler » garde tout.
  Pareil pour « compresser » et « extraire » en supprimant l'original, quand il est lui-même sur un tel NAS. Un film compressé
  là-bas, courant coupé 7 secondes après « terminé » : il ne restait ni le film ni l'archive ; maintenant, le film est toujours là.
- Un fichier choisi **seul**, déplacé d'un tel NAS à un autre ou d'un téléphone vers un NAS, ne passait pas par la copie
  d'Odysseus : pour Linux, tout ce qui est dans la barre latérale est sur un même « disque ». GVfs le copiait, puis supprimait
  aussitôt l'original, sans rien vérifier. Trouvé en regardant la barre d'avancement ; il est maintenant copié, relu et gardé
  comme le reste.
- Ce que ça coûte : la place n'est rendue qu'au bout de deux minutes.

### Odysseus tué net

Tué à chaque étape de 14 opérations. 3.0.0 : 140 arrêts sur 213 laissaient un morceau sous un nom caché, dont 5 fois le fichier de
l'utilisateur lui-même ; aucun contenu perdu, mais il fallait savoir où chercher. Maintenant, 307 arrêts : tout est rangé au
démarrage suivant.

### Un document échangé par un collègue, sur un NAS en NFS

Trouvé par le marathon : des gestes au hasard, pendant qu'un collègue range, enregistre et échange des fichiers depuis un autre PC.
On déplace vers ici un film et huit documents ; pendant le film, il range les huit ailleurs et met ses nouvelles versions à leur
place. Linux, de mémoire, ouvre encore les anciennes ; elles sont copiées, puis « note1 »… « note8 » sont effacés là-bas : ce sont
les nouvelles.

| Nouvelles versions perdues sur 8 | mv | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| Linux 6.8 et 7.0 | 0 | 0 | 8 | **0** |

`mv` et Nautilus y échappent ici par chance : ils retirent chaque original aussitôt copié, et ce premier retrait remet le noyau
d'accord avec le serveur. Odysseus les retire tous à la fin, une fois sûr que tout est arrivé : plus prudent partout ailleurs, et
c'était le piège.

Le noyau a le droit d'être en retard, une minute au plus. Mais depuis un changement de Linux 6.19 (novembre 2025, commit
`0f900f11002f`), déjà repris dans les noyaux d'Ubuntu 24.04, un fichier ouvert de cette façon lui fait croire que ce nom est
garanti : il n'en démord plus pendant des minutes, même quand on exige qu'il redemande au serveur. Vérifié avec le seul `mv` : un
collègue échange huit documents, un programme d'ici ouvre encore les anciens, et l'on déplace le tout plus d'une minute après.
Linux 6.18 n'en perd aucun ; Linux 6.19, 7.4 (le plus récent) et les deux noyaux d'Ubuntu 24.04 (6.8 et 7.0), huit sur huit, sans
les avoir jamais lus.

Maintenant, Odysseus ouvre les originaux sans que le serveur les confie à ce PC, et relit leur dossier avant de les retirer : la
liste, elle, dit toujours vrai.
Rien de plus à payer : 8 à 9 requêtes par fichier déplacé, au lieu de 9 à 11.

## Les pistes, une par une

1. **Remplacement transactionnel.** `_swap_into` l'était déjà : le nouveau complet à côté, l'ancien mis de côté si le serveur le
   demande, l'échange, puis seulement le retrait de l'ancien. Ajouté : l'échange attend que le contenu soit vraiment sur le disque du
   NAS, et les noms provisoires sont notés dans un carnet.
2. **Empreinte.** Pas d'empreinte : au moment de vérifier, l'original est encore là, donc tout est relu sur la clé et comparé à lui,
   octet par octet. C'est plus sûr qu'une empreinte, et il n'y a rien à calculer ni à garder. Deux conditions, sans lesquelles la
   vérification est une illusion :
   - lire en contournant la mémoire du PC (O_DIRECT). Clé usée, film de 60 Mo : `cp` et `sync` disent que tout va bien ; une
     empreinte SHA-256 relue normalement répond « identique », sans avoir lu un seul octet sur la clé ; en lecture directe, la
     différence se voit dès le premier Mo (exFAT, FAT32, ext4).
   - relire à la toute fin, pas fichier par fichier : une fausse clé écrase en route ce qu'elle avait bien gardé.

   Pas sur un NAS : c'est la mémoire du serveur qui répond. Disque de NAS usé, tout relu par le réseau : 0 erreur, et 43 fichiers
   perdus sur 43, pour deux fois le temps et deux fois le trafic.
3. **Journal.** Le nom provisoire est noté avant de servir. Au démarrage, ou au retour du disque : morceau inachevé à la corbeille,
   fichier complet remis à son nom. Tout nom caché qui n'est pas dans le carnet est laissé : sur un NAS, il est peut-être à un autre
   PC, qui copie en ce moment.
4. **Mesures.** Plus bas.
5. **Le dire.** Pendant la relecture, la fenêtre de progression écrit « Tout est relu sur le support avant de retirer les
   originaux ». Une clé démasquée : une alerte, une seule, et tous les originaux sont encore là.
6. **Garanti, ou dépend d'autrui.** Plus bas aussi.

## Ce que ça coûte

Une clé ordinaire (simulée : 18 Mo/s en écriture, 87 en lecture), secondes jusqu'à « on peut la retirer » :

| | mv | Nautilus | 3.0.0 | maintenant |
|---|---|---|---|---|
| un film de 300 Mo | 16,0 | 16,0 (« terminé » après 0,3) | 15,7 | 19,3 |
| 150 photos de 2 Mo | 15,9 | 16,9 (« terminé » après 1,3) | 16,7 | 20,3 |
| 3 000 fichiers de 10 Ko | 2,5 | | 15,0 | 16,1 |

Un quart de temps en plus pour déplacer ; rien de sensible pour copier. Sur un disque USB rapide, la relecture pèse davantage : 1 Go
en 1,8 s au lieu de 1,0. L'original est lu deux fois : depuis un téléphone ou un NAS lent, cela se sent.

Un NAS (1 Gbit/s ; processeur émulé, donc des ordres de grandeur) : rien de plus qu'avant.

| secondes | mv | Nautilus | 3.0.0 | maintenant | si tout était relu |
|---|---|---|---|---|---|
| SMB, un film de 100 Mo | 7,8 | 14,5 | 8,5 | 6,5 | 11,5 |
| SMB, 300 fichiers de 20 Ko | 16,8 | 55,6 | 33,5 | 30,4 | 34,7 |
| NFS, un film de 100 Mo | 10,8 | 12,5 | 4,1 | 5,6 | 11,2 |
| NFS, 300 fichiers de 20 Ko | 15,7 | 48,2 | 25,4 | 24,6 | 31,7 |

## Ce qui est garanti, ce qui ne l'est pas

Odysseus s'en charge :
- aucun original ne part d'ici avant que sa copie soit complète, mise sur le disque de là-bas, et relue sur la clé si c'en est une
  (un NAS ouvert par la barre latérale ne sait pas répondre là-dessus : deux minutes d'attente, puis un contrôle) ;
- « terminé » veut dire écrit sur la clé, noms compris ;
- une opération coupée net est rangée au démarrage suivant ;
- un original qu'un programme de ce PC a encore ouvert pour y écrire (téléchargement, enregistrement) reste, avec sa copie, même sur un
  NAS ;
- dans le doute, les deux restent, et c'est dit.

Dépend d'autrui, et reste écrit comme limite :
- ce qu'une opération **précédente** avait mis sur une fausse clé, et que la suivante écrase ;
- la mémoire propre à la clé, qui peut mentir une fois retirée ;
- sur un NAS, un document échangé par un collègue contre un autre de même taille et de même date, à la nanoseconde près ;
- un NAS dont le disque est usé, ou réglé pour répondre « écrit » sans écrire (« strict sync = no », NFS « async ») ;
- sur un NAS, ce qu'un collègue enregistre entre le dernier regard sur un fichier et son retrait : le temps d'une question (FTP : une
  seconde). GVfs supprime par le nom, sans pouvoir y mettre de condition ;
- sur un NAS ouvert par la barre latérale, ce qu'on **réécrit** (photo pivotée, texte remplacé) : là, rien n'attend à la corbeille ;
  Ctrl+Z d'un déplacement entre deux de ces NAS n'attend pas non plus. Et le milieu d'une copie n'y est relu que si sa date a changé,
  à la seconde près.

## Rejouer

```sh
export BANC=/un/dossier; CLE=1 tests/kernel_vm.sh start
tests/kernel_vm.sh epreuve cle boucle exfat mv nautilus odysseus
tests/kernel_vm.sh epreuve arrache vfat 1 cp copie nautilus-copie
tests/kernel_vm.sh epreuve pendant cifs 420 mv odysseus
tests/kernel_vm.sh epreuve apres cifs 1 ext4 odysseus archive smb
tests/kernel_vm.sh epreuve 'export ICI=/srv/nas/originaux QUOI="0 0 1 20000000"; apres cifs 7 smb-archive'
tests/kernel_vm.sh epreuve echange mv nautilus odysseus
python3.12 -m unittest discover -s tests -p test_unfinished.py       # Odysseus tué à chaque étape
```

`ANCIEN=/le/code/d'une/autre/version` devant, et « ancien » dans la liste, pour comparer deux versions. `NOYAU` : un autre noyau.
