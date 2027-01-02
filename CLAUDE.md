# Odysseus — notes de travail

Gestionnaire de fichiers GTK4 / libadwaita en Python, look Nautilus, intégrant les extensions de
`ToFpon/nautilus-extensions` (dépôt en lecture seule) ; moteur d'archives maison sur 7-Zip.

## Règles

- **« J'ADMETS UN DÉFAUT, JAMAIS UNE PERTE. »** (Tof et Codex, décembre 2026) Elle passe avant toutes les autres :
  - dans le doute (est-ce le même fichier ? est-il vraiment arrivé ?), GARDER LES DEUX et le dire. Un « (2) » de trop, une question
    reposée, une opération refusée ou plus lente se pardonnent ; un fichier disparu sans un mot, non ;
  - rien n'est retiré ni remplacé avant que ce qui en tient lieu soit PROUVÉ là-bas : complet, mis sur le disque, et relu quand le
    support ment peut-être (« SUPPORTS QUI MENTENT ») ;
  - ce qui dépend d'autrui (noyau, serveur, clé) est vérifié si l'on peut, sinon écrit ici comme limite : ne jamais annoncer une
    vérification qui n'en est pas une ;
  - une perte corrigée = un essai qui échoue sur l'ancien code.
- Le principe : l'utilisateur doit avoir l'impression d'utiliser Nautilus, sans ses lacunes. Même
  apparence, mêmes gestes, mêmes libellés ; ce qui manque à Nautilus (double panneau, archives qu'on
  parcourt et dont on glisse le contenu, tri dans le menu du fond…) s'ajoute sans le dépayser.
- Répondre à Tof en français, tutoiement, avis francs. Messages de commit en français.
- Dossiers des dépôts chez Tof (la casse compte, dans les commandes à lui donner) : ~/argos, ~/Calypso,
  ~/Ithaca, ~/Nausicaa, ~/Odysseus, ~/Sirene, ~/Telemaque. Toujours donner les commandes complètes, `git pull` compris.
- Cible : Zorin OS 18.1 (Ubuntu 24.04, GNOME 46, X11, GTK 4.14, libadwaita 1.5). Pas d'API plus récente.
  Validé aussi par des utilisateurs sous Wayland (Zorin 18) ; Ubuntu 26.04 (GNOME 50, Wayland seul) :
  premier essai rapide concluant (lancement, navigation), retours sur la durée attendus.
  Debian 13 (GNOME) : installé par `install.sh`, fonctionne (retour d'utilisateur) ; Debian 12 trop ancien
  (GTK 4.8, libadwaita 1.2).
  PCLinuxOS Debian sous KDE Plasma : le .deb resolute (Launchpad) s'installe et fonctionne, rendu correct
  (Adwaita sombre ; libadwaita ne suit pas le thème KDE, seulement clair / sombre) — vidéo d'un utilisateur.
  Pop!_OS 24.04 sous COSMIC 1.11 (base Ubuntu 24.04, PPA noble) : fonctionne, premier retour d'utilisateur
  (pas tout essayé).
  Arch / Manjaro GNOME (demande de Tof pour un ami, décembre 2026) : essayé en entier sur un Arch à jour (`tests/arch.sh` :
  GTK 4.24, libadwaita 1.10, GNOME 51, Python 3.14, 7-Zip 26 ; X11 et Wayland). Vrai Manjaro stable essayé aussi (28/12/2026, 3.0.2 posée par
  les trois lignes du README) : mêmes versions, pacman, pamac et le tour de l'application sans erreur. À rejouer avant chaque version : le README le
  promet, et Arch montre avant les autres ce que casseront les prochaines Ubuntu et Debian (les liens des archives, plus bas).
  AUR : fermé aux nouveaux comptes depuis l'été 2026 (vagues de paquets piégés), « when it's ready » (rapport d'Arch de
  novembre). Donc le robot GitHub pose dans chaque Release le paquet d'Arch et odysseus.db, qui fait de la dernière Release un
  dépôt pacman (`packaging/arch/`, trois lignes de /etc/pacman.conf dans le README). PIÈGE : une Release sans odysseus.db
  bloquerait « pacman -Syu » de TOUT le système chez ceux qui l'ont ajouté → tout est construit avant de publier. Nom du paquet :
  « odysseus » est pris sur l'AUR par un navigateur Web, que yay ou pamac prendraient pour notre mise à jour →
  `odysseus-file-manager`. Le jour où l'AUR rouvre : compte et clé SSH de Tof, ce PKGBUILD avec la vraie empreinte, .SRCINFO,
  LICENSE 0BSD (celle de la recette).
  PPA : `tools/ppa.sh` envoie la même entrée du changelog pour noble (24.04), stonking (26.10) et resolute (26.04,
  version « X~resolute1 », réécrite dans une copie) ; le changelog du dépôt ne vise que noble.
  Nouvelle Ubuntu : sa série s'ajoute à `SERIES` (sinon « pas de fichier Release », issue ToFpon/Odysseus#121). En attendant, le
  dépôt resolute marche sur la suivante (paquet « all ») ; essayé sur 26.10 (GTK 4.24, Python 3.14, 7-Zip 26) par mmdebstrap.
  Jamais de « à » en FIN de ligne du changelog (octets C3 A0) : sur resolute, A0 est pris pour une espace
  et coupé, « Changes » devient de l'UTF-8 invalide et Launchpad plante (« Failed to upload », OOPS, sans
  autre message — Odysseus 2.0.1, deux relances, une resolute2). `tools/ppa.sh` refuse d'envoyer dans ce cas.
  Commit « Version X » poussé sur main (debian/changelog change) : `.github/workflows/release-deb.yml` construit le
  .deb sur ubuntu-24.04 (version « X~deb1 », plus ancienne que « X~noble1 » : le PPA prend le relais) et le
  publie dans les Releases (`odysseus_X_all.deb`, notes en anglais tirées de la fiche AppStream). Aussi
  lançable à la main (workflow_dispatch) ; depuis une autre branche que main, il construit tout et ne publie rien. Pour
  Debian 13, PCLinuxOS Debian… L'étiquette `vX` est créée par
  la publication (`gh release create --target`) : le clone HTTPS de Tof n'a pas d'identifiants pour pousser.
  La version est écrite à six endroits (`VersionTest` les compare) : `odysseus/__init__.py`, debian/changelog, debian/odysseus.1,
  fiche AppStream, `site/index.html`, `packaging/arch/PKGBUILD`.
- Suivre le thème GTK du système : `data/base.css` ne fait que de la mise en page, aucune couleur fixe.
  La zone des fichiers utilise le fond / texte de la fenêtre (pas `view`), classe `nautilus-list-view`,
  lignes de liste compactes (~35 px).
- Dialogues : de vraies fenêtres comme Nautilus 46, pour que le thème du système (fond, transparence,
  bordure) s'y applique — `common.AlertDialog` (Adw.MessageDialog), `common.DialogWindow` (remplace
  Adw.Dialog, même usage), `Adw.PreferencesWindow`, `Adw.AboutWindow`. Jamais Adw.Dialog /
  Adw.AlertDialog (feuilles dessinées dans la fenêtre). Libellés des confirmations : ceux de Nautilus.
  La fenêtre de progression s'efface pendant une question « Remplacer ? ».
  « Fantôme » de la fenêtre de progression (vu chez Tof : question « Fusionner » coupée en bas, puis, en copiant une photo
  vers son téléphone, un coin de son écran au milieu de la fenêtre, jusqu'à l'ouverture d'une autre). Cause prouvée sous le
  VRAI Mutter : `set_visible(False)` juste après `present()` (opération finie à l'instant où la fenêtre apparaît, question
  qui s'ouvre). Mutter (X11) traite la demande d'affichage APRÈS le retrait : la fenêtre reste, GTK la croit cachée, elle
  n'est jamais dessinée, et montre ce que le serveur X y a copié — l'écran à la place où elle est née (0,0 la première
  fois, sinon là où était la question). → `ProgressWindow._hide` : `set_visible(False)` + `unrealize()`, la fenêtre X est
  détruite, plus rien ne peut rester. C'est la SEULE fenêtre d'Odysseus cachée au lieu d'être détruite : toute autre qui
  le serait un jour a besoin de la même chose. Montrée, elle reste au moins `MIN_SHOWN_S` (0,9 s), « Terminé » : sinon un
  éclair d'une image ; pendant ce temps rien ne bouge sous la souris (`JobRow.finish` : « Journal » glissait à la place
  d'« Annuler », un clic trop tardif ouvrait un journal modal). Après une question : `RESHOW_AFTER_QUESTION_MS`. Les
  redessins forcés de la fenêtre du dessous essayés en novembre n'y faisaient RIEN (5 fantômes sur 10 avec, 4 sans) :
  retirés. Invisible sous Xvfb seul et sous openbox → `tests/ui_wm.py` ; et `dialogues_fenetres` d'ui_smoke.
  VALIDÉ chez Tof (2.9.15, son Zorin et son Pixel : « tout est nickel ») ; la seconde « Terminé » en vert (classe
  `success` de `JobRow`) lui plaît : la garder.
  Question « Remplacer ? » (`_ask_conflict`, posée depuis le fil de la tâche) : attente par tranches de 0,25 s ; la
  tâche annulée pendant que la boîte est ouverte (Quitter annule tout) rend « cancel » tout de suite et la boîte est
  fermée (avant : tâche « en cours » jusqu'à la réponse). Issue ToFpon/Odysseus#83, étape `points_faibles_83`.
  Question de conflit : nom du dossier, pas le chemin complet (comme Nautilus).
  Boîte « Renommer » / « Nouveau dossier » (`ask_name`) : largeur d'après le nom (`name_dialog_width`, 420 à
  760 px) — Adw.MessageDialog seul faisait ~370 px, un nom long était coupé (remarque d'un utilisateur ; Nautilus
  montre le nom entier dans sa bulle).
- Barre latérale : l'emplacement courant y est sélectionné ; jamais de bouton d'éjection pour les
  disques fstab ou internes (mêmes règles que Nautilus).
  Bureau et « Ce PC » en option (`sidebar_desktop`, `sidebar_this_pc`, suivis en direct par
  `Sidebar.fill_places`). « Ce PC » (`ui/this_pc.py`, `computer:///`) : page spéciale comme « Autres
  emplacements » (`pane.PAGES`, mode « other ») ; espace des disques lu par GIO en asynchrone.
  Ses tuiles portent les noms CSS de la grille des fichiers (`gridview > child.activatable`,
  `set_css_name`) : survol / sélection viennent du thème, comme dans la vue grille.
  Réglage `this_pc_folders` (idée d'un utilisateur, Préférences, grisé sans « Ce PC ») : coupé, la section
  « Dossiers » est masquée en direct (déjà dans la barre latérale), restent disques et réseau.
  « Ce PC » actif : « Autres emplacements » quitte la barre latérale (`Sidebar._sync_other`), donc
  Ce PC montre aussi le réseau découvert et la barre « Se connecter à un serveur » (`other_locations.
  connect_bar` / `discover_network`, partagés). Largeur de la barre latérale : assez pour lire en entier
  les emplacements fixes dans la langue et la police courantes (`MainWindow.fit_sidebar`, suivi en direct).
  Fenêtre étroite : replier la barre à 840 sp (à 700 px, les contrôles de fenêtre débordaient à droite,
  avertissement « AdwToastOverlay exceeds OdysseusWindow width »). Avec `pin_sidebar`, le passage en
  superposition ne force pas la réouverture au retour. `_sidebar_collapsed` retient le choix en mode
  large, y compris si on ferme la fenêtre étroite. Ctrl+F9 reste disponible. Test `fenetre_etroite`.
  Signets (`~/.config/gtk-3.0/bookmarks`, partagé avec Nautilus et Thunar) vers un dossier déjà affiché
  dans les emplacements : masqués comme dans Nautilus (Thunar y met Documents, Images…), jamais retirés
  du fichier. Lecture tolérante pour la barre latérale. Avant toute modification, utiliser
  `bookmarks.load(for_update=True)` pour éviter de remplacer les signets par une liste incomplète
  après une erreur de lecture. Au dépôt, tester et ajouter en une seule lecture (`add_only=True`).
  Pour ajouter, retirer, renommer ou déplacer, `_for_update` relève `Original` avant cette lecture.
  `_save` écrit dans son propre fichier temporaire, revérifie l’état avant le remplacement, ou utilise
  `_rename_new` si le fichier manquait. Sinon, une sauvegarde de Nautilus ou Thunar peut disparaître.
  Le contrôle et le remplacement restent distincts. Voir `MiscTest.test_bookmarks_concurrent_save` et
  `test_bookmarks_private_temp`.
  Dossier renommé ou déplacé : ses signets le suivent (`bookmarks.moved`, appelé par `folder_prefs.follow`), comme
  dans Nautilus ; avant, le signet disparaissait. Voir `test_bookmarks_follow_moved_folder`.
  Dans `folder_prefs.new_path`, arrêter la remontée à `//` aussi. Un signet `file:////home/tof/Photos`
  suffit à figer le fil principal au renommage d’un autre dossier car `dirname("//") == "//"`.
  Voir `MiscTest.test_bookmarks_double_slash_root`. Même boucle en tapant « //serveur/partage » dans la barre de
  chemin ou en ligne de commande (`Pane.open` ramène « // » à « / », `app._inside_archive`) ; testé dans `navigation`.
  Si `bookmarks` est un lien symbolique (dotfiles), écrire le temporaire à côté de `original.target`,
  conserver les droits de la cible et remplacer celle-ci après `original.check(path)` sur le chemin
  initial. Un lien cassé reste protégé par `_rename_new`. Voir `MiscTest.test_bookmarks_symlink`.
- Pull requests (Codex cherche les cas tordus, Boccolarg ajoute des fonctions ; schéma validé par Tof) : relire, lancer
  le test de la PR sur l'ancien code (doit échouer) puis sur la PR, puis moteur + ui_smoke ; fusionner sur l'accord
  de Tof, remercier sur la PR. Tri : perte / écrasement de données possible, même rare → on prend si la correction
  reste raisonnable ; simple gêne → si c'est petit ; correction lourde pour un cas quasi impossible → refusée
  poliment, signalée à Tof (comme « nom de 255 octets + (copie) »).
- Ajouts « externes » (règle de Tof, décembre 2026 : Odysseus a déjà assez d'options et de choses qui gravitent
  autour, éviter l'usine à gaz) : on accepte ce qui AMÉLIORE une fonction déjà présente avec les outils du système
  (ex. ToFpon/Odysseus#63 : miniatures par les `.thumbnailer` installés, comme Nautilus) ; on refuse poliment ce qui
  ferait dépendre Odysseus d'un service ou d'un logiciel tiers à suivre en continu (ex. ToFpon/Odysseus#64 :
  emblèmes Git / Dropbox, refusés). Règle aussi écrite dans le README (« Contributing » / « Contribuer »).
- Chaque fonctionnalité issue d'une extension est déclarée dans `odysseus/features.py` et doit rester
  désactivable sans redémarrage (`features.enabled(id)` au moment de l'usage, pas à l'import).
- Tout texte visible passe par `tr()` / `ntr()` (jamais `_`). Après modification :
  `python3 tools/update-pot.py`, compléter `data/locale/en.po`, `de.po` et `pt.po`, puis
  `msgfmt -c --statistics` et `msgcmp` (aucune chaîne non traduite, placeholders identiques).
  Portugais du Brésil (`pt`, issue ToFpon/Odysseus#35 de m4rcosg4briel, crédité dans « À propos » → Traductions) :
  0 prend le singulier comme en français (`ntr`) ; vocabulaire de GNOME pt_BR (Lixeira, Colar, Nova pasta…).
  Portugais du Portugal (`pt_PT.po`, pull request ToFpon/Odysseus#61 de lauren7ino, crédité aussi) : choisi pour un
  système en pt_PT (`i18n.system_language` essaie la variante avant la langue), pt_BR / pt gardent `pt.po` ;
  vocabulaire de GNOME pt_PT (Lixo, Mudar o nome, ficheiro). Compléter aussi `pt_PT.po` à chaque nouveau texte.
  En mode système, parcourir toute la liste `LANGUAGE` dans l’ordre avant le repli anglais.
  Par exemple, `es_ES:pt_PT:pt` choisit le portugais du Portugal. Une liste sans traduction
  disponible garde le repli anglais même si `LANG` est français (`MiscTest.test_system_language_preferences`).
  Textes faciles à traduire (issue ToFpon/Odysseus#62 du même traducteur) : jamais de pluriel « (s) », toujours
  `ntr()` ; jamais de morceau de phrase recollé (`job.title + tr(" a échoué")`) mais une phrase entière à gabarit
  (`tr("{0} a échoué")`) ; mot court ou accord figé (« Vitesse », « Moyen », « (pivotée) ») : commentaire
  `# Traducteurs : …` juste au-dessus de l'instruction, repris en `#.` dans le .pot par `tools/update-pot.py`
  (« # Traducteurs : « X » : … » ne vaut que pour le texte X). « Lien (brisé) » reste : c'est le libellé de Nautilus.

## Lecture rapide des dossiers (ne pas casser)

- `backend/scanner.py` : `os.scandir` dans un fil ; au-delà de 4000 éléments les noms sont affichés
  avant le `stat` (`stat_all` en seconde phase). Tri en Python avec `scanner.collate_key`
  (`g_utf8_collate_key_for_filename` par ctypes, en octets : ordre naturel de Nautilus). Jamais par
  PyGObject : la clé vient de strxfrm et n'est pas toujours de l'UTF-8 (allemand : 0xed pour « ⽨ »…),
  le dossier entier devenait « Accès impossible » (`CollateKeyTest`).
- `scanner.scan_slot()` (verrou `SCAN_LOCK`) sérialise les lectures locales massives (panneaux,
  colonnes, comptage des dossiers). Sans lui, deux fils qui font des `stat` en parallèle se battent
  pour le GIL (« convoi ») : ×10 à ×50. L'attente est plafonnée à 0,3 s : un périphérique bloqué dans
  un `stat` ne gèle pas les autres panneaux. Les lectures GIO (réseau, corbeille, admin://) ne le
  prennent pas.
- `ui/model.py` : `DirModel` est un `Gio.ListModel` virtuel ; les `Entry` ne sont créés que pour les
  lignes affichées. `Selection` maison sur `Gtk.Bitset` (`difference` = différence symétrique,
  utiliser `subtract`).
- Au-delà de 2000 éléments, `items_changed` en deux temps (vider puis remplir) ; le contenu du modèle
  doit être cohérent avec chaque signal, sinon GTK plante (segfault).
- Grille = celle de Nautilus 46 (`nautilus-grid-cell.ui`, style.css) : case = icône + 18 + 2 + 16 (colonne
  des emblèmes) + 2 × 6, nom dans un `Adw.Clamp(maximum_size=0)` (il passe à la ligne sous l'icône,
  « … » au milieu), 18 px autour, 6 px entre les cases (`border-spacing`). `GRID_*` de views.py et
  base.css doivent rester d'accord : `max_columns` calculé = le choix de GTK avec max_columns=20.
- Seule la vue visible est branchée sur le modèle (`Pane._attach_views`). La grille ne reçoit son
  modèle qu'une fois dimensionnée (`GridView.attach`) et `max_columns` suit la largeur réelle :
  sinon Gtk.GridView crée 64 × 32 cases d'un coup (2 s figées sur 20 000 fichiers).
- Référence : un dossier de 100 500 fichiers est prêt en ~1 s, tout sélectionner ~0,4 s.

## Tests

Le `python3` du bac à sable n'a pas `gi` : utiliser `python3.12`.

```sh
dbus-run-session -- python3.12 -m unittest discover -s tests   # moteur (sans GTK) ; sans session, les essais de corbeille SAUTENT
xvfb-run -a python3.12 tests/ui_smoke.py            # interface : doit finir par « Aucune erreur. »
LANGUAGE=en xvfb-run -a python3.12 tests/ui_smoke.py
LANGUAGE=de xvfb-run -a python3.12 tests/ui_smoke.py
xvfb-run -a -s "-screen 0 1600x1000x24" python3.12 tests/ui_mouse.py   # vrais clics (xdotool)
ODYSSEUS_UI_GVFS=1 dbus-run-session -- xvfb-run -a python3.12 tests/ui_smoke.py   # + corbeille GVfs
xvfb-run -a -s "-screen 0 1600x1000x24" dbus-run-session -- python3.12 tests/ui_wm.py   # sous Mutter (apt install mutter)
```

Vrai bureau dans le bac à sable (GNOME 46, X11, celui de Tof) : `mutter --x11 --sm-disable` sous `dbus-run-session` et Xvfb ;
GNOME Shell COMPLET aussi (`gnome-shell --x11 --sm-disable`, barre, dock, animations), avec un bus « système » à lui
(`dbus-daemon` sur une adresse à part, DBUS_SYSTEM_BUS_ADDRESS) et Échap deux fois pour quitter la vue d'ensemble. À sortir dès
qu'un défaut parle de fenêtres, de fantômes ou de focus. Juger sur les PIXELS (`import -window root`), filmer par `ffmpeg -f
x11grab`, et cliquer pour de vrai (xdotool) : c'est là qu'on a vu un clic perdu que tous les autres tests laissaient passer.

Avec `ODYSSEUS_UI_GVFS=1`, ui_smoke lance lui-même gvfsd sur son HOME jetable (un gvfsd lancé à part
garde le vrai HOME et montre la vraie corbeille) ; sans, les étapes qui lisent trash:/// sont sautées.
Les tests de corbeille du moteur retirent de la vraie corbeille ce qu'ils y ont mis (`_purge_trash`, sans GVfs aussi). Aucun ne doit
la vider sans filtrer : même avec un HOME jetable, trash:/// montre celle des autres disques de qui lance les essais
(`test_empty_trash` de la 2.9.19 l'aurait vidée ; il a emporté celle d'un marathon voisin).
Avec `ODYSSEUS_DOCK=1` en plus, trash:/// est surveillée comme par le dock de GNOME. À passer aussi en vrai simple utilisateur
(uid 1000, `setpriv`), comme chez tout le monde : les étapes qui demandent root se sautent d'elles-mêmes.

Faux Google Drive (`tests/fake_drive.py`, root seulement ; aucun compte, rien ne sort de la machine) : un VRAI gvfsd-google devant un
serveur en mémoire — www.googleapis.com détourné dans un espace de montage à part, comptes en ligne de GNOME imités sur D-Bus.
`test_drive` (cas dans `drive_cases.py`), et l'étape `google_drive` d'ui_smoke avec `ODYSSEUS_UI_GVFS=1`. Il sait refuser les envois
(espace plein), ralentir, se figer. PIÈGE : GVfs garde une minute la liste d'un dossier → créer les dossiers côté serveur avant leur
première lecture. OneDrive (`fake_onedrive.py`) : un VRAI gvfsd-onedrive devant un faux Microsoft Graph ; mêmes cas
(`drive_cases`, `ODYSSEUS_CLOUD=onedrive`), même étape d'ui_smoke avec cette variable.
Partages réseau (`tests/fake_share.py`, sans root ni paquet de plus) : de VRAIS gvfsd-dav / gvfsd-ftp et leur chemin FUSE devant un
petit serveur WebDAV ou FTP d'ici, qui refuse les envois (`room`) ou les fait attendre (`slow`). `test_shares` (cas dans
`share_cases.py`, `LIEN=1` : par un raccourci) ; le même fichier imite un téléphone, un fichier de NAS ouvert sur un autre PC et
des inodes oubliés dans un dossier ordinaire. SFTP (`Sftp`) : le VRAI gvfsd-sftp sans serveur SSH — « ssh » est un script du test, qui lance le sftp-server
d'OpenSSH derrière `relay` ; `refuse(2, 3)` refuse les 2e et 3e renommages (sauté si openssh-sftp-server manque).
Vrai noyau (`tests/kernel_vm.sh`, qui dit tout en tête ; `on_support.py`) : celui d'Ubuntu 24.04 dans QEMU, prêt en 20 s, avec un
vrai Samba et un vrai NFS montés comme par fstab, et de vraies clés FAT, exFAT, NTFS — le bac à sable n'a aucun de ces modules.
NOYAU=linux-image-generic-hwe-24.04, dans un BANC à lui : le noyau des systèmes à jour. LES DEUX, à chaque fois : en NFS, l'un perd
ce que l'autre garde. Un noyau qu'Ubuntu n'a pas encore : linux-image-unsigned et linux-modules de kernel.ubuntu.com/mainline
décompressés dans BANC/noyau, usr/lib/modules déplacé en lib/modules, `depmod -b`, puis start (7.4, décembre 2026 : tout passe).
`test cifs question_cases.ToolTest`, `marathon vfat 1000 60 --seul`, et SIMPLE=1 devant : en simple utilisateur, comme chez tout le
monde (root passe outre la lecture seule et peut tout étiqueter) ; LIEN=1 : par un raccourci ; `--pertes --collegue` : l'autre
programme est sur un autre PC, avec sa propre vue du NAS. À sortir pour tout ce qui touche un NAS monté ou une clé : treize
défauts de la 2.9.19 n'étaient visibles que là. Doivent passer : ToolTest, ExtractionTest, ColleagueTest (cifs, nfs : le collègue a
sa connexion à lui, /autre, ou le dossier du serveur), marathon `--seul` et `--pertes` ; AllTest sur un NAS. Échecs connus :
QuestionTest (un fichier échangé, ou enregistré, fait reposer la question au lieu d'être laissé, ou reconnu ; éléments choisis
suivants), AllTest sur une clé (homonymes : « (2) » sans question ; même taille, même date à 2 secondes près), RefusedTest (pas de
dossier en lecture seule sur une clé), UndoAuditTest (liens, inodes). Rapide, sans machine : `question_cases.py … --comme=cifs`
(ou vfat : `taken_for`), et `SupportTest`, qui rejoue ici ces défauts.
`epreuve` (trials.sh, joué dans la machine ; fake_key.py, trial.py) : des fichiers déplacés, une panne, puis combien il en reste —
clé qui ment, disque arraché, NAS qui perd le courant ; par mv, Nautilus, cette version ou une autre (ANCIEN=son dossier).
Arch à jour (`tests/arch.sh`, qui dit tout en tête) : `prepare` une fois, puis `moteur`, `ui`, `wayland`, `paquet` (le paquet construit
comme par GitHub, installé dans un Arch vierge avec ses seules dépendances obligatoires, et `tests/tour.py` : ce qui manque est dit,
rien ne lève). Un lien posé par un autre 7-Zip s'essaie aussi ici : `tests/recent_7zip.py` imite les récents devant celui d'ici.
Avec un dock (`ODYSSEUS_DOCK=1` devant test_questions, test_undo_audit ou un marathon) : trash:/// surveillée, comme sur tout bureau
GNOME. GVfs s'y conduit autrement (plus bas) ; tous les essais d'avant décembre 2026 se passaient sans.

`tests/test_destructive.py` : remplacer, fusionner, annuler, déplacer entre deux systèmes de fichiers,
liens symboliques, corbeille — sur un arbre jetable, avec un dossier « précieux » qui ne doit jamais
changer. Règles : un déplacement ne supprime à la source que ce qui a été copié (`_prune_moved`) ;
« remplacer » copie sous un nom temporaire dans le dossier de destination (renommage atomique),
`fsync` des fichiers puis du dossier, puis échange (`_swap_into`) ; l'ancien reste si ça échoue.
Dossier remplacé : `renameat2(RENAME_EXCHANGE)` (ctypes, `_exchange`), le nom visé existe à tout
instant ; repli en deux renommages là où ce n'est pas géré (FAT, FUSE : testé sur ntfs-3g).
Déplacer par copie (fusion, autre disque) — rapports de Codex, décembre 2026, `tests/test_move_safety.py`. RÈGLE, dans les deux
sens : ni l'original (`arrived`) ni la copie d'un déplacement arrêté (`untouched`) n'est supprimé si les deux ne sont plus
IDENTIQUES. `_Copier.copied` = source → `_Copied` (place de la copie, état de la source AVANT lecture, SCEAU de la copie = son
état en la posant, `seal`). Le sceau tient → rien à relire ; il a changé → le contenu décide, à l'octet près (`identical` →
`same_bytes`, par GIO : ça s'interrompt) : copie modifiée, vidée, disparue → l'original reste, erreur signalée ; ses droits
seuls ont changé → il part. `_prune_moved` contrôle juste avant CHAQUE suppression, l'original en dernier (relire prend du temps).
Ce que vaut un sceau (`_trust`) : « firm » (disque ordinaire), une preuve, ctime compris (il change même si la date est
remise ; liens durs : pas de ctime, relus) ; « loose » (FAT, NTFS, FUSE) et « network », taille et date exactes, un indice ; vide (téléphone,
WebDAV, Drive : vus par GIO), la taille envoyée, presque rien. D'où `_Copier.read_again` : une question restée ouverte (« Remplacer ? »
sur l'élément suivant) laisse le temps de retoucher ce qui est déjà copié → relu avant de retirer les originaux, sauf preuve des
deux côtés, au plus aussi longtemps que la question a duré (2 à 20 s ; au-delà, le sceau décide). Sans question, aucune relecture d'office : pas
une requête par fichier sur WebDAV. Limites : sans question, même taille ET date remise à l'identique (clé, NAS), même taille
(téléphone, serveur) ne se voient pas.
CONTRÔLER, PUIS RETIRER : DEUX GESTES (rapport de Codex sur la 3.0.2, décembre 2026 ; `StillOpenTest`). Les deux minutes passées
(« NAS DE LA BARRE LATÉRALE »), `let_go` contrôlait tous les originaux, puis les retirait tous : ce qu'un programme enregistrait
entre-temps dans l'un d'eux partait avec lui. Pareil pour Ctrl+Z depuis un NAS (rmtree : le document qu'un collègue venait d'y ranger),
par GIO, pour « Supprimer définitivement » mille fichiers. RÈGLE : chacun est regardé à l'instant où il part, et seul part ce qu'on a vu.
- `fsinfo.alone(original)`, le temps de le retirer : un « bail » du noyau (F_SETLEASE) dit si un programme d'ici l'a encore ouvert pour
  y écrire, et fait attendre celui qui le voudrait. Téléchargement, enregistrement, machine virtuelle : tout ce qu'il y mettait après
  le déplacement partait avec un fichier déjà supprimé (mv et Nautilus aussi) → « Encore ouvert dans un programme : original gardé »,
  sa copie reste aussi. Partout où quelque chose part d'ici pour de bon (`_prune_moved`, `take_out`, `take_back`, `_remove_sources`), et
  quand un outil remplace un fichier (`swap_in` : F8 dans un journal). 5 µs par fichier ; essayé sur ext4, btrfs, FAT, exFAT, NTFS,
  noyaux 6.8 et 7.0. PAS DE BAIL (NAS, partage de la barre latérale, fichier d'un autre utilisateur) : `_written_here` cherche dans
  /proc/PID/fdinfo (mode, montage, numéro ; idée de Codex) si un programme de cette session l'a ouvert en écriture. Vérifié sur de vrais
  Samba, NFS, FAT, exFAT, NTFS, 6.8 et 7.0, mémoire du noyau vidée (`test_open_here`, `test_writing_program_on_a_nas`,
  `test_writing_program_there` : vrai SFTP). 16 µs par fichier ouvert dans la session : relu une fois par rafale, un dixième du temps au
  plus (un essai qui ouvre un fichier remet `_writers` à zéro) ; un oui est toujours revérifié à l'instant : le numéro d'un fichier fermé
  depuis est redonné aussitôt, et l'opération était refusée pour rien ; rien n'est demandé au serveur si rien n'y est ouvert ainsi. Un fichier partagé en
  mémoire (mmap) puis refermé n'est plus dans fdinfo, et le programme y écrit encore : /proc/PID/maps (« w » et « s », disque et numéro),
  essayé sur les mêmes vrais supports (rapport de Codex, `test_shared_in_memory`) ; le bail, lui, le voit. PIÈGES : il prévient par SIGIO, qui nous
  arrêterait (F_SETSIG) ; écrire dans ce fichier depuis le même fil attend 45 s (vu dans un essai).
- `take_out(top, vu)`, jamais rmtree sur un original (`discard` ne sert plus qu'à nos morceaux) : dossiers ouverts depuis le haut sans
  suivre un raccourci (un dossier rangé ailleurs, un lien à sa place : il y était vidé), un dossier ne part que vide, le premier fichier
  qui a changé arrête tout.
- Sur un serveur, l'état lu au début ne vaut rien quand arrive le tour d'un fichier : lire tous les dossiers, relire toutes les copies
  prend des minutes (rapport de Codex, décembre 2026 : « le chronomètre démarre trop tard », `test_saved_during_the_last_look`,
  `test_copy_changed_while_the_others_are_read`). `fileops.last_look` le demande à l'instant, pour l'original ET pour sa copie ; FTP et
  téléphone, où GVfs ne répond bien que par dossier : `Listing`, datée d'AVANT sa lecture, périmée au bout d'une seconde ou du temps
  qu'elle a pris (`stale`). `latest` : toutes les copies d'un élément, juste avant qu'il parte (`let_go`, `leave`). Toute nouvelle liste
  gardée d'un tour de boucle à l'autre doit passer par là.
LIMITES : sur un NAS, le temps d'une question entre le dernier regard et le retrait (FTP, téléphone : une seconde, ou une lecture du
dossier), et un programme qui y écrit d'un autre PC, d'un autre compte, sans passer par un chemin (smb:// par GIO), ou qui vient de
l'ouvrir (la rafale). Rien à faire d'ici : GVfs 1.54 supprime par le NOM, sans condition (WebDAV : DELETE sans
If-Match ; SMB : smbc_unlink), et GIO n'a rien pour le demander ; en NFS, un COMPOUND n'est pas atomique (RFC 8881). Renommer, regarder,
puis supprimer : écarté, un nom caché de plus par original chez un collègue si l'on est coupé là. Google Drive,
dont GVfs garde une minute la liste d'un dossier ; un dossier qu'on supprime définitivement : lui est reconnu, pas ce qu'on y enregistre.
Téléphone, serveur : une énumération par DOSSIER (`children`, `Listing` : iPhone et Mac décomposent « é »), tout est réglé à la fin (un dossier
relu une fois), jamais une question par fichier (GVfs relit chaque fois tout le dossier du téléphone) ; débranché ou muet
(`ANSWER_S`, 120 s : un serveur modeste est lent à lister) → tout reste, dit une fois par élément choisi, sans redemander (`lost`).
Même règle dans `move_new` (annuler vers un autre disque) et par GIO (admin://, Drive, WebDAV : `gioops._look` par énumération,
`_remove_copied` rend les seuls éléments partis, `res.moved`). Fichier SEUL par GIO : `NO_FALLBACK_FOR_MOVE`, puis notre copie —
sinon GIO copie et supprime l'original sans rien vérifier (version enregistrée pendant l'envoi perdue), sans avancement ni « Annuler ».
`_gio_copy` : annulé à l'instant où GIO termine → `withdraw` décide (avant : copie effacée même modifiée) ; une copie simple la garde.
« Annuler » en plein envoi par GIO (`fileops.interruption`) : coupé tout de suite tant qu'il reste à envoyer ; tout est parti (les derniers
Mo sont dans les tampons du réseau, GVfs ne dit plus rien) → on laisse finir, `CUT_S` (10 s) au plus, puis la copie est retirée : coupé
là, le fichier arrivait quand même, et restait chez Google sans un mot. Serveur figé : rendu en 20 s au plus (avant : quand il
répondait). Reste : un appel par le chemin FUSE (mkdir…) à un serveur figé attend dans le noyau.
Tableau de Codex (support × changement) : `OriginalTest`, `SingleByGioTest`. Vrais essais : WebDAV (wsgidav + gvfsd sous
dbus-run-session), NTFS, ext4, vrai gvfsd-google devant un faux Google (`tests/fake_drive.py`) ; vrai téléphone chez Tof (2.9.13 :
déplacement rapide, sans souci).
Déplacement arrêté au milieu d'un dossier (bouton, « Annuler » à une question, Quitter ; demande de Tof) : son original est
encore entier, la copie entamée est retirée (`_Copier.withdraw`, `gioops._withdraw` → `take_back`), ce qu'elle avait
remplacé revient de la corbeille ; sans corbeille (`_Copied.over`), le nouveau reste. Un élément arrivé en entier reste
déplacé (Ctrl+Z le ramène). Avant : copie partielle laissée sur la clé, anciens fichiers à la corbeille, et Ctrl+Z défaisait
l'opération d'AVANT. Une COPIE annulée garde ce qui est déjà copié (entrée d'annulation), comme Nautilus.
Copie retirée seulement si elle est encore l'original (`untouched`) : un document modifié à destination pendant que le reste se
copiait disparaissait à l'annulation. Disque ordinaire : le sceau suffit, sauf jusqu'à 1 Mio (le ctime n'avance que toutes les
4 ms avant Linux 6.13) ; ailleurs, relue. `VERIFY_S` : 20 s de relecture en tout ; au-delà, clé et NAS → taille et date EXACTE du sceau
(une date remise à la seconde seulement est donc vue), téléphone, WebDAV et Drive → la copie reste. Limite connue : plus de
20 s à relire, même taille ET date remise à l'identique (FAT32 : à 2 s près). Et l'ORIGINAL est redemandé après la comparaison
(`untouched`, `source(fresh)` : comparé à lui-même d'avant la lecture ; sur un serveur, jamais par une liste gardée) : enregistré ou
disparu pendant qu'on lisait les deux, la copie partait, peut-être le dernier exemplaire (rapport de Codex ;
`test_original_changes_while_compared`). Il ne répond plus : la copie reste. Puis la COPIE, tout à la fin (`look(True)`, toutes les voies,
« sans relire » et « délai » compris) : remplacée pendant qu'on redemandait l'original, c'est le nouveau document qui partait ; le bail
ne tient que l'ancien fichier, pas son nom (rapport de Codex ; `test_copy_replaced_during_the_last_look`). FTP : `last_look`, jamais
`ask_state`, GVfs y redit l'ancien état. Copie par GIO vers un disque d'ici (Drive, admin://…) :
`gioops._arrive`, sous un nom caché, scellée, puis son vrai nom sans rien écraser ; GIO ne fait que LIRE (plus bas). Il écrivait sous le vrai nom : un document mis là au
dernier octet, de la même taille, recevait notre sceau et l'original partait, ou lui à l'annulation (rapport de Codex ;
`test_someone_at_the_last_byte`) ; et Odysseus tué en route y laissait un fichier tronqué (`killed_cases`, `MoveByGio`). Vers un
téléphone ou un serveur, GIO écrit toujours sous le vrai nom, limite : un autre document de la même taille ne s'y distingue pas.
NOM CACHÉ DÉJÀ PRIS (même rapport, `test_hidden_name_taken`) : ce que NOUS n'avons pas créé ne se retire pas, même sous un nom à nous.
Création refusée (`_Taken`, FileExistsError) → `unfinished.forget`, jamais `os.remove` ni `discard`.
CE QUI PASSE PAR UN NOM PEUT TOMBER SUR LE FICHIER D'UN AUTRE (rapport suivant de Codex) : GIO posait les droits de l'original par le nom,
donc sur le fichier mis entre-temps sous notre nom caché (0600 devenu 0644, lisible par tous). `_arrive` crée donc lui-même son fichier
(`fsinfo.create`), y verse ce que GIO lit, puis pose droits, date et étiquettes par le descripteur (`_Held.path` = /proc/self/fd/N, que
`set_attributes_from_info` suit) ; il ne retire que ce qu'il a créé (`held.at`). `copy_file` (copie ordinaire) : `held.check` avant de poser
les attributs, puis avant de renommer ; un intrus y était posé pour notre copie, et l'original partait. Ne jamais y revenir à `Gio.File.copy`.
Google et OneDrive ne donnent pas de droits : ceux d'un fichier ordinaire (`test_rights_and_date`), sinon il restait en 0600. Essayé sur de
vrais cifs, nfs, vfat, exfat, ntfs3, ntfs-3g, 6.8 et 7.0.
 Les outils qui écrivent par un autre programme (7-Zip, ffmpeg…) s'en remettent au nom, tiré au hasard.
LE BON FICHIER, AVEC LE MAUVAIS CONTENU (rapport suivant de Codex, `test_someone_writes_in_our_copy`) : un programme qui ouvrait notre
copie cachée et y changeait six octets passait inaperçu, le sceau étant relevé après. → `fsinfo.sole` : un bail d'ÉCRITURE dès la
création, tenu par `_Held` jusqu'au vrai nom ; `check` demande (F_GETLEASE) si quelqu'un l'a ouverte pour y écrire, même refermée depuis.
Le lire ne compte pas (sauvegarde, antivirus), mais attend que nous ayons fini, 45 s au plus. Marche sur tout disque d'ici, FAT et NTFS
compris. O_TMPFILE (sa piste, un fichier sans nom) écarté : ni FAT, ni NTFS, ni NAS, et les programmes qui guettent un dossier
(close_write, moved_to) ne voient rien arriver. LIMITE : NAS, pas de bail. PIÈGE d'essai : ouvrir notre copie depuis le même fil attend 45 s.
Bail REFUSÉ (EAGAIN) n'est pas bail ABSENT (rapport suivant, `test_someone_before_the_lease`) : un programme l'a ouverte entre la
création et le bail → redemandé `SOLE_S` (0,5 s ; un antivirus ne fait que passer), puis la copie est refusée, original gardé, avant
d'avoir rien écrit. Ce qu'il y avait mis avant est recouvert, ou la taille le trahit.
« C'EST FINI », AU MILIEU (même rapport, panne simulée, `test_reading_stops_early`) : 300 octets rendus sur 1000 annoncés, sans erreur ;
l'original partait. → `all_read` (copie, outils), `_arrive`, et `same_bytes(size=)` : deux lectures écourtées ne se valident plus l'une
l'autre. Copie plus courte que l'original : jamais de sceau (`_note`). Google et OneDrive annoncent parfois une fausse taille : la copie
reste, l'original aussi. La plus grande taille annoncée, au recensement ou pendant l'envoi, reste dans le sceau, même « différente »
(`expected`) : Drive la donnait un instant puis l'oubliait, et la copie courte passait (`test_size_known_for_a_moment`). LIMITE :
une taille que le service ne donne à aucun moment. Ce que GIO a TRANSMIS compte aussi (rapport suivant, `fileops.Sent`,
`test_bytes_sent_are_remembered`) : 1000 octets partis sans taille annoncée, 300 gardés là-bas ; ou 300 partis sur 1000, et un serveur
qui annonce 1000 : relue en entier avant que l'original parte. SEULEMENT d'un service à un autre, où GIO compte lui-même. PIÈGE : d'ici
vers un téléphone, ses compteurs ajoutent 24 octets d'en-têtes (libmtp), plus aucun original ne partait (défaut de 69fa738, jamais
publié, trouvé en lisant GVfs) ; et GVfs peut taire le dernier compte. COPIE SIMPLE écourtée : elle reste, et c'est dit (`cut_short`), car
on effacerait l'original, confiant ; vers un téléphone ou un serveur, ce qu'il a gardé n'est pas redemandé après une copie simple, limite.
Un compteur qui annonce 0 sur 1000 est une réponse ; aucun compteur (None) n'en est pas une.
Copie de travail d'un partage lue à moitié : l'outil s'arrête (`work_copy`), elle aurait remplacé l'original. ET AU RETOUR (rapport
suivant, `test_server_keeps_half_a_file`) : le serveur ne gardait que 300 octets du fichier modifié, l'original cédait sa place et notre
copie partait → `_Copier.kept_whole`, pour tout ce que porte `_carrier` (`swap_in`, `pose`), AVANT l'échange ; téléphone, où l'ancien
est déjà parti : notre copie va dans le dossier personnel. Extraction envoyée par GIO : `lost_there`, une requête par dossier.
RÈGLE : ce qu'on LIT pour remplacer un fichier, en supprimer un, ou dire que deux sont pareils passe par `engine.blocks` / `whole`
(ou `all_read`), jamais `f.read()` ni `shutil.copy2` / `copyfile` : F8, version gardée pour Ctrl+Z, liste de lecture, signets, photos,
découpage (l'original partait), recollage, doublons, empreintes, compression (`relay`) ; `test_every_reader_reads_to_the_end`. LIMITE :
ce que lit un AUTRE programme (tar, 7-Zip, ffmpeg, Ghostscript).
« JE N'AI PAS PU REGARDER » N'EST PAS « IL N'EST PAS LÀ » (rapport suivant de Codex). `os.path.exists` rend non pour une erreur de
lecture : un EIO sur le .002, un volume posé sur trois, « réussi », originaux supprimés (défaut de 83df918, jamais publié). Dès qu'une
absence décide de ce qu'on supprime : `fsinfo.exists`, ou la liste du dossier. Une série de volumes (`tools.find_volumes`, `numbered`)
est complète ou refusée. Et un numéro qui suit n'est pas forcément à nous : un vieux « sac.7z.004 » après trois volumes, un « sac.z01 »
à côté d'un ZIP ordinaire partaient avec l'archive (3.0.2 aussi) → à la création, le nom est pris (« sac (2) ») ; avant de supprimer,
`archive._own_volumes` demande à 7-Zip ce qui fait partie de l'archive ; dans le doute (.gz, .tar découpés), rien ne part, et c'est dit.
Extraire puis supprimer : TOUT ce qui est sorti est relevé avant d'être rangé, et comparé juste avant que l'archive parte
(`_note_contents`, `_check_contents`), plus seulement les dossiers ; hors d'un disque ordinaire, début et fin du contenu compris : dates de FAT à 2 secondes près ; SMB, Linux
7.0, un fichier réécrit d'ici garde sa date une ou deux secondes, FORCE_SYNC ou pas. Ce qu'on DÉPLACE vers un tel NAS n'a que taille et
date pour sceau : réécrit là-bas, même taille, dans ces deux secondes-là, ça ne se voit pas (LIMITE ; pas en 6.8). `kept_whole` : même taille ne suffit pas, début et fin aussi (LIMITE :
même taille, seul le milieu change). `retract` : une taille de 0 veut dire aussi « inconnue », donc lu, puis redemandé juste avant de
retirer. Voir `test_a_volume_that_cannot_be_read`, `test_numbered_file_of_someone_else`, `test_extracted_content_changed`,
`test_piece_of_unknown_size`.
« SONT-ILS TOUS LÀ ? » (rapport suivant de Codex). .001 et .002 présents ne disent pas qu'il fallait un .003 : dernier volume retiré,
coupé ou échangé, archive inutilisable, « réussi », originaux supprimés. → les volumes sont relevés TOUS ensemble dès qu'ils sont
écrits (`split_file(made=)`), chacun recomparé juste avant d'être posé ; ceux de 7-Zip sont relus en entier (`archive._whole` : `7z t`
si les originaux partent, `7z l` sinon). PIÈGE : sous un nom sans extension, 7-Zip ne reconnaît plus une archive abîmée et « teste »
la pile de morceaux, code 0 → exiger « Type = 7z » dans sa réponse. ORDRE avant de supprimer l'archive : 7-Zip (`_own_volumes`), PUIS
ce qui en est sorti, PUIS les volumes : rien de long après un contrôle. Fichier posé directement (pas dans un dossier) : le renommer
change son ctime → contrôlé juste avant, relevé juste après (`_still_here`) ; son empreinte de fin était ignorée, indice pris pour le
ctime. Volumes de même taille : un vide n'est jamais à nous ; un dernier plein de zéros (tar), un qui commence comme le premier (gzip
bout à bout) → tout reste, et c'est dit (LIMITE : un vrai tar découpé qui finit ainsi reste aussi). `_check_contents` range d'abord
les chemins par élément posé : jamais une boucle sur tout dans une boucle sur chacun (5 000 fichiers à plat : 2,7 s → 0,5).
Voir `test_last_volume_gone_or_changed`, `test_volumes_still_made`, `test_volume_that_may_be_another`,
`test_extracted_while_7zip_looks`, `test_last_byte_of_a_file_at_the_top`.
RELUE CONTRE LES ORIGINAUX (rapport suivant de Codex). « Supprimer après compression » : l'archive est relue avant d'être posée, dans
tous les formats, volumes ou pas, et comparée aux originaux octet par octet (`archive._whole`, `_same_inside`). TAR, TAR.*, GZ… : en
flux (`_tar_items`) ; un TAR n'a AUCUNE somme de contrôle de son contenu, et 7-Zip le dit bon même abîmé. 7z, ZIP, WIM (`_7z_items`) :
`7z x -so` rend tout le contenu dans l'ordre du sommaire (`l -slt`), on le découpe d'après les tailles (essayé, 23.01, 25.01, 26.00,
chiffrés compris ; un lien y est le texte de sa cible) ; « 7z t » ne disait pas que c'est la BONNE archive : une autre, valide, mise à sa
place, passait. Abîmée → rien n'est posé ; un nom manque ou n'est pas reconnu (prise de réseau ; 7-Zip écrit « _ » pour un retour à la ligne, et
lui seul : son sommaire se coupe à « \n », jamais par splitlines) → tout reste, et c'est dit (`sources_doubt`). Coûte une lecture de l'archive, seulement avec cette option.
DÉCOUPÉE, on relit les VOLUMES, pas l'archive d'avant : un octet abîmé dans le deuxième avant son premier relevé, et GZ, TAR.GZ… ne
s'extrayaient plus, originaux partis. `tools.split_file` : l'empreinte des volumes relus doit être celle de ce qu'on a lu (retirer
l'original, ou .sha256 ; idée de Tof). GZ, XZ… d'un raccourci : refusé, ils ne savent pas le garder.
Extraire puis supprimer : `fsinfo.tree` pour tout inventaire dont dépend une suppression, jamais `walk` sans `onerror` : un dossier
illisible y est une ERREUR (oublié, il pouvait se vider), et les dossiers vides comptent. NAS : relevé avant ET après avoir fixé les
dates, seule la date a pu changer. Partage de la barre latérale : ce qui est arrivé est comparé à ce qu'on a envoyé tant qu'on l'a
encore (`_note_contents(copies=)`) ; mille X valaient mille A. LIMITE : début et fin seulement ; une extraction simple ne le fait pas. Lisible puis illisible : changé.
Les deux minutes laissées au serveur (`for_good`, `leave`) : dossiers relus aussi.
CE QUI EST SORTI EST-IL CE QUE L'ARCHIVE CONTIENT ? (piste de Codex ; `archive._all_out`, extraire puis supprimer) Comparé aux empreintes de
son sommaire (CRC, SHA-1 d'un WIM) si tous les fichiers en ont une, sinon à son contenu relu (TAR, GZ, et par `7z x -so` ZIP en AES,
ISO, cpio, squashfs) ; les liens à leur cible, les dossiers un par un, vides compris ; sans se fier aux noms des fichiers, que le
support change. Trouvé ainsi : 7-Zip rend faux un fichier à trous d'un TAR pax (`tar --format=pax -S`), et l'archive partait, découpée
aussi. Un seul fichier illisible : doute (de même taille, il en couvrait un autre, abîmé ; rapport de Codex). Un doute : extraction
gardée, archive aussi, et c'est dit (`archive_doubt`, le texte). RAR : un lien physique n'a pas d'empreinte, celle de son jumeau (`Entry.same`).
MODIFIER UNE ARCHIVE (rapport suivant de Codex) : l'ancienne n'est gardée nulle part, la nouvelle est donc relue AVANT de prendre sa place,
`_check_edit` : tout ce qui y était doit y être encore, même taille, même empreinte (TAR, AES : contenu relu), et `7z t` ne trouve rien
d'abîmé qui ne l'était déjà. Toute nouvelle modification passe par `_edit` ou `_on_copy` avec son `_Plan` (ce qu'elle a le droit de
changer). TAR : retirer ou renommer un fichier dont un autre nom n'est qu'un lien physique laissait celui-ci sans contenu → refusé.
Fichier ILLISIBLE à l'ajout ou à la mise à jour : refusé AVANT l'échange (`_adding`, `_Plan.still`). L'erreur était bien dite, mais
l'ancienne version, seul exemplaire, avait déjà quitté l'archive (rapport de Codex ; `test_unreadable_replacement_keeps_the_old_one`,
par `setpriv` : root passe outre les droits).
CE QUI REMPLACE est comparé aux fichiers donnés (`_added`, `_Plan.fresh`, `_is_that`), avant l'échange : une archive valide, mais avec
autre chose à la place de paie.txt, passait (rapport sur 75ef4a1 ; `test_valid_archive_with_the_wrong_file`). Fichier modifié pendant
l'ajout, et l'ancienne version partirait : refusé, « Modifié depuis ». « Mettre à jour », « Rafraîchir » : lui, ou l'ancien resté.
LIMITE : ZIP en AES à plusieurs mots de passe, la taille. PIÈGE : `read_blocks` ne lit que de vrais fichiers (fileno).
NOMS D'UN TAR : les vrais (`_raw`) ; « image, retour à la ligne, 1 » et « image_1 », que 7-Zip écrit pareil, passaient pour deux versions
du même (même rapport ; `test_two_names_that_7zip_writes_the_same`). Deux noms qui se confondent une fois écrits par lui : doute.
Coût, 300 Mo : une demi-seconde en 7z et ZIP, quatre en TAR.
CONTRÔLER, PUIS RETIRER, encore : `_standing` redemande ce qu'on a tiré d'un original avant CHAQUE retrait, plus une fois pour toutes les
archives d'un lot (`leave`, `_remove_sources`). Comparer deux lectures : compter aussi les octets, la taille d'origine à l'appui
(`_same_inside`) ; un lien physique ne vaut que s'il mène à un fichier déjà lu.
7-ZIP PREND TOUT NOM POUR UN MOTIF : « image?.txt » emportait image1.txt, extraire « sac?.zip » ouvrait aussi sac1.zip → `-spd` partout ;
ajouter à une archive aussi (le voisin y écrasait un document) ; à la création, `-iw-!NOM`, car `-spd` prend aussi à la lettre les exclusions voulues. `-snl` dans TOUS les formats : TAR et WIM
emportaient le document visé par un lien. Jamais `.format()` sur un chemin (« sac{tof}.zip » : KeyError). `test_changed_while_dates_settle`,
`test_server_keeps_other_bytes`, `test_folder_not_read_in_the_inventory`, `test_archive_reread_against_the_originals`,
`test_link_stays_a_link_in_every_format`, `test_names_that_look_like_patterns`, `test_braces_in_the_name`, `test_another_valid_archive`,
`test_split_part_damaged_before_it_is_noted`, `test_unreadable_between_the_two_looks`, `test_empty_folder_gone_while_the_server_writes`,
`test_adding_a_name_that_looks_like_a_pattern`, `test_a_link_is_not_compressed_alone`,
`test_edited_archive_checked_before_it_replaces_the_old_one`, `test_hard_link_whose_file_is_removed`, `test_both_readings_cut_short`,
`test_second_archive_changes_while_the_first_original_leaves`, `test_hard_links_that_lead_nowhere`, `test_sparse_file_of_a_pax_tar`,
`test_extracted_file_damaged_before_it_is_noted`, `test_control_characters_in_a_name`, `test_unreadable_file_covers_a_damaged_one`.
CE QU'UN OUTIL POSE EST RELEVÉ DÈS SON ARRIVÉE (rapport suivant de Codex, déjà là en 3.0.2) : `mark` avant (sous le nom caché), `laid`
après (OSError si c'est déjà autre chose), `still_laid` avant qu'un original parte, `take_up` pour retirer les nôtres, et eux seuls.
État, début et fin du contenu. Relevé à la fin, le fichier de 7 octets mis à la place du premier volume pendant l'envoi du deuxième
passait pour le nôtre : archive inutilisable, originaux supprimés ; et « Annuler » faisait un rmtree du DOSSIER de quelqu'un qui
avait pris ce nom. JAMAIS `os.remove` ni `rmtree` d'une sortie d'après son seul nom. Les volumes, ici aussi, naissent dans un dossier
caché (`bench`) ou sous un nom caché (`split_file`), puis sont posés : 7-Zip les écrivait sous leurs vrais noms. `kept_whole`,
`by_hidden_name`, `swap_in` : un lien à la place de notre copie est refusé AVANT d'être relu (il menait au document : « film → film »,
Codex y tenait). Envoi refusé ou arrêté : `retract` ne retire que ce qui est le début de ce qu'on envoyait. Extraire puis supprimer :
ce qu'on a sorti est encore là, et à nous (`check_ours`). LIMITE : même taille, même début, même fin que notre volume, posé à l'instant
même. Voir `test_volume_replaced_while_the_next_arrives`, `test_cancel_spares_what_took_our_place`, `test_split_volume_replaced`,
`test_link_in_place_of_our_copy`, `test_refused_sending_spares_what_took_our_place`, `test_extracted_folder_replaced`. Un dossier n'a pas de
taille : comparer `seen[:2]`, jamais `seen[1]` seul (`test_folder_for_a_moment`). Droits posés APRÈS les étiquettes dans `_arrive` : un fichier protégé perdait les siennes, sauf en root.
Serveur muet : chaque suppression a son délai, la première sans réponse arrête tout.
Ce qui reste est toujours DIT : `job.partial.errors`, alerte « … : annulé » de `_run`, jamais laissé en silence.
Dossier en lecture seule (copié d'un CD) : la copie a déjà reçu ses droits → rouvert le temps d'en sortir le contenu ; copie
cachée de « Remplacer », ancien dossier : `discard` (avant : « Échec » et dossier `.odysseus-copie-…` laissé). PAS de droits
posés à la fin seulement : un arrêt brutal laisserait ouverts des dossiers privés. Déplacement mené à terme : une erreur par fichier
qui ne peut pas partir, le reste part. Essayé sur de vrais WebDAV (wsgidav, chemin FUSE et URI, serveur figé) et NTFS
(ntfs-3g) ; fusefat perd la date en renommant et n'ajoute rien en fin de fichier : ne pas y tester ça. Testeurs aléatoires
(quelqu'un retouche la destination, déplacement arrêté ou mené à terme) : plus de 10 000 essais, aucune perte
hors des limites ci-dessus ; avant, 220 sur 783. Voir `InterruptedMoveTest`, `test_interrupted_move_gives_everything_back`, `deplacement_annule_en_route` d'ui_smoke.
Un test ne doit pas dépendre de l'ordre où le disque rend les noms (deux tests y passaient par chance) : suite repassée avec
`os.scandir` / `os.listdir` triés, à l'envers et au hasard.
Pile Rétablir : `undo` y réserve une entrée VIDE (`pending`), remplie à la fin par ce qui a vraiment été annulé
(`_moved_by`, opération arrêtée comprise). L'entrée entière posée d'avance faisait emporter par Ctrl+Maj+Z un nouveau
fichier au nom repris (`test_folder_selection.test_redo_only_what_was_undone`).
« Annuler » pendant un Ctrl+Z ou un Ctrl+Maj+Z : ce qui reste à faire garde son entrée (`Result.left`, remis sur la pile
par `_keep_rest`), la même touche finit. Avant : entrée perdue, un remplacement laissait l'ancien ET le nouveau à la
corbeille, et la touche suivante défaisait l'opération d'AVANT. Tout nouveau genre de l'historique doit remplir `left`.
Testé à CHAQUE point d'arrêt : `StoppedTest` (`stopped_at`), `test_gio_transfer.test_undo_stopped_midway` (Drive).
Un pas à la fois, comme Nautilus (`_one_step`, `_replaying`) : Ctrl+Z et Ctrl+Maj+Z sont grisés pendant qu'un pas dure,
sauf si l'on a fait autre chose depuis (cette opération-là s'annule tout de suite). Avant, appuyer trois fois pendant un
long Ctrl+Z défaisait en même temps l'opération d'avant, qui cherchait des fichiers encore en route
(`ctrl_z_impatient` d'ui_smoke). `Job.closed` : la fenêtre en a fini avec cette tâche.
Fusion : `copystat` seulement sur un dossier CRÉÉ ; le dossier déjà là garde ses droits et sa date.
`Result.moved` d'un déplacement = correspondances exactes (`_follow_copied` : une par élément parti dont la place ne se
déduit pas de son dossier) — signets, étoiles, réglages, onglets, recherches suivent, GVfs prévenu pareil ; aussi après
une opération annulée (`_run`). Avant : fusion partielle = signet cassé, « Photos (2) » = signet vers l'homonyme.
Voir `fusion_partielle_suivie` d'ui_smoke.
Onglet ouvert sur un dossier déplacé par copie : la surveillance le voit disparaître avant la fin, le panneau remonte au parent et
ne suivait plus rien → `Pane._gone` (dossiers disparus et quand, oubliés dès qu'on ouvre autre chose) et `place_since(job.started)`,
lus par `_follow_moves` à la fin. Disparu AVANT l'opération : pas suivi (un homonyme recréé peut être déplacé). Voir `long_retrait_suivi`.
Dossier affiché effacé AVEC ses parents (« rm -rf » d'un autre programme) : remonter aussitôt tombait sur un parent sur le point
de partir, disparu avant d'être surveillé → panneau resté sur un dossier absent, plus d'une fois sur deux. `Pane._climb_soon` :
100 ms après, et revérifié une fois ouvert ; un dossier vidé puis recréé (compilation, git) n'est plus quitté
(`disparu_avec_ses_parents` d'ui_smoke).
Historique (Ctrl+Z / Ctrl+Maj+Z) : chaque chemin où Odysseus a posé un élément est un `fileops.Place` (str + de quoi le
reconnaître), marqué dans le fil de l'opération (`_run` → `mark_places`, `placed` pour renommer / créer). DEUX contrôles
SÉPARÉS (principe de Codex), pour TOUTES les entrées (déplacer, copier, renommer, lot, créer, corbeille) :
- l'élément qu'on reprend (`check_ours`, `Place.ident`) : un nouveau document au nom repris n'est ni déplacé ni jeté.
  Inode différent mais original introuvable à côté = document enregistré depuis par un éditeur (écrit puis renommé) →
  suivi quand même (sinon Ctrl+Z refusé après chaque modification), sauf si son dossier a été remplacé lui aussi, ou si
  NOUS l'avons mis ailleurs ou jeté depuis (`Identity.at` = dossier et nom de sa dernière place ; supprimé : `gone`) :
  A → B → C, nouveau document en B, deux Ctrl+Z emportaient le nouveau (`test_new_document_where_ours_was`).
  Limite : déplacé par un AUTRE programme dans un autre dossier, et nom repris → pas distingué ;
- le dossier où on le remet (`check_home`, par `remake_home` ; `Place.home`) : remplacé par un autre du même nom, lien
  redirigé, lien intact dont la CIBLE a été remplacée, dossier devenu un lien vers ailleurs, disque démonté → laissé en
  place, avec le nom du dossier en cause. Seul compte le dossier où l'on ARRIVE (`real`, `link`) : déplacé avec un lien
  laissé à sa place, lien refait à l'identique → accepté. Dossier disparu → recréé avec ses droits (jamais un lien), si
  le premier encore là au-dessus est le même. DIFFÉRENCE VOULUE avec Nautilus, qui remet l'élément dans n'importe quel
  dossier du même nom. Voir `test_return_folder_replaced`, `test_undo_not_under_an_unmounted_disk`.
Identité (`_ident`) = disque + inode + type + date de création. Le disque par `statvfs().f_fsid` (tiré de son UUID : ext4,
btrfs), PAS par `st_dev` : rebranché, un disque peut changer de numéro, et un AUTRE disque branché à sa place reprend le
même numéro et les mêmes premiers inodes (deux sauvegardes du même nom échangées : Ctrl+Z emportait le fichier de l'autre,
vérifié avec de vrais ext4). La date (`_born`, statx par ctypes : os.stat ne la donne pas), parce qu'ext4 redonne aussitôt
un inode libéré : trois documents déplacés puis enregistrés l'un après l'autre, Ctrl+Z en refusait deux (« l'original est
encore à côté » : c'était l'inode de l'autre), `test_inode_given_to_another_after_a_save` ; pas sur overlay (session
d'essai), où un dossier change de date à sa première modification (`_dated`, `test_folder_of_a_live_session`). Document
enregistré par un éditeur : reconnu une fois, sa fiche suit (`renewed`), pour les entrées d'avant aussi
(`test_saved_document_moved_twice`). FAT, FUSE : pas d'identité, le chemin réel du dossier doit être le même ; réseau :
aucun contrôle.
`Identity` = UNE fiche par élément, partagée par toutes les entrées : quand Odysseus change LUI-MÊME l'inode (dossier
recréé, autre disque), `renewed` / `retired` la mettent à jour AU MOMENT où l'ancien inode est libéré (`_prune_moved`,
`move_new`, `_replay_moves`) — le système le redonne aussitôt au prochain fichier : une table ancien → nouveau faite en fin
d'opération mélangeait les éléments. Sans ça, le 2e Ctrl+Z après une fusion refusait notre propre dossier. Tout nouveau
code qui recrée un élément de l'historique doit appeler `renewed`. Voir les tests `test_successive_undos_*`.
`new_moves` est rangé dans l'ordre où les déplacements ont été faits ; annuler les défait dans l'ordre INVERSE, rétablir
dans l'ordre : A/P et B/P déplacés ensemble vers C (le second versé dans le premier), ou un élément et son dossier
(résultats de recherche), se mélangeaient ou restaient bloqués. Fusion dans un dossier créé dans la même opération : ce qui
vient de B reste une racine à part (`_made`), B/P un dossier fusionné (`_follow_copied`).
Fusion annulée / rétablie : les DEUX dossiers doivent être les mêmes, sinon rien n'y est versé, recréé ni retiré
(`check_folder`, `barred`) ; fusion partielle comprise (`Place.merged` : éléments partis d'un dossier fusionné, même s'il
reste). `Place.home` s'enchaîne jusqu'en haut : plusieurs dossiers disparus sont recréés chacun avec ses droits.
Annuler : un dossier d'arrivée qui contient encore un élément refusé reste en place (`full`), sinon il l'emportait chez lui.
Sources imbriquées (dossier + son contenu, résultats de recherche) : `Leaving` / `top_sources`, le contenu part avec son
dossier, une seule fois (déplacer, corbeille, supprimer, suppression sécurisée, GIO) ; sauf si ce dossier est déjà à
destination. Élément ou dossier d'arrivée atteint à travers un lien qui part aussi (lien choisi, ou rangé dans un dossier
choisi) : pris par son vrai chemin (`Leaving.cut`, `safe`), l'ordre n'importe plus.
« Remplacer » : `Result.replaced` = [(place où le remettre, URI trash:///)] ; Ctrl+Z remet chaque élément remplacé DÈS que
son remplaçant est reparti (`_replay_moves.put_back`) : un élément sorti d'un dossier remplacé ensuite doit y retourner.
Homonymes déplacés ensemble au même endroit (résultats de recherche) : le premier, posé puis remplacé à son tour, rentre
de la corbeille directement chez lui ; copie d'un homonyme encore à la source (`_Copier._twin`) : rien à remettre. Élément
choisi avec un homonyme du dossier où il est rangé, à destination : traité d'abord (`Leaving.within`), sinon son chemin
désignait déjà le contenu du nouveau dossier, qui partait à sa place. Voir `test_undo_replace_of_twins`.
Signets, étoiles, réglages JSON d'un dossier retiré par une fusion : `folder_prefs.merge` (avant `follow`) les passe à la
destination si elle n'en a pas et note sur la `Place` ce qui était à lui (`marks`) ; `unmerge` le lui rend — inverser les
chemins ne suffit pas, plusieurs sources arrivent au même endroit. Réglages GVfs (couleur, emblèmes) : `Place.prefs`,
remis par `restore_folder`. `merge` cherche aussi les homonymes venus avec un PARENT (A/P -> C/P emmène A/P/D) ; destination
remplacée depuis (`replaced`) : elle garde ses signets et réglages, le dossier recréé reprend ceux notés.
GVfs ignore « déplacé » si le dossier PARENT de l'ancien chemin a disparu : contenu d'un dossier fusionné annoncé avant de
retirer celui-ci (`_prune_moved.announce`), sinon un sous-dossier perdait sa couleur dès la fusion.
Même élément choisi sous plusieurs noms (deux liens vers son dossier) : ses signets et réglages le suivent sous chacun
(`transfer`, `aliases`) ; Ctrl+Z les rend tous au chemin qui a servi. Limite : connu par un lien qui n'a PAS été choisi.
Testé : `test_marks_*`, `test_undo_leaves_marks_of_a_foreign_folder`, `test_undo_does_not_turn_a_link_into_a_folder`, `test_undo_merge_gives_colour_back`.
Dossier source retiré par une fusion, vide compris : paire (`Place.folder`, destination) en tête de `new_moves` ;
`_replay_moves` le recrée (0700, puis droits, ACL, dates) ou le retire de nouveau s'il est vide. Avant : privé 0700
rendu en 0755, et la fusion d'un dossier vide sans entrée (Ctrl+Z défaisait l'opération d'avant).
Voir `test_folder_selection`.
Une RÉPONSE ne vaut que pour ce que la QUESTION montrait (rapport de Codex sur la 2.9.16, décembre 2026 ; `test_questions`, cas
dans `question_cases.py`). « Remplacer ? » reste parfois ouverte des minutes : une autre opération, un autre programme emporte
« ancien » et pose « précieux » sous ce nom → la réponse emportait « précieux ». `_Copier.decide` relève les deux éléments AVANT
de demander (`_seen` : `Place` + contenu) et les contrôle APRÈS : celui qui est déjà là a changé (`_moved_on`) → `_Changed`, la
question est reposée avec son nouvel état (`Conflict.again`, 4 fois au plus) ; un autre a pris le nom de l'élément choisi → laissé,
et c'est dit ; un de leurs dossiers n'est plus le même → tout s'arrête (`stopped`). Les éléments choisis suivants sont relevés à la
première question (`waiting` → `chosen`) et vérifiés à leur tour. Remplacer par copie : contrôlé encore juste avant l'échange.
Enregistré depuis : reposée une seule fois pour ça (`again` = 2), sinon un fichier écrit sans arrêt la reposerait sans fin.
Clé, NAS : aucun numéro n'y dure, donc une RÉFÉRENCE tenue le temps de la question (`_Held`, O_PATH ; idée de Codex, mesurée
sur le banc) : ce qu'on tient garde le sien, que le noyau ne donne à personne d'autre. Tout élément d'une clé ; d'un NAS, les
dossiers seulement (NFS ne supprime pas un fichier que quelqu'un tient, il le cache : « .nfs… »). Deux par question, jamais une
par élément choisi (1024 descripteurs par programme, `test_few_references`), et lâchées avec elle : une clé ne s'éjecte pas tant
qu'on la tient. Ce que ça vaut sur chaque support : « NAS MONTÉ PAR FSTAB, CLÉS ».
« Pour tous » et la question reposée : ne retenir la réponse que si rien n'a changé (`decide`), sinon elle répondait d'avance.
« Appliquer à tous » + « Remplacer » ne vaut que pour les conflits PAREILS à celui montré (`alike` : fichier ou dossier des
deux côtés, et si l'élément en place vient d'être posé par cette même opération) ; les autres choix, pour tout le genre. Et
seulement pour ce qui était là à la question (`told`, `_later` : date de modification, ctime sur un disque) : enregistré ou posé
depuis par un autre programme, même pendant la copie, la question est reposée pour lui — sur un partage sans corbeille, la
version d'un collègue était perdue. Redit « pour tous » : plus rien n'est demandé, sinon une question par fichier quand une
autre copie arrive au même endroit. `test_saved_after_the_answer`, `test_saved_by_someone_else` (vrais WebDAV et SFTP).
Sur un disque d'ici, le noyau ne change d'heure que toutes les 4 à 10 ms : enregistré aussitôt après la question, un fichier paraissait
d'avant elle, et partait (un essai sur cent ; `TICK_NS`, `test_saved_during_the_question`). Ce que nous avons posé nous-mêmes juste
avant est reconnu à son état (`ours`). Un essai qui écrit ses fichiers à l'instant doit attendre 20 ms avant de lancer l'opération.
Un DOSSIER posé par nous est reconnu à sa fiche (`_ident`), pas à son état, le même pour tous (`FOLDER`) : échangé contre un autre pendant
la question, celui-ci partait tout entier (rapport de Codex sur 75ef4a1 ; `test_swapped_for_a_folder_like_ours`) ; NAS, posé depuis la
question, et clé, toujours (date à 2 secondes près) : redemandé. Fichier à plusieurs noms (liens physiques) : son ctime compte, `test_dropped_with_another_name`.
CE QUI EST SORTI N'EST PLUS À NOUS (rapport de Codex sur 1873cef). `_swap_into` ne le laisse jamais sous le nom que l'appelant retire en
cas d'échec (« copie », dossier d'extraction) : le retour en place échouait, et le document d'un autre était supprimé comme notre copie.
Il prend un nom à part, noté `WHOLE` ; retour impossible (`_put_back`) → « doc (2) », à la vue (`_beside`), et c'est dit
(`test_way_back_refused`). QUELQU'UN Y ÉCRIT ENCORE (téléchargement, dans le fichier ou le dossier remplacé) : la suite partait avec lui →
`alone` tenu pendant tout le remplacement, redemandé juste avant de supprimer : refusé, « Encore ouvert dans un programme » ; à
l'extraction, les deux restent (`_Busy`, `job.kept_both`). Avec une corbeille, rien à craindre : il y est, la suite aussi.
Mis de côté (NAS, FAT) : regardé une seconde fois avant de partir (`test_saved_while_it_leaves`). Un dossier remplacé part fichier par
fichier (`snapshot`, `take_out`), plus par rmtree. `_Changed` s'intercepte AVANT `_Taken`, dont elle est un cas. Sur un NAS :
/proc relu après chaque question (`forget_writers`), sinon ouvert pendant la question, il ne se voyait pas (vrais SMB et NFS).
ENTRE LA RÉPONSE ET L'ÉCHANGE (rapport sur 75ef4a1 ; `test_saved_between_the_answer_and_the_swap`) : trouver un nom libre, essayer la corbeille
prennent du temps, et ce qu'on enregistrait alors partait, sans corbeille, pour de bon. `take_place(there=)` revérifie avant chaque
geste, puis `_swap_into(there=)` échange (RENAME_EXCHANGE) et regarde ce qui est SORTI avant de le supprimer (`_came_out`) : un autre, tout
est remis, et la question est reposée. Sans échange (SMB, NFS) : mis de côté, regardé (un dossier : à sa date), puis retiré. Tout code qui remplace après une
question passe `there`. LIMITES : WebDAV et FTP, l'instant de la dernière requête ; à la corbeille, il s'y retrouve, et Ctrl+Z le sort.
Ni pour ce que contient un dossier arrivé, ou touché, depuis (`entered` : dossier où l'on verse, y compris pendant sa propre
question), ni pour ce qu'un autre met à la place d'un homonyme que nous venions de poser (`ours` : son état en le posant).
Dossier d'arrivée ou de fusion échangé contre un autre entre deux de ses fichiers (`homes`) : tout s'arrête, et c'est dit (NAS :
la question est reposée, sauf dans un dossier fusionné, limite). Trouvés par le marathon « barre » sans corbeille, où c'était perdu
(3.0.0 et avant ; un pas sur mille). `test_folder_arrived_after_the_answer`, `test_folder_swapped_while_it_fills`,
`test_saved_over_a_namesake`.
Avant (2.9.17) : dit pour deux fichiers, il emportait tout un DOSSIER du même nom, sans le montrer — perdu pour de bon sur un
partage ou à l'extraction ; et de deux homonymes choisis ensemble (résultats de recherche), le second remplaçait le premier.
La question sur un DOSSIER à remplacer le dit (« effacer tous les fichiers dans ce dossier », libellé de Nautilus). `AllTest`.
Extraction : même `_Copier` (`job.extract_copier`), mêmes questions ; tout ce qui sort d'une archive est rangé par
`archive._put`, un seul endroit : l'ancien part à la CORBEILLE (accord de Tof ; avant, supprimé), noté par `trail` (plus bas) →
entrée « extract », « Annuler l'extraction » comme Nautilus (avant, Ctrl+Z défaisait l'opération d'AVANT). `ExtractionTest`.
Corbeille, « Supprimer
définitivement », support sans corbeille, lien cassé : `_as_shown` relève dans un fil ce que montre la question ; supprimer est
STRICT (`only_ours(exact=True)`) : même seulement enregistré depuis, le fichier reste. Toute nouvelle question sur des fichiers
passe par l'un ou l'autre. Ctrl+Z au clavier n'arrive pas pendant une question (GTK bloque toutes nos fenêtres : vraies touches),
mais une opération déjà lancée ou un autre programme suffisent. `check_ours` : un nouvel inode n'est « le même, enregistré
depuis » que s'il est né après la dernière fois où nous avons vu l'original (2 s de marge).
REMPLACER EN DÉPLAÇANT (`_Copier.move_onto`) : le nouveau sort D'ABORD de chez lui, sous « nom (2) » à côté, et SEULEMENT ensuite
l'ancien part à la corbeille ; refusé, rien n'a bougé. L'inverse vidait la destination, sans aucune concurrence et sans Ctrl+Z :
dossier d'où l'on n'a pas le droit de sortir, deux montages d'un même disque (mergerfs, bind), « Film.mkv » rangé dans le dossier
« Film.mkv » dont il prend la place (film et sous-titres sortis d'un cran : tout partait à la corbeille). Ce qui sort d'un dossier
qu'un autre élément choisi va remplacer passe d'abord ; Ctrl+Z remet le dossier, puis range l'élément dedans (`_replay_moves`,
`here`). Dernier renommage refusé : l'ancien revient de la corbeille (`_give_back`). Vrais SFTP (`test_move_within_the_share`,
renommages refusés à chaque rang) et Samba essayés.
CORBEILLE QUI REFUSE (`_retire`, trouvé par le marathon en simple utilisateur) : seul NOT_SUPPORTED veut dire « pas de corbeille
ici », donc remplacer pour de bon. Toute autre erreur (dossier en lecture seule, disque plein) → l'ancien reste, et c'est dit
(2.9.18 et avant : supprimé, sans un mot). Dossier en lecture seule : ni jeté ni remplacé, sans corbeille non plus, comme
Nautilus. NE PAS le rouvrir le temps de le jeter (essayé, retiré) : GVfs ne sait plus l'en sortir, la corbeille ne se vide
plus jamais, ni par GNOME ni par nous. `RefusedTest`. « Vider la corbeille » (`empty_trash`) : chaque élément d'un bloc (le
contenu demandé fichier par fichier était refusé, 5 s pour 8 000), et ce qui n'a pas pu partir est dit (`test_empty_trash`).
Marathon (`MarathonTest`) : copier, déplacer, extraire, compresser, jeter, supprimer, Ctrl+Z et Ctrl+Maj+Z au hasard,
« Annuler » en route compris, pendant qu'un « autre programme » enregistre, échange ou emporte les fichiers des questions
ouvertes, avec et sans second disque (ext4 monté, root), avec et sans corbeille ; aucun contenu ne doit disparaître sans qu'on
l'ait demandé. À la main :
`dbus-run-session -- python3.12 tests/question_cases.py GRAINE SECONDES [--disque] [--sans-corbeille] [--simple] [--lien]
[--comme=cifs|vfat|barre]` (barre : le second disque est un NAS de la barre latérale, `let_go` compris). La 2.9.16 y
tombe tous les 12 pas. `--simple` (`no_privilege` : root privé de passer outre les droits, 7-Zip compris) : les dossiers en
lecture seule y arrêtent comme tout le monde ; un refus y est permis, s'il est dit. PIÈGE : `question_cases` et `undo_audit_cases` dans des processus séparés (le second supprime son dossier personnel).
LIMITES : un dossier est reconnu, son contenu n'est pas surveillé ; fichier enregistré encore une fois pendant la question
reposée : remplacé ; clé, NAS : les éléments choisis suivants n'y sont pas vérifiés, et un FICHIER de NAS ne se reconnaît qu'à sa
taille et à sa date (« pour tous », clé comprise : un vieux fichier, ou un dossier entier, rangé entre-temps dans un AUTRE dossier
que celui de la question, sauf un fichier en NFS, ou de mêmes taille et date ; une date à la minute près sur FTP) ; fichier tout
neuf posé là où un autre programme vient d'emporter l'élément choisi : pris pour lui (sauf pour supprimer) ; archives : les entrées
sont désignées par leur nom ; dossier versé dans celui qui le contient (« P/P/P »), ou versé puis remplacé par un fichier choisi
aussi : rien de perdu, mais Ctrl+Z ne range pas tout.
CTRL+Z APRÈS UN OUTIL (compresser, extraire, PDF, images, son, liste de lecture, « Restaurer » ; demande de Tof, décembre 2026 ;
`ToolTest` de question_cases, `annuler_outils` d'ui_smoke). Avant, rien n'était noté : Ctrl+Z défaisait l'opération d'AVANT, sans
un mot. RÈGLE : un outil qui écrit passe par `FileActions.run_tool` (ou `_run`), jamais par `manager.submit`, et note au fur et à
mesure ce qu'il laisse dans `fileops.trail(job)`, commun à ses étapes (`Job.shared`) : `new_items` (posés), `replaced` (dont il a
pris la place), `thrown` (originaux que l'on ne voulait plus : « supprimer après », conversion). Arrêté en route ou en échec, ce
qui est fait s'annule aussi. `find_thrown` : leurs adresses dans la corbeille, en UNE lecture, à la fin.
Ce qu'un outil remplace ou « supprime après » va donc à la CORBEILLE (`swap_out`, `throw`) ; support qui n'en a pas : supprimé
comme avant, noté (place, None). `_undo_made` rend les originaux D'ABORD, le dernier parti en premier ; s'il en manque un
(corbeille vidée, partage réseau, nom repris), ce qu'on en a tiré RESTE — peut-être leur seule copie —, et c'est dit. Document
remplacé dont la version d'avant n'existe plus : laissé, et dit. Archive modifiée (ajout, renommage…) : l'ancienne n'est pas
gardée (trop gros), Ctrl+Z le dit au lieu de défaire autre chose. Liste de lecture complétée : `keep.Backups`, genre « kept ».
Pas de Rétablir après un remplacement (`final`, gardé quand Ctrl+Z est lui-même arrêté en route).
RÉÉCRITS SUR PLACE (genres `KEPT` : F8, Annoter, liste complétée, étiquettes, photos ; demande de Tof, décembre 2026) : la
version d'avant n'est pas à la corbeille mais gardée (`keep.Backups`, ~/.cache/odysseus/undo). `trail(job).kept` = (fichier,
avant, après, empreinte[, sauvegarde .bak]), rejoué par `keep.replay`, le dernier changé d'abord ; « après » n'est gardé qu'au
moment d'annuler. `Backups.take` : garde la version relevée, puis relève de nouveau l'original (le lien dur change son ctime,
`Original.check` refusait tout). `keep` rend None si c'est trop gros ou s'il n'y a plus de place : on écrit quand même et
`_warn_no_undo` le dit ; pas de lien dur d'un fichier qui a un autre nom ailleurs (ce qu'on y écrit ensuite changerait la version
gardée). .bak de F8 : Ctrl+Z la retire si elle est encore identique, Rétablir la refait ; fichier laissé tel quel → sa .bak aussi.
Permissions (« Annuler les modifications de permissions », comme Nautilus ; genre « chmod ») : `fileops.rights_step` = (vrai
chemin, (droits, groupe) d'avant, d'après, inode), une entrée par changement ; `replay_rights` seulement si l'élément a encore les
droits que nous lui avions laissés ; autre inode accepté (document enregistré depuis), pas au bout d'un lien apparu en chemin.
Dossier entier : exactement à l'envers (un dossier fermé au propriétaire l'a été APRÈS son contenu).
RÈGLE : `swap_in` / `swap_out` donnent à la sortie le groupe, les droits, les ACL et les xattr de l'original
(`engine.normal_mode(like=)`), à ce SEUL endroit. Avant (2.9.18), F8, Annoter, photos, PDF, archives, listes les perdaient :
dans un dossier partagé, les autres n'ouvraient plus le fichier. Voir `test_rewritten_file_stays_shared`, `test_replace_*`,
`test_permissions*` de `ToolTest`, `share_cases.test_undo_a_rewrite` (vrais WebDAV, FTP, SFTP ; Samba essayé), et les étapes
`remplacer_ctrl_z`, `annoter_ctrl_z`, `permissions_ctrl_z` d'ui_smoke.
Reste sans annulation : une archive modifiée (Ctrl+Z le dit).
Annulation testée en annulant après N octets copiés (pas de délai fixe : la copie va trop vite).
Dans `_Copier._replace`, vérifier aussi l’annulation après `copy_tree`, avant de toucher à la destination.
Elle peut arriver pendant le dernier `copystat` du dossier. Oublier alors les entrées temporaires de
l’historique avant nettoyage (`DestructiveTest.test_cancel_after_staging_keeps_existing_folder`).
Même élément vu à travers un lien symbolique (`Docs-lien → Documents`) : comparé par `_real_location`
(parent résolu + nom), jamais par `abspath` — sinon déplacer « sur lui-même » vidait le dossier.
Remplacement abandonné (erreur dans la copie temporaire) : `_Copier._forget` retire ses fichiers de
`copied`, sinon `_prune_moved` les supprimait de la source alors qu'ils n'existaient plus nulle part.
Opérations simultanées (une par fenêtre) vers le même nom : vérifier puis créer laissait une course.
Création exclusive (`O_EXCL`, liens compris) → `_Taken` → `_Copier.place` repose le conflit ;
renommages par `_rename_new` (renameat2 `RENAME_NOREPLACE`) ; sorties nouvelles (archives, 7z
compris via un nom temporaire, PDF, extraction, volumes) posées par `fileops.place_new` (« nom (2) »
si pris entre-temps) ; `os.replace` seulement pour un remplacement voulu (choix « Remplacer », PDF
modifié sur place). Boucles de reprise bornées (vfat : lexists dit libre, le noyau dit pris).
Nouveau document (`fileops.make_file`) : le modèle est copié par `open(chemin, "xb")`, jamais `shutil.copyfile`
(ouverture en « wb » : un nom ou un lien apparu depuis la vérification était écrasé ou écrit à travers ;
`DestructiveTest.test_new_document_from_template_keeps_existing`).
Testé par `ConcurrentTest` / `ConcurrentArchiveTest` : barrière après la vérification « libre »
(avant : contenus mélangés, premier fichier écrasé, sources de déplacement supprimées).
Renommer un élément (`fileops.rename`) : le renommage final passe par `_rename_new`, jamais `os.rename`, qui
écrasait un nom apparu depuis les vérifications (lien vers la source compris). Garanti là où `RENAME_NOREPLACE`
marche ; FAT / FUSE / NFS : seule la vérification juste avant reste (`test_rename_new_fallback_refuses_existing_name`).
Un nom qui désigne déjà la source (lien vers elle) est donc refusé aussi. Voir `test_rename_does_not_overwrite_new_name`.
Découpage interne (`tools.split_file`) : vérifier tous les noms avant de commencer, y compris
le volume suivant (sinon `find_volumes` le recolle) et le .sha256 demandé. Création exclusive
si un nom est pris entre-temps. Pour une taille exacte, regarder la fin du flux avant d’ouvrir
le volume suivant : l’ancien code le tronquait puis le supprimait. Voir `BackendTest.test_split_*`.
Si le découpage doit supprimer l’archive, relever `Original` avant la lecture et vérifier
l’annulation et `original.check(path)` **après** `flush_to_disk` : une sauvegarde ou une annulation
pendant la synchronisation doit laisser le fichier en place (`test_split_recheck_before_removing_original`).
Avant cette suppression, vérifier aussi chaque volume après synchronisation et l’absence du suivant.
Relever les métadonnées par `fstat` après `flush` sur le fichier encore ouvert : son nom peut déjà
désigner un autre fichier. Voir `test_split_recheck_volumes_before_removing_original`.
Extraction avec suppression : relever `Original` pour chaque volume avant l’extraction.
Après `flush_to_disk`, vérifier l’annulation, la liste et tous les originaux avant le premier retrait.
`_protected` seul ne détecte pas une modification sur place et ne protège pas le début de la série
si le deuxième volume disparaît. Voir `BackendTest.test_extract_delete_rechecks_archive`.
Compression avec suppression : `_delete_sources_after` relève les sorties avant la synchronisation
et revérifie leur état et l’annulation avant de mettre les sources à la corbeille. Utiliser les chemins renvoyés par
`split_file` ou la série native 7-Zip depuis le .001, car le nom sans suffixe peut ne pas exister.
Voir `AuditArchiveTest.test_compress_rechecks_output_before_deleting_sources`.
Suppression sécurisée (`tools.secure_delete`) : ouvrir chaque fichier par `os.open(..., O_NOFOLLOW)`, jamais
par `open()`. Un lien choisi tel quel, ou apparu depuis le listage, faisait vider sa cible. `ELOOP` →
seul le lien est retiré. Voir `BackendTest.test_secure_delete_keeps_link_target` et
`test_secure_delete_keeps_target_of_link_swapped_in`. Dossier et son contenu choisis ensemble : `top_sources`, sinon arrêt
en erreur au second passage, le reste laissé intact (`test_secure_delete_folder_and_its_content`).
Odysseus tué net (SIGKILL) : un fichier copié est écrit sous un nom caché (`_tmp_name`) puis
renommé d'un coup une fois complet (`copy_file`), jamais de fichier tronqué sous le vrai nom ;
compression « supprimer après » : jamais `-sdel` (7-Zip supprimait avant que l'archive soit posée),
sources retirées par `archive._delete_sources_after` une fois l'archive en place. `KilledTest` tue
un vrai processus au pire moment.
CE QUI RESTE D'UNE OPÉRATION COUPÉE NET (accord de Tof, décembre 2026 ; `backend/unfinished.py`). Avant (3.0.0) : des
« .odysseus-copie-… » que rien ne montrait, parfois des gigaoctets ; 140 arrêts sur 213, dont 5 où le fichier de l'utilisateur
lui-même, pris au vol par un renommage, restait sous un nom caché. RÈGLE : un nom caché est noté AVANT de servir —
`fileops.hidden`, `hidden_folder`, `work_name`, `workshop`, jamais `_tmp_name` seul à côté d'un fichier de l'utilisateur. Carnet :
~/.cache/odysseus/en-cours, un par Odysseus qui tourne, tenu par `flock` (celui que personne ne tient est à un mort). `PIECE` :
morceau à nous → « film (inachevé).mkv », à la corbeille, supprimé là où il n'y en a pas. `WHOLE` : entier, peut-être à
l'utilisateur → jamais jeté : sa place, sinon l'autre nom, sinon « (2) ». `TREE` : un dossier qu'on remplit ; ses petits fichiers
(8 Mio au plus) portent la marque `SMALL` et ne sont pas notés un par un (10 000 fichiers : pas plus lent qu'avant).
`tidy` range au premier affichage d'une fenêtre et au retour d'un disque. SEULS les noms du carnet sont touchés : sur un NAS, les
autres sont à un autre PC qui copie en ce moment. Disque absent, NAS éteint (un dossier illisible n'est pas vide) : une autre
fois, un an au plus. Travail hors d'une tâche (`Job`) : l'entourer de `unfinished.task()`, sinon le carnet reste ouvert
(`images.write_safely`). Nouvelle opération qui pose un nom caché → l'ajouter à `tests/killed_cases.py`, qui tue Odysseus
(strace) à CHAQUE étape de chacune : 17 opérations, plus de 350 arrêts, une minute. Anciens restes, chez quelqu'un d'une version
d'avant : `find ~ -name '.odysseus-*'`, à regarder à la main. Une opération qui dure retient aussi la veille et la fermeture de la
session, comme Nautilus (`app._stay_awake`).
Coupure de courant (le cache du noyau est perdu, pas seulement le processus) : un original n'est
supprimé qu'après `fileops.flush_to_disk` (syncfs du disque de destination) — déplacement vers un
autre disque (par lots de 64 éléments : un syncfs par élément coûtait cher sur une clé), « supprimer
après » de la compression, de l'extraction et du découpage en volumes. `PowerLossOrderTest` vérifie
l'ordre : mise sur disque, puis suppression.
Si l’ouverture du dossier ou syncfs échoue, conserver les originaux. Seule l’absence de syncfs
justifie le repli sur sync(), qui ne rapporte pas les erreurs. Dans `_transfer.settle`, détacher le lot
avant la synchronisation : une erreur différée peut ne remonter qu’une fois et le finally rejouait
le lot de 64, supprimant les sources au second passage (`PowerLossOrderTest`).

SUPPORTS QUI MENTENT (étude demandée par Tof et Codex, décembre 2026, tous les chiffres dans `docs/etude-transferts.md` ;
`LiarTest`, `support_menteur` d'ui_smoke). Fausse clé USB (64 Go annoncés, 8 en vrai : le reste est jeté, ou réécrit par-dessus le
début), clé ou disque en fin de vie : « écrit », et rien n'est gardé. Clé simulée, vraie pour le noyau, 43 fichiers déplacés :
`mv`, Nautilus 46.4 et Odysseus 3.0.0 en perdent jusqu'à 43, « terminé ». RÈGLE : sur un support USB (`fsinfo.may_lie` : « /usb » dans /sys, carte SD, clé chiffrée d'après ce qu'il y a
dessous), rien n'est retiré ni remplacé avant d'avoir été RELU LÀ-BAS.
- Déplacer (`_Copier.read_back`, `move_new`) : tout, à l'octet près, contre l'original encore là — plus sûr qu'une empreinte, et
  plus simple. À la TOUTE fin : une fausse clé détruit en route ce qu'elle avait bien gardé. Un seul mensonge → AUCUN original ne
  part, même ceux bien rendus : elle écrase aussi son propre sommaire (trié fichier par fichier : 1 perdu). « Annuler » : rien ne part.
- Partout ailleurs, une centaine de morceaux (`probe`), une demi-seconde : `must_hold` avant de retirer ou de remplacer (F8, photos,
  étiquettes, archives, Drive → clé), `liar` à la fin d'un outil (`landed`), `sound` après une simple copie. Comparés à l'original, sinon à ce
  que le PC a encore en mémoire. Nouvel outil : `swap_in` / `swap_out` s'en chargent ; sinon `must_hold` après `flush_to_disk`.
- `fsinfo.straight` : O_DIRECT, sinon c'est la mémoire du PC qui répond. DÈS l'ouverture : posé après par fcntl, SMB rend « Invalid
  argument » à chaque lecture. Bloc aligné (`mmap`), pas de lecture après la fin.
- PAS SUR UN NAS : tout relire par le réseau ne prouve rien. Essayé, disque de serveur usé, SMB et NFS : « 0 erreur », et 43 perdus
  sur 43 ; c'est la mémoire du serveur qui répond, pour deux fois le temps et deux fois le trafic. Ni par ntfs-3g (disque NTFS
  débranché sans être éjecté ; Ubuntu prend ntfs3 d'abord) : il garde tout dans la mémoire du noyau, que seul root peut vider.
  Arraché une seconde après la fin, rien n'y était perdu (mv : 1 fichier sur 41, Nautilus : 2).
- LIMITES : ce qu'une opération PRÉCÉDENTE avait mis sur une fausse clé, et que celle-ci écrase ; une clé qui déborde de moins que
  son sommaire (quelques Mo) ; la mémoire de la clé elle-même ; un nom rangé dans un dossier qu'elle ne garde pas (le contenu est
  relu, pas le dossier). Une fausse clé ne se formate pas en NTFS : le pilote échoue tout de suite.

NAS QUI PERD LE COURANT, PUIS REDÉMARRE (même étude ; vrai Samba dont on coupe le disque et le réseau, `kernel_vm.sh epreuve
pendant` et `apres` ; `RestartedServerTest`). Ce qu'il n'avait encore qu'en mémoire (jusqu'à 35 s d'écritures) est perdu. SMB
monté par fstab : le noyau refait la connexion, écrit la suite, et n'en dit rien à personne. Trois pertes, « terminé », sans
une erreur (3.0.0 et avant) :
- AU MILIEU d'une copie (`mv` aussi) : un film troué, de la bonne taille, l'original retiré. Seule trace, les « reconnects » de
  /proc/fs/cifs/Stats (`fsinfo.connections`, lisible par tous). Ils ont changé pendant la copie d'un fichier → il est relu
  là-bas (`copy_file`) ; pendant un outil → aucun original ne part (`away`, compté depuis le début de la tâche).
- JUSTE APRÈS la fin : le dernier fichier sous son nom caché. Ni syncfs ni fsync d'un dossier ne demandent rien au serveur →
  `keep_names`, à la fin de `flush_to_disk` : un fichier vide mis sur son disque y met tous les noms donnés avant (ext4, XFS,
  btrfs, ZFS). À côté de ce qu'on vient de poser, pas dedans : un dossier déplacé en perdrait sa date. sshfs aussi (essayé). Le
  courant coupé dans les secondes qui suivent, ce fichier vide, `.odysseus-noms-…`, peut y rester : rien à faire, sans gravité.
- APRÈS UN OUTIL : l'archive vide, les originaux à la corbeille (partis pour de bon, là où il n'y en a pas). fsync ne demande rien
  non plus pour un fichier ouvert en LECTURE, et dit que c'est fait (parfois, par chance, le noyau le tient encore ouvert en écriture : une seconde, si le serveur accorde des
  « leases ») → `fsinfo.fsync`, et `must_hold` pour tout ce que l'outil a écrit. Tout nouvel outil passe donc sa tâche :
  `must_hold(…, job)`, après `flush_to_disk`.
NFS n'a aucun des trois (essayé) : il ne répond qu'une fois les noms sur son disque, et le noyau renvoie ce qui s'est perdu.
NAS DE LA BARRE LATÉRALE (smb://, sftp://, ftp://… de GVfs) : ni lui ni la bibliothèque de Samba ne savent demander au serveur
d'écrire sur son disque. Coupure une seconde après la fin, 41 perdus sur 41, 40 au bout de dix, aucun au bout de quarante (ext4,
btrfs) ; Nautilus, pareil. Donc (`fsinfo.unsure`, choix de Tof : « corbeille deux minutes ») les originaux d'un DÉPLACEMENT vont à
la corbeille (`set_aside`), d'un bloc pour tout dossier copié vers un nouveau, notés dans `Result.aside` ; `ASIDE_S` (120 s) plus
tard, `fileops.let_go` les en sort, à deux conditions, sinon ils y restent, et c'est dit :
- le serveur a toujours la copie : même genre, même taille, même cible pour un lien, son début et sa fin lus pour de vrai
  (`really_there`), et tout son contenu si sa date a changé depuis qu'on l'a posée (120 s au plus ; 3.0.2 : une copie allongée, ou
  retouchée au milieu, passait pour bonne). Courant coupé, elle manque, elle est vide, coupée, ou pleine de zéros à la bonne taille
  (Windows) ; et d'un FTP, GVfs redit les tailles qu'il connaissait tant qu'on ne relit pas le dossier. Il ne répond plus : tout
  reste, sans l'attendre pour chacun ;
- il n'y a rien de plus dans l'original (`snapshot`) : un fichier déposé dans le dossier à l'instant où il partait, un autre
  enregistré ensuite par un programme qui le tenait ouvert n'ont pas de copie, et partaient avec le reste.
Chacun part dès que SES copies sont relues, regardé de nouveau à cet instant (`expunge(check=)`, puis `take_out`) : relire celles de tous
prend des minutes. Et jamais par GVfs si un autre, jeté depuis, a pris son nom dans la corbeille : c'est celui-là qu'il supprimait.
Copie rangée ailleurs par nous entre-temps : suivie (`folder_prefs.followed`). Fenêtres fermées, Ctrl+Q : Odysseus reste jusque-là,
puis s'arrête ; session fermée : ils restent à la corbeille. Sorti de là ou jeté de nouveau, un élément n'est plus à nous (`_label` :
sa fiche .trashinfo, lue par nous ; avec un dock, GVfs redit un moment l'ancienne).
Pas de corbeille ici (téléphone, autre NAS, disque plein), ou depuis Google Drive, où supprimé veut dire pour de bon : c'est
l'opération qui attend les deux minutes, une fois pour tous (`outwait`), puis relit et retire ; la date de chaque copie est notée juste
avant d'attendre (WebDAV, Drive : leur sceau n'a que la taille ; `_note_dates`, et `_marks` pour les outils) ; « Annuler », ou une panne
imprévue (`test_by_its_address`), garde tout, des deux côtés. Pendant ce temps, la barre avance et dit le vrai temps restant
(`Job.left` ; estimé d'après elle, c'était « ≈ 4 s »). Ctrl+Z et Ctrl+Maj+Z vers un tel NAS passent aussi par la corbeille ; sans
corbeille, ou depuis Drive, ils n'attendent pas.
« SUPPRIMER APRÈS » (compresser, extraire) quand l'original est lui-même sur un tel NAS, donc sans corbeille : il partait pour de
bon alors que l'archive n'était encore que dans la mémoire du serveur. `for_good` note ce qu'il faudra retirer, `leave` (fin de
`run_tool`) attend, une fois pour toute la tâche, relit (`_marks`) et retire. Tout outil qui supprime pour de bon passe par là
(`test_tool_deletes_last`, `test_delete_after` ; vrai Samba, `epreuve … smb-archive`).
D'UN NAS À UN AUTRE, D'UN TÉLÉPHONE À UN NAS : gvfsd-fuse n'est qu'un montage, tout y a le même st_dev. Un fichier choisi seul
passait donc pour un simple renommage, que GVfs mène en copiant puis en supprimant aussitôt l'original : ni contrôle, ni attente,
ni avancement, ni « Annuler » (3.0.0 et avant ; un dossier passait bien par notre copie) → `fsinfo.apart` : traités comme deux
disques dès `_transfer`, et `_rename_new` refuse (EXDEV), pour Ctrl+Z (`test_to_another_nas`). Jamais `st_dev` seul.
Ce que ça se voit : le compteur de la corbeille monte deux minutes, la place ne se libère qu'après, et éjecter la clé d'où l'on
déplaçait pose la question de la corbeille. Testé : `SidebarNasTest`, `test_originals_*` (vrais WebDAV, FTP, SFTP),
`test_to_a_sidebar_nas` (Drive), `originaux_a_la_corbeille` d'ui_smoke, marathon `--comme=barre`, `epreuve apres … smb` (vrai Samba,
fin des deux minutes comprise : coupure 1 et 10 s après, 0 perdu, tout reste à la corbeille ; 45 s après, tout en sort).
LIMITES, rien à faire d'ici : ce qu'on RÉÉCRIT sur un tel NAS (photo pivotée…) ; un NAS réglé pour ne pas obéir (« strict sync =
no », NFS « async ») ; davfs2 et rclone, qui envoient plus tard.

Copie vers une clé / un disque externe / le réseau (`fsinfo.is_removable_or_slow` : /media, /run/media,
FAT / exFAT / NTFS, réseau) : `_Copier.stream` — chaque bloc de 8 Mo part vers le support (sync_file_range WRITE)
et on attend ce qui a été écrit plus de 64 Mo avant (`_flush_range`, WAIT_BEFORE|WRITE|WAIT_AFTER, fenêtre
`STREAM_WINDOW` ; repli fdatasync), puis fdatasync final. Première version (attendre chaque bloc de 8 Mo) :
la clé restait sans travail entre deux blocs, 1,7 Go en plus de 6 minutes chez Tof. Avec la fenêtre de 64 Mo,
toujours plus de 5 minutes sur CETTE clé : c'est elle (~5 Mo/s) ; sur un disque dur USB 3, « ultra rapide »
(validé chez Tof). Nautilus est aussi lent en vrai, sa barre à 96 % le cache. Avant (retour de Tof, 1.8.6) : le noyau avalait des centaines de Mo en cache, barre à 96 %
d'un coup puis bloquée, « Annuler » sans effet et le renommage final passait quand même. `check_cancel`
juste avant le renommage : annulé pendant la mise sur disque = rien de posé. Coût mesuré sur disque rapide :
400 Mo en 0,43 s au lieu de 0,19 s (invisible sur une clé). Téléphone / appareil photo / iPhone par le
chemin FUSE de GVfs (`fsinfo.is_gvfs_device` : …/gvfs/mtp:…, gphoto2:, afc:) : `_Copier._gio_copy`, envoi par
GIO directement sous le vrai nom, comme Nautilus (le MTP d'un recovery refusait le renommage du nom caché :
« Erreur d'entrée/sortie » à la fin) ; annulé ou interrompu → fichier retiré de l'appareil ; « Remplacer » un
fichier = GIO avec OVERWRITE. Testé : `SlowDeviceCopyTest` (pas de vraie clé lente ni de vrai téléphone ici).
« TERMINÉ » VEUT DIRE ÉCRIT LÀ-BAS, noms compris (`written` ; décembre 2026, vraie clé sous le vrai noyau, `epreuve arrache`,
`test_finished_means_written`). fdatasync met sur la clé le contenu d'un fichier, pas le nom qu'on lui donne ensuite : 41 fichiers
COPIÉS, clé retirée une seconde après, sans l'éjecter → FAT32, AUCUN n'y était (cp, si : udisks y monte la FAT avec « flush »),
exFAT, 40 et un caché ; après un outil, rien n'était attendu, l'archive manquait (3.0.0 et avant). NTFS (ntfs3) : restée « en cours
d'usage », la clé ne se remontait même plus ; un syncfs le lui retire. Toute copie, tout outil finit donc par un syncfs, une fois ;
« Annuler » ne l'attend pas (une clé lente en a parfois pour des minutes). Une nouvelle opération qui écrit finit par
`landed(res, job)` : ce qu'elle a posé, remplacé, réécrit, et `liar`.
Échec GIO avant le premier octet : la source peut avoir disparu avant même que GIO vérifie la destination.
Ne pas effacer un homonyme concurrent. Comparer la progression au début du fichier, pas au début du lot
(`SlowDeviceCopyTest.test_gio_source_gone_keeps_concurrent_file`).
WebDAV de GVfs (Nextcloud, Murena… par les comptes en ligne de GNOME, chemin …/gvfs/dav:…) : même voie GIO
(`fsinfo.copies_by_gio`, pas `is_gvfs_device` qui coupe aussi surveillance et comptage). Par FUSE, chaque
vérification d'un nom est un PROPFIND et le nom caché un PUT + MOVE (retour d'un utilisateur : plus lent que
Nautilus). Dans un dossier qu'on vient de créer en exclusif, `place(known_free=True)` saute la vérification de
chaque enfant ; une copie concurrente est rattrapée par la création exclusive (`_Taken`, revérifié au 2e essai).
`scan_gvfs` ne lit « .hidden » que s'il figure dans la liste, par GIO. Banc (wsgidav + relais à 30 ms + gvfsd sous
dbus-run-session, XDG_RUNTIME_DIR jetable pour un chemin …/gvfs/dav:… ; ne PAS lancer un second gvfsd-fuse : blocage
dans un stat) : 20 petits fichiers 19,1 s → 3,7 s (GIO seul 2,8 s), 20 Mo inchangé. Testé : `SlowDeviceCopyTest`.
Copie DEPUIS un CD ou une image ISO (support monté en lecture seule, `_Copier._attributes`) : droits ordinaires, comme avec
Nautilus. Avant, la copie arrivait en 0555 / 0444 : rien ne s'y renommait ni ne se jetait (`test_copy_from_a_disc`).
Supports amovibles (`backend/fsinfo.py`, type lu dans `/proc/self/mountinfo`, sans `stat`) : vers
FAT / exFAT / NTFS, noms nettoyés (`: ? * " < > | \\`, points et espaces finaux → `safe_name`),
deux noms qui ne diffèrent que par la casse dans une même copie → le second est renommé, liens
symboliques refusés avec un message clair (la source reste), FAT32 : fichier > 4 Go refusé avant
d'écrire. `FatKeyTest` monte une vraie image `mkfs.vfat` avec `fusefat -o rw+` (pas de module vfat
dans le bac à sable ; fusefat refuse les accents, n'a pas d'inodes stables — pas de `samefile` — et
perd le contenu d'un dossier non vide renommé : ne pas y tester les remplacements de dossier).
Noms nettoyés qui se rejoignent (`a:b.txt` / `a_b.txt`, `fin.` / `fin`) : même renommage « (2) ».
Vu sur une vraie clé (vfat du noyau monté en utf8 par udisks) : `lexists("Photo.jpg")` répond non
alors que `photo.jpg` existe, puis la création échoue (« Le fichier existe »). Sur ces supports, les
conflits se décident sur la liste du dossier en casefold (`_Copier._existing`), jamais sur lexists ;
`_kernel_vfat_lookup` imite ce comportement dans les tests (fusefat, lui, est insensible à la casse).
Vue : un élément arrivé dans un dossier vide doit faire quitter la page « Dossier vide »
(`Pane._on_items_changed`, testé dans ui_smoke).
La page « Dossier vide » a son propre clic droit (`Pane._on_empty_click`) : elle remplace la vue, qui
portait seule le menu du fond (Coller, Nouveau dossier…) ; testé avec de vrais clics dans `ui_mouse.py`.

`tests/test_archive_safety.py` : archives piégées (`../`, chemins absolus, liens vers l'extérieur puis
écriture à travers, liens durs, fichiers spéciaux, setuid) extraites par le vrai moteur dans chaque
mode : rien ne doit changer hors du dossier d'extraction. C'est 7-Zip (23.01, celui d'Ubuntu 24.04)
qui protège ; il renvoie une erreur quand il IGNORE un lien dangereux alors que tout le reste est
extrait : `archive.skipped_links` reconnaît ce cas (on garde, on prévient) — « Dangerous link path » OU « Dangerous symbolic
link path » (vu chez Tof : thème d'icônes FairyWren, 18 liens de dossiers « symbolic/apps -> ../apps » refusés, et
l'extraction annoncée EN ÉCHEC faute de reconnaître la 2e forme). Un lien refusé qui reste DANS l'extraction (cible
relative, parent réel et cible résolue sous le dossier) est recréé après coup par `_restore_inner_links` (plus rien
ne peut être écrit à travers) ; cible absolue ou qui sort : toujours refusé et signalé
(`test_inner_relative_dir_links_restored`). Il réécrit aussi les liens
absolus d'un tar vers l'intérieur du dossier de sortie (notre dossier temporaire caché) :
`_restore_absolute_links` leur rend leur cible une fois l'extraction finie.
7-ZIP RÉCENT (25.01 et suivants : Debian 13, Ubuntu 26.04, Arch ; trouvé en essayant Arch, décembre 2026 ; `RecentLinksTest`,
`RecentTrappedArchiveTest`, vrais 25.01, 26.00 et 26.06). Il pose les liens après coup : en attendant, un FICHIER VIDE tient leur
place, et y reste si le lien est refusé. Et il refuse, « Dangerous link via another link was ignored », tout lien qui en croise un
autre : une simple chaîne libx.so → libx.so.1 → libx.so.1.0 suffisait à ne RIEN extraire (« Échec », 3.0.1 et avant). →
`_restore_inner_links` lève le fichier vide et refait ce qui reste dans l'extraction ; `_true_targets` relit les cibles qu'il tait ou
abrège (« / » de tête perdu) en extrayant ces seuls liens à part. Ce qui sort reste refusé, et dit, sans fichier vide.
Toute extraction passe par un dossier temporaire caché dans la destination, puis est rangée par
nous (`_merge_into`, `_put` : un lien déjà présent à destination n'est jamais suivi ; 7-Zip, lui, écrivait à
travers). Choix « Remplacer » sur un fichier déjà là : le nouveau est posé à côté, puis l'ancien va à la corbeille, jamais
`os.remove` d'abord — un arrêt entre les deux perdait l'ancien (`OverwriteExtractTest`). Lien vers un dossier déjà là :
remplacé comme un fichier (ré-extraire un thème ne donne pas des « (2) » partout). Clé FAT, même nom dans une autre casse
(« PROJET » et « projet.zip ») : « projet (2) » (avant, échec ou contenus mélangés, `test_extract_into_folder_in_other_case`).
« Supprimer l'archive après » : gardée si des éléments ont été ignorés (`archive_kept`).
Inclure les liens encore refusés après `_restore_inner_links` (`job.skipped_links`) : une seule
alerte liste ces liens et précise que l’archive est conservée. Un lien interne recréé ne bloque
pas la suppression. Voir `LegitArchiveWithLinksTest.test_delete_after_keeps_zip_with_refused_link`.
Supprimer dans une archive : 7-Zip peut répondre « OK » sans rien supprimer — tar fait avec « . »
(`tar -cf x.tar .`, entrées `./x` : 7-Zip retire le `./` des noms donnés, ne trouve rien). tar ordinaire avec
des noms en `./` : GNU `tar --delete --no-wildcards` (noms exacts, dossier avec son contenu) sur une copie
cachée posée à côté. Dans `_tar_delete`, relever `engine.Original` avant la copie, puis après fsync
revérifier l’archive et l’annulation juste avant `os.replace`. Le verrou interne ne couvre pas un
ajout extérieur par `tar -rf` (`DotTarDeleteTest`).
Archive ouverte par un lien symbolique : copie de travail dans le dossier de `original.target`, et remplacer
cette cible, jamais le lien (devenu copie, il laissait l'archive d'origine inchangée ; `test_symlinked_archive_stays_link`).
Tous formats : l'archive est relue après, un
élément resté → erreur « Non supprimé de l'archive : … » au lieu d'un succès (`DotTarDeleteTest`).
Sorties qui n'écrasent jamais : `archive.free_output` (« nom (2) », premier volume `.001` compris ;
en 7z / zip, `update_mode="new"` par défaut, la mise à jour d'une archive existante reste un choix
explicite du dialogue), fichier temporaire `_tmp_name` (jamais un « X.part » existant), Éclater PDF,
Pages / filigrane (`pdf_dialogs._free_output`, au lancement). Compression + « supprimer après » :
un fichier ou un dossier illisible (absent de l'archive) → RIEN ne part. Dossier illisible, élément disparu : 7-Zip le dit
à part (« Scan WARNINGS », `unreadable_from_7z`) ; avant, il manquait à l'archive sans un mot.
Inventorier les sources sans suivre les liens avant compression et comparer après synchronisation.
Inventaire incomplet ou modifié → garder les originaux. Support sans corbeille (`_remove_sources`) : pendant le retrait,
revérifier chaque entrée inventoriée, retirer les dossiers uniquement avec `rmdir` : `rmtree` emportait aussi les nouveaux
fichiers absents de l’archive. Voir `AuditArchiveTest.test_compress_preserves_*`. Hors d'un disque ordinaire, la date d'un dossier n'y
compte pas (`_source_state`) : en retard en NFS récent, elle faisait garder des originaux que personne n'avait touchés.

Créer : deux sources de même nom (résultats de recherche) refusées — un tar en gardait deux entrées, une seule revenait à
l'extraction, « supprimer après » effaçait les deux. « Mettre à jour » / « Synchroniser » gardent le plus récent, parfois
celui de l'archive : originaux conservés. Taille de volume : toujours par `tools.parse_size` (7-Zip refuse « 1,5g »).
Découpage annulé ou interrompu : morceaux retirés (`split_file.discard`), l'archive entière aussi si annulé
(`CreateSafetyTest`).

Modifier une archive par 7-Zip (ajout, suppression, renommage, nouveau dossier, mise à jour) : TOUJOURS par `_edit`.
De lui-même, 7-Zip écrit une nouvelle archive, SUPPRIME l'ancienne, puis renomme la nouvelle : courant coupé, serveur qui
refuse, archive ouverte sur un autre PC → plus rien sous ce nom ; enregistrée entre-temps par un autre programme → sa version
perdue. `_edit` lui fait écrire la nouvelle à côté (`-u- -u!NOUVELLE` ; « -uq0!… » pour synchroniser), fsync, puis `swap_in`
(`test_edit_swaps_at_the_end`). Ouverte par un lien, le lien devenait une copie et la
vraie archive restait telle quelle ; une archive 0600 devenait 0644 (umask + chmod). Vrai nom sans extension : point
final, sinon 7-Zip crée « nom.zip » à côté. Ajout à une archive protégée : `_check_password` d'abord — sans mot de
passe le fichier était rangé EN CLAIR, avec un mot de passe mal tapé il était chiffré avec la faute de frappe ;
`PasswordRequired` → la fenêtre le demande et recommence. Fichier illisible à l'ajout : erreur, plus un faux succès.
Voir `test_edit_through_link_and_keep_mode`, `test_add_to_protected_archive`.

Extraire : dans notre dossier temporaire, un nom déjà pris vient de l'archive ELLE-MÊME ; le choix « déjà présents » n'y vaut
pas (`_extract_raw`). Sans « Conserver l'arborescence », `a/n.txt` et `b/n.txt` : un seul restait, puis « supprimer
l'archive » effaçait l'autre (« n_1.txt » maintenant, dossiers vides de `7z e` retirés) ; tar complété par `tar -r` : la
dernière version vaut. Voir `test_extract_same_name_twice`, `test_extract_tar_last_version`.
Remplacer dans les fichiers (F8) : une opération comme les autres (`run_tool("kept", …)` : avancement, « Annuler », Ctrl+Z). Le
bouton « Annuler » d'une notification = SON remplacement ; Ctrl+Z DANS cette fenêtre = le dernier fait d'ici, après le champ qui
a le clavier (il y annule la frappe ; vraies touches : `replace_steps` d'ui_mouse) ; la recherche est refaite ensuite. Fenêtre
fermée en route : l'opération finit, la principale le dit (`FileActions.live`, une autre si elle est fermée).
`apply_replace` reçoit {ligne: texte montré} et refuse un fichier dont une ligne a changé
depuis l'aperçu (lignes décalées : une autre ligne était modifiée) ; texte de remplacement = celui de l'aperçu, bouton
grisé s'il change ; « \r » final hors du remplacement (`_subn`) ; `check_replacement` avant de lancer (une erreur dans le
fil laissait « Recherche en cours… » pour toujours) ; `ResultItem.after` : None = recherche, "" = ligne vidée.
  Rapport de Codex (décembre 2026 ; `SearchFilterRgTest`, `SearchFilterGrepTest`) : « .secret.txt » et « b.log » proposés
  malgré « txt » sans « Fichiers cachés » — rg : la DERNIÈRE règle --glob gagne (exclusions à la fin) ; grep : --include
  d'abord ; et `search._wanted` a le dernier mot dans `run`, quel que soit l'outil. `preview_replace` met la ligne ENTIÈRE
  dans `m.text` (ripgrep coupe à 400 colonnes) et `_same_line` compare exactement : une fin de ligne changée depuis
  l'aperçu passait. BOM mis à part à la lecture, remis à l'écriture. rg `--crlf` : « chat$ » dans un fichier Windows.
Page Corbeille, supprimer définitivement : `delete` sur l'élément entier, jamais sur son contenu — GVfs le refuse, un
dossier non vide n'était jamais supprimé (`corbeille_colonnes` d'ui_smoke, sous GVfs).

tar.* (`build_tar_create`, `create`) : un nom qui commence par « - » passe par `--add-file=` — sinon c'est une OPTION
de tar : « -v » absent de l'archive puis effacé par « supprimer après », `--checkpoint-action=exec=…` exécuté.
stderr de tar vidé en continu (`_drain`) : au-delà de 64 Ko d'avertissements, tar et nous nous attendions à vie.
tar lancé en LC_ALL=C.UTF-8 : `unreadable_from_tar` lit ses messages en anglais ; sur un système en français, un
seul fichier illisible faisait échouer toute l'archive. Les tests doivent donc aussi passer en fr_FR.UTF-8
(`apt install language-pack-fr-base`). Voir `test_tar_names_starting_with_dash`, `test_tar_many_warnings_does_not_block`.

« Une archive par élément » : `create_each` transmet les avertissements des sous-tâches
dans `job.archive_warnings`, avec le chemin réellement créé. Ne pas généraliser « Rien n’a été
supprimé » à tout le lot. Garder les avertissements précédents si une archive échoue ou si le lot
est annulé. Voir `AuditArchiveTest.test_create_each_*`. Les plus profonds d'abord : un dossier compressé puis retiré
emportait l'élément choisi qu'il contient (résultats de recherche ; `test_folder_and_its_content`).

Liens physiques et « Supprimer après » : le retrait d’un nom change `ctime` et `nlink` des autres.
Dans `_remove_sources`, relever leur nouvel état par `fstat` sur le même descripteur si le nombre
de liens baisse de un et que les autres champs restent identiques. Ne pas ignorer `ctime` pour
les retraits suivants. Voir `AuditArchiveTest.test_compress_hard_links`.

Audit de novembre 2026 (agents, corrigé, tests `AuditFileopsTest` / `AuditArchiveTest`) : écriture
courte vers un autre disque complétée (boucle sur `os.write`) + taille vérifiée avant de poser le fichier ;
« Remplacer » sur FAT note le nom (`_created`, sinon la casse suivante écrasait) ; nouveau dossier créé
en exclusif (`copy_tree(fresh=True)` → `_Taken`, deux copies ne fusionnent plus) ; déplacement en partie
raté : l'annulation ramène les éléments partis (`_follow_copied`), jamais « annuler une copie » (corbeille) ;
`move_new` vers un autre disque sans `shutil.move` (nom caché, mise sur disque, puis suppression) ; EXDEV
sur un même st_dev (bind, mergerfs) → copie. Archives, « supprimer après » : rien n'est supprimé avec des
exclusions / options 7-Zip, en « Rafraîchir », ou si l'archive est dans un dossier compressé
(`_keep_sources_reason`, message « Originaux conservés ») ; extraction : l'archive (même inode,
`_protected`) n'est jamais remplacée ni prise pour un élément extrait ; `-spd` pour les noms passés à 7-Zip
(`*.txt` est un nom). Signets : URI comme `g_file_get_uri` (`to_uri`, comparées par chemin `_same`),
lecture tolérante. Réglages d'un mauvais type ignorés (`settings._fits`), sort.json / share-permissions.json
non-dict ignorés. `net usershare <cmd> -- …`.
Noms hostiles : titres / sous-titres de libadwaita (ActionRow, PreferencesGroup, StatusPage, Toast) lisent
du BALISAGE par défaut — un nom « Tom & Jerry » s'affichait vide. Nom de fichier dedans : `markup_safe()`
(échappé + `shown`), ou `use_markup=False` posé AVANT le sous-titre (au constructeur, il est lu avant) ;
`toast()` est en texte brut, `alert()` passe par `shown`. Corbeille : `scanner.trash_orig_path` (un seul nom
non UTF-8 faisait lever PyGObject, page Corbeille et annulation cassées). Vue en colonnes → liste : le
modèle est relu (`leaving_columns`), il n'avait suivi que le NOM du dossier ouvert dans les colonnes.
Archives : valeurs de `7z -slt` gardées telles quelles (espaces de tête / fin), sortie décodée en
surrogateescape (noms non UTF-8 extractibles), « ./ » des tar sans faux dossier « . » (chemins réels gardés
pour 7-Zip), `-snl` en 7z / zip (liens stockés comme liens), `volume_set` connaît .partN.rar, .rNN, .zNN ;
extraction ratée : pas de dossier vide laissé ; cache du glisser limité à la sélection + éléments glissés
(`DragCache._evict`), `odysseus-view-*` balayés au démarrage. Fermeture : `MainWindow._teardown` (panneaux
retirés, réglages / opérations débranchés, `Sidebar.stop`), `Pane._cleanup` arrête la recherche et les pages
spéciales, Autres emplacements branche ses moniteurs à l'affichage ; `SpringLoad` reçoit le contrôleur (la
cellule restait retenue) ; grille non affichée : attend « map » au lieu d'un minuteur ; `scroll_to` ignore
une position hors du modèle. Testé : `fermeture_sans_fuite` d'ui_smoke, `Audit*Test` de test_archives.
Second audit (régressions, `Audit2FileopsTest`) : le filet de taille compare la copie aux octets ÉCRITS (un
journal qui grossit, /proc : refusés sinon) ; même dossier vu par un montage « bind » reconnu par l'inode
(`_is_inside` / `_same_item`, pas sur FAT / NTFS FUSE) — se recopiait en lui-même sans fin, ou fusion +
remplacement sur lui-même supprimait tout ; `children(".")` = racine (tar « ./ ») ; cache du glisser garde la
sélection du moment. Barre latérale arrêtée (`_stopped`) : plus de recomptage / moniteurs réarmés par une
opération finie après la fermeture ; Propriétés d'une fenêtre fermée → `_host()` (une fenêtre vivante) ;
`Adw.WindowTitle` ne lit PAS de balisage (`shown`, pas `markup_safe`) ; listes de réglages : éléments `str`.

Partages GVfs (smb://, sftp://, ftp://… vus par leur chemin FUSE) : la LECTURE du dossier passe par GIO
(`scanner.gvfs_uri` + `scan_gvfs`, dans `DirModel.load` ; comptage des sous-dossiers : `count_children`),
les éléments gardent leur chemin FUSE (copier, coller, conflits, corbeille inchangés). Par FUSE, chaque
élément coûtait des allers-retours réseau : banc d'essai (vrai Samba + gvfsd-fuse, relais TCP à 30 ms) —
55 éléments au 6e niveau : 73 s de readdir + 72 s de stat ; par GIO 1,5 s, comme Nautilus (retour d'un
utilisateur : NAS en Wi-Fi lent, « une minute ou plus » par dossier, fenêtre figée). Valeurs = celles du
stat de gvfsd-fuse (0700, sans w si access::can-write faux ; propriétaire = l'utilisateur ; date à la
seconde). Testé : `GvfsScanTest` (même résultat que `scan_local`). Banc : `apt install gvfs-fuse`, smbd
invité, `gvfsd` + `gvfsd-fuse` sous dbus-run-session, `gio mount smb://127.0.0.1:4450/share` (pas de
netem dans le noyau du bac à sable : relais asyncio qui retarde chaque paquet).

ÉCRIRE sur un partage de GVfs (décembre 2026, trouvé en vérifiant Drive ; essayé sur de vrais Samba, sshd, wsgidav,
pyftpdlib) — RÈGLE : un outil ne travaille JAMAIS par le chemin FUSE, il travaille ICI puis on envoie. `fileops.work_name`
(sur un disque ordinaire : nom caché à côté ; sur un partage : `WORK_DIR`, ~/.cache/odysseus/travail, balayé au démarrage),
`work_copy` (copie à retoucher), puis `pose` / `place_new` (sans écraser) ou `swap_in` (remplacer). `Job.part` : étape d'une
tâche, même « Annuler », avancement rapporté. Archive créée (`big=True`) : directement sur SMB / SFTP, une sauvegarde de
200 Go n'a pas à tenir ici ; WebDAV non, gvfsd-dav la gardait entière en MÉMOIRE. Ce que fait le chemin FUSE (gvfsfusedaemon.c) :
- l'envoi d'un WebDAV ou d'un FTP n'a lieu qu'à la fermeture, et son refus (507 quota, 413 taille, disque plein) n'est dit à
  PERSONNE (`fsinfo.answers_late`) ; seul un renommage l'attend. Avant : ajouter à une archive (7-Zip supprime l'ancienne
  avant de renommer la nouvelle), découper ou extraire + supprimer après → plus rien nulle part ; FTP : vidéo tronquée,
  « copiée », original retiré. Copie vers un FTP : par GIO sous un nom caché (`_Copier.late`, `by_hidden_name`) ;
- droits refusés (errno 95), pas d'écriture au milieu d'un fichier, sortie pas encore relisible : étiquettes, métadonnées,
  images, PDF, extraction de toute archive faite sous Linux échouaient ; 7-Zip se bloquait sur un lien vers un SFTP ;
- l'INODE d'un fichier change tout seul, en 2 ou 3 s (`echo 2 > /proc/sys/vm/drop_caches` pour le voir tout de suite) : toute
  opération un peu longue répondait « Modifié depuis ». `fsinfo.trust` / `identity` : inode et ctime ne comptent que sur un
  disque ordinaire (`Original`, `split_file`, `_source_state`, `_protected`) ; ailleurs, taille et date, ou le chemin.
Le contrôle « modifié depuis » est DANS `swap_in`, après l'envoi, juste avant l'échange. Extraction : ici, puis envoi par GIO
sous les vrais noms dans notre dossier caché (`transfer(ours=True)`), 3 fois plus vite qu'avant ; pas la place ici
(`_fits_here`) : directement sur SMB / SFTP. Liens refusés par le support : signalés sans cible, le reste est extrait. Samba
ignore la casse : « a » et « A » d'une même archive → « a (2) » (`_both` ; avant : « annulée » par personne).
REMPLACER un fichier sur SMB, SFTP, AFP, ou sur un NAS monté par fstab (`fsinfo.removes_first`) : la bibliothèque de Samba,
GVfs (gvfsbackendsftp.c, `move_lstat_reply`) et le noyau (`cifs_rename2`, dès que le serveur refuse) SUPPRIMENT l'ancien, puis
renomment le nouveau. Photo ouverte sur un autre PC, renommage refusé, connexion coupée entre les deux : ancien ET nouveau
perdus (2.9.15 et avant ; piste donnée par Codex, prouvé sur un vrai Samba : pivoter, F8, étiquettes, PDF ; et sur un vrai sshd ;
« Remplacer » : l'ancien seul, la source restait).
→ `_swap_into` : l'ancien mis de côté sous un nom caché, le nouveau prend son nom, et SEULEMENT ensuite l'ancien part ; refusé,
tout est remis, sinon l'erreur dit le nom caché. Ouvert ailleurs : renommer est permis, `.odysseus-ancien-…` part de lui-même
quand l'autre PC le referme (même chose que sur un disque : ce que l'autre y écrirait encore est perdu). WebDAV, FTP, NFS : un
seul renommage, fait par le serveur. Filet pour tous les partages (`swap_in`, `untouched`) : échange raté et original plus
vérifiable → notre copie va dans le dossier personnel, et c'est dit. Jamais d'`os.replace` direct sur un fichier de
l'utilisateur. Voir `SftpTest`, `OpenElsewhereTest`.
NAS MONTÉ PAR FSTAB, CLÉS (essayés sur le vrai noyau, décembre 2026 ; `SupportTest`) : rien n'y est sûr que la taille et la date.
- Fichier que nous venons d'écrire : sa date est celle de ce PC puis, dans la seconde, celle du serveur → `engine.settle_date` avant
  d'en relever l'`Original` (compresser en volumes, supprimer après : « Modifié depuis », à chaque fois).
- GVfs ne relit une corbeille que si la DATE de son dossier a changé → `_look_again` après chaque sortie : NAS, le noyau rend
  l'ancienne (statx FORCE_SYNC) ; FAT, 2 secondes près, une date jamais vue, dans le passé (aussi avant d'y chercher ce qu'on vient de
  jeter). Sinon « n'est plus dans la corbeille » au second Ctrl+Z, ou au second fichier remplacé dans les mêmes 2 secondes.
  FANTÔMES, même cause, même sur un disque ordinaire (4 ms avant Linux 6.13) : GVfs relit avant CHAQUE suppression ; deux dans la même
  graduation, il garde le dernier parti, et le même nom jeté ensuite reste invisible → toute suppression dans la corbeille passe par
  `fileops.expunge` (un simple fichier en sort directement, `_unlink_trashed` : GVfs relisait tout avant chacun, 4 000 demandaient
  50 s sans dock, 5 maintenant, « Vider la corbeille » compris). Laissés par un autre programme, ou GVfs qui a perdu un disque : `trashed_uris` et `look_in_trash` ne trouvent pas
  → `trashwatch.wake` le relance et cherche de nouveau. `test_ghosts_in_the_trash`.
  AVEC UN DOCK (Zorin, Ubuntu), c'est l'inverse : trash:/// surveillée, GVfs ne relit plus rien et n'apprend une arrivée que par inotify,
  souvent 0,1 s après. Cherchée tout de suite, elle manquait : Ctrl+Z ne rendait pas toujours ce qu'on venait de remplacer (une fois
  sur 700 au marathon) → `trashwatch.insist` cherche encore, une demi-seconde au plus, avant de s'en prendre à GVfs.
  NE JAMAIS relancer gvfsd-trash sur un seul compte : pendant qu'on vide, les nombres bougent ; le compteur de la barre latérale le tuait
  en plein « Vider la corbeille » (un ou deux fichiers restaient, avec une erreur) → `trashwatch.compare`, et rien pendant une opération.
- Élément jeté sans fiche d'identité : `Place.look` (taille, date) dit lequel, jamais le même pour deux (`trashed_uris`, `twins`).
- Droits et noms perdus là-bas (0600 lisible par tous, « 10:30 » → « 10_30 »), rendus par Ctrl+Z : `_Copier.modes` → `way_back` →
  `Place.back` → `move_new(…, back)`.
- « Photo » et « photo » dans une même copie : un seul nom là-bas (`nocase`) → « photo (2) ».
- Samba note « caché » pour Windows ce qui a porté un instant un nom en point : `_tmp_name(lent=True)` pour un élément prêté. Et le
  noyau le réécrit quand un fichier passe en lecture seule sous un nom à nous (document protégé, réécrit ou rendu par Ctrl+Z) →
  `_rename_new` finit par `_unhide`, qui regarde et corrige (`test_protected_but_not_hidden`).
- DOCUMENT EN LECTURE SEULE, SMB (décembre 2026 ; `test_protected_he_sees`, `test_protected_file_rewritten` : ils échouent sans, sur
  6.8 et 7.0). La lecture seule posée juste après l'écriture lui faisait reprendre la date du jour, une seconde plus tard
  (shutil.copy2 aussi) → sa date EN DERNIER, `fsinfo.keep_date`. Le noyau ne transmet rien, et ne le dit pas, quand il croit la
  lecture seule déjà posée ou déjà retirée ; ce qu'il croit date d'une seconde → `fsinfo.chmod`, qui redemande d'abord. Un fichier
  noté « caché » ne se laisse plus vider (ouverture « w », exiv2 : la position de la photo n'était pas retirée) → une copie de
  travail (`work_copy`) n'est JAMAIS en lecture seule ; `normal_mode` la lui donne au moment de l'échange. Reste : ce que 7-Zip
  extrait directement sur le NAS, daté du jour quand c'est protégé.
- « Supprimer définitivement ? » (tout NAS sans corbeille) : `shown` note taille et date, strict comme ailleurs. Un dossier :
  sa date, qui dit qu'on y a rangé quelque chose depuis, ou que c'en est un autre (`_shown_state` ; « Remplacer le dossier »
  aussi, `test_folder_touched_meanwhile`).
- UN COLLÈGUE SUR UN AUTRE PC (`ColleagueTest`, imité ici, vrai sur le banc). Le noyau répond de MÉMOIRE : une seconde en SMB,
  jusqu'à UNE MINUTE en NFS. Ce qu'il venait d'enregistrer, de ranger ou de retirer ne se voyait pas, et partait pour de bon :
  « Remplacer ? », « Supprimer définitivement ? », « supprimer après », F8, déplacement (2.9.19 : 25 échecs sur un vrai NFS) →
  `fsinfo.ask_server` (statx FORCE_SYNC) avant TOUT contrôle « est-ce encore lui ? », « ce nom est-il libre ? » : `_state`,
  `Original.read`, `_later`, `Backups.stamp`, `_source_state`, `_rename_new`. Un nouveau contrôle doit y passer aussi. Pas
  `_look` : l'état d'une source est celui du fichier OUVERT (fstat), que le serveur vient de donner ; ouvert par `fsinfo.reading`.
  En NFS, un dossier est désigné par un NUMÉRO, qu'il garde quand on le range ailleurs : le collègue déplaçait « E », et
  « Remplacer » vidait « E/P » à sa nouvelle place. `ask_server` redemande donc tous les dossiers du chemin, de la racine du
  NAS vers le bas, une fois par rafale (0,1 s) ; SMB, lui, désigne tout par son chemin. Trouvé par `marathon nfs … --collegue`.
  NFS ne sait pas renommer « sans écraser » : notre copie cachée prend son nom par un lien dur, que le serveur refuse s'il est
  pris (`_second_name`) ; un fichier arrivé sous ce nom pendant la copie était écrasé sans un mot.
  Coût, compté sur le banc (/proc/fs/cifs/Stats, /proc/self/mountstats) : une requête de plus par fichier déplacé, aucune pour
  copier en SMB. Demandé à chaque regard, c'était dix : recompter après tout changement.
  « Remplacer » pour tous : un document qu'on dépose garde sa date d'origine, et Samba donne cette date-là pour le changement
  aussi → `_around` relève le dossier au moment de la question (`test_old_version_put_back`).
  Limite : SMB garde ouvert une seconde un fichier que nous venons de lire (closetimeo), et répond pour l'ancien. Le PC du
  collègue aussi, s'il a un Linux récent (7.0, 7.4) : le serveur donne alors l'ancienne date de ce qu'il vient d'enregistrer, mais
  refuse qu'on le remplace (« Input/output error ») : rien de perdu.
  sshfs : vingt secondes de mémoire, que seule l'ouverture du fichier renouvelle (`test_sshfs_is_asked_again`, vrai sshfs).
- UN DOSSIER ÉCHANGÉ CONTRE UN AUTRE pendant une question (défi lancé à Codex, qui a donné la piste). Ce que vaut la référence
  tenue, mesuré sur onze situations, noyaux 6.8 et 7.0 : FAT, exFAT, NTFS, toujours juste ; SMB, juste pour ce qui est fait d'ici,
  pas pour ce que fait un collègue : dès qu'il renomme un dossier que ce PC connaît, le noyau oublie les numéros du serveur
  jusqu'au démontage (« Autodisabling the use of server inode numbers ») et dit « le même » de tout ce qui porte ce nom ; NFS :
  un numéro libéré est resservi. Donc, sur un NAS, la DATE du dossier en plus (`_moved_on`) : elle a changé, la question est
  reposée UNE fois ; sur une clé, la référence suffit, et y ranger un fichier ne la repose pas. `test_another_folder`,
  `test_same_folder_still`.
- « RETIRE CE DOSSIER », en NFS 4, retire ce qui porte ce nom, FICHIER compris (REMOVE ignore de quel genre il est), et le noyau,
  qui répond de mémoire, y voit encore le dossier : un collègue rangeait « P » ailleurs, posait un document « P » à sa place, et
  déplacer, fusionner, Ctrl+Z ou « supprimer après » le supprimait pour de bon, sans un mot (3.0.0 et avant, tous noyaux ; trouvé
  par `marathon nfs 87500 60 --collegue`). JAMAIS `os.rmdir` sur un dossier de l'utilisateur : `fsinfo.rmdir` (deux requêtes).
  SMB refuse de lui-même. `test_folder_replaced_by_a_file`.
- UN FICHIER ÉCHANGÉ JUSTE AVANT QU'ON L'OUVRE, en NFS 4 (trouvé par `marathon nfs 91000 --pertes --collegue`, décembre 2026 ;
  `test_original_to_come`, `ViewerTest`). Le collègue range « note » ailleurs (bien des logiciels gardent ainsi la version d'avant)
  et met la sienne à sa place. Le noyau, de mémoire, ouvre l'ancienne, par son numéro ; le serveur la CONFIE à ce PC (délégation
  de lecture), et le noyau tient dès lors ce nom pour garanti, FORCE_SYNC ou pas, des minutes durant. L'ancienne était copiée, la
  nouvelle effacée, sans un mot (3.0.0 et avant) ; de même pour « Supprimer définitivement », « Remplacer », « supprimer après »,
  F8, Ctrl+Z, dès qu'un programme d'ici (visionneuse, nos miniatures) avait ouvert le fichier entre-temps. Deux parades :
  `fsinfo.reading` ouvre un original sans qu'il soit confié (O_DIRECT, retiré aussitôt) ; `ask_server` LIT LE DOSSIER du fichier,
  qui dit toujours vrai, et détrompe le noyau : une fois par rafale, un dixième du temps au plus ; encore après une question ou un
  outil, s'il a changé (`look_again`), un tiers du temps au plus : F8 dans dix mille fichiers d'un même dossier le relisait dix
  mille fois. Tout nouvel outil qui laisse un autre programme lire un original passe par `look_again` avant de contrôler.
  Le défaut est dans Linux : commit 0f900f11002f (novembre 2025), repris dans les 6.12 et dans les noyaux d'Ubuntu 24.04
  (6.8.0-155 et 7.0.0-44 essayés). « mv » seul, sans délégation de dossiers : 6.18 d'origine, sain ; ces deux-là, 6.19 et 7.4
  d'origine, 8 documents sur 8 supprimés qu'il n'a jamais lus (à ne pas faire écrire à l'instant par le collègue de l'essai : ils lui
  sont encore confiés, et rien ne se voit). Pas signalé. Épreuve « echange » du banc : 8 perdus sur 8 en 3.0.0, aucun depuis ; mv et
  Nautilus y échappent, ils retirent chaque original aussitôt copié, ce qui détrompe le noyau.
  LIMITE gardée, comme sur tout NAS : même taille et même date, à la nanoseconde. Le ctime la lèverait, mais il bouge tout seul :
  Linux 7.0, fichier enregistré d'ici puis daté (cp -p, `settle_date`), 23 ms de moins une seconde après.
- NFS DEPUIS LINUX 6.19 (« directory delegations » ; déjà le noyau d'une Ubuntu 24.04 à jour, il faut aussi un serveur récent) :
  d'un dossier que le serveur lui CONFIE (`fsinfo.delegates`), le noyau (1) tient le nom pour bon même rangé ailleurs par un
  collègue, un autre à sa place, FORCE_SYNC ou pas : seule la lecture du dossier qui le contient le détrompe →
  `fsinfo.check_names`, à la réponse d'une question seulement (à chaque contrôle, une copie demandait deux fois plus au serveur) ;
  (2) ne met plus à jour sa DATE après ce qu'on y change d'ici → `fsinfo.dull_dates`, corbeille redatée comme sur une clé (sinon
  Ctrl+Z répondait « n'est plus dans la corbeille »), et `_shown_state` note aussi ce qu'il contient (sinon un fichier déposé par un
  programme d'ici pendant « Remplacer ce dossier ? » partait avec lui). 3.0.0 : un document perdu tous les vingt pas du marathon. À
  n'accuser personne à tort : partage monté dedans, nom que le serveur cache (« .zfs »), serveur qui ignore majuscules et formes
  d'accents (TrueNAS partagé aussi avec des Windows) : `test_names`, et de vrais ZFS et btrfs. Samba 4.22 et suivants confie aussi
  des dossiers : essayé (4.23 d'Ubuntu 26.04, tiré par mmdebstrap, en chroot dans la machine), aucun défaut.
  OÙ EN EST LINUX (26/12/2026, noyaux 6.8 à 7.4 essayés) : (1) 6.18 sain, 6.19 atteint, et pire en 7.4 :
  même sans l'option de montage `noac`, le nom reste faux plus d'une minute, au lieu de 30 s → signalé par Tof
  (https://bugs.launchpad.net/bugs/2194227, script et piste de correction joints ; `rmdir`, ci-dessus, y est aussi), voisin du bug
  2178273, dont le correctif n'y change rien ; (2) corrigé en 7.1 et 7.2 ; dates d'origine, ci-dessous : signalé le 13/12/2026,
  correctif en discussion. Nos précautions restent : ces noyaux-là serviront des années.
- DATE D'ORIGINE, NFS, PC et serveur récents (« delegated timestamps », vu dès 6.17) : un FICHIER qu'on écrit est confié aussi ;
  une date ancienne posée dessus reste sur ce PC, puis tout prend la date du jour au bout d'une minute ou deux. cp -p, mv, touch -d,
  Nautilus : de même, c'est un défaut de Linux. Nos copies y échappent : ouvertes par `fsinfo.create` (O_DIRECT, retiré avant
  d'écrire : le noyau ne demande rien ; refusé, on s'en passe), et `fileops.copy2` au lieu de shutil.copy2 pour ce que rend Ctrl+Z.
  Tout nouveau code qui écrit une copie datée y passe. `test_date_he_sees`. Reste : ce que 7-Zip extrait directement sur le NAS.
- PAR UN RACCOURCI (« ~/Vidéos » → /mnt/nas/Vidéos, courant chez qui a un NAS) : seul comptait le chemin ÉCRIT ; un NAS, une
  clé, un partage de GVfs y passaient pour un disque ordinaire, sans aucune des précautions ci-dessus (2.9.19 et avant), et un
  NAS éteint figeait la fenêtre. `fsinfo.place` suit les raccourcis tant qu'on est ici, s'arrête à la porte du réseau (rien ne
  lui est demandé) et le retient une seconde, pour les dossiers traversés seulement : l'élément lui-même est toujours regardé
  (F2 sur un raccourci : « rien ici », demandé juste avant, le faisait passer pour un élément ordinaire, fenêtre figée) ;
  `fs_type`, `trust`, `is_samba`, `is_gvfs`… en viennent tous. « chemin » =
  l'élément (un raccourci est ici) ; « chemin/ » = où il mène : TOUJOURS la barre pour un dossier affiché ou de destination.
  `is_network` suit toujours. GIO ne reconnaît un partage de GVfs qu'à son vrai chemin (`_gio`), et la corbeille d'un NAS note
  le vrai chemin (`_trash_names`). Miniatures « de cet ordinateur seulement » : d'après le chemin écrit, exprès (elles restent par
  un raccourci ; Nautilus les retire). `ShortcutTest`, `test_through_a_shortcut`, `LIEN=1` devant `kernel_vm.sh test`,
  `partage_gele` d'ui_smoke.
- Archive avec un lien (NAS, errno 5) ou un nom interdit (clé, `_there`) : le reste sort, avant rien n'était extrait.
- Support plein (`test_full`) : la vraie raison, pas « Broken pipe » (`_compress`, `_run_decompress_into`) ; l'échec d'un fichier
  ressort en retard au syncfs du lot → `settle` le relance une fois, les originaux bien arrivés partent ; déplacement dont aucun
  original n'a pu partir = entrée « copy » : Ctrl+Z retire ces copies (avant : il défaisait l'opération d'avant).
Ctrl+Z d'un déplacement (`move_new`, autre disque) : par `_Copier` (`_copy_whole`), plus par shutil — rien ne revenait sur un
partage (droits refusés), ni avancement ni « Annuler » vers une clé.
Limite : gvfsd-ftp ne sait pas se déplacer dans un fichier lu : image, PDF ou archive RANGÉS sur un FTP → à copier ici d'abord.
Voir `test_shares`, `share_cases`.

Métadonnées sur copie (`keep.rewrite` et `tags._ffmpeg_rewrite`) : relever `engine.Original` avant
la copie, puis revérifier le chemin demandé après fsync et avant l’échange. Conserver ce chemin
jusqu’au contrôle pour détecter aussi un lien redirigé (`VideoTagsTest.test_metadata_concurrent_save`).
Le parcours en place de mkvpropedit reste distinct.

Pour Ctrl+Z et Rétablir sur les métadonnées, transmettre l’empreinte de l’historique à
`keep.restore`. Comparer taille et date sur le même `Original` que celui revérifié après la copie
et son fsync. Sinon, une sauvegarde effectuée pendant la restauration est écrasée. Si la cible
manque, seul un appel sans empreinte peut la recréer, avec `_rename_new`. Le contrôle et
l’échange restent deux opérations distinctes. Voir `KeepRestoreTest` dans `tests/test_backend.py`.

Audit 2.0 (5 agents, corrigé, tests `*AuditTest`) : étiquettes et métadonnées photo réécrites par
`backend/keep.py` — `rewrite` suit les liens symboliques (la cible change, le lien reste), refuse un fichier à
plusieurs liens durs (hors nos propres sauvegardes : `_own_links`, sinon la 2e modification était refusée),
garde propriétaire / groupe / lecture seule, nom caché AVEC l'extension (mutagen reconnaît un MP3 sans ID3 à
son nom) ; annulation = l'ORIGINAL gardé (lien dur dans ~/.cache/odysseus/undo, copie ≤ 512 Mo sinon, alerte
si impossible) remis octet pour octet par `keep.restore` (avant : instantané des champs → pochettes secondaires,
étiquettes inconnues perdues au Ctrl+Z), refusé si le fichier a changé depuis (empreinte taille + date notée à
l'écriture, pas celle de la sauvegarde-lien) ; sauvegardes effacées dès que l'entrée quitte les deux piles
(`_release_backups`). ID3 : version du fichier gardée (v2.4 reste v2.4 ; v2.3 par `update_to_v23`, avant :
trames v2.4 sous en-tête v2.3). Ogg FLAC / Speex = commentaires Vorbis. Toast « Annuler » seulement si une
entrée a été posée (sinon il annulait l'opération d'avant). Photos : position aussi en XMP seul / drones DJI
(`_is_coord`), lieux Panasonic, blocs texte PNG « exif:GPS* » d'ImageMagick (`_scrub_png`), XMP WebP vidé laissé
par exiv2 0.27 (`_drop_webp_xmp`), fichiers XMP posés à côté (`_edit_side`, lieux seulement : ils portent
l'historique darktable), VÉRIFICATION après écriture (`leaks` : exiv2 + octets bruts, sinon erreur et original
intact). Propriétés : APEX absurde, listes à la place de nombres, APP1 de longueur 0 / 1, PNG « Raw profile type
exif / xmp » (exiv2, ImageMagick), TIFF lu par mmap (IFD après l'image), étiquettes de la pochette ignorées
(fuzzer : 9000 fichiers mutés, aucun plantage). `<bureau>-mimeapps.list` : lignes du type / alias retirées.
Dépôt sur les segments spéciaux de la barre de chemin : ignoré.
Audit réseau 2.0 (`NetAuditTest`) : presse-papiers comme le glisser (`clipboard.location`, partagé avec
`drop_locations`) — Google Drive / OneDrive restent des URI, sinon copie sous les IDENTIFIANTS par FUSE et
couper-coller qui supprimait les originaux ; titres Drive rendus valides avant d'en faire un nom
(`gioops.valid_name` : « / » → « _ », « .. » / « . » / vide → « _ », FAT) — « ../x » écrivait au-dessus de la
destination ; `_copy_tree` continue après un élément raté (erreurs notées), déplacement incomplet = original
gardé. Fil principal : changements d'un dossier réseau lus dans un fil (`DirModel._flush_changes`, lots en
ordre par `_NET_CHANGES`), aperçu d'un dossier réseau sans stat, `starred.can_star` sans realpath sur le
réseau, `_follow_moves` sans isdir, Courriel (`document-export` Flatpak) dans un fil, sortie en surrogateescape.
smb://… ouvert par son URI (mode « remote » avec chemin FUSE) : Ctrl+V et dépôt dans ce chemin (avant : rien).
NAS (retour d'un utilisateur, 2.0.9) : glisser d'une fenêtre vers un smb://… ouvert par son URI ne faisait RIEN —
`preferred_action` répondait 0 au survol (mode « remote »), GTK n'envoyait jamais le dépôt, alors que Ctrl+V
marchait → `Pane.drop_dir` (dossier affiché / chemin FUSE du smb:// / URI Drive) sert au survol ET au dépôt. Et le
dossier du NAS ne montrait ni la copie ni la suppression avant F5 (inotify ne voit rien de ce que GIO fait sur un
partage ; GVfs n'a pas de surveillance pour smb) → `_refresh_devices` relit, après chacune de nos opérations, les
dossiers réseau / smb:// / téléphones de TOUTES les fenêtres (avant : téléphones de la fenêtre courante seulement),
par `DirModel.refresh_quiet` (local, partage GVfs par `scan_gvfs` ou URI GIO ; fusion : défilement et sélection
gardés). Testé : `nas_releve` d'ui_smoke (dossier déclaré réseau, surveillance retirée, deuxième fenêtre ; échoue
sur l'ancien code).
Question « Supprimer définitivement » et erreurs : vrais noms Drive (`scanner.display_name`), pas les IDs.

Audit « invisible » (novembre 2026, 5 agents : fils, annuler, modèle, réglages, outils externes ; corrigé, tests
`test_undo_audit` — cas dans `undo_audit_cases.py`, lancé dans un processus à part avec son propre bus, car il
change HOME / XDG). Annuler : « Remplacer » met l'élément remplacé à la CORBEILLE (`fileops._retire`, repli
suppression définitive là où il n'y en a pas : FUSE, tmpfs…) et Ctrl+Z le remet (`Result.replaced`, URI
trash:/// relevées en une lecture en fin d'opération par `trashed_uris`) ; avant, l'ancien était supprimé et
Ctrl+Z laissait la destination vide. Mise à la corbeille : URI notées (`Result.trash_uris`), l'annulation remet
CET élément (`restore_trashed_uris`), pas le plus récent homonyme ; disparu → « n'est plus dans la corbeille ».
GVfs peut réattribuer une URI après suppression définitive : l'élément jeté est reconnu à son INODE et à sa date de création
(`_TRASHED`, `_same_trashed` : l'ext4 redonne aussitôt l'inode ; avec lui seul, Ctrl+Z rendait parfois le fichier d'un autre, échec
intermittent d'un test), sinon (FAT, FUSE) à `trash::orig-path` (`test_undo_trash_uri_reused_in_another_folder`,
`test_undo_trash_inode_given_to_another`).
Jeté à travers un lien vers un autre disque (~/Vidéos → /mnt/data/Vidéos), GVfs note son VRAI chemin : les deux sont
cherchés (`_trash_names` ; un homonyme rendu ailleurs que là d'où il a été jeté : `Place.last` dit sous quel nom le
chercher) — avant, Ctrl+Z ne rendait rien, sans le dire (`test_trash_through_a_link_to_another_disk`,
vrai ext4 monté, sauté sans root). Il revient dans SON dossier (`remake_home`, 0700 compris).
Bug de GVfs 1.54 : sans surveillance de trash:/// (pas de dock), un élément sorti de la corbeille puis rejeté sous le même
nom y reste invisible → `trashwatch.settle()` après chaque sortie ou suppression (`test_trash_and_undo_again_and_again`).
GVfs relit TOUTE la corbeille à la première question qui suit un changement : 3000 fichiers ramenés un par un, 41 s. Les
renseignements sont donc lus en UNE fois (`look_in_trash`), puis chaque élément sort directement sur le disque
(`_leave_trash` : `_rename_new`, retrait du `.trashinfo` ; repli `Gio.File.move`) : 4 s. `_leave_trash` rend aussi au dossier
sa couleur, ses emblèmes, son tri, perdus à la corbeille même par « Restaurer » (`test_back_from_the_trash`).
Création de liens (menu, Ctrl+M ou dépôt) : même `_create_links`. Vérifier l’annulation avant chaque
lien et ne garder dans l’historique que les liens créés (`job.partial.created`). Si aucun lien n’a été
créé, garder les piles intactes (`test_link_undo_after_drop_or_cancel`).
Opération annulée en cours : `job.partial` (transfer / trash, dans un finally) → entrée posée quand même (avant,
Ctrl+Z défaisait l'opération d'AVANT). Bouton « Annuler » d'une notification = SON entrée (`_undo_entry`), refusé
si ce n'est plus la dernière. Rétablir une copie : entrée = où elle est revenue (« a (2).txt »), jamais le fichier
de l'utilisateur ; annuler sans corbeille : question « supprimer ? » (`_offer_delete`). Dépôt sur la barre latérale /
barre de chemin : Ctrl / Maj respectés (`common.drop_mode`). Renommer en changeant la casse sur FAT / exFAT
(`_case_only`). « Nouveau document » en recherche / smb:// comme « Nouveau dossier ».
Annuler une mise à la corbeille : réserver dans la pile Rétablir une entrée vide et désactivée
pendant la restauration. La retirer en cas d'échec ou d'annulation, la remplir uniquement avec les chemins
réellement restaurés. Sinon Ctrl+Maj+Z pouvait jeter un nouveau fichier créé au même emplacement.
Modèle : sélection gardée par identité (`model.rec_ident` : chemin / URI / chemin dans l'archive), jamais par le
nom — dans une recherche, la Corbeille, les Favoris, tous les homonymes étaient sélectionnés (Suppr les jetait
tous). Changements reçus pendant la lecture du dossier : gardés pour après (`_flush_changes` attend `loading`).
Rafale > 300 changements (copie massive vers le dossier affiché) : relecture SILENCIEUSE (`_rescan_quiet` →
`_merge` : objets gardés, une seule plage signalée à GTK, défilement gardé) au lieu d'un chargement complet par
lot. Clé de tri modifiée (date, taille) → la ligne change de place ; nombre d'éléments / durée arrivés après coup
en tri par taille / durée : `value_arrived`. Lecture en deux temps (> 4000) seulement en tri par nom (le tri par
type devinait le type avant le stat) ; tri demandé pendant les stat → retrié à la fin. Clic différé : la position
suit les insertions. Recherche : la vue n'est plus ramenée au meilleur résultat à chaque lot. Colonnes : F5 garde
le chemin sélectionné, colonnes retirées = surveillance arrêtée (`MillerView.stop`, fuite inotify).
Élément choisi, puis supprimé (Suppr, autre programme) : le modèle n'annonce pas de changement de sélection, seulement des lignes
en moins → `Pane._chosen` comparé après coup (`_check_empty_page`) ; avant, l'encart du bas disait encore « « x » sélectionné », et
l'aperçu F4 montrait le fichier parti (`selection_disparue` d'ui_smoke).
Fils : `workers.Pool` garde TOUS les rappels d'une clé (ligne relue pendant le calcul : nombre d'éléments vide pour
toujours) et prévient `dropped` d'une tâche retirée ; recherche dans le contenu (`search.run`) : stderr lu à part
(au-delà de 64 Ko de « Permission non accordée », grep et nous nous attendions à vie), « Arrêter » tue le groupe de
processus tout de suite ; compteur de la corbeille et relectures GIO : le plus récent gagne (numéros de séquence) ;
minuteurs d'Autres emplacements / Ce PC retirés à l'arrêt.
Réglages : chaque sauvegarde a son propre temporaire dans le dossier de destination. Un .tmp partagé
permettait à un autre processus de continuer à écrire dans le JSON déjà renommé (test_settings_overlapping_writes).
La dernière sauvegarde terminée gagne, sans fusion des réglages. settings.json en `ensure_ascii` (un dernier emplacement non UTF-8 bloquait TOUT enregistrement) + fsync,
JSON abîmé (y compris une racine autre qu’un objet) gardé en `settings.json.bad`. Si le nom est
pris, réserver un `settings.json-….bad` distinct dans le même dossier. Un second incident écrasait
la première copie récupérable (`MiscTest.test_settings_preserve_bad_files`).
Une opération en cours garde l'application en vie (`app._sync_hold` : fermer la
fenêtre principale puis l'archive, ou des Propriétés venues du bureau, la tuait), et jusqu'à ce que sa fin soit
traitée (`Job.closed`) : « Quitter » pendant une copie, ce qui restait n'était jamais dit ; hôte caché des Propriétés
partagé et compté (`_prop_users`), jamais pris pour « dernier emplacement » ni montré par le dock
(`app._window(visible_only=True)`) ; dossier ouvert depuis une autre application = nouvel onglet ; automontage
systemd : la ligne du DESSUS de mountinfo gagne (`fsinfo.mounts`, table relue seulement quand le noyau prévient d'un
changement, `_Mounts` : une question par fichier la relisait à chaque fois), « autofs » traité comme réseau ; dossiers
utilisateur / signets sur un NAS (ou lien vers lui) montrés sans isdir / realpath (`sidebar._network_target`) ;
`features` : vrais booléens seulement ; metadata.json non dict ignoré.
Outils externes (`test_tools_audit`) : .deb dont le chemin contient « : » (partage GVfs « smb-share:server=… »,
téléphone, « Logiciels: pilotes ») — apt-get le prenait pour « paquet:arch », ne faisait RIEN et répondait 0
(« ✓ Paquet installé ») : copie sous un nom sûr dans un dossier lisible par root (`debpkg.safe_copy`, aussi pour
la simulation), version vérifiée après coup (`installed_version`), simulation sans le paquet lui-même = échec ;
« Annuler » grisé pendant l'installation (root : rien ne l'arrête d'ici). Ghostscript : « % » de -sOutputFile est
un gabarit → `pdf._gs_output` (« %% ») ; filet `_check_output` (vide ou pages manquantes : gs pdfimage24 répondait
0 sans rien écrire, filigrane aplati de 0 octet annoncé réussi). ImageMagick 6 : « %d », « %o », « %x » d'un
chemin sont des gabarits et « %% » n'échappe pas → liens aux noms sûrs dans un dossier privé (`images.process`,
seulement si un chemin contient « % » ; « fd:N » ne marche pas avec cet IM6). Sur place à travers un lien
symbolique : le VRAI fichier est remplacé (`pdf._finish` / `_tmp_near`), plus le lien. Extraire l'audio : sortie
cachée puis `place_new` (plus de `-y` sous le vrai nom), sortie de ffmpeg en `errors="replace"` (nom ou
étiquette non UTF-8 : exception, ffmpeg bloqué). Fichiers d'empreintes : algorithme d'après le nom (B2SUMS →
BLAKE2b) et tous les candidats de la longueur calculés en une lecture (SHA-256 dans un « .md5 »), lignes échappées
de sha256sum (`_unescape_gnu`), nom finissant par une espace. Listes de lecture : « #1 Hit.mp3 » / « ␣x.mp3 »
écrits « ./… » et relus sans strip. `pdf.page_count` en `errors="replace"`.
PDF : `pdf._finish` vérifie l’annulation avant `os.replace` ou `place_new`. Un arrêt pendant
`PdfWriter.write` pouvait laisser un document amputé d’une page malgré « Annulé ». Garder ce contrôle
après l’écriture, en plus de ceux entre les pages. Voir `PdfCancelTest` (original, lien et copie).
PDF : seule une sortie demandée sous le même chemin que l’entrée est une modification sur place
(y compris via un lien). Un autre nom pris par un lien vers l’original doit passer par `place_new`,
sinon éclater un PDF peut remplacer l’original par sa première page. Conserver le chemin réellement
obtenu pour la liste de l’éclatement et les messages de création (`tests/test_pdf.py`).
PDF sur place : prendre l’empreinte de l’original avant lecture (cible réelle, périphérique, inode,
taille, mtime et ctime en ns). La revérifier dans `_finish` avant de remplacer la cible initiale,
sinon une sauvegarde concurrente ou la nouvelle cible d’un lien peut être écrasée. Ce contrôle
ne rend pas la vérification et le renommage atomiques. Test dans `tests/test_tools_audit.py`.

Audit « Mister Audit » (novembre 2026, 5 agents : réseau, recherche / renommage, propriétés / sécurité, archives,
fenêtres / D-Bus ; corrigé, tests `Audit3ArchiveTest`, `SearchAudit2026Test`, `test_perm_audit`, `nas_releve`) :
- Archives : ajout de deux éléments du même nom dans un sous-dossier → la préparation (lien symbolique déjà posé)
  écrivait le second PAR-DESSUS l'original de l'utilisateur → refusé (« Plusieurs éléments portent le même nom ») ;
  préparation par `_stage_tree` (liens durs, liens symboliques recréés) dans `.odysseus-stage-*` À CÔTÉ de l'archive
  (jamais /tmp) + `-snl` partout (un « up -> .. » rangeait le parent 40 fois) ; modifications d'UNE archive
  sérialisées (`_one_at_a_time` : deux ajouts rapprochés, l'un perdu, les deux « réussis ») ; « \ » gardé dans les
  noms de tar (faux dossier impossible à extraire / supprimer) ; archive ouverte depuis une autre archive
  (`opened_from_archive` : copie odysseus-view-*) en lecture seule (`archive.modifiable`) ; glisser d'un contenu
  chiffré sans mot de passe : message au lieu de rien ; dépôt dans le panneau de la fenêtre d'archive = copie (Maj
  déplace), Drive par `drop_locations`. LAISSÉ : mot de passe visible dans `ps` pendant que 7-Zip tourne (7-Zip ne le
  lit pas autrement : essayé par stdin, refusé) ; caches du glisser dans /tmp (jusqu'à 4 Go, tmpfs sur Debian).
- Réseau : sous gvfsd-fuse, UN montage pour tous les partages / appareils → `fsinfo.volume_key` (le partage lui-même :
  « mtp:host=… », « smb-share:… ») pour décider déplacer / copier (téléphone → NAS DÉPLAÇAIT les photos) ;
  `drop_files` « auto » sur le réseau par cette clé, sans stat (isdir borné : NAS mort) ; lignes de dossier des
  panneaux smb:// / Drive acceptent le dépôt (`views.target_of`) et passent par `drop_locations` ; `_rescanned`
  ne touche le drapeau `_quiet_scan` que pour la génération courante, page d'erreur → vrai rechargement ;
  `_keep_grid_place` seulement si la case retirée avait le focus (détachée) ; renommer / annuler / rétablir relisent
  les dossiers sans surveillance ; `_refresh_devices` saute les montages noyau surveillés (cifs, nfs : inotify voit
  nos opérations), relit les téléphones sans tout recharger, et trouve les autres fenêtres même si la sienne est
  fermée (`Gio.Application.get_default`).
- Propriétés / sécurité : `chmod_tree` par descripteurs (O_NOFOLLOW relatif au parent, fichiers par O_PATH +
  /proc/self/fd : un lien glissé pendant le parcours rendait ~/.ssh 0777) et dossier changé APRÈS son contenu si le
  propriétaire perd l'accès ; `chmod_nofollow` / lchown pour un seul élément ; « Ouvrir en tant qu'administrateur » :
  `admin_uri` échappé (« Wi-Fi #2.nmconnection » ouvrait et enregistrait « Wi-Fi ») ; partage Samba : caractères de
  contrôle refusés (fichier de partage mal formé, plus aucun partage lisible), « info » lu même en erreur ; Propriétés
  d'une grosse sélection : ensemble au lieu de liste (N²) ; copie du .deb en 0444, infos lues SUR la copie, balayée
  au démarrage. LAISSÉS : partage invité d'un dossier du dossier personnel 0750 (comme nautilus-share), dialogue de
  partage qui attend `net` sur le fil principal.
- Recherche : sortie de grep / rg lue en OCTETS par enregistrements (`parse_records` : le chemin peut contenir
  « \n » — « a\nb.txt » donnait « b.txt » RELATIF et « Remplacer » modifiait un autre fichier ; noms non UTF-8
  gardés) ; rg `--no-ignore` ; Remplacer : vrai fichier derrière un lien, temporaire exclusif, fsync ; renommage
  multiple : les plus profonds d'abord + chemins réécrits après un dossier renommé (dossier + contenu ensemble),
  chemins d'arrivée finaux pour l'annulation ; résultats de recherche suivis après nos opérations
  (`DirModel.static_follow`) ; « fini » lu avec le dernier lot ; nom replié mis en cache (`DirModel.folded`).
  Dans `DirModel.static_follow`, après le chemin exact, chercher le parent renommé le plus proche.
  Prendre le premier parent du lot faisait pointer la sélection sur un homonyme après renommage
  de Photos en Album et échange de A et B à l’intérieur (`recherche_permutation` de ui_smoke,
  vérification par inode).
  Déplacement avec remplacement entre deux résultats : conserver la ligne arrivée, retirer
  l’ancienne cible et restaurer la sélection par identité des lignes restantes. Une restauration
  par chemin sélectionnait aussi le fichier remplaçant (`recherche_remplacement` de ui_smoke).
  Dans `search.apply_replace`, relever `engine.Original` avant lecture et revérifier le chemin demandé
  avant la sauvegarde éventuelle et juste avant l’échange. Si le fichier a changé, signaler le conflit
  et poursuivre le lot (`ReplaceTest.test_replace_concurrent_save`). Ce contrôle commence à la lecture
  du fichier lors de l’application, pas à l’aperçu.
- Fenêtres / D-Bus : annulation d'une opération finie après la fermeture de sa fenêtre → fenêtre vivante ; Ctrl+Q
  avec des opérations : UNE question avant de fermer (fenêtres d'archive / Propriétés ne comptent plus) ; recherche
  différée retirée au `_teardown` ; ligne de commande et FileManager1 : jamais l'hôte caché des Propriétés
  (`visible_only`) ; fenêtre vidée par un onglet glissé : pas d'écriture de dual_panel / taille ; FileManager1 :
  URI relatives ignorées, parent d'une URI par GIO, `lexists` borné sur le réseau.

Audit « rendu » (décembre 2026, 5 agents : menus, CSS / thème, fenêtres, vues, nouveautés ; corrigé, étape
`audit_decembre` d'ui_smoke, tests vidéo de `VideoTagsTest`) :
- Vues : GTK 4.14 refait le bind de TOUTES les cases visibles à chaque insertion / retrait au-dessus d'elles
  (~200 binds, 60-80 ms). Un items_changed par fichier figeait la fenêtre : 250 fichiers supprimés en tête 21 s,
  200 copiés 12,7 s → `DirModel._apply_many` (plus de 2 changements : self.all modifié en Python, retrié, UNE plage
  par `_publish_diff`, sélection gardée par `rec_ident`) : 0,5 s / 0,3 s. Tri par taille / durée : chaque valeur
  arrivée déplaçait sa ligne, en cascade (1500 dossiers : 62 s de blocages cumulés, un de 21 s) → `value_arrived`
  ne fait que `notify_rec` et un retri regroupé 250 ms plus tard (`_resort_arrived`) : 1,4 s. Miniatures : taille
  demandée en pixels RÉELS (× échelle, HiDPI), classe retenue (`thumb_cls`) et redemandée si la grille grandit
  (`thumbnails.lookup(smaller=False)` d'abord), une seule demande en cours (`thumb_pending`).
  `thumb_pending` est réservé aux travaux en cours. Si le PNG trouvé est plus petit que demandé,
  `thumb_fallback` évite une boucle de demandes tant que sa texture est en mémoire. Après éviction
  (défilement dans un grand dossier), relire le PNG même si sa classe diffère de la demande.
  Voir `ThumbnailTest.test_reload_after_eviction_when_cache_returns_another_size`.
  Miniatures en vol : au remplacement d'une image, le modèle peut réutiliser le même Rec et le PNG
  freedesktop garde son nom. Distinguer chemin, date, taille et type dans la file et le cache mémoire,
  ignorer les retours périmés (échec et retrait compris). Voir `tests/test_thumbnails.py`.
  Zoom pendant la lecture : deux tailles de la même photo peuvent répondre dans les deux ordres.
  Un échec vérifie la texture disponible à la livraison et un succès efface `thumb_fail`, sinon
  le résultat valide reste invisible. Voir `ThumbnailTest.test_zoom_success_survives_other_size_failure`.
  Cache disque : deux sauvegardes dans la même seconde peuvent avoir des dates distinctes dans le
  modèle. Garder `Thumb::MTime` entier (freedesktop) et ajouter `Odysseus::MTime` avec la précision
  du modèle. En son absence (Nautilus, anciens PNG), conserver le contrôle à la seconde. Dans
  `fail/odysseus-1.0`, garder aussi la fraction pour pouvoir réessayer après une écriture rapide.
  Voir les tests `same_second` de `tests/test_system_thumbnails.py`.
  Colonnes : Ctrl+H
  sur une colonne > 2000 éléments perdait la sélection (`MillerColumn._on_reset`), clic droit par `index_of`
  (un Entry par ligne sinon). `Pane.scroll_to` résolu au moment de l'idle. Colonnes facultatives masquées
  seulement en DOUBLE panneau (`ListView._in_dual`) : en ×2, une colonne cochée restait invisible.
- Menus : `Gtk.MenuButton.set_menu_model` recrée le popover à chaque fois ; fermé souris dessus puis rouvert au
  clavier → « gdk_surface_get_device_position: assertion GDK_IS_SURFACE » (famille du plantage connu) →
  `common.rebuilt_menu` (UN popover, modèle remplacé à l'ouverture, menu fermé) : menu principal, « ⋮ » de la barre
  de chemin, bouton des vues. Renommage multiple : menus « Ajouter » / ordre JAMAIS reconstruits ouverts (ils
  l'étaient à l'arrivée des métadonnées, redimensionnés sous la souris) → à la fermeture
  (`_fill_menus_when_closed`). `popup_menu` ne touche jamais un menu affiché. Menu contextuel au clavier :
  Maj+F10 / touche Menu (F10 = menu principal). Appui long tactile : élément choisi, coordonnées du panneau.
- Fenêtres : `ask_password` appelait son rappel deux fois (None puis le mot de passe : la fenêtre d'archive se
  fermait en déverrouillant) ; fenêtre de progression détruite au `_teardown` (restait orpheline), ses opérations
  seulement (`_mine`), largeur par `get_default_size` (perdait 10 px par question sous un vrai gestionnaire de
  fenêtres) ; installateur .deb : Échap refusé pendant apt ; recherche : « done » en finally (pompage éternel
  sinon) ; Préférences / À propos jamais sur l'hôte caché ; références à une fenêtre fermée oubliées (dernier
  emplacement, aperçu Sushi) ; fenêtre d'archive fermée : rappels ignorés ; signets relus une fois par rafale.
- Étiquettes vidéo : MKV lu par mkvmerge -J (titre du segment) + XML de mkvextract, globale de NIVEAU 50 seulement
  (une « TITLE=Ma Série » de niveau 70 passait pour le titre chez ffprobe) ; annulation = valeurs EXACTES par nom
  d'étiquette (`_mkv_raw`, avant : Ctrl+Z effaçait DESCRIPTION et DATE) ; seul le nom principal est écrit
  (COMMENT ne retire plus DESCRIPTION) ; références numériques invalides retirées avant expat (« &#1; » rendait
  le fichier inmodifiable), caractères de contrôle retirés à l'écriture ; liens durs refusés (`_check_links`) ;
  mkvpropedit et le repli ffmpeg sans délai (tué au milieu = fichier abîmé / une heure perdue). MOV : titre
  QuickTime (udta) que mutagen ne voit pas → lu par ffprobe, écrit par ffmpeg (`is_mov`), sans affiche. F2 : pas
  de ffprobe sur un téléphone.
- Relecture de Codex (décembre 2026, analyse statique, chaque point vérifié puis corrigé ; étape `relecture_codex`
  d'ui_smoke, qui échoue sur l'ancien code) : `refresh_quiet` pendant une lecture déjà en cours était PERDU (dernière
  copie vers un téléphone / NAS invisible jusqu'à F5) → `_quiet_again`, UNE relecture de plus à la fin (demandes
  regroupées, oubliée au changement de dossier / si illisible) ; « .hidden » modifié par un autre programme : seul
  lui-même suivait → relecture discrète (`_flush_changes`) et `_merge` reprend `hidden` ; `_merge` ne reprenait
  propriétaire / groupe / lien que si taille, date, droits ou type changeaient → comparés aussi, miniatures jetées
  seulement si le CONTENU change ; « .hidden » lu UNE fois par lot de changements (`rec_for_path(path, hidden)`).
  Fichier `.hidden` par GIO : normaliser CRLF et CR comme la lecture locale en mode texte, sans retirer
  les espaces des noms (`GvfsScanTest.test_hidden_line_endings`).
  Colonne Taille : `count_children` exclut aussi les sauvegardes en ~ et les noms du .hidden.
  Ne lire .hidden que si les cachés sont masqués et le fichier ordinaire présent (pas de lien ni de tube).
  Au-delà de 1 Mio annoncé pour .hidden, laisser la cellule vide plutôt que le charger depuis le parent.
  Local : second scandir si .hidden est lu. GVfs : garder les noms candidats pour une seule énumération
  GIO, sans requête par enfant (`ScannerTest.test_count_visibility`).
  Ctrl+H en liste : `DirModel.set_show_hidden` réutilise les lignes, donc oublier leurs comptages avant
  de les republier. `request_count` suit le filtre du modèle et identifie chaque demande pour ignorer
  les retours tardifs (résultat ou abandon) de la précédente. Voir `tests/test_folder_count.py`.
  Relecture pendant un comptage : inclure mtime et taille du dossier dans la clé de `Pool.submit`.
  Sinon le nouveau rappel reçoit le résultat du comptage déjà en cours au même chemin, même après
  invalidation du ticket par `_merge` (`FolderCountTest.test_refresh_during_count`).
  Colonne Durée : attendre le stat puis garder la date sans arrondi et la taille dans la clé du travail
  et dans durations.json. Une entrée sans taille est recalculée au prochain affichage. Un ancien retour
  de ffprobe ne doit pas écraser la durée du fichier remplaçant (`tests/test_duration.py`).
  `DurationCache` est construit à l’import de media, avant la première fenêtre, même si la colonne est
  masquée. Si durations.json contient par exemple [] ou une entrée null, ignorer la racine invalide ou
  seulement les entrées inutilisables pour ne pas bloquer le démarrage (`DurationCacheTest`).
- Relecture discrète d'un emplacement GIO (corbeille, URI réseau, admin://) : `DirModel._reloaded` passe par `_merge`
  comme un dossier local (objets gardés, plage différente seulement, aucun signal sans changement ; avant, toute la
  liste refaite, miniatures perdues). Issue ToFpon/Odysseus#83, fin de `corbeille_colonnes` (sous GVfs).
  Une URI stable ne garantit ni le nom affiché (Drive), ni l’origine en corbeille, ni la cible d’un raccourci.
  Si ces informations changent, reprendre le nouveau Rec (clé de tri et filtre compris). Comparer les icônes
  avec Gio.Icon.equal pour garder les lignes inchangées. Test `relecture_gio` sans serveur.
- Toast de fin (`jobs.finished_toast`) : réussite sans texte = pas de toast (l'appelant montre son bilan : alerte
  « Compression terminée ») ; avant, un toast au titre vide. Même issue.
- LAISSÉS (mineurs) : coins arrondis des miniatures (Gtk.Image : sans effet visible en paysage), hauteur de
  l'aperçu figée à l'ouverture, `refresh_rows` sur tous les Entry créés.

Téléphone / appareil photo (MTP, PTP, iPhone ; `fsinfo.is_gvfs_device`) : l'appareil ne traite qu'UNE demande à
la fois. Retour d'un utilisateur (Pixel 7, Odysseus 2.0.4) : en entrant dans DCIM, fenêtre figée, « Forcer à
quitter ou attendre » ; pas reproduit chez Tof (Pixel 8a, peu de photos). Cause trouvée : la surveillance
(inotify sur le chemin FUSE) était posée DEPUIS LE FIL PRINCIPAL juste après la lecture, pendant que le comptage
des sous-dossiers (Camera : des milliers de photos) occupait l'appareil → le fil principal attendait derrière.
Maintenant : aucune surveillance sur ces appareils (inotify n'y voit de toute façon rien venu de l'appareil, ni
nos copies faites par GIO), aucun comptage des sous-dossiers (case vide), et après chacune de nos opérations les
panneaux qui affichent un appareil sont relus (`ActionsFiles._refresh_devices`, à la fin de `_run`).
Testé : `telephone_mtp` d'ui_smoke (dossier déclaré « téléphone »).
Renommer, « Nouveau dossier », « Nouveau document », renommage multiple, Ctrl+Z d'un renommage : JAMAIS une question au téléphone
depuis le fil principal. GVfs garde son verrou pendant tout un envoi (`do_push`), et un nom absent lui fait relire chaque
dossier du chemin : F2 pendant la copie d'une vidéo = fenêtre figée jusqu'à la fin (une question par lettre tapée ; relevé
au `strace`, 120 appels dans le scénario du test). Comme Nautilus : le nom est comparé à la liste affichée (`_names_in`), et
l'opération se fait dans un fil (`_away` : téléphone, partage, Drive, admin:// ; `_make_away`, `_rename_again`) — c'est elle
qui refuse un nom pris entre-temps. Sélection après coup : `Pane.select_soon`. Testé : `telephone_occupe` d'ui_smoke (chaque appel
système attend la fin d'un « envoi », ceux du fil principal sont comptés).
Renommer sur un téléphone (lu dans gvfsbackendmtp.c et MtpStorageManager.java d'Android ; VALIDÉ chez Tof sur son Pixel 8a : F2 et
« Pivoter » en copie, 2.9.14, « Pivoter » en remplaçant l'original, 2.9.15) : par le
chemin FUSE, c'est un « déplacement » ; GVfs SUPPRIME d'abord la destination, puis Android refuse (« déjà dans ce dossier ») :
pivoter une photo sur place la faisait disparaître, F2 échouait. `_rename_new` → `_rename_on_device` (GIO, comme Nautilus),
seulement si les deux chemins sont dans CE téléphone (sinon c'est le fichier d'ici qui était renommé) ;
`swap_in` : GIO avec OVERWRITE, sans « Annuler » ; débranché au milieu, le fichier modifié est gardé dans le dossier personnel, et
c'est dit. Voir `PhoneTest`.

`workers.Pool` : un fil bloqué dans un appel système ne se tue pas ; si tous sont pris depuis plus
de 3 s, un fil est ajouté (6 au plus).

Partage réseau qui ne répond plus (NAS éteint, Wi-Fi coupé ; Nautilus se fige) : tout appel système sur
ses chemins bloque — stat, statvfs, et même `monitor_directory` (inotify parcourt le chemin) sur un dossier
jamais visité. Règle : AUCUN appel système sur un chemin réseau depuis le fil principal. Réseau =
`fsinfo.is_network` (type lu dans mountinfo, sans stat : cifs, nfs, sshfs, gvfsd-fuse — les smb:// de GVfs
sont parcourus par leur chemin FUSE —, davfs, rclone…). Espace libre (barre latérale, Autres emplacements,
Ce PC) : `common.space_later` (fil, une lecture en attente par chemin), pour tous les disques. Sondes
indispensables sur le fil principal (ouvrir un chemin, dossier disparu, tri / colonnes du dossier,
complétion Tab) : `fsinfo.bounded(fn, chemin, default=…)`, 0,3 s au plus, puis le montage est tenu pour
muet tant que le fil n'est pas revenu (réponse immédiate) ; un disque d'ici est interrogé directement : inutile de
demander `is_network` avant. Sans réponse, le dossier s'ouvre quand même :
la lecture (fil) affiche le chargement puis « Accès impossible ».
UN RACCOURCI vers ce NAS (« ~/Vidéos ») retenait la lecture de tout le dossier d'ici où il se trouve, « ~ » le plus souvent, et la
recherche, la copie de ce dossier (2.9.19 et avant ; Nautilus aussi). `rec_for_path` attend sa cible 2 s au plus (0,3 s sur le fil
principal), puis le montre comme un dossier (un film, si son nom le dit), pas comme un lien cassé. JAMAIS `os.walk`,
`entry.is_dir()`, ni `isdir(x) and not islink(x)`, qui suivent chaque lien : `fsinfo.walk`, `shows_folder`, `is_real_folder`
(`test_shortcut_to_a_silent_share`, `test_walk`, `partage_gele`).
UN NAS QUI DORT (ses disques mettent 5 à 10 s à se réveiller) n'est pas un NAS absent : sans réponse à temps, `default=True`
dès que la suite se passe dans un fil. Des fichiers déposés dessus étaient ignorés, sans un mot (2.9.19 et avant). Propriétés
d'un fichier de NAS : la fenêtre d'abord, sa fiche quand il répond (`_when_read`). Double-clic : son type d'après son nom
(`_default_app`), l'application attendra. Fin de `partage_gele`. Ignorés sur le réseau : vérification
au clic (`_check_location`), cadenas (`_parent_writable`), existence des signets. Surveillance posée
après la lecture réussie (`DirModel._monitor_after_load`). Travaux paresseux sur le réseau : `net_pool`
(`workers.pool_for`), lectures réseau sans `scan_slot` (un serveur mort garderait le tour : chaque lecture
locale attendait 0,3 s). Glisser : même disque d'après le point de montage (`pane._same_fs`), sans stat.
Éjecter un partage réseau : pas de recherche de corbeille (elle bloquait le fil jusqu'au délai du réseau,
l'éjection ne partait pas — vu chez Tof en FTP Freebox, Wi-Fi coupé) ; serveur muet (`bounded(os.stat)`
sans réponse) → `MountUnmountFlags.FORCE`, sinon GVfs voit nos accès en attente et redemande « Démonter
quand même ? » en boucle. Questions de GIO pendant le démontage (« Le volume est occupé », show-processes /
ask-question) : notre dialogue (`sidebar.own_questions`), celui de Gtk.MountOperation tronquait « Démonter
tout d… » ; choix de GVfs tels quels (0 = démonter tout de même), un seul dialogue (GIO réémet), une seule
réponse, fermé sur « aborted ». Dans `ui_smoke.volume_occupe`, passer `None` pour simuler l'absence de PID.
Avec `emit("show-processes", …, [], …)`, PyGObject 3.48.2 et 3.50.0 signalent « Stack overflow protection »
à chacune des trois émissions Python. C'est le contrôle de taille des éléments du GArray à la conversion
en GIArgument (pas une récursion). Avec un GArray natif de GPid, les PID arrivent bien. Le test doit aussi
relever les diagnostics sans domaine (`: CRITICAL **`), en plus des `Gtk-CRITICAL`.
Testé : `partage_gele` d'ui_smoke (image FAT montée par fusefat, processus gelé par SIGSTOP, caches vidés,
déclarée réseau ; garde-fou qui dégèle à 14 s). Restent hors de notre main : les opérations lancées sur le partage mort
(gestes explicites ; Propriétés, elles, s'ouvrent), et le moniteur de volumes de GIO lui-même.
Écritures du tri / des colonnes d'un dossier (`folder_sort.save`, `folder_columns.save` / `clear`) : sur un partage
réseau, métadonnées GVfs écrites par `fsinfo.bounded`, comme les lectures ; sans réponse, le choix va au
fichier de repli (sort.json / columns.json). Avant : fenêtre figée tant que le serveur gelé ne répondait pas
(issue ToFpon/Odysseus#83, testé dans `partage_gele`).

`tests/ui_smoke.py` pilote l'interface par des générateurs exécutés dans la vraie boucle GLib
(une boucle imbriquée dans un timeout ne traite pas les sources idle).

Captures (Gtk.WidgetPaintable) : `xvfb-run -a python3.12 tools/screenshot.py SORTIE.png [--dual]
[--other=DOSSIER] [--grid] [--columns] [--preview] [--select=NOMS] [--action=ACTION] [--prefs=PAGE]
[--dark] [--delay=S] [--size=LxH] [--rename=MODÈLE]` (`--rename` avec `--action=win.rename` : modèle
rempli, « {num2} » = balise 01, 02…) ; captures de la documentation dans `docs/captures/`, faites sur le
dossier personnel de démonstration de `tools/demo-home.py` (HOME pointé dessus, LANGUAGE=fr,
settings.json remis à zéro avant chaque capture : la vue et le double panneau sont mémorisés).
Les dialogues ouverts (fenêtres posées sur la principale) sont composés au centre de la capture.
Site de présentation (`site/`, anglais ; https://tofmicro.pages-perso.free.fr/Odysseus/), refait en 3D en décembre 2026 (défi de Tof :
« avec ta touche unique, pour que ça soit waouh »). Envoyé par FTP à la fin de `tools/ppa.sh` par `tools/site.sh` (lftp, identifiants
dans ~/.netrc de Tof, tout renvoyé — les dates trompaient —, jamais de suppression), ou par `tools/site.sh` seul. La VERSION n'y est
écrite qu'une fois (`index.html`, « Version 3.0.1 is out. ») : à changer à chaque version. Aucune bibliothèque, aucune image dans la
scène, rien demandé à un autre site (police Commissioner hébergée ici, OFL, dans debian/copyright). Aucune ligne de plus de 512
caractères (lintian).
- L'idée : l'odyssée de vos fichiers. Une seule mer, une seule caméra, treize tableaux (`SCENES`) dans l'ordre des chapitres de la page ;
  le défilement donne `voyage.s` (0 à 12). TOUT est fonction du temps T et de s (`DANCE` : où est chaque bateau dans chaque tableau) :
  Ctrl+Z fait vraiment reculer le temps. Chaque chapitre montre ce que fait Odysseus (vues = la flotte se range, F8 = le phare, archives
  = le cheval de Troie « gift.zip », sûreté = la tempête…) ; clic sur l'eau = un bateau.
- `js/gl.js` (vecteurs, matrices, WebGL 2), `js/shaders.js` (mer, ciel, papier, halo), `js/models.js` (pliage bateau → feuille → avion,
  dossiers, voilier, cheval, île, textes imprimés), `js/voyage.js` (lumières `LIGHT`, tableaux, chorégraphie, caméra `aim`), `js/page.js`
  (défilement, onglets, Ctrl+Z, copie). Scripts classiques, dans cet ordre : la page marche aussi ouverte depuis le disque.
- Trois façons d'être vue : animée ; « moins de mouvement » dans le système → les mêmes tableaux, immobiles ; pas de WebGL 2 ou carte
  graphique simulée → cartes postales (`img/voyage/*.webp`, voile du texte en CSS). Sans JavaScript, tout reste lisible.
  Trop lent : la finesse baisse toute seule (`temper`), et remonte si l'on n'y gagne rien ; plus de 90 ms par image malgré tout
  (très vieille carte graphique) : tableaux immobiles. Fond de page flou : une image sur deux.
- LISIBILITÉ (retours de deux utilisateurs : texte perdu dans les vagues au téléphone, lettres fines sur les lanternes, flou venu trop
  tard). RÈGLE : tout texte posé à même la mer porte la classe `afloat` (dans un `.lead`, le bloc à l'intérieur). À chaque image,
  `page.js` (`fit`, `oil`) donne à la 3D l'emprise de ses lignes, et le dessin en fait une zone calme (`calm`, shaders.js) : ni clapot
  ni paillettes, flou tout de suite, clarté plafonnée (`uLook.w`). Écran debout : calme jusqu'en bas ; texte d'un côté : tout ce côté ;
  sinon toute une bande (comme en photo, c'est une distance qui devient floue).
  PIÈGES : une ombre en CSS faisait une tache sur le soleil et la voile (gardée sans 3D et sans JavaScript, où elle est la seule aide) ;
  la zone se mesure sur le CANEVAS, pas sur la fenêtre : au téléphone il la dépasse tant que la barre d'adresse est là (50 px d'écart,
  invisible en émulation). Au téléphone, la mer y est dessinée par une version légère (`S.pond`, `voyage.pond`) : une image va 10 %
  plus vite qu'avant, flou compris (ordinateur : 11 % de travail en plus ; rendu logiciel, les deux versions dessinées à tour de rôle).
  Tableaux immobiles : `finish()` refait la dernière touche seule quand le texte bouge. Chargement : une aube sombre (`--dawn`).
  CONTRÔLE, après tout changement de texte ou de lumière (moins d'une minute au téléphone) : `node tools/site-shots.js contrast
  390x844+99` (barre d'adresse comprise), puis `1440x900` : le contraste derrière chaque ligne, à toutes les hauteurs de défilement.
  Avant : 15 % des lignes sous le seuil au téléphone, 22 % sur grand écran. Depuis : aucune, et deux textes à 4,3 et 4,4 pour 4,5.
- « Trois naufrages » (`#trials`, dans la tempête : lien direct à donner) : un bateau par fichier, 15 par rangée de 24 × 20. Ses chiffres
  sont ceux de `docs/etude-transferts.md` : à changer ensemble, jamais l'un sans l'autre. Les perdus coulent une seconde après qu'on
  arrive devant (`.seen`, page.js), comme dans l'essai ; sans JavaScript, c'est déjà fait. « 48,800 random operations » : le marathon de
  la 3.0.1, seize mondes (`question_cases.py`, 3 à 4 à la fois, vingt minutes) ; à refaire avant de citer une autre version.
- Clin d'œil : du 18 décembre au 6 janvier, le voilier porte une guirlande (`festive`, `voyage.feast`), absente des images tirées.
- Images tirées de la 3D : `node tools/site-shots.js cards|social|page …` (Playwright ; à refaire si un tableau change). Adresses d'essai :
  `?3d` force la 3D (rendu logiciel, ici), `?3d=live` animée si lent que ce soit, `?3d=still` les tableaux immobiles, `?3d&pose`
  n'anime pas : `voyage.pose(47)` dessine une image, toujours la même. Essayé dans Chromium, Firefox et WebKitGTK (rendu logiciel : la fluidité ne se juge que chez Tof), de
  390 à 2560 px de large. PIÈGE : regarder aussi ENTRE les tableaux (s = 4,3 ; 11,4…), la caméra y traversait des objets.
- « Copy » ne copie que les deux commandes. Captures de l'application (`site/img/*.png`), en anglais et en sombre (`--dark`, sauf
  `light.png`) sur `tools/demo-home.py /home/tof --en` (chemin court : il s'affiche dans la recherche) ; `--search=… --replace=…`
  capture la fenêtre de recherche dans le contenu.

## En attente (petits cas, pour une prochaine version — choix de Tof)

- Rien. Laissés de côté pour de bon (choix de Tof : « improbable de chez improbable ») : nom de 255 octets +
  « (copie) » (dépasse NAME_MAX, sélectionné alors que non créé) ; glisser hors d'une archive deux fichiers
  de même nom depuis la liste filtrée (un seul arrive). Après `apt remove`, le service FileManager1 de
  l'utilisateur reste (un paquet ne touche pas aux dossiers personnels) : avertissement dans le README
  (couper « Gestionnaire de fichiers par défaut » avant, sinon `rm` + `xdg-mime` donnés) ; `install.sh
  --uninstall` le retire déjà.

## Pièges connus

- Actions de fenêtre : préfixe `win.` ; l'application gère la ligne de commande (`HANDLES_COMMAND_LINE`).
- Lanceur installé : `python3 -P -c …` (sans -P, le dossier courant était dans les chemins d'import :
  lancé depuis un dossier supprimé, l'import de gi plantait ; un « gi.py » du dossier courant aurait
  été exécuté). Ligne de commande : `app._cwd()` (dossier personnel si le dossier courant n'existe plus).
- Verdict de comparaison d'empreinte : `data/verdict.css`, priorité USER+1 (au-dessus du gtk.css du
  thème), `background-image: none` (thèmes à boutons en dégradé).
- Nom du processus : `app._process_name` (prctl PR_SET_NAME) → « odysseus » dans le Moniteur
  système, `ps`, `killall` (sinon « python3 », le lanceur étant `python3 -c …`). WM_CLASS :
  `GLib.set_prgname(APP_ID)`.
- Fenêtre fermée maximisée (ou plein écran) : rouverte maximisée (`window_maximized`, comme Nautilus), `maximize()`
  avant l'affichage ; `window_width` / `height` = `get_default_size()`, la taille d'AVANT la maximisation (GTK 4),
  rendue par « Restaurer ». L'hôte caché des Propriétés ne touche pas au réglage. Remarque d'un utilisateur.
- « Ouvrir Odysseus sur » (Préférences → Général → Comportement, idée de Tof ; `ui/startup.py`) : dossier
  personnel (défaut, comme Nautilus), dernier emplacement, dossier choisi (`startup_location` / `startup_folder`).
  Seulement pour une fenêtre ouverte SANS dossier précis (`app._new_window(location=None)` : dock, menu,
  `odysseus` seul ; pas l'hôte caché des Propriétés, `startup=False`) ; Ctrl+N garde le dossier courant.
  Dernier emplacement = `last_locations` [gauche, droite si double panneau] + `last_active`, via `place_of`
  (archive → son dossier, recherche → dossier de départ, pages gardées) ; retenu 3 s après un changement
  (`remember_soon`, écrit par settings.data sans prévenir les écouteurs), à la fermeture de la dernière
  fenêtre visible, et par Ctrl+Q depuis la fenêtre active (`app._quitting` : les fermetures suivantes ne
  l'écrasent pas). Rouvert : disparu → personnel ; distant (smb://, ftp://) seulement s'il est encore monté
  (liste de GIO, rien n'est monté au démarrage) ; partage réseau en chemin : `fsinfo.bounded`. Panneau de
  droite créé directement sur son dossier (`Workspace(second=…)`) ; panneau actif désigné en idle, après
  l'affichage — avant, GTK posait le focus initial à travers le GtkPaned : `gtk_widget_set_focus_child:
  assertion … failed` ; `new_tab` lit `ws.active` au moment de donner le focus. Testé : `ouverture_au_demarrage`.
- Onglet glissé vers une autre fenêtre (ou une fenêtre créée par le glisser) : `page-attached` →
  `MainWindow._adopt` — `Workspace.window` mis à jour, gestionnaires des panneaux (`connect_pane`, ids dans
  `pane._win_handlers`) et « active-changed » débranchés puis rebranchés sur la nouvelle fenêtre. Avant, ils
  restaient sur l'ancienne : titre / barre de chemin figés, nouveaux onglets ouverts dans l'ancienne fenêtre,
  CRITICAL `adw_tab_view_get_page`. Testé : `onglet_vers_autre_fenetre` d'ui_smoke (`transfer_page`).
- Listes de lecture (fonctionnalité `playlists`, idée de Tof ; `backend/playlist.py`, actions dans
  `actions_tools`, sous-menu « Liste de lecture » du clic droit sur de la musique ou des dossiers — aucun accès
  disque dans le menu) : « Créer une liste de lecture… » (nom proposé = dossier sélectionné ou affiché, .m3u
  ajouté, posée dans le dossier affiché / de départ d'une recherche par `place_new`, jamais d'écrasement),
  « Ajouter à « X » » (dernière liste, `last_playlist`) et « Ajouter à une autre liste de lecture… »
  (Gtk.FileDialog .m3u / .m3u8). Medley = ajout dossier par dossier, ou création depuis des résultats de
  recherche. `collect` : ordre de la sélection, dossiers en ordre naturel (`collate_key`), sous-dossiers après
  les fichiers, cachés ignorés, liens de dossiers non suivis, sans doublon. Écriture : UTF-8 (surrogateescape
  pour les noms non UTF-8), `#EXTM3U` + `#EXTINF:durée,Artiste - Titre` (ffprobe ; sinon -1 et le nom), chemins
  RELATIFS au dossier de la liste (« ../ » compris). Exception pour CR ou LF dans le chemin relatif :
  écrire une URI file:// absolue (moins portable, mais une seule entrée), reconnue par `_resolve` au prochain
  ajout. Nettoyer aussi le titre sans ffprobe (`PlaylistTest.test_line_breaks_stay_in_one_entry`).
  Ajout : lignes existantes gardées telles quelles (absolus, file://, flux),
  doublons reconnus par chemin réel, liste sans #EXTM3U complétée en chemins simples ; copie
  cachée + fsync + `os.replace`. Listes importées : ignorer le BOM UTF-8 en tête pour reconnaître le premier
  morceau, le conserver sur disque. Lire avec `newline=""` pour garder les fins de ligne et les reprendre
  à l’ajout (LF si absentes ou mélangées). Création et ajout : vérifier l’annulation après le fsync
  du temporaire, juste avant `place_new` ou `os.replace`, sinon la liste change malgré « Annulé ».
  À l’ajout, relever `engine.Original` avant lecture et revérifier la liste après écriture du
  temporaire, juste avant le contrôle d’annulation. Le lecteur a pu l’enregistrer ou la supprimer
  pendant la lecture des métadonnées des morceaux (`test_append_concurrent_save`).
  Liste ouverte par un lien symbolique : calculer les chemins des morceaux et créer le temporaire
  dans le dossier de `original.target`. Remplacer cette cible, sinon le lien devient une copie et
  la liste d’origine ne reçoit rien. Garder la vérification sur le chemin choisi pour détecter un
  lien redirigé pendant l’ajout (`test_append_symlink`).
  Si le dossier de la liste est lui-même atteint par un lien, ramener les morceaux sous ce même
  préfixe au dossier réel avant le calcul relatif. Sinon l’ajout écrit `../Favoris/Album/…` au lieu
  de `Album/…` et la copie sur clé perd ces morceaux (`test_append_through_folder_symlink_stays_portable`).
  Si la liste est dans Favoris/Listes/Trajets et la musique dans Favoris/Album, remonter jusqu’au lien
  Favoris pour remplacer le préfixe commun. Garder les liens propres aux albums et calculer les chemins
  relatifs depuis le vrai dossier de la liste (`test_append_in_subfolder_through_symlink`).
  Testé : `test_playlist`, `liste_de_lecture` d'ui_smoke.
- Fenêtre de progression : `ProgressWindow._fit` recalcule la hauteur quand le nombre d'opérations
  change ou à la réouverture (GTK garde la taille d'une fenêtre masquée).
- `.desktop` en `DBusActivatable=true` : GIO (dock, `gio open`, autres applications) passe par D-Bus et
  le bus lance Odysseus (`--gapplication-service`, fichier de service écrit par `install.sh`) avec
  l'environnement de la session — un lanceur hors session (script udev) n'a plus besoin de DISPLAY /
  XAUTHORITY. Les actions du .desktop sont alors activées par leur nom : `app.new-window`, `app.dual`.
- Préférences → Général → « Gestionnaire de fichiers par défaut » : UN interrupteur (`defaultapp.py`, idée
  reprise de « Mira ») = `inode/directory` → notre .desktop dans mimeapps.list (comme `xdg-mime default`, la
  commande est écrite dans le sous-titre) + `dbus_file_manager` ; coupé : Nautilus redevient l'application
  par défaut. État affiché = celui du système. L'ancien interrupteur « Répondre à Afficher dans le dossier »
  a disparu (le réglage `dbus_file_manager` reste, piloté par celui-ci). Testé : `gestionnaire_par_defaut`.
  Validé chez Tof dans les deux sens (1.7.6). La Corbeille du dock ne suit le changement qu'après une
  reconnexion (dash-to-dock garde l'application de la corbeille en mémoire) : normal, pas un bug à chercher.
  Au démarrage, `defaultapp.reconcile` : Odysseus par défaut mais `dbus_file_manager` faux (vieux settings.json
  remis après un Timeshift, vu chez Tof : Firefox et le dock repartaient chez Nautilus, interrupteur « actif »)
  → remis à vrai. Jamais dans l'autre sens (FileManager1 activé à part avant 1.7.6 : on n'y touche pas).
- « Afficher dans le dossier » (org.freedesktop.FileManager1, option `dbus_file_manager`) : Odysseus
  fermé, le bus lançait Nautilus (son service dans /usr/share). Option active, `dbus.sync_service`
  écrit le nôtre dans ~/.local/share/dbus-1/services (prioritaire, 1re ligne `# Odysseus`) ; option
  coupée, il est retiré et le nom rendu, sans redémarrage. Un fichier qui n'est pas à nous : jamais touché. Le bus (dbus-daemon,
  dbus-broker d'Arch) ne surveille que les dossiers de services déjà là à l'ouverture de la session : sur un compte tout neuf,
  Nautilus répondait encore jusqu'à la reconnexion → ReloadConfig après l'écriture (`_tell_the_bus`, `test_bus_sees_it_at_once`).
  `ShowItemProperties` (« Propriétés » du bureau DING, Zorin et Debian) : seule la fenêtre des propriétés,
  comme Nautilus (`FileManager1.show_properties`, sans parent, rattachée à l'application) ; Odysseus fermé :
  MainWindow CACHÉE comme hôte, détruite avec elle sauf si « Ouvrir le dossier parent » l'a montrée. Avant,
  la fenêtre principale venait au premier plan derrière. `app._window` ne renvoie qu'une MainWindow.
  Testé : `proprietes_depuis_le_bureau` d'ui_smoke.
- FileManager1 publie aussi `OpenWindowsWithLocations` (a{sas}, propriété de Nautilus hors norme) : chemin
  D-Bus de chaque MainWindow (`<app>/window/<id>`, = _GTK_WINDOW_OBJECT_PATH vérifié avec xprop) → URI des
  onglets, republiée (PropertiesChanged) à l'ouverture / fermeture d'une fenêtre, d'un onglet, à chaque
  changement de dossier. dash-to-dock (fileManager1API.js) s'en sert : sa Corbeille passe en STARTING au
  clic et n'en sort que sur cette propriété ; sans elle, après le premier clic, plus rien ne se passait
  (activate_full n'a pas de cas STARTING). Demande l'interrupteur « Gestionnaire de fichiers par défaut ».
  Validé chez Tof (Zorin 18, 1.7.4) : clics répétés OK, et l'icône du dash passe bien en « pleine ».
- Glisser au-dessus d'un dossier (vue, barre latérale sauf Corbeille, barre de chemin) l'ouvre après
  500 ms comme Nautilus 46 (`common.SpringLoad`, réglage `dnd_hover_open`) : minuteur lancé seulement
  après un seuil de glisser dans la cible, relancé tant que le pointeur bouge. Testé avec de vrais
  glisser dans `ui_mouse.py` ; y déposer au milieu (la notification « déplacé — Annuler » du dépôt
  précédent, en bas de la fenêtre, n'accepte pas de fichiers).
- Recherche par nom comme Nautilus (`nautilus_query_matches_string`) : le texte est coupé en mots, chacun
  doit être dans le nom (accents et casse ignorés, ordre libre) — « fol sy » trouve « kfoldersync.svg »
  et « folder-symbolic.svg » (`model.query_words` / `matches` : filtre du dossier, recherche dans les
  sous-dossiers, filtre de la fenêtre d'archive).
- Recherche comme Nautilus : le meilleur résultat est sélectionné d'office (`Pane.select_best` : nom
  identique, puis qui commence par le texte, puis le plus court), Entrée dans le champ l'ouvre
  (`_on_search_activate`) ; ouvrir un autre dossier que celui de départ (`_search_origin`) ferme la
  recherche, sinon le filtre restait posé sur le nouveau dossier.
  `Gtk.SearchEntry` retarde `search-changed`. Même sans minuteur de 350 ms, Entrée doit comparer la saisie
  au dernier texte traité (`_searched_text`) avant d’ouvrir la sélection. Filtrer immédiatement en local,
  relancer et attendre les résultats en récursif, ignorer le signal tardif pour la même saisie.
  Test `recherche_entree_immediate` (« Photo » puis « Photos »).
  Au retour d’une recherche récursive, retirer les résultats dans `Pane._open_dir` après la sauvegarde
  de l’historique et avant la lecture asynchrone. Cela couvre aussi bien « Sous-dossiers » décoché que
  le champ effacé ou la barre fermée (`recherche_effacement` dans ui_smoke).
  À l’arrivée des lignes locales, choisir le meilleur résultat du filtre courant dans la branche `_to_top`
  de `Pane._on_state` pour respecter les restaurations de sélection et de défilement. Voir
  `recherche_retour_local` dans ui_smoke (Photo imbriqué, Photos local).
  Mémoriser `_search_origin` dès l’ouverture du champ. Tant que le champ est vide, il peut suivre
  la navigation. Dès la saisie, changer de dossier doit fermer la recherche, même avant le signal
  différé de GTK ou pendant le délai de 350 ms (`recherche_navigation_immediate` dans ui_smoke).
  Le champ commun appartient au panneau où il a été ouvert (`_search_pane`). Changer de panneau ou
  d'onglet, même vers le même dossier, ferme le champ, retire le filtre de départ et annule le délai
  de 350 ms sans déplacer le focus. Une recherche récursive déjà lancée garde ses résultats.
  Testé dans `recherche_double_panneau` d'ui_smoke.
- « Précédent » / « Suivant » comme Nautilus (demande de Tof : la vue repartait du début) : la vue laissée est notée par
  emplacement (`Pane._remember_view` : sélection + défilement, dans `_push` et avant chaque Précédent / Suivant,
  200 emplacements) et rendue par `_go` ; en remontant (/a/b/c → /a), le dossier d'où l'on vient est sélectionné
  (`_came_from`) ; défilement remis APRÈS le scroll_to de la sélection, puis 120 ms plus tard (`_restore_scroll`,
  hauteur connue seulement après la mise en page). `_scroll_after` remis à zéro par chaque `open`. Pas en vue en
  colonnes. Testé : `retour_a_sa_place` d'ui_smoke (liste et grille, 300 dossiers).
- Bouton « Dossier parent » (↑, `win.up`, Alt+↑) après Précédent / Suivant, comme Nemo (demande d'un utilisateur) :
  réglage `up_button` (actif par défaut, Préférences → Général → Apparence, suivi en direct). Testé : `navigation`.
- Recherche : ↓ / ↑ dans le champ passe le focus à la liste sur le meilleur résultat (`MainWindow._on_search_key`),
  puis les flèches y naviguent. En colonnes, vérifier les résultats dans le modèle de la colonne active
  comme pour le filtre et le focus. `Pane.model` peut encore contenir les lignes de l’ancienne vue
  (étape `recherche_fleches_colonnes` de ui_smoke).
  Avant de quitter le champ, ↑ et ↓ traitent la saisie en attente comme Entrée (`_flush_search`).
  Sans résultat, garder le focus dans le champ, y compris pendant la recherche récursive.
  Test `recherche_fleche_immediate` dans ui_smoke.
  F9 reprend le filtre local dans la colonne active. En colonnes, garder le filtre de `Pane.model`
  synchronisé, même à la fermeture de la recherche, sans republier les anciennes lignes. Elles sont
  relues à la sortie des colonnes. Sinon le filtre revient alors que le champ est fermé
  (`recherche_changement_vue` de ui_smoke).
- Taper pour aller au fichier (réglage `type_ahead`, coupé par défaut : sinon taper lance la recherche
  comme Nautilus, `search_bar.set_key_capture_widget`) : `MainWindow._on_type_ahead`, en capture avant les
  raccourcis (Retour arrière ne fait pas « Précédent »), seulement si le focus est dans la vue du panneau ;
  `/` et `~` restent des raccourcis. `Pane.type_ahead` : premier nom qui commence par le texte (accents
  ignorés), liste entière, encart `.type-ahead` en bas ; 1 s sans frappe → on repart de zéro.
  Dossier ouvert depuis Autres emplacements / Ce PC : la vue prend le focus (`Pane._focus_from_page`,
  seulement en quittant une de ces pages : sinon elle volait le focus à l'autre panneau), sinon il
  restait sur la ligne cliquée (invisible) et Entrée rouvrait « / ». GTK remonte aussi parfois le focus
  sur un conteneur (GtkPaned) ou nulle part : `Pane.lost_focus` ; la frappe donne alors le focus à la vue.
- Barre de chemin en saisie : suggestions des sous-dossiers comme Nautilus (`PathBar._update_suggestions`,
  lecture du dossier dans un fil, 10 au plus) dans un Gtk.Popover qui ne prend jamais le focus
  (`autohide=False`, `can_focus=False`) ; touches en capture sur le champ (sinon le texte prend les
  flèches) : ↑/↓ choisir, Tab / clic compléter, Entrée y aller, Échap ferme d'abord la liste.
- `Adw.TabView` capte Ctrl+Tab : `remove_shortcuts(...)` pour l'utiliser entre panneaux.
- D-Bus : `conn.register_object(path, info, method_cb, None, None)` (pas de `register_object_with_closures`).
- Double panneau : la position du séparateur se calcule avec `paned.get_width()`, et le ratio n'est
  mis à jour que pendant un glisser de l'utilisateur.
  Passage en double / simple (retour de Tof, « un peu saccadé ») : séparateur placé AVANT d'ajouter le 2e panneau
  (sinon une image du panneau seul en pleine largeur, coupé en deux l'image suivante) ; en revenant au simple, le
  panneau de GAUCHE gardé reste dans le Gtk.Paned (`set_end_child(None)`) — le sortir et le remettre le
  reconstruisait : 100 à 220 ms figées et une image où il faisait 0 px (mesuré image par image) ; seul le panneau
  de droite gardé est encore déplacé. Deux dossiers sélectionnés + double panneau (idée de Tof) : le 1er à gauche,
  le 2e à droite (`MainWindow._two_folders`, ordre de la vue) ; trois ou un fichier dans le lot : double panneau
  ordinaire. Testé : `double_panneau_deux_dossiers` d'ui_smoke.
- Ouvrir un fichier : `common.launch_default` (Gio.AppInfo par défaut du type, lancée directement,
  comme Nautilus). Pas `Gtk.FileLauncher` en premier : il passe par le portail, qui affiche
  « Ouvrir avec… » sous GNOME même quand une application par défaut existe (repli seulement).
  Plusieurs fichiers : `common.launch_defaults` les regroupe par application par défaut, un seul
  lancement chacune (VLC met tout dans sa file), dans l'ordre naturel des noms (`name_order`) ;
  double-clic sur un fichier d'une sélection multiple = toute la sélection (`_on_pane_activated`).
  GTK 4.14 réduit la sélection au relâchement du 1er clic (`set_selection`) : `Selection` diffère cette
  réduction (`clicking`, posé par le geste en capture de `Pane`) jusqu'au délai du double-clic, annulée
  par l'activation ou un glisser ; testé avec de vrais clics dans `ui_mouse.py`.
  VLC (« une seule instance ») déjà ouvert démarrait la lecture sur un fichier au hasard de la liste :
  ses fichiers lui sont passés en une liste .m3u (`_vlc_playlist`, ~/.cache/odysseus/playlists),
  lue depuis le début dans tous les cas (vérifié avec VLC 3.0.20).
  Menu comme Nautilus : « Ouvrir avec <app par défaut> » puis « Ouvrir avec… »
  (`dialogs.AppChooser` : `Gtk.AppChooserWidget`, le composant de Nautilus 46, déprécié mais présent
  en GTK 4.14 ; ses titres de section viennent des traductions de GTK ; sa treeview a un fond `view`
  opaque : rendu transparent dans base.css, `.odysseus-app-chooser`).
  « Toujours utiliser pour ce type de fichiers » : `defaultapp.set_default_app` — GIO écrit « audio/mp4=app »
  mais laisse une ancienne ligne d'ALIAS (audio/x-m4a=rhythmbox…), qui continue de gagner (vu chez Tof : Ithaca
  pour les .m4a, mimeapps.list corrigé à la main ; Nautilus a le même défaut). Les alias du type trouvés dans
  mimeapps.list / <bureau>-mimeapps.list (`Gio.content_type_equals`) reçoivent le même choix. Testé :
  `DefaultAppAliasTest`.
- Raccourcis : GTK 4 traite ceux de l'application AVANT le widget qui a le focus. Ceux qui ont un
  sens dans un champ (Suppr, Retour arrière, `/`, `~`, Ctrl+A/X/C/V/Z…) sont renvoyés au texte qui a
  le focus par un contrôleur clavier en capture (`MainWindow._on_text_key`, qui passe avant les
  raccourcis) — jamais dans l'action : un clic sur « Précédent » doit naviguer ; testé dans `ui_mouse.py`.
  « / » et « ~ » se tapent avec Maj / AltGr en AZERTY (clavier de Tof) et QWERTZ : pour eux, Maj ne
  compte pas ; `ui_mouse.py` les tape aussi avec `setxkbmap fr` et `de`.
  Ctrl+1 / 2 / 3 (vues) et Ctrl+0 : en AZERTY, la rangée des chiffres donne `& é " à` sans Maj — reconnus par
  la TOUCHE physique (`MainWindow._on_digit_row`, codes XKB 10-12 et 19, en capture), jamais par le caractère :
  `<Ctrl>eacute` passait en grille sur un clavier tchèque (é = touche 0). Testé en fr / de / cz.
- Renommage multiple (F2 / « Renommer… » sur plusieurs éléments locaux) = dialogue de Nautilus 46
  (`ui/batch_rename.py`, moteur `backend/batchrename.py`, testé par `test_batchrename` et ui_smoke) :
  modèle (texte + balises « [Nom du fichier original] », « [01, 02, 03] »… effacées d'un bloc,
  extension gardée), ordre de numérotation, ou rechercher / remplacer ; aperçu, conflits (nom non
  unique, nom pris par un élément non renommé ; casse ignorée sur FAT / NTFS), bouton grisé tant qu'il
  en reste. Métadonnées lues dans un fil (EXIF maison pour JPEG / TIFF / RAW, ffprobe pour l'audio /
  la vidéo) ; une balise n'est proposée que si TOUS les éléments l'ont. `batchrename.apply` : chaînes
  dans le bon ordre, permutations par un nom caché, `_rename_new` (jamais d'écrasement).
  Dans `BatchRenameDialog._apply`, exécuter l’aperçu en attente AVANT de vérifier le bouton.
  Sinon Entrée dans les 60 ms suivant la frappe applique les noms précédents et ignore les nouveaux
  conflits (étape `renommage_validation_immediate` de ui_smoke).
  Échange de dossiers et renommage de leur contenu dans le même lot : `follow_children` suit
  chaque déplacement réel, y compris vers le nom temporaire et au retour. Actualiser les chemins
  encore à traiter et les destinations déjà enregistrées pour Ctrl+Z. Rejouer seulement A → B et
  B → A à la fin confond les homonymes (`test_undo_folder_swap_with_renamed_child`,
  `test_folder_swap_with_nested_swap`).
  Côté onglets, `_follow_moves` recherche le dossier affiché puis ses parents dans les sources du
  lot et suit uniquement la première correspondance. Appliquer les destinations l’une après l’autre
  faisait aboutir les deux onglets dans le même dossier lors d’un échange A ↔ B, y compris à
  l’annulation (étape `onglets_permutation` de ui_smoke).
  Si une permutation échoue, seuls les éléments de `staged` sont sous un nom temporaire. Rétablir
  leur nom dans le dossier courant, car le lot a pu renommer le parent et un autre dossier peut
  déjà occuper son ancien chemin. Si le nom est pris, signaler le chemin caché dans l’erreur
  (`test_swap_failure_after_parent_rename`, `test_swap_target_taken_reports_temporary_path`).
  Pour un simple changement de casse, F2 et le lot passent par
  `fileops._rename_case_only` : si la seconde étape échoue, rendre le nom initial avec `_rename_new`.
  Si ce nom est repris, indiquer le chemin temporaire dans l'erreur (voir `test_batchrename`).
  Une seule entrée d'annulation (« batch-rename »). À l’interruption du lot, terminer la permutation
  déjà engagée sous un nom temporaire puis rendre les chemins finaux à `job.partial` pour Ctrl+Z
  (`test_cancelled_batch_rename_stays_undoable`).
- Aperçu rapide (fonctionnalité `quick_look`) = Sushi piloté comme par Nautilus 46 (`ui/sushi.py`,
  D-Bus org.gnome.NautilusPreviewer2 : ShowFile(uri, « x11:<xid> », fermer si visible), propriété
  Visible, signal SelectionEvent(GtkDirectionType) → `Pane.move_selection`). Espace pris en capture par
  `MainWindow._quick_look` (avant type-ahead, sauf frappe en cours) ; l'aperçu ouvert suit la sélection
  de la fenêtre qui l'a ouvert (`previewer.owner`), clavier resté dans Odysseus compris (Sushi ne prend
  pas toujours le focus sous X11). Visible : d'après les ANNONCES de Sushi (PropertiesChanged écouté
  nous-mêmes, NameOwnerChanged = fermé, une flèche de Sushi = ouvert), jamais par Properties.Get — Sushi
  46 n'a pas de lecteur pour Visible, Get reste sans réponse (vu chez Tof avec dbus-monitor : flèches
  reçues, aucun ShowFile ensuite) — ni par le seul cache du proxy (vide quand Sushi démarre après lui).
  `fake_sushi.py` imite ça (Get sans réponse ; `--muet` : pas d'annonce non plus). Sushi présent = son fichier de service D-Bus (`lib:sushi`, features.LIBS),
  `gnome-sushi` en Recommends. Sous Wayland (Zorin 18), poignée « x11:0 » : Sushi s'ouvre centré, au
  premier plan, flèches comprises (deux retours d'utilisateurs) — pas besoin d'exporter une poignée
  Wayland. Testé avec `tests/fake_sushi.py` : ui_smoke sous `dbus-run-session`
  (sans bus de session, l'étape est sautée).
- Photos animées (Pixel, Samsung) : la vidéo collée au bout du JPEG garde la position, invisible pour exiv2 → boîtes
  « ©xyz » / « loci » vidées sur place (`photometa._scrub_video`), vérifiées par `leaks`. Fichiers XMP d'à côté : gardés
  eux aussi pour Ctrl+Z (`write_photo_meta`, `all_sidecars`). Voir `test_motion_photo_video_place`.
- Emblème / couleur : `folder_colors._write` rend au fichier SA date (`os.utime` avec les dates d'avant), jamais None.
- PDF « Supprimer les pages » : `qpdf src --pages .` (sommaire, titre gardés ; un signet vers une page supprimée garde son
  nom, sans cible), « Extraire » : `--empty`. Voir `test_delete_pages_keeps_outline`.
- Outils image (fonctionnalité `image_tools`, reprise de nautilus-image-converter + conversion) :
  `backend/images.py` + `ui/image_dialog.py`, menu « Outils image » (redimensionner / pivoter / convertir,
  combinables en une passe d'ImageMagick 6 : `convert`, `magick` si présent). Entrée avec sélecteur
  explicite (`[0]`, GIF animé → GIF : `[0-99999]` + coalesce) sinon « photo [1].jpg » est mal lu ;
  chemin absolu (un « x:y.png » relatif = format « x »). `-auto-orient` d'abord (photos de téléphone).
  Sortie sous un nom caché puis `place_new` ; « remplacer » : la nouvelle image complète et mise sur disque, l'original
  part à la corbeille (même format : `fileops.swap_out` ; autre format : `throw`, une fois la nouvelle posée à côté).
  `fsinfo.fsync(tmp)` doit laisser remonter les erreurs du disque. En cas d’échec, nettoyer le temporaire,
  conserver l’original et passer à l’image suivante (`test_replace_fsync_error_preserves_original`).
  Vérifier l’annulation après synchronisation, juste avant le remplacement, la création ou la mise
  à la corbeille. Si la conversion est déjà en place, garder les deux fichiers. Nettoyer le temporaire
  et signaler l’interruption à `on_file` (`test_cancel_before_replace_or_trash`). Ctrl+Z après
  interruption rend tout, remplacements compris (`fileops.trail`, `test_cancel_batch_leaves_a_way_back`).
  « Remplacer l’original » — comme pour les PDF, relever la cible et ses métadonnées avant
  traitement (`engine.Original`). Revérifier le chemin demandé (lien compris) avant remplacement
  ou dépôt de la conversion, puis après synchronisation avant la corbeille. En cas de changement,
  signaler l’image et poursuivre le lot. Une conversion déjà déposée reste annulable par Ctrl+Z.
  Le contrôle et l’opération suivante restent distincts (`test_replace_concurrent_save`).
  Ubuntu 24.04 :
  HEIC / AVIF en lecture seule, et le décodeur HEIC (`libheif-plugin-libde265`) n'est que suggéré par
  libheif → Recommends du paquet, composant `lib:heif-libde265` (features.LIBS), message clair sinon.
  Testé par `tests/test_images.py` et ui_smoke.
  Plusieurs pages ou images (`images.several`, d'après l'en-tête : TIFF numérisé, WebP / GIF / PNG animé) : même
  format → toutes les pages traitées (`[0-99999]`, `-coalesce` pour les animations) ; « Remplacer » vers un autre
  format, ou un PNG animé → refusé, l'original reste. « [0] » ne gardait que la première page, le reste perdu sans
  annulation. Annoter une telle image → « Enregistrer sous ». Voir `MultiPageTest`.
- Propriétés d'un dossier : icône personnalisée comme Nautilus 46 (crayon → Gtk.FileDialog d'images,
  croix → retirée avec « Annuler »), dans metadata::custom-icon (`folder_colors.set_custom_icon` /
  `reset_icon` / `restore_icon`, repli JSON si GVfs n'écrit pas) : Nautilus la voit aussi.
  Dans `ui_smoke.icone_personnalisee`, reprendre le PNG créé par Cairo et vérifier que le
  `Gio.FileIcon` de la fenêtre vise le bon fichier et que GDK le décode. L’ancien PNG en hexadécimal
  était illisible (IDAT) mais les contrôles de la métadonnée et de la croix passaient quand même.
  Issue #117 (Debian 13, signalée par nd13-beep). GTK 4.14 et 4.18 peuvent planter en affichant un
  `Gio.FileIcon` sans chemin local, sauf pour les ressources GTK. Dans `gicon_for`, vérifier les métadonnées
  et l'icône reçue de GIO avant affichage. Résoudre une URI relative depuis le dossier comme Nautilus.
  En cas d'échec, garder le repli habituel sans modifier les métadonnées (`ui_smoke.icones_sans_chemin`).
- Propriétés = disposition de Nautilus 46 (`ui/properties.py`, Adw.NavigationView), fenêtre NON modale comme
  Nautilus (plusieurs à la fois, comparer une archive et l'original ; testé par de vrais clics), à la hauteur
  du contenu (`FittedPage` : Adw.PreferencesPage ne transmet pas sa hauteur ; défilement au-delà de 85 %
  de l'écran), nom pas sélectionné d'office : en tête icône, nom,
  « N éléments, totalisant X » / « Type, taille », espace libre ; dossier parent ; dates (« 21 octobre
  2026 à 22:27:04 », création par GIO time::created) ; ligne « Permissions » → page « Définir des
  permissions personnalisées » (accès de Nautilus : dossiers Aucun / Lister / Accès / Création et
  suppression, fichiers Aucun / Lecture seule / Lecture et écriture ; combinaison hors liste montrée
  avec le libellé de Nautilus ; groupe changeable parmi ceux de l'utilisateur), « Changer les permissions
  des fichiers inclus… » (`chmod_tree` : dossier + contenu, fichiers r/w seulement — l'exécution reste —,
  dossiers rwx, valeurs proposées d'après l'umask, liens jamais suivis ni modifiés). Ne recalculer que
  la catégorie modifiée (tout recalculer changeait les autres catégories), jamais de chmod / chown à
  travers un lien. Droits changés ailleurs (Ctrl+Z, terminal) : la page ouverte suit (`_reread_rights`, Gio.FileMonitor sur
  l'élément, jamais sur le réseau ; `_rereading` : montrer n'applique rien).
- Lots de métadonnées (`write_tags`, `write_photo_meta`) : renseigner `job.partial` avant la boucle
  pour que Ctrl+Z après interruption retrouve les versions déjà gardées ou les copies photo créées.
  Sinon il défait l’opération précédente (`undo_audit_cases.test_cancelled_metadata_stays_undoable`).
- Étiquettes audio (fonctionnalité `tag_editor`, idée de Tof, module Python `mutagen` → python3-mutagen en
  Recommends, `install.sh` le propose) : clic droit sur des fichiers audio → « Modifier les étiquettes… »
  (`ui/tag_dialog.py`, menu d'après le nom seulement), moteur `backend/tags.py` — MP3 / WAV / AIFF (ID3,
  enregistré en v2.3 : lu par les autoradios, Windows), FLAC / Ogg / Opus (commentaires Vorbis, pochette
  METADATA_BLOCK_PICTURE), M4A / M4B. Champs : titre, artiste, album, artiste de l'album, année, genre,
  commentaire, piste / total, disque / total, pochette (JPEG / PNG ; autre format converti en PNG). Plusieurs
  fichiers : champ commun affiché, sinon « (valeurs différentes) » et laissé tel quel ; seuls les champs
  modifiés sont écrits (valeurs multiples gardées), « Numéroter dans l'ordre des noms ». Écriture SÛRE : copie
  cachée (`fileops._tmp_name`), mutagen, fsync, `os.replace`, fsync du dossier — l'original n'est jamais
  réécrit sur place. Fil + progression (`write_tags`), entrée d'annulation « tags » (instantanés avant /
  après, pochette comprise : `_tag_steps`). Testé : `TagsTest` (6 formats faits par ffmpeg, relus par
  ffprobe), `etiquettes_audio` d'ui_smoke (menu, valeurs différentes, numérotation, Ctrl+Z, Rétablir).
  « Titres et pistes d'après les noms de fichiers » (`tags.from_filename` : « 03 - X », « 03. X », « 03 X »,
  « Artiste - 03 - X », « CD1-07 X » ; une année « 2004 - X » n'est pas une piste ; testé `TagsFromNameTest`).
  VIDÉOS (demande de Tof, même dialogue, fonctionnalité renommée « Étiquettes audio et vidéo ») : titre, année,
  genre, commentaire (`tags.VIDEO_FIELDS`) ; champs de musique et numérotation cachés (`TagDialog.video`).
  MP4 / M4V / MOV : mutagen comme les M4A (copie échangée, Ctrl+Z par l'original gardé), affiche = `covr`.
  MKV / WebM : `mkvpropedit` (mkvtoolnix, Recommends, proposé par install.sh) modifie l'EN-TÊTE sur place,
  instantané même pour 20 Go — titre du segment (`--edit info --set title=`), étiquettes globales DATE_RELEASED /
  GENRE / COMMENT réécrites dans le XML COMPLET tiré par `mkvextract` (`--tags all:` : celles des pistes gardées ;
  `--tags global:` aurait effacé les autres globales). mkvtoolnix lancé en LC_ALL=C.UTF-8 (en locale C, `mkvmerge
  -J` coupait les noms accentués : JSON illisible). Pas d'affiche pour les MKV (cachée). Sur place → la sauvegarde
  par lien dur suivrait la modification : Ctrl+Z remet les anciennes VALEURS (`tags.in_place`, `values_of` /
  `put_values` ; entrée « tags » avec ("values", {…}) au lieu d'un chemin, `_keep_steps` / `_release_backups`).
  Sans mkvtoolnix : ffmpeg recopie le film sans réencoder (`-map 0 -c copy -map_metadata 0`, pistes, chapitres,
  pièces jointes) sous un nom caché, puis échange (`_ffmpeg_rewrite`) — lent et il faut la place d'une copie, mais
  personne n'est bloqué. Lecture par ffprobe (étiquettes du FORMAT). Titre d'après le nom pour une vidéo :
  `tags.video_title` (repris de `library.clean_title` de Nausicaa : « Mon.Film.2019.1080p.x264.mkv » → « Mon Film
  (2019) »), jamais de numéro de piste. AVI et autres : non proposé (réécriture entière, étiquettes mal portées).
  Renommage multiple, balise « [Titre] » (`batchrename._probe_tags`) : titre du FICHIER seulement (avant : à
  défaut, celui d'une PISTE — « Français AC3 5.1 » dans un MKV) et titres de rippeurs écartés (`worthy_title`,
  règles de `media.tag_title` de Nausicaa). Testé : `VideoTagsTest`, `etiquettes_video` d'ui_smoke.
  F2 sur UN fichier (demande de Tof : la balise [Titre] n'était que dans le renommage multiple) : la boîte
  « Renommer » (`ask_name(title_of=)`) lit le titre de la vidéo / du morceau dans un fil (`batchrename.read_metadata`,
  mêmes filtres) et propose « Utiliser le titre : « X » » sous le champ (vrai bouton avec icône — plat, Tof ne le voyait qu'au survol —, extension gardée, « / »
  → « - ») ; rien si pas de titre digne ou si c'est déjà le nom. Testé : fin de `etiquettes_video`.
- Métadonnées des photos (fonctionnalité `photo_metadata`, gir GExiv2 0.10, ou 0.16 depuis Ubuntu 26.10 — mêmes fonctions —, en Recommends,
  la bibliothèque de Nautilus et Shotwell) : clic droit → « Métadonnées des photos… » (`ui/photo_meta_dialog.py`,
  `backend/photometa.py`) — ce que la photo révèle (position, lieu, appareil, n° de série, date, auteur), retirer
  la position (`try_delete_gps_info` + lieux en clair XMP / IPTC : ville, pays, LocationCreated…), tout retirer
  (`clear`, orientation remise sinon la photo se couche ; profil ICC gardé par exiv2), auteur / copyright /
  description (EXIF + XMP + IPTC), décaler l'heure (dates EXIF et XMP, forme gardée ; date seule : jours
  entiers — `timedelta(hours=-3).days` vaut -1). Seules les métadonnées sont réécrites : image identique au
  pixel près (testé, jpg / png / webp / tif), jamais ImageMagick `-strip` (réencodage). PyGObject perd le
  booléen de `try_get_gps_info` (0, 0 sans position) : présence d'après les étiquettes GPSLatitude /
  Longitude. Écriture sûre (copie cachée, fsync, échange) ; copies « nom (sans position).jpg » par `place_new`.
  Annuler : originaux gardés par lien dur dans ~/.cache/odysseus/photo-undo (copie si autre disque, 512 Mo
  au plus), avant ET après pour Rétablir (`_photo_steps`, `photometa.restore`), balayés au démarrage (> 1 j).
  Testé : `PhotoMetaTest`, `metadonnees_photos` d'ui_smoke.
- Propriétés d'une image / d'un fichier audio ou vidéo : ligne « Propriétés de l'image » / « Propriétés audio »
  / « vidéo » / « audio et vidéo » en bas, page à part (`PropertiesDialog._details_row`, lue dans un fil) =
  les extensions image-properties / audio-video-properties livrées avec Nautilus 46 (mêmes champs, même
  ordre, libellés repris de ses traductions fr / de). `backend/fileinfo.py`, sans dépendance de plus :
  GdkPixbuf (type, taille, quart de tour EXIF), EXIF / XMP maison (JPEG, TIFF / RAW, PNG eXIf / iTXt, WebP),
  ffprobe (noms de codecs de GStreamer pour les courants, « H.264 (High Profile) » ; pas de conteneur pour
  un MP3 / FLAC brut ; pochette « attached_pic » ignorée). « Moyenne globale » (mesure) distincte de
  « Moyenne » (qualité, « Medium »). Testé : `FileInfoTest` (EXIF + XMP construits par le test),
  `proprietes_image` d'ui_smoke.
- Favoris (fonctionnalité `starred`, COUPÉE par défaut — choix de Tof, activable dans les Préférences) = ceux de Nautilus 46 : MÊME base TinySPARQL privée
  (`$XDG_DATA_HOME/nautilus/tags`, ontologie /usr/share/nautilus/ontology — copie identique dans
  data/nautilus-ontology si Nautilus est absent), mêmes requêtes que nautilus-tag-manager.c
  (`nautilus:File` / `nautilus:starred`, sujets = URI GIO), `backend/starred.py` (gir Tsparql ou
  Tracker 3.0 ; validé par un utilisateur sur Zorin 18 et Debian 13, dépendance tirée par le paquet). Base relue quand ses fichiers changent (moniteur) : une étoile de Nautilus apparaît ;
  Nautilus, lui, ne relit qu'à son démarrage. Seulement dans le dossier personnel (pas lui-même).
  Barre latérale « Favoris » sous Récents (`starred:///`, déposer dessus = marquer), page `mode
  "starred"` (liste statique + colonne Emplacement, vide : « Aucun fichier favori »), colonne étoile
  en fin de ligne (`star`, sans titre, nautilus-star-cell.c : starred / non-starred-symbolic ; une Gtk.Image +
  GestureClick comme Nautilus, jamais un bouton : sa hauteur minimale du thème grossissait toutes les lignes), menu
  « Marquer comme favori » (absent de Nautilus 46, qui marque par l'étoile) / « Démarquer » + toast
  « Annuler ». Pas de raccourci : Ctrl+D = signet, comme Nautilus. Déplacements / renommages (y compris
  annuler, renommage multiple) : `starred.moved` dans `_follow_moves` / `_follow_rename`.
  Quand le lot renomme un dossier et son sous-dossier, chaque étoile suit uniquement la source
  la plus précise. Les destinations du lot sont déjà finales. Sinon une seconde étoile reste dans
  la base au nom ancien du sous-dossier et peut marquer un futur homonyme. Vérifier les URI en
  base, même celles des chemins absents (`StarredTest.test_star_nested_rename`). Testé :
  `StarredTest` (autre processus = Nautilus), étape `favoris` d'ui_smoke, vrai clic sur l'étoile
  (`star_steps` d'ui_mouse).
- « Colonnes visibles… » (menu des vues, `win.visible-columns`) = sélecteur de Nautilus 46
  (`ui/column_chooser.py`) : Nom en tête, poignée (glisser la ligne), interrupteur, menu « Déplacer vers le
  haut / bas » (pas « Monter » : déjà le libellé de « monter un disque », une seule traduction possible),
  changements appliqués tout de suite ; en bas « N'appliquer qu'au dossier actuel » → `backend/folder_columns.py`,
  MÊMES métadonnées que Nautilus (`metadata::nautilus-list-view-visible-columns` / `-column-order`, stringv ;
  ids name, size, type, date_modified, permissions, owner), nos colonnes inconnues de lui (durée) dans
  columns.json avec sa valeur du moment (il gagne s'il change) ; coupé = métadonnées retirées. Par défaut :
  settings `list_columns` (visibles) + `column_order`. `Pane.column_prefs` / `set_column_prefs` ;
  `views.column_sequence` (Compressé / Ratio des archives après Taille). En-tête glissé (ColumnView
  reorderable) : ordre enregistré (`ListView._save_column_order`, les colonnes cachées gardent leur place).
  Testé : `selecteur_colonnes` d'ui_smoke (aussi sous GVfs).
  « Déplacer vers le haut / bas » vient du menu « ⋯ » DE LA LIGNE : la liste est refaite en idle (`_move`, comme
  `_dropped`), sinon le menu encore ouvert était retiré (`GDK_IS_SURFACE`, issue ToFpon/Odysseus#83 ; vrai menu activé
  dans `points_faibles_83`).
- Tri propre à chaque dossier comme Nautilus 46 (`backend/folder_sort.py`) : mêmes métadonnées GVfs
  (`metadata::nautilus-icon-view-sort-by` = name / size / type / date_modified, `-sort-reversed` =
  "true" / "false") ; nos autres tris (durée, droits…) dans `sort.json` avec la valeur de Nautilus du
  moment (s'il la change, il gagne) — jamais dans son attribut, sa vue en liste resterait sans tri.
  Comparer aussi le sens du tri de Nautilus (`base_reverse`) même si la colonne reste identique.
  Sans ce champ (ancien fichier), comparer seulement la colonne jusqu’au prochain enregistrement.
  Voir `FolderSortTest.test_nautilus_reverses_same_column`.
  Un sort.json lisible peut contenir un tri incomplet (sans `reverse`, ouverture du dossier interrompue).
  Vérifier la clé et le booléen par dossier, sinon reprendre le tri de Nautilus ou les préférences
  sans écarter les autres entrées. Test `FolderSortTest.test_invalid_folder_sort`.
  Distant / corbeille / archive : session seulement. `Pane.sort_place` / `place_sort` /
  `_take_place_sort` (avant le chargement) ; un choix (menu, en-tête, menu du fond « Trier ») ne vaut que
  pour ce dossier, les panneaux qui l'affichent suivent (`folder_sort.listeners`). `settings` sort_key /
  sort_reverse = tri par défaut (Préférences), plus changé par les menus. Actions `win.sort-*` : état
  = tri du panneau actif (`MainWindow._sync_sort_actions`).
- Réglages rangés par CHEMIN (couleur, emblèmes, icône, tri, colonnes, vue) : ils suivent l'élément renommé ou
  déplacé, comme dans Nautilus (`backend/folder_prefs.py`). Nos renommages passent par renameat2 : GVfs n'en savait
  rien, un dossier coloré perdait sa couleur au F2 et un nouveau dossier à l'ancien nom en héritait. `moved` /
  `removed` appellent les fonctions que GIO appelle lui-même (`local_file_moved` de Gio.Vfs, contenu compris) depuis
  fileops et batchrename ; `settle` attend GVfs une fois par opération, jamais par élément ; `follow` (fil
  principal, dans `_follow_moves` / `_follow_rename` / F2) déplace les entrées de metadata / sort / columns /
  views.json. Fusion : la destination garde ses réglages. Tout nouveau code qui renomme un élément de l'utilisateur
  doit appeler `folder_prefs.moved`. Testé : `FolderPrefsFollowTest` (undo_audit_cases, vrai GVfs), `test_folder_view`.
- Colonne Nom sur les pages à colonne Emplacement (Favoris, Recherche, Corbeille ; issue ToFpon/Odysseus#50 de
  lauren7ino) : les 240 px d'Emplacement s'ajoutaient aux colonnes fixes, le nom n'avait que le reste (56 px dans une
  fenêtre de 900 px). `ListView._compute_fit` garde au nom `_name_min` (marque « copié » 3 + 10 px, icône, 200 px de
  texte) : Emplacement rétrécit d'abord (140 px au moins, largeur posée par nous jamais prise pour un réglage de
  l'utilisateur : `_loc_auto`), puis les colonnes facultatives s'effacent (`FIT_DROP_ORDER`), et reviennent quand la
  place revient. Testé : fin de `favoris` d'ui_smoke (900 et 700 px,
  échoue sur l'ancien code). Autres dossiers : voir la note suivante.
- Colonne Nom dans les dossiers ordinaires : elle rétrécit la première, mais garde 90 px de texte en plus de l'icône
  et des marges ; en dessous, la liste défile horizontalement sans masquer les autres colonnes. Le plancher est posé
  à chaque remplissage de cellule pour suivre aussi le zoom sans reconstruire la vue. Voir `nom_garde_sa_largeur`
  d'ui_smoke.
- Vue propre à chaque dossier (réglage `folder_view`, COUPÉ par défaut, Préférences → Affichage des dossiers ; même
  issue) : `backend/folder_view.py`, views.json (liste / grille seulement, 2000 dossiers au plus, écriture sûre, aucun
  appel système sur le dossier). Activé : changer de vue l'enregistre pour CE dossier sans toucher à la vue par défaut
  (`Pane.set_view_mode`) ; à l'ouverture (`Pane._take_place_view`, dans `_open_dir`) sa vue, sinon la vue par défaut ;
  jamais en vue en colonnes. Avec ce réglage, entrer en colonnes ne change pas la vue par défaut.
  Au retour par F9 ou le bouton, relire la vue du dossier atteint (`Pane.place_view`) avec `save=False`
  pour ne pas lui attribuer la vue du dossier de départ. Vue changée à l'ouverture (`_open_dir`) : l'ancienne vue
  reste affichée jusqu'à la fin de la lecture (le modèle garde l'ancien dossier ; montrée tout de suite, la nouvelle
  vue affichait un instant l'ANCIEN dossier en liste — retour de Tof). Si le défaut est Colonnes et le dossier sans
  choix, reprendre la vue précédente. Tests : `test_folder_view`, `vue_par_dossier`, `f9_vue_par_dossier` d'ui_smoke.
- Fenêtre d'archive (réglage `archive_window`, par défaut) = Archive Browser de Tof, pas une deuxième
  Odysseus : double-clic, « Parcourir l'archive », F7 → `actions_files.browse_archive_path` →
  `ui/archive_window.ArchiveWindow` (Adw.ApplicationWindow, une par archive). À gauche l'arbre de
  l'archive (Gtk.TreeListModel + TreeExpander, dossiers dépliés sur place, filtre = liste plate avec le
  chemin), à droite `FolderPanel` (↑, chemin, nouveau dossier — bouton, Ctrl+Maj+N, clic droit —,
  accueil, actualiser ; suivi par un moniteur, la sélection survit aux rafraîchissements ; dépôt sur un
  dossier de la liste ou dans le dossier affiché). `ask_name(…, parent=)` : question posée sur la
  fenêtre d'archive, pas sur la principale. « Tout extraire » / « Extraire la sélection » vers le
  dossier de droite. Copies et extractions passent par la fenêtre principale (`host_window` :
  `drop_files`, `_extract_one` → conflits, progression, mots de passe). Réglage coupé : archive dans le
  panneau, comme avant.
  Extraire depuis la fenêtre d'archive (demande de Tof) : TOUJOURS la question des copies (`overwrite="ask"`,
  `ExtractOptions.ask` = `_ask_conflict(c, parent=fenêtre d'archive)`) — avant, le réglage « Renommer » donnait
  « nom (2) » / « dossier (2) » sans rien demander. Moteur `archive._put` : dossier sur dossier = Fusionner
  (chaque conflit dedans demandé à son tour), sinon Remplacer (corbeille), Garder les deux, Ignorer, Annuler ;
  « Appliquer à tous » comme pour une copie. Branché dans `_merge_into`, `_extract_smart`
  (élément seul, et dossier « nom de l'archive » déjà là → « Fusionner ? » ; sous-dossier « toujours » y
  passe aussi) et `_put_chosen`. « Demander » est aussi un choix de « Fichiers déjà présents » (dialogue
  d'extraction, Préférences). Testé : `AskConflictExtractTest`, fin de `fenetre_archive` d'ui_smoke.
  Glisser hors d'une archive (fenêtre d'archive et panneau) : `ui/archive_drag.DragCache` — la sélection
  est extraite d'avance en fond (350 ms après la sélection, ≤ 4 Go) dans un cache `odysseus-drag-*` ; au
  début du glisser GTK veut les fichiers tout de suite (extraire à ce moment figeait la fenêtre). Pas prêt :
  extrait sur le moment jusqu'à 64 Mo, sinon message + préparation. Glisser en COPY seulement.
  Archive quittée : extractions jamais glissées retirées ; glissées gardées (Nautilus peut encore copier
  depuis elles) jusqu'à `archive.sweep_drag_caches` au démarrage (> 12 h). Testé dans ui_smoke
  (`fenetre_archive`) et par de vrais glisser (vers la fenêtre principale et vers un dossier du panneau
  de droite) dans `ui_mouse.py`.
- GTK 4.14 / Gtk.ColumnView : NE JAMAIS changer la visibilité d'une colonne d'une vue remplie (une
  cellule libérée reste dans la liste de la colonne → segfault à la suppression suivante d'une ligne,
  `gtk_column_view_column_queue_resize`). `ListView.update_columns` reconstruit la vue avec les
  bonnes colonnes. Symboles de libgtk-4 : `.ddeb` sur launchpad.net (même Build ID) + gdb.
- Gtk.GridView (GTK 4.14) : la case qui a le FOCUS clavier retirée (photo cliquée puis Suppr, ou supprimée par un
  autre programme), la grille retombe EN HAUT à la mise en page suivante (retour d'un utilisateur : 300 photos à
  trier ; Nautilus garde sa place ; la vue en liste, elle, ne saute pas). `Pane._keep_grid_place` : position notée
  pendant le signal (encore juste), remise si la grille a sauté, focus à la voisine (`scroll_to` FOCUS). PIÈGE : quand
  le signal arrive, GTK a déjà DÉTACHÉ la case retirée — le focus pointe dessus mais elle n'est plus dans la grille
  (`get_root()` vide) : tester aussi ce cas. Testé : `grille_garde_sa_place` d'ui_smoke (échoue sur l'ancien code).
- Annoter (`ui/annotate.py`, retour d'un utilisateur, même code repris dans Argos) : raccourcis en CAPTURE
  (Gtk.ShortcutController LOCAL + PropagationPhase.CAPTURE) — curseur dans « Épaisseur », la SpinButton prenait Ctrl+Z
  et le dessin n'était pas annulé ; le canevas prend le focus quand on dessine. Fermeture : une seule question
  (`_close_asked`), fenêtre détruite en idle après elle (« A window is shown after it has been destroyed » vu une fois).
  Enregistrement : jamais sous le vrai nom (PNG tronqué, JPEG supprimé par gdk-pixbuf si l'écriture échoue en route) :
  `images.write_safely` (copie cachée à côté de la cible réelle, droits de l'original, fsync, `Original` relevé à
  l'ouverture et revérifié, `os.replace`) ; « Enregistrer sous » un nom libre : `_rename_new`, jamais d'écrasement.
  Testé : `WriteSafelySafetyTest`, étape `annoter_ecriture_interrompue` d'ui_smoke (vraie erreur d'écriture,
  `RLIMIT_FSIZE`, dans un processus à part).
  Rattachée à l'application (`application=`) : fermer la fenêtre principale, ou Ctrl+Q, arrêtait Odysseus et emportait un dessin
  pas encore enregistré, sans question. Ctrl+Z ici = la dernière forme ; l'image d'avant revient par Ctrl+Z dans la fenêtre
  principale, et l'on peut réenregistrer d'ici ensuite (`_ours` : versions ouverte et enregistrées ici, reconnues à leur date).
- Ne jamais rebrancher une vue sur son modèle PENDANT un signal items-changed (GtkListItemManager
  est en plein traitement) : `Pane._on_items_changed` passe par `idle_add`.
- Panneau retiré (sortie du double panneau, onglet fermé) : `Pane.retire()` (réglages, presse-papiers,
  modèle débranché). « destroy » n'arrive pas tant que Python garde une référence.
- Gestionnaires des cellules : ne capturer ni la cellule ni le Gtk.ListItem dans une fermeture
  (`controller.get_widget()`, `widget._rec`).
- Menus contextuels (`common.popup_menu`) : un seul Gtk.PopoverMenu par widget, gardé et réutilisé,
  jamais détruit à la fermeture. Détruit après Échap (souris dessus), GTK 4.14 gardait une de ses
  entrées comme widget sous le pointeur et la mise en page suivante de la fenêtre plantait
  (`gtk_window_native_layout` → `gdk_surface_request_motion(NULL)`) ; testé dans `ui_mouse.py`.
  Menu ouvert à l'appui du clic droit (comme Nautilus) : l'ouvrir au relâchement laissait le glisser
  du clic droit lancer un lasso (GtkColumnListView) que GTK ne retirait plus. Clic droit maintenu puis
  relâché sur une entrée : « Broken accounting of active state » — bénin, bug de GTK 4.14 reproduit
  sans Odysseus.
  Menu long (archive : ~25 entrées) ouvert au milieu d'une fenêtre haute : GTK 4.14 le RACCOURCIT (barre de
  défilement) au lieu de le faire glisser pour qu'il tienne sur l'écran. ESSAYÉ ET RETIRÉ (décembre 2026, choix
  de Tof : « je préfère scroller ») : menu montré à l'opacité 0, ancre recalculée puis `present()` du menu déjà
  ouvert — parfait sous Xvfb + openbox, mais chez Tof (compositeur de Zorin, thème transparent) le menu replacé
  gardait une GRANDE zone vide, seules quelques entrées dessinées. Ne pas replacer un popover déjà affiché.
- Lasso et glisser (pull request ToFpon/Odysseus#2 de vorhey, première contribution extérieure, fusionnée) : un
  appui gauche sur une cellule coupe la sélection par rectangle (`_CellMixin._set_rubberband(False)`, GestureClick
  posé avec la DragSource dans `_attach_drag`), rétablie au relâchement, à « stopped », à la fin du glisser et à
  chaque `Pane.open` — comme Nautilus 46 (`rubberband_set_state`). Bug (lasso lancé avant le glisser) vu aussi par
  Tof, qui le croyait lié au glisser ; corrigé et VALIDÉ chez lui (2.1.1 : « nickel et précis », essais répétés). PAS
  reproduit sous Xvfb (vrais gestes xdotool, liste et grille) : seul un vrai bureau le montre. Vérifié ici : aucune
  régression du lasso parti du vide, ui_mouse et ui_smoke sans erreur.
- Jamais `GLib.idle_add(champ.grab_focus)` : grab_focus renvoie True, la source est rappelée sans fin,
  le texte est resélectionné en boucle (une seule lettre possible dans le champ) et le processeur
  tourne. `common.focus_later(widget)` ; un test interdit le motif. Toute fonction passée à
  `idle_add` / `timeout_add` doit renvoyer False (sauf répétition voulue).
- GSConnect (`backend/gsconnect.py`) : pas de lien vers nautilus-gsconnect.py ; on suit directement
  l'ObjectManager D-Bus de GSConnect (appareils en direct) et on envoie par l'action « shareFile »
  de l'appareil (`Gio.DBusActionGroup`). Testé avec `tests/fake_gsconnect.py` sous dbus-run-session.
  « Courriel… » : `backend/mail.compose_argv` — Thunderbird par défaut (deb, snap, Flatpak) : commande de
  son lanceur (codes %u et marqueurs @@ retirés) + `-compose attachment='uri,…'` (virgule / apostrophe
  encodées) ; sinon `xdg-email --attach …`. xdg-email ne reconnaît Thunderbird que si l'Exec commence par
  « thunderbird » : snap (`env BAMF… /snap/bin/thunderbird`) / Flatpak → `mailto:?attach=`, ignoré par
  Thunderbird, message sans pièce jointe (retour d'utilisateur). Testé : `MailTest`.
  Flatpak (Betterbird / Thunderbird de Flathub) : le bac à sable ne voit pas le fichier, message ouvert sans
  pièce jointe ni erreur (retour d'utilisateur, Betterbird) → chaque fichier passe par le portail de documents
  (`flatpak document-export --app=ID -r`, `mail.export_to_flatpak`), l'URI donnée est celle de
  /run/user/UID/doc/…. Testé : `MailFlatpakTest` (faux flatpak). Proton Mail (application de bureau) :
  n'accepte aucune pièce jointe venue d'une autre application (comme depuis Nautilus) — rien à faire.
- Programme exécutable au double-clic (retour d'un utilisateur : « comme dans Nautilus ») : un BINAIRE (ELF,
  AppImage ; `BINARY_TYPES`, PIE compris : application/x-pie-executable que GLib ne dit pas exécutable) avec
  le bit x est lancé directement, sans terminal, depuis son dossier (`launches_directly` → `launch_program`),
  comme Nautilus 46 ; un script texte exécutable s'ouvre dans l'éditeur (« Exécuter comme un programme » le
  lance dans un terminal). Programme sans extension (« octet-stream » d'après le nom) : 4 Ko lus au double-clic,
  disque local seulement (jamais sur le réseau depuis le fil principal) ; le menu, lui, reste sans accès
  disque (`can_run` accepte un type inconnu). Testé : `executer_comme_programme` d'ui_smoke.
- Application par défaut au double-clic : « doit accepter les URI » seulement si le fichier n'a pas de
  chemin local (`f.get_path() is None`, comme Nautilus) — un smb:// a son chemin FUSE ; avec
  `not is_native()`, TextMaker (%F) était écarté sur le NAS au profit de LibreOffice (%U).
- « Ajouter à la file d'Ithaca » / « … de Nausicaa » (fonctionnalités `ithaca_queue` / `nausicaa_queue`, demande de Tof,
  comme « Analyser avec Moly ») : clic droit sur de la musique (`playlist.is_audio`) / des vidéos (`media.is_video`), des
  dossiers (les deux), d'après les NOMS (aucun accès disque dans le menu), seulement si le programme est là (grisée
  sinon) ; `ActionsFiles.enqueue_in` lance `ithaca|nausicaa --enqueue CHEMIN…` : au bout de la file SANS couper ce qui
  joue, lecture du premier ajouté si rien ne joue, aucune liste de lecture écrite (options ajoutées dans Ithaca et
  corrigées dans Nausicaa en même temps). Testé : `ajouter_a_la_file` d'ui_smoke (faux lecteurs dans le PATH).
- « Analyser avec Moly » (fonctionnalité `moly_scan`, idée de l'utilisateur allemand, comme clamtk-gnome de Nautilus) :
  entrée du clic droit sur des fichiers / dossiers à chemin local, seulement si le programme `moly` est là (grisée
  sinon) ; `ActionsFiles.moly_scan` lance `moly CHEMIN…` (Moly : instance unique, l'analyse s'ouvre dans sa
  fenêtre). Testé : `analyser_avec_moly` d'ui_smoke (faux moly dans le PATH).
- Sommes de contrôle (fonctionnalité `checksums`) : `tools.expected_digest` lit l'empreinte collée
  (seule, avec le nom, format BSD, en groupes) ; `compare_digest` calcule en une lecture tous les
  algorithmes de cette longueur (64 : SHA-256, SHA3-256, BLAKE2s…). `verify_hash_file` renvoie des
  états (ok, mismatch, missing, unreadable) traduits par `checksum_dialog`.
  Liste venue de Windows : BOM UTF-8 / UTF-16 reconnus (la première ligne était ignorée sans rien dire : « tous
  intacts ») ; noms non UTF-8 en surrogateescape (`test_checksum_file_from_windows`).
- Installateur .deb : `pkexec env DEBIAN_FRONTEND=noninteractive apt-get install …` (`debpkg.install_command`),
  stdin fermé ; sans ça, debconf sans terminal affichait « unable to initialize frontend: Dialog /
  Readline… » (bénin mais inquiétant, reproduit avec apt-utils). Lignes d'avancement de dpkg
  (« (Lecture de la base… 45% ») écartées (`debpkg.is_progress_line`).
- RAR : le 7z d'Ubuntu / Debian n'a pas le décodeur RAR (licence) — la liste se lit, l'extraction des
  fichiers compressés dit « Unsupported Method » (les fichiers « stockés » passent : tester avec
  `rar a -m5`). Il vient de `7zip-rar` (multiverse ; Debian non-free) ou p7zip-rar ; 7zz et celui d'Arch l'ont déjà
  (`engine.rar_codec` le demande à `7z i`). Sans lui : message avec `sudo apt install 7zip-rar` (`raise_for_7z`),
  composant « RAR » (`lib:7zip-rar`), Recommends du paquet, suggéré par install.sh. Les extensions de
  Tof passaient par `unrar`.
  Ouvrir une archive (double-clic, « Ouvrir », chemin saisi) : `features.available("archives")`, jamais `enabled` —
  interrupteur actif mais 7-Zip absent, l'archive reste un fichier ordinaire (issue ToFpon/Odysseus#83).
- Commande d'installation montrée à l'utilisateur : toujours `features.install_line(*paquets)`, avec les noms d'Ubuntu ; sous Arch
  et Manjaro elle devient « sudo pacman -S … » (`ARCH_NAMES`, noms vérifiés un par un ; `PackagesHereTest`).
- `emblem-ok-symbolic` (la coche de « Terminé ») n'est plus dans Adwaita depuis GNOME 50 : la nôtre, dans data/icons, prend le relais.
  Fiche AppStream : `xml:lang` sur chaque `<li>`, jamais sur `<ul>` (refusé par les versions récentes).
- Ghostscript `pdfimage24` : `-sCompression=JPEG` en majuscules.
- `view-column-symbolic` n'existe pas dans Adwaita : `icons.first_icon` avec repli.
- Partage réseau (fonctionnalité `samba_share`, comme nautilus-share) : `backend/usershare.py` (`net usershare`
  add / delete / info ; droits « Everyone:R,<moi>:F » ou « Everyone:F » ; `guest_ok` seulement si testparm
  « usershare allow guests ») + `ui/share_dialog.py` (clic droit sur un dossier → « Options de partage… »,
  libellés de nautilus-share). Erreurs reconnues : pas dans le groupe `sambashare` (« do not have
  permission » / « Permission denied ») → commande usermod + reconnexion ; smbd arrêté (« smbd is not
  running ») → systemctl. Noms comparés sans casse (Samba remplaçait « test » par « Test »). Droits du
  dossier manquants (invité : r-x autres, écriture : w autres) ajoutés après accord, notés dans
  share-permissions.json, retirés à l'arrêt ou quand l'écriture est retirée. Emblème `emblem-shared`
  depuis le cache (`icons.shared_paths`), relu en fond au plus toutes les 10 s (`refresh_soon`, jamais
  pendant le dessin). Testé avec la vraie Samba du bac à sable (`apt install samba`, `smbd -D`) :
  `UsershareTest`, étape `partage_samba` d'ui_smoke ; l'accès depuis une autre machine n'est pas testable ici.
  Présence de Samba = `/usr/sbin/smbd` (`lib:smbd`), pas `net` seul : `net` vient de samba-common-bin,
  installé sur bien des Zorin sans le serveur (vu chez Tof : « Samba ✓ » alors qu'il n'est pas installé).
- Fonctionnalité dont un programme indispensable manque (`features.blocked`, hors `GRACEFUL`) :
  interrupteur grisé et éteint dans Préférences → Fonctionnalités (`dialogs._lock_switch` : seul le
  Gtk.Switch interne est insensible, la ligne « ⚠ Manquant … » reste lisible) ; testé dans ui_smoke
  (`fonction_bloquee`).
- Google Drive / OneDrive (GVfs, comptes en ligne de GNOME) : leur chemin FUSE n'a que des identifiants
  (« 0ALd6LEox2-EBUk9PVA », « GVfsSharedWithMe ») et chaque stat y interroge le service (chargement sans
  fin, retour d'utilisateur reproduit par Tof). Comme Nautilus, tout passe par GIO : `fsinfo.is_gio_only`
  (chemin) / `is_gio_only_uri` ; `Pane.open` convertit le chemin en google-drive://… (mode « remote »,
  `scan_gio`, vrais noms = standard::display-name) ; ligne de la barre latérale = URI de la racine ;
  éléments SANS `path` (`rec_from_info`), donc opérations par `gioops` (`current_dir()` vide → `_gio_dir`) ;
  copie : nom de la source = display-name (`gioops.source_name`), destination non locale créée par
  `get_child_for_display_name` (`child_named`). Titre / barre de chemin : `scanner.display_name` (cache
  rempli par les lectures, parents interrogés dans le fil) ; `location-changed` réémis à la fin de la
  lecture. Glisser : URI (`drag_paths`), dépôts par `common.drop_locations`.
  Copier, déplacer (captures de Tof, 2.9.13 : « L'autre panneau n'affiche pas un dossier », puis « Déplacer vers… » en erreur) :
  `FileActions.run_transfer` est le SEUL point d'entrée (boutons du double panneau, menu, coller, glisser), chemins ou URI, par
  `gioops` dès qu'il y a une URI ; `fsinfo.location(f)` / `by_uri` = chemin ou URI d'un élément ; `Pane.work_dir()` = où copier et
  créer dans un panneau, URI comprise (`current_dir()` : chemin local seulement).
  Élément créé par son titre : adresse « volatile », un raccourci vers son identifiant, pris pour un lien → depuis les contrôles de la
  2.9.13, l'original d'un déplacement vers Drive n'était JAMAIS retiré → `gioops._real` après chaque création (aucune requête). Tout
  est désigné par l'identifiant (`_under`), jamais par le titre : Drive accepte deux éléments du même titre côte à côte.
  Ctrl+Z / Ctrl+Maj+Z (avant : c'était l'opération D'AVANT qui était défaite, sans un mot) : les entrées ordinaires, avec des URI
  (`gioops.spot` = `Place` + son titre, que l'adresse ne dit pas) ; déplacements rejoués par `gioops.replay`, aiguillé par
  `_replay_moves` ; copie, création là-bas : suppression proposée (`_offer_delete`, pas de corbeille par GIO) ; déplacement resté
  incomplet : sa copie seule (`new_items`). Créer, renommer et annuler un renommage se font dans un fil (`_make_away`,
  `_rename_again`) : la fenêtre se figeait.
  Aucun OUTIL (archives, PDF, images, listes de lecture…) ne lit ni n'écrit sur Drive : par le chemin FUSE, un envoi refusé (espace
  plein) ne donne AUCUNE erreur — extraction « réussie », archive supprimée, fichiers vides là-bas (prouvé) ; et une archive ne
  gardait que les identifiants comme noms. `common.refuse_drive` dans les sélecteurs, entrées du menu masquées sans chemin local.
  `fsinfo.mount_point(URI)` = le service : un nom demandé à Google (`bounded`) rendait muets les dossiers du disque en attendant.
  Vieux nom, pas en UTF-8, par GIO : il arrêtait toute l'opération. Vers un NAS, tel quel, comme Nautilus (`child_named`) ; chez
  Google et OneDrive, dont les titres sont toujours en UTF-8, « caf�.txt » (`valid_name`), et Ctrl+Z rend le vrai (`test_old_name`).
  Testé : `test_drive`, `google_drive` d'ui_smoke, `GioOnlyTest` ; VALIDÉ chez Tof sur un vrai compte Google, avant la 2.9.14
  (« ça fonctionne parfaitement »).
  OneDrive (vrai gvfsd, faux serveur ; jamais essayé sur un vrai compte) : ses adresses portent de vrais noms. « Photo.jpg » et
  « photo.jpg » n'y font qu'un, et envoyer sous un nom pris REMPLACE sans un mot → `gioops._taken` (la liste du dossier, sans la casse),
  lu une fois par dossier, pour copier, déplacer, créer. Suppression refusée (fichier ouvert dans Word en ligne) : GVfs répond
  « supprimé » → `_check_gone`, et `_remove_copied` relit la source à la fin. Limites de GVfs 1.54, rien à faire d'ici : carnets OneNote
  invisibles (jeter leur dossier les emporte), plus de 250 Mo refusé, date de l'envoi, noms avec `" * : < > ? \ |` refusés et dits.
  `gioops.transfer` (`test_gio_transfer`) : un dossier déposé ou collé dans lui-même est refusé (`_where`, admin://
  compris) — copié dans son sous-dossier puis « l'original » supprimé, TOUT disparaissait ; coupé-collé au même endroit :
  rien. Déplacer par copie : mise sur disque, puis retrait des seuls éléments copiés (`_remove_copied`), jamais
  `delete_tree`. Copie coupée ou annulée : GIO laisse le fichier entamé sous son vrai nom → retiré.
  Copie par GIO (Drive → disque, retour de Tof : dossier de 70 petits fichiers, barre à 0 % jusqu'à la fin) :
  tout est recensé d'abord (`gioops._scan`, type et taille tirés de l'énumération : plus de requête par
  fichier, chacune était un aller-retour vers Google), puis copié avec une vraie progression (`_Progress` :
  octets + 256 Ko par fichier, « nom (12 / 70) », jamais en arrière). Marque « copié » / « coupé » à côté du nom : cherchée par `rec.path or rec.uri`
  (les éléments Drive n'ont que l'URI). Testé : `test_progress_single_folder`, `test_cancel_midway`.
- Lien cassé (cible absente) comme Nautilus : seul le `lstat` répond → `scanner.apply_stat` lui donne le
  type `inode/symlink` (`BROKEN_LINK`, celui de GIO), `Rec.is_broken_link`, libellé « Lien (brisé) »
  (`type_description`), icône des liens ; Propriétés : dates du lien, pas d'« Ouvrir avec » ; ouvert :
  question de Nautilus (`report_broken_link` : « Le lien … est cassé. Voulez-vous le mettre à la
  corbeille ? », sa cible dans le détail). Avant : il prenait le type de son nom (script Python, ouvrir
  avec File Roller…).
- Emblèmes comme Nautilus (lien, `emblem-readonly`, `emblem-unreadable`, puis Folder Color), à la suite
  après le nom en liste ; en grille, dans une colonne de 16 px à droite de l'icône comme Nautilus 46. Droits calculés depuis mode / uid / gid du `stat`
  (`icons._access`, aucun appel système par ligne). Cadenas seulement si le dossier parent est
  modifiable (dans / ou /usr : aucun cadenas, comme Nautilus) ; parent lu une fois par dossier
  (`_parent_writable`, cache de 5 s). Le bac à sable tourne en root (aucun
  emblème) : les tests posent `icons._ids = (1000, {1000})`.
- Corbeille comme Nautilus : colonne date = « Mis à la corbeille le » (`trash::deletion-date` → `trashed`,
  tri « date » dessus, par défaut les derniers d'abord : `Pane.place_sort`), « Emplacement d'origine »
  rempli depuis `trash::orig-path` (`scanner.trash_origin_label`, relatif au dossier personnel) — la
  colonne restait vide. Testé avec la vraie corbeille GVfs (`corbeille_colonnes` d'ui_smoke).
- Compteur à côté de « Corbeille » (réglage `sidebar_trash_count`, idée de Tof) : `Sidebar._setup_trash_row`,
  compté par nous (`trashwatch.expected_count`, toutes les corbeilles, pas GVfs), suivi par inotify sur les
  dossiers `files/` (aucune relecture périodique : un disque au repos le reste), recompté aussi après nos
  opérations et au montage d'un disque ; pastille aux couleurs d'accent du thème (`.trash-count`), icône
  pleine / vide comme Nautilus. `trashwatch.count_and_sync` : si GVfs annonce moins (trash::item-count),
  gvfsd-trash est relancé → le dash du bureau revoit les éléments des autres disques. Testé :
  `compteur_corbeille` d'ui_smoke, `TrashSyncTest`.
- Éjecter / démonter un support dont la corbeille n'est pas vide : question de Nautilus (« Souhaitez-vous
  vider la corbeille avant de démonter ? », Annuler / Ne pas vider la corbeille / Vider la corbeille),
  `Sidebar.eject` → `_ask_empty_trash` → `_do_eject`. Seule la corbeille de CE support est vidée
  (`trashwatch.empty_mount_trash` : .Trash-UID et .Trash/UID, contenu de files/ info/ expunged/, aucun
  lien suivi), par `_run` (progression, erreur → pas d'éjection). Idée d'un utilisateur (fork « Mira »).
  Testé : `MountTrashTest`, `ejecter_vider_corbeille` d'ui_smoke ; validé chez Tof avec une vraie clé (1.7.5).
  Retrait : vraie notification du bureau comme Nautilus (`sidebar.notify_unmount`, Gio.Notification, id
  « unmount ») — « Écriture des données sur X / Ne débranchez pas avant la fin » pendant le vidage du cache
  (signal `show-unmount-progress` du Gtk.MountOperation, bytes_left > 0), remplacée par « X peut être retiré
  en toute sécurité » ; échec : retirée. Sans bus / application non enregistrée : toast. Demandé par Tof (le
  toast passait inaperçu). Testé : `notification_retrait` d'ui_smoke (faux org.freedesktop.Notifications) ;
  validé chez Tof avec une vraie clé (1.8.2, Zorin 18), comme le sélecteur de colonnes.
- Corbeille / GVfs : au bout d'un moment, gvfsd-trash ne voit plus les `.Trash-1000` des autres disques
  (les fichiers y sont, trash:/// ne les montre plus ; `pkill gvfsd-trash` répare). `backend/trashwatch.py` :
  à chaque lecture de la corbeille, on compte nous-mêmes (éléments de `files/` ayant leur `.trashinfo`,
  disques réseau / FUSE exclus, et ceux dont GVfs ignore la corbeille exprès, `_ignored` : montés à une place du système,
  /srv ou /mnt lui-même ; comptés, il était relancé pour rien chaque minute) ; s'il en manque, `pkill -u UID -x gvfsd-trash`
  (une fois par minute au plus) puis relecture. GVfs corrigé → comptes égaux, rien ne se passe. `_last_restart` part de -inf, pas de 0.0 :
  `time.monotonic()` compte depuis le démarrage, une relance était refusée pendant la première minute (et
  `test_restart_throttled` échouait au hasard sur une machine fraîchement démarrée, vu chez Tof et ici). Le smoke test de la corbeille
  a besoin de GVfs : `dbus-run-session` + `/usr/libexec/gvfsd &` (sinon il est sauté).
- Boutons latéraux de la souris (8/9) : bug de GTK 4.14 (`gtkmain.c`, `handle_pointing_event`) — le
  verrou implicite du pointeur posé à l'appui n'est levé au relâchement que pour les boutons 1 à 5.
  Il reste accroché au widget visé (clic gauche suivant perdu, « Broken accounting of active state »
  quand la page change). Contournement dans `MainWindow._release_pointer_grab` : à l'appui, la
  fenêtre est rendue insensible puis sensible (GTK fait alors le ménage complet), puis navigation en
  `idle_add`. Événements lus par `Gtk.EventControllerLegacy` + `get_current_event()` (le paramètre
  `event` vaut None en Python). Test avec de vrais clics : `tests/ui_mouse.py` (xdotool).
- Deux boutons de la souris appuyés ensemble (gauche tenu, puis droit) : sous Wayland (Mutter), un menu
  ouvert pendant que le gauche est tenu reste bloqué (Échap et clics sans effet), dans Fichiers aussi.
  `MainWindow._on_mouse_nav` (moteur Wayland seulement) annule l'appui gauche (`_release_pointer_grab`)
  et avale l'appui droit et son relâchement ; le relâchement gauche reste transmis (l'avaler casse le
  clic gauche suivant). Pas reproductible sous X11, donc pas de test xdotool. Voir `MainWindow._on_mouse_nav`.
- Terminal (`ui/actions_files.py`, `find_terminal` / `terminal_open_argv` / `terminal_command`) :
  priorité au réglage d'Odysseus, puis à celui du bureau actif selon `XDG_CURRENT_DESKTOP` (GSettings
  sous GNOME / Zorin / Cinnamon / MATE, `kdeglobals` sous KDE Plasma), puis `$TERMINAL`, avant
  `x-terminal-emulator` et `TERMINALS` ; cherche aussi dans `~/.local/bin` (souvent hors `PATH` depuis
  un `.desktop`). Dossier de travail passé explicitement aux terminaux à instance unique
  (`--working-directory=…`, `--directory=…`, `--workdir`, `start --cwd`), y compris derrière un lien
  direct d'alternative Debian (`realpath`), mais jamais pour `*.wrapper` (`gnome-terminal.wrapper`
  traduit `-e` de type xterm et ignore `--` / `--working-directory=`). Testé : `tests/test_terminal.py`.
  Pull request ToFpon/Odysseus#13 de Boccolarg (deuxième contribution extérieure, fusionnée après correction du
  wrapper). Ubuntu remplace le défaut GSettings `gnome-terminal` par `x-terminal-emulator` (générique, ignoré) :
  un terminal choisi par `update-alternatives` reste respecté. VALIDÉ chez Tof (Zorin 18, terminal d'origine) :
  ouvert dans le bon dossier, terminal déjà ouvert compris ; « Exécuter comme un programme » (script, Ren'Py).
  GSettings : `get_string("exec")` donne déjà la valeur brute. Laisser les guillemets à `_split_cmd`,
  sinon un profil final comme `--profile "Travail perso"` est coupé en deux et un chemin d’exécutable
  entre guillemets contenant une espace peut faire choisir un autre terminal (`tests/test_terminal.py`).
- « Nouveau dossier contenant la sélection ({0} éléments) » comme Nautilus 46 (`win.new-folder-with-selection`
  en tête du menu contextuel dès 2 éléments sélectionnés dans un dossier modifiable `fs` / `remote`, sans
  raccourci clavier par défaut) : préfixe commun ≥ 4 caractères proposé (`common_folder_name`), création par
  `fileops.make_folder` puis déplacement par `fileops.transfer(..., move=True)` (dossier vide retiré si
  annulation ou échec avant tout déplacement), et une seule entrée d'annulation `"folder-selection"` dont
  `Ctrl+Z` ramène les éléments et ne retire le dossier créé que s'il est vide (`os.rmdir`), avec `Ctrl+Maj+Z`
  symétrique (`tests/test_folder_selection.py`).
  Pull request ToFpon/Odysseus#28 de Boccolarg (libellés vérifiés sur les traductions de Nautilus d'Ubuntu 24.04).
  VALIDÉ chez Tof (2.5.7 : « super bien, fonctionne parfaitement »).
  Pour Ctrl+Z et Ctrl+Maj+Z, le dossier créé est une `Place` (`fileops.check_folder`), reconnu même passé par un autre
  disque (avant, inode noté à part : `test_group_that_went_to_another_disk`). Si Ctrl+Z a retiré le dossier, Ctrl+Maj+Z
  exige un nom libre (dernier champ de l'entrée faux). Si le dossier est resté, seul celui-ci peut être réutilisé.
  Vérifier avant les déplacements et le nettoyage, sans se fier au seul nom du dossier
  (`test_group_replaced_before_undo_or_redo`). Le contrôle et le déplacement ne sont pas atomiques.
- Panneau d'aperçu `F4` (`ui/preview.py`) : sélecteur de page `< 1 / N >` sous les PDF multipages
  (`attach_pdf_stepper`, repli sur `pdf.page_count` sans Poppler, cache borné des pages déjà rendues et
  au plus un rendu en arrière-plan à la fois pour que les clics rapides sautent directement à la page
  demandée) ; métadonnées des documents OOXML (`.docx`, `.pptx`, `.xlsx`…) et OpenDocument (`.odt`,
  `.odp`, `.ods`, `.odg`…) extraites par `office_metadata` (pages / diapositives / feuilles, titre,
  auteur, sujet) avec décompression bornée (`_CappedReader`) et rejet des déclarations `<!ENTITY` contre
  les bombes ZIP / XML (`tests/test_preview_docs.py`).
- Miniatures des documents OOXML / ODF et entrées `/usr/share/thumbnailers` (`backend/thumbnails.py`,
  `ui/icons.py`, `ui/preview.py`) : extraction prioritaire de la miniature intégrée (`Thumbnails/thumbnail.png`,
  `docProps/thumbnail.*`, `mergedimage.png`) avec taille décompressée et dimensions en pixels plafonnées
  contre les bombes ZIP / PNG, puis exécution des `.thumbnailer` système isolés dans `bwrap` comme
  `libgnome-desktop` (`--unshare-all` sans réseau, `--clearenv`, système en lecture seule, seul le fichier
  cible monté en `--ro-bind` dans `/tmp`, délai de 15 s, jamais sur le fil principal ni sur un montage
  réseau `fsinfo.is_network`), résultats écrits dans `~/.cache/thumbnails` et échecs dans `fail/odysseus-1.0`
  sans empoisonner `fail/` si un fichier change en cours de lecture ou si `bwrap` est indisponible
  (`tests/test_system_thumbnails.py`).
  Après lecture par `_office_or_system`, recontrôler le chemin demandé avec `_local_regular_target(path)`.
  Un lien (ou un dossier parent lié) peut viser un autre document alors que la première cible est
  intacte. La clé du cache dépend du chemin demandé et la date à la seconde peut être identique.
  Si la cible change, abandonner le résultat sans écrire de miniature ni marquer un échec
  (`SystemThumbnailsTest.test_thumbnail_link_retargeted_during_read`).
- Vue en colonnes (`ui/columns.py`) : clic du milieu (`Gtk.GestureClick(button=2)`) sur un dossier (colonne
  active ou parente, lien vers un dossier compris) → signal `open-in-tab` comme dans la liste et la grille, sans
  modifier la chaîne ni la sélection courantes ; un onglet en colonnes ouvert en arrière-plan diffère son
  défilement horizontal (`_pending_scroll`) jusqu'à son premier affichage (`colonnes_clic_milieu` d'ui_smoke,
  `columns_middle_click_steps` d'ui_mouse). Sélection multiple dans chaque colonne par `Selection` (ensemble de
  bits, réduction différée au simple clic pour que le double-clic ouvre toute la sélection, clic gauche dans le
  vide = désélectionner, clic droit sur une sélection multiple conservé) ; une colonne enfant ne s'ouvre que
  lorsqu'un seul dossier est sélectionné ; `Ctrl+A`, `Ctrl+Maj+A` et l'inversion agissent sur la colonne active
  (`colonnes_selection_multiple` d'ui_smoke, `columns_multi_select_steps` d'ui_mouse).
  Ctrl+H republie les lignes de chaque colonne. Garder la restauration des sélections silencieuse
  (`_quiet`) pendant cette opération, sinon un parent reprend le focus et tronque les colonnes à droite.
  Signaler ensuite la sélection active, car les fichiers redevenus cachés en sortent.
  Test `colonnes_fichiers_caches` d'ui_smoke.
  Le filtre par nom utilise la même restauration silencieuse (`MillerView._refilter`). Si une sélection
  multiple se réduit à un dossier seul dans la dernière colonne, le désélectionner pour que le prochain
  clic puisse l’ouvrir. La saisie seule ne doit pas changer de dossier (`colonnes_filtre_selection`).
  Lors d’une mise à jour groupée dans un dossier parent, `DirModel._publish_diff` peut rétablir la
  sélection du dossier déjà affiché à droite. Dans `MillerView.column_selected`, vérifier le chemin
  de la colonne suivante avant de tronquer la chaîne, sinon la surveillance fait remonter l’utilisateur
  et perdre sa sélection. Test `colonnes_surveillance_parent` d’ui_smoke.
  Quand des éléments sélectionnés quittent le dossier, la surveillance passe par `_publish_diff`
  pour les lots et par `_remove_rec` pour les départs isolés. Dans les deux cas, les colonnes utilisent
  `MillerColumn.preserve_selection` comme pour le filtrage. Un dossier resté seul doit attendre le clic,
  un fichier reste sélectionné et l’indicateur suit. Voir `colonnes_deplacement_selection` d’ui_smoke.
  F5 en colonnes : chaque modèle relit son propre chemin avec `keep_selection=True`. Reprendre les
  éléments encore présents lors de la publication, sous `selection_update`. Ne pas figer le choix du
  parent au départ dans `_pending_select` ni celui de la colonne dans le panneau masqué : une sélection
  faite pendant la lecture doit rester prioritaire (`colonnes_actualisation` d’ui_smoke).
  Glisser-déposer en colonnes : `Gtk.DragSource` et `Gtk.DropTarget` + `common.SpringLoad` (`dnd_hover_open`)
  sur chaque ligne de dossier (sans capturer la cellule ni le `Gtk.ListItem`) et `Gtk.DropTarget` sur chaque
  `MillerColumn` (`.miller-column.drop-hover`) ; glisser un élément non sélectionné depuis une colonne parente
  garde sa sélection pour ne pas refermer les colonnes à droite, et un dossier ne peut être déposé ni sur
  lui-même ni dans une de ses sous-colonnes (`colonnes_glisser_deposer` d'ui_smoke, `columns_dnd_steps` d'ui_mouse).
  Tri en colonnes : chaque `MillerColumn` suit le tri de son propre dossier (`folder_sort`, sinon le défaut des
  Préférences, « duration » retombant sur « name ») ; le menu « Trier » agit sur `active_column` et affiche son
  état (`Pane.current_sort`), et changer le tri passe par `preserve_selection` (`DirModel.resort` / `_update_rec`
  sous `selection_update`) pour conserver la sélection de chaque colonne sans fermer les colonnes à droite
  (`colonnes_tri` d'ui_smoke, `columns_sort_steps` d'ui_mouse).
  Frappe (`type_ahead`) et aperçu rapide Sushi en colonnes : `Pane._ta_select`, `Pane.move_selection` et
  `Pane.scroll_to` agissent sur `active_column` (`MillerColumn.scroll_to` avec `FOCUS`), changer de colonne active
  annule la frappe en cours, et tomber sur un dossier avec `↑` / `↓` dans Sushi ouvre sa sous-colonne à droite sans
  déplacer `active_column` (`colonnes_frappe_apercu` d'ui_smoke, `columns_type_ahead_steps` d'ui_mouse).
  `Pane.scroll_to(rang, modèle)` : toujours dire de QUEL modèle est le rang. En colonnes, `self.model` est caché et garde
  souvent un autre dossier : coller « f40.txt » faisait sauter la colonne active sur « s40.txt » (même étape).
  F5 en liste et grille : utiliser aussi `keep_selection=True`. Mémoriser les noms affichés avant
  la lecture rétablissait une sélection abandonnée et sélectionnait tous les homonymes GIO. Garder
  la génération de cette lecture uniquement pour défiler vers la première ligne encore sélectionnée.
  Test `actualisation_selection` d’ui_smoke avec deux URI distinctes affichées « Photo.jpg ».
