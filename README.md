# Odysseus

**A fast GTK4 / libadwaita file manager for Linux, with the look of Nautilus and the power of its extensions built in.**
**Gestionnaire de fichiers GTK4 / libadwaita rapide, au look de Nautilus, avec ses extensions intégrées.**

[English](#english) · [Français](#français)

![File browser / Navigateur de fichiers](docs/captures/accueil.png)

| Dual panel / Double panneau | Column view / Vue en colonnes | Grid / Grille |
|---|---|---|
| ![Dual panel](docs/captures/double-panneau.png) | ![Columns](docs/captures/colonnes.png) | ![Grid](docs/captures/grille.png) |

| Archive browser / Archive ouverte | PDF watermark / Filigrane PDF | Other locations / Autres emplacements |
|---|---|---|
| ![Archive](docs/captures/archive.png) | ![Watermark](docs/captures/filigrane.png) | ![Other locations](docs/captures/autres-emplacements.png) |

| Batch rename / Renommage multiple | Image tools / Outils image | Properties / Propriétés |
|---|---|---|
| ![Batch rename](docs/captures/renommage.png) | ![Image tools](docs/captures/outils-image.png) | ![Properties](docs/captures/proprietes.png) |

| This PC / Ce PC | Features / Fonctionnalités | Dark mode / Mode sombre |
|---|---|---|
| ![This PC](docs/captures/ce-pc.png) | ![Features](docs/captures/fonctionnalites.png) | ![Dark](docs/captures/sombre.png) |

---

## English

Odysseus is a file manager that looks and behaves like GNOME Files (Nautilus) and natively includes every feature of the [nautilus-extensions](https://github.com/ToFpon/nautilus-extensions) collection. Each feature can be turned off in **Preferences → Features**, without restarting. The external programs they use (7-Zip, qpdf, FFmpeg…) are listed in **Preferences → Components**, with the command that installs the missing ones. It follows your desktop's GTK4 theme (Adwaita, light/dark, accent color, or a theme installed in `~/.config/gtk-4.0/`).

### Speed

Huge folders open almost instantly: a folder of **100,000 files is displayed in about one second**.

- the folder is read with `os.scandir` in a background thread; names appear first, sizes and dates follow;
- the views use a virtual list model: row objects are only created for the rows on screen;
- metadata reads (`stat`) of all panels and columns are serialized through a single lock, which avoids the Python GIL “convoy” effect that made two panels ten times slower than one;
- only the visible view (list, grid or columns) is attached to the model;
- thumbnails and folder sizes are computed in a LIFO worker pool: what you are looking at comes first.
- network shares (NAS over SMB, SFTP, FTP…) are read in one go like Nautilus does, not file by file: a folder that took over a minute on slow Wi-Fi opens in a second or two, and a share that stops answering never freezes the window. Google Drive and OneDrive (GNOME Online Accounts) show their real names, not their internal identifiers.

### Features

#### Views (from Dual Panel, Column Browser, Preview Panel…)
- **List** (compact 35 px rows like Nautilus, optional columns: size, type, date, permissions, owner, duration), **grid** (64 to 256 px) and **columns** (Miller columns, resizable, ← / → between columns). Ctrl+1 / 2 / 3, Ctrl+plus / minus / 0 or Ctrl+mouse wheel.
- **Dual panel** (F3): two locations side by side, F6 / Shift+F6 copy or move to the other panel, Ctrl+Tab switches panels.
- **Preview panel** (F4): images, videos, PDF pages, text, detailed information.
- **Each folder keeps its own sort order** (menu, column header or right-click → Sort), shared with Nautilus; the default one is set in Preferences.
- **Thumbnails** shared with Nautilus (freedesktop cache).
- Hidden files dimmed (icon only or icon and name), cut items dimmed until pasted, a colored bar in front of copied items.
- **Folder colors and emblems**, compatible with Folder Color.
- **Duration column** for audio and video files (ffprobe, cached).
- File types detected like Nautilus: when the name is not enough (`.bashrc`, `script.sh.bak`…), the start of the file is read. The view follows files replaced in the background (a finished download gets its real icon).
- The status bar at the bottom fades out under the pointer, and lists keep some room below the last item, like Nautilus.

#### Files
- Tabs, history, breadcrumb path bar with Tab completion (a mounted disk starts the path, like Nautilus), bookmarks shared with GTK, Recent (shown or hidden with GNOME's file history setting), Trash (restore, empty), Network, devices with the same eject rules as Nautilus (no eject button for fstab and internal disks).
- **Type to jump to a file** (optional, Preferences → General): typing the start of a name selects the file without filtering the list, like Nemo or Thunar; by default, typing starts a search, like Nautilus.
- **This PC** (optional, Preferences → General → Sidebar): for those coming from Windows, your folders and all your drives on one page, with a usage bar and the free space of each drive. The Desktop entry of the sidebar is optional too.
- **Batch rename** (F2 on several items), the Nautilus 46 dialog: a template with tags (original name, numbering 1, 01, 001, date taken, camera, artist, album, track…) or find and replace, live preview with the changes highlighted, conflicts shown before anything is renamed, one Ctrl+Z to undo it all.
- **Quick Look** with the space bar, like Nautilus: GNOME's previewer (Sushi) shows the selected file, and the arrow keys move through the folder.
- **Properties** laid out like Nautilus 46: size under the name, free space, dates, a custom folder icon (seen by Nautilus too), permissions on their own page, with “Change Permissions for Enclosed Files…”. Photos, music and videos get Nautilus's extra pages: **Image Properties** (type, size, camera, exposure, aperture, ISO, focal length, software, keywords, author, date taken, GPS coordinates) and **Audio / Video Properties** (duration, container, title, artist, album, year, dimensions, codecs, bit rates, frame rate, sample rate, channels).
- Copy / move with conflict dialog (skip, rename, merge, replace, apply to all), **progress window** for long operations, undo (Ctrl+Z), drag and drop, clipboard compatible with Nautilus.
- **Archives** (F7): browse 50+ formats like folders, extract here, extract to, compress (7-Zip). Double-clicking an archive opens it in a small window, like the Archive Browser extension: the archive tree on the left (folders unfold in place, filter by name), a folder on the right; drag anything out of it to any folder — that one, Odysseus, Nautilus or the desktop — or extract everything or the selection there.
- **Content search** (F8): search and replace text in files with ripgrep or grep, with preview and backups. Recursive file name search.
- Open in text editor, open terminal here (Ctrl+Alt+T), **run executable scripts** in a terminal that stays open, like Nautilus.
- **Starred files**, shared with Nautilus: click the star at the end of a row (or right-click → Star) and find them under Starred in the sidebar. Same stars as Nautilus, in both directions; they follow renamed and moved items. Off by default: turn it on in Preferences → Features.
- **Network sharing** (Samba, like nautilus-share): right-click a folder → Sharing Options… to share it on the local network, read-only or writable, with optional guest access; shared folders get an emblem.
- **Send by email** (your default mail client, files attached) and **send to your phone** with GSConnect: connected devices appear live in the context menu.
- Several archives extracted at once: one notification at the end, not one per archive.
- **Checksums**: right-click a file → “Checksums and Comparison…” opens a separate window that computes MD5, SHA-1, SHA-256 and SHA-512 in a single read (each one copyable); paste the checksum published on the download page (alone or with the file name) and the verdict shows at once: green, red, or grey while computing. Right-click a `.sha256` / `.md5` / `.sfv` / `SHA256SUMS` file to verify every file it lists.

#### Desktop integration
- Odysseus is D-Bus activatable, like Nautilus: the dock, `gio open` or a script started outside the session (udev rule, USB notification…) open it with the session's environment, even when it is closed.
- Optional `org.freedesktop.FileManager1` service: “Show in folder” from Firefox, Thunderbird and other applications opens Odysseus, even when it is closed. Turned off, Nautilus gets these requests back, without restarting.

#### Your files come first
Every destructive operation is tested on throwaway trees, next to a “precious” folder that must never change: on Samba and NFS shares and on FAT, exFAT and NTFS keys, with Ubuntu's own kernel; with booby-trapped archives; and while another program changes the same files.
- **Replacing a file never loses it**: your old file stays put until the new one is completely copied. If something goes wrong halfway (disk full, USB key pulled out, power cut), you still have your old file — never half of one.
- **A move only removes what was copied**: skipped, failed or cancelled items stay at the source, between disks too.
- **A question stands for what it shows**: if the file changes while “Replace?” is open, you are asked again; “Apply to all” only covers items like the one shown.
- **Shared NAS understood**: a file that someone saves from another PC while you copy, replace or delete is noticed, not overwritten. A NAS that is off or asleep does not freeze the window, even behind a symbolic link.
- **USB keys understood**: FAT, exFAT, NTFS — forbidden characters cleaned, case clashes renamed, files over 4 GB refused before writing. “Done” means written on the key itself: pulled out the next second, it has everything.
- **A NAS that loses power does not take your files with it**: it keeps what it has just received in memory for a while. Odysseus has it written to its disk before removing your originals; a NAS opened from the sidebar cannot be asked that, so the originals wait in the trash for two minutes, and leave it on their own once the copies are confirmed.
- **A lying key gets caught**: fake USB keys (sold as 64 GB, holding 8) and worn-out ones answer “written” and keep nothing. What you move there is read back from the key itself before a single original is removed; one difference, and they all stay. A plain copy, an archive or a rotated photo gets a half-second check.
- **Nothing left behind, hidden**: an operation cut short (power cut, key pulled out, closed session) is tidied up at the next start: the unfinished piece goes to the trash, a complete file gets its name back.
- **Nothing is overwritten silently**: archives, PDF outputs, backups get “name (2)”.
- **Trapped archives defused**: `../` paths, absolute paths and links pointing outside never escape the destination folder.
- **Undo that doesn't bite**: undo and redo never overwrite a file created in the meantime. The tools can be undone too: archives, PDF, images, text replaced in files, annotations, permissions.
- **Batch rename without casualties**: names swapped in chains or cycles go through a hidden name, an existing file is never overwritten, an item that fails keeps its name.

#### PDF (rewritten and improved)
- **Compress** with Ghostscript: real page-by-page progress, before/after sizes, original kept if smaller.
- **Merge** in any order, with page ranges per file (`1-3,7,10-`).
- **Watermark**: vector text or image, nine positions or tiled, opacity, angle, pages, live preview, optional flattening so the watermark cannot be removed.
- **Pages**: extract, delete, rotate or split pages, with thumbnails.

#### Media and system
- **Video to audio**: MP3, M4A, OGG, OPUS, FLAC, WAV.
- **Audio tags**: right-click audio files → Edit Tags… — title, artist, album, album artist, year, genre, comment, track and disc numbers, cover art (choose, drop or remove an image). Several files at once: shared values are shown, different ones are left alone, only what you change is written; “Number in name order” numbers a whole album, and titles and track numbers can be filled in from the file names (“03 - Monospace.mp3”). MP3, FLAC, Ogg, Opus, M4A, WAV, AIFF. Files are never rewritten in place (a crash cannot damage a track), and Ctrl+Z puts the old tags back.
- **Photo metadata**: right-click photos → Photo Metadata… shows what they reveal (GPS position, place, camera, serial number, date, author) and **removes the location** — or every piece of metadata, keeping the orientation — without re-encoding the picture (pixel-identical). Also edits author, copyright and description, and shifts the time taken (wrong camera clock, another time zone). Replace the originals (Ctrl+Z brings them back) or create copies. JPEG, PNG, WebP, TIFF.
- **Playlists**: right-click tracks or music folders → Playlist → create an .m3u (natural order, relative paths, titles and durations), then add tracks from other folders — or from search results — to build a medley.
- **Ithaca and Nausicaa**: right-click tracks or music folders → “Add to Ithaca's playlist”, videos → “Add to Nausicaa's playlist” (shown only when the player is installed): they join the end of the player's queue without interrupting what is playing, and no playlist file is created.
- **Image tools** (from nautilus-image-converter, plus conversion): resize, rotate, convert to JPEG, PNG, WebP, TIFF, BMP or GIF — combined in one pass (phone HEIC photos → 1920 px JPEG). New images get a suffix, or replace the originals safely.
- **Image annotation**: arrows, frames, text, highlighter, freehand.
- **.deb installer** with dependency check and live log (pkexec).

Duplicates in the original extensions were merged: Archive Browser + Extract Here, Hidden Dim icon/all (now an option), the extensions manager (now Preferences → Features), Progress Mirror (now the progress window).

### Installation

Ubuntu 24.04, 26.04 and 26.10 / Zorin OS 18, from the PPA (updates come with the system's). Works under X11 and Wayland.

```sh
sudo add-apt-repository ppa:nourpon/odysseus
sudo apt update && sudo apt install odysseus
```

Other Debian-based distributions (Debian 13, PCLinuxOS Debian…): download `odysseus_<version>_all.deb` from the [Releases page](https://github.com/ToFpon/Odysseus/releases), then `sudo apt install ./odysseus_<version>_all.deb` (dependencies come with it).

Arch Linux and Manjaro: add this at the end of `/etc/pacman.conf`, updates then come with the system's:

```ini
[odysseus]
SigLevel = Optional TrustAll
Server = https://github.com/ToFpon/Odysseus/releases/latest/download
```

```sh
sudo pacman -Syu odysseus-file-manager
```

Or, without adding anything, download `odysseus-file-manager-<version>-1-any.pkg.tar.zst` from the [Releases page](https://github.com/ToFpon/Odysseus/releases), then `sudo pacman -U ./odysseus-file-manager-<version>-1-any.pkg.tar.zst`. The package only brings what Odysseus cannot do without: **Preferences → Components** lists the rest (PDF, video, images…), with the command that installs it. Every version is tried on an up-to-date Arch, with GNOME and Wayland.

To make Odysseus the default file manager, turn on **Preferences → General → Default file manager**: folders opened from the desktop, the dock and other applications, and “Show in folder” (Firefox, downloads…) then open Odysseus; turn it off and Nautilus takes over again. For folders, it does the same as:

```sh
xdg-mime default io.github.odysseus.Odysseus.desktop inode/directory
```

> ⚠️ **Before removing the package** (`sudo apt remove odysseus`, `sudo pacman -Rs odysseus-file-manager`), turn **Default file manager** off first. A package cannot clean your home folder: the small file that makes Odysseus answer “Show in folder” would stay behind, and “Show in folder” (Firefox, the dock…) would do nothing until it is removed. Already removed? Run:
>
> ```sh
> rm ~/.local/share/dbus-1/services/org.freedesktop.FileManager1.service
> xdg-mime default org.gnome.Nautilus.desktop inode/directory
> ```
>
> (`./install.sh --uninstall` cleans this up by itself.)

Or by hand, from the sources (Debian 13 reported working this way too, with GNOME). Requirements: Python 3.10+, PyGObject, GTK ≥ 4.14, libadwaita ≥ 1.5. Every other program is optional: a feature whose tool is missing tells you which package to install.

```sh
# Debian / Ubuntu 24.04+ / Zorin OS 18
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1
# optional
sudo apt install 7zip lbzip2 pigz ghostscript qpdf python3-pypdf ffmpeg ffmpegthumbnailer ripgrep gir1.2-poppler-0.18 python3-mutagen gir1.2-gexiv2-0.10
```

```sh
wget https://github.com/ToFpon/Odysseus/archive/refs/heads/main.tar.gz -O odysseus.tar.gz
tar -xzf odysseus.tar.gz && cd Odysseus-main
./install.sh              # installs into ~/.local (no sudo)
./install.sh --default    # same, and makes Odysseus the default file manager
./install.sh --uninstall
./install.sh --help       # these options
```

To try it without installing: `./bin/odysseus`.

#### Command line

```sh
odysseus [FOLDERS…]       # open folders (one tab each)
odysseus --new-window     # new window
odysseus --dual A B       # dual panel with A on the left and B on the right
odysseus --search-content FOLDER
```

### Languages

French (source), English, German, Brazilian Portuguese and European Portuguese. Odysseus uses the first supported language in `LANGUAGE`. You can also choose a language in Preferences.

### Architecture

- `odysseus/backend/`: no GTK — folder scanning (`scanner.py`), file operations, trash, bookmarks, thumbnails, folder colors, archives (7-Zip), PDF, content search, media, .deb.
- `odysseus/ui/`: virtual model and selection (`model.py`), list/grid views, Miller columns, panes, workspace (dual panel), window, sidebar, path bar, dialogs.
- `odysseus/features.py`: the list of features, their required tools and their on/off state.

### Tests

```sh
python3 -m unittest discover -s tests       # back end, destructive operations, trapped archives
xvfb-run -a python3 tests/ui_smoke.py       # interface
xvfb-run -a -s "-screen 0 1600x1000x24" python3 tests/ui_mouse.py   # real clicks (xdotool)
```

### Contributing

Bug reports, translations and pull requests are welcome. One rule for new features: improvements to something
Odysseus already does, using what the system provides (for example thumbnails from the installed thumbnailers,
like Nautilus), are welcome. Features that would make Odysseus depend on an outside service or third-party
program it has to keep track of (sync clients, version control status…) will be politely declined: Odysseus
already has plenty of options, and it should stay simple.

### License

GPL-3.0-or-later.

---

## Français

Odysseus est un gestionnaire de fichiers qui ressemble à Fichiers (Nautilus) et se comporte comme lui, en intégrant nativement toutes les fonctionnalités des extensions [nautilus-extensions](https://github.com/ToFpon/nautilus-extensions). Chacune se désactive dans **Préférences → Fonctionnalités**, sans redémarrer. Les programmes externes qu'elles utilisent (7-Zip, qpdf, FFmpeg…) sont listés dans **Préférences → Composants**, avec la commande qui installe ceux qui manquent. Il suit le thème GTK4 du bureau (Adwaita, clair/sombre, couleur d'accentuation ou thème installé dans `~/.config/gtk-4.0/`).

### Rapidité

Les très gros dossiers s'ouvrent quasi instantanément : un dossier de **100 000 fichiers s'affiche en une seconde environ**.

- le dossier est lu avec `os.scandir` dans un fil d'exécution séparé ; les noms s'affichent d'abord, tailles et dates suivent ;
- les vues reposent sur un modèle de liste virtuel : les objets ne sont créés que pour les lignes à l'écran ;
- les lectures de métadonnées (`stat`) de tous les panneaux et colonnes passent par un verrou unique, ce qui évite l'effet « convoi » du GIL Python qui rendait deux panneaux dix fois plus lents qu'un seul ;
- seule la vue visible (liste, grille ou colonnes) est branchée sur le modèle ;
- miniatures et tailles de dossiers sont calculées par une file LIFO : ce que tu regardes passe en premier.
- les partages réseau (NAS en SMB, SFTP, FTP…) sont lus d'un coup comme dans Nautilus, pas fichier par fichier : un dossier qui prenait plus d'une minute en Wi-Fi lent s'ouvre en une ou deux secondes, et un partage qui ne répond plus ne fige jamais la fenêtre. Google Drive et OneDrive (comptes en ligne de GNOME) affichent leurs vrais noms, pas leurs identifiants internes.

### Fonctionnalités

#### Affichage (Dual Panel, Column Browser, Preview Panel…)
- **Liste** (lignes compactes de 35 px comme Nautilus, colonnes facultatives : taille, type, date, permissions, propriétaire, durée), **grille** (64 à 256 px) et **colonnes** (colonnes de Miller redimensionnables, ← / → d'une colonne à l'autre). Ctrl+1 / 2 / 3, Ctrl+plus / moins / 0 ou Ctrl+molette.
- **Double panneau** (F3) : deux emplacements côte à côte, F6 / Maj+F6 pour copier ou déplacer vers l'autre panneau, Ctrl+Tab pour changer de panneau.
- **Panneau d'aperçu** (F4) : images, vidéos, pages PDF, textes, informations détaillées.
- **Chaque dossier garde son propre tri** (menu, en-tête de colonne ou clic droit → Trier), partagé avec Nautilus ; le tri par défaut se règle dans les Préférences.
- **Miniatures** partagées avec Nautilus (cache freedesktop).
- Fichiers cachés estompés (icône seule ou icône et nom), éléments coupés estompés jusqu'au collage, barre colorée devant les éléments copiés.
- **Couleurs et emblèmes de dossiers**, compatibles avec Folder Color.
- **Colonne Durée** des fichiers audio et vidéo (ffprobe, avec cache).
- Types de fichiers reconnus comme dans Nautilus : quand le nom ne suffit pas (`.bashrc`, `script.sh.bak`…), le début du fichier est lu. La vue suit les fichiers remplacés en arrière-plan (un téléchargement terminé prend sa vraie icône).
- La barre d'information du bas s'efface sous le pointeur, et les listes gardent de la place sous le dernier élément, comme dans Nautilus.

#### Fichiers
- Onglets, historique, fil d'Ariane avec complétion par Tab (un disque monté commence le chemin, comme dans Nautilus), signets partagés avec GTK, Récents (affichés ou non selon l'historique des fichiers de GNOME), Corbeille (restaurer, vider), Réseau, périphériques avec les mêmes règles d'éjection que Nautilus (jamais de bouton d'éjection pour les disques fstab et internes).
- **Taper pour aller au fichier** (en option, Préférences → Général) : taper le début d'un nom sélectionne le fichier sans filtrer la liste, comme dans Nemo ou Thunar ; par défaut, taper lance la recherche, comme dans Nautilus.
- **Ce PC** (en option, Préférences → Général → Barre latérale) : pour ceux qui viennent de Windows, tes dossiers et tous tes disques sur une seule page, avec une barre d'occupation et l'espace libre de chacun. Il montre aussi les emplacements réseau et la connexion à un serveur : « Autres emplacements » quitte alors la barre latérale (il revient si l'option est coupée). Le Bureau de la barre latérale est lui aussi en option.
- **Renommage multiple** (F2 sur plusieurs éléments), le dialogue de Nautilus 46 : modèle avec balises (nom d'origine, numérotation 1, 01, 001, date de prise de vue, appareil photo, artiste, album, piste…) ou rechercher / remplacer, aperçu en direct avec les changements surlignés, conflits signalés avant de renommer quoi que ce soit, un seul Ctrl+Z pour tout annuler.
- **Aperçu rapide** avec la barre d'espace, comme dans Nautilus : l'aperçu de GNOME (Sushi) montre le fichier sélectionné, et les flèches font défiler le dossier.
- **Propriétés** disposées comme dans Nautilus 46 : taille sous le nom, espace libre, dates, icône de dossier personnalisée (vue aussi par Nautilus), permissions sur une page à part, avec « Changer les permissions des fichiers inclus… ». Photos, musique et vidéos ont les pages en plus de Nautilus : **Propriétés de l'image** (type, taille, appareil photo, temps de pose, ouverture, ISO, focale, logiciel, mots-clés, auteur, date de prise de vue, coordonnées GPS) et **Propriétés audio / vidéo** (durée, conteneur, titre, artiste, album, année, dimensions, codecs, débits, cadence, échantillonnage, canaux).
- Copie / déplacement avec gestion des conflits (ignorer, renommer, fusionner, remplacer, appliquer à tous), **fenêtre de progression** pour les opérations longues, annulation (Ctrl+Z), glisser-déposer, presse-papiers compatible avec Nautilus.
- **Archives** (F7) : parcourir plus de 50 formats comme des dossiers, extraire ici, extraire vers, compresser (7-Zip). Un double-clic sur une archive l'ouvre dans une petite fenêtre, comme l'extension Archive Browser : l'arborescence de l'archive à gauche (dossiers dépliés sur place, filtre par nom), un dossier à droite ; n'importe quel élément se glisse vers n'importe quel dossier — celui-là, Odysseus, Nautilus ou le bureau — ou tout / la sélection s'y extrait.
- **Recherche dans le contenu** (F8) : rechercher et remplacer du texte dans les fichiers avec ripgrep ou grep, avec aperçu et sauvegardes. Recherche récursive par nom.
- Ouvrir avec l'éditeur de texte, terminal ici (Ctrl+Alt+T), **exécuter les scripts exécutables** dans un terminal qui reste ouvert, comme dans Nautilus.
- **Favoris**, partagés avec Nautilus : un clic sur l'étoile en fin de ligne (ou clic droit → Marquer comme favori), et ils se retrouvent dans Favoris, dans la barre latérale. Mêmes favoris que Nautilus, dans les deux sens ; ils suivent les éléments renommés ou déplacés. Désactivés par défaut : à activer dans Préférences → Fonctionnalités.
- **Partage réseau** (Samba, comme nautilus-share) : clic droit sur un dossier → Options de partage… pour le partager sur le réseau local, en lecture seule ou en écriture, avec accès invité facultatif ; les dossiers partagés portent un emblème.
- **Envoyer par courriel** (logiciel de courriel par défaut, fichiers joints) et **envoyer vers ton téléphone** avec GSConnect : les appareils connectés apparaissent en direct dans le menu contextuel.
- Plusieurs archives extraites d'un coup : une seule notification à la fin, pas une par archive.
- **Sommes de contrôle** : clic droit sur un fichier → « Empreintes et comparaison… » ouvre une fenêtre à part qui calcule MD5, SHA-1, SHA-256 et SHA-512 en une seule lecture (chacune copiable) ; colle l'empreinte publiée sur la page de téléchargement (seule ou avec le nom du fichier) et le verdict s'affiche aussitôt : pastille verte, rouge, ou grise pendant le calcul. Clic droit sur un fichier `.sha256` / `.md5` / `.sfv` / `SHA256SUMS` pour vérifier tous les fichiers qu'il liste.

#### Intégration au bureau
- Odysseus se lance par D-Bus, comme Nautilus : le dock, `gio open` ou un script lancé hors de la session (règle udev, notification USB…) l'ouvrent avec l'environnement de la session, même quand il est fermé.
- Service `org.freedesktop.FileManager1` facultatif : « Afficher dans le dossier » depuis Firefox, Thunderbird et les autres applications ouvre Odysseus, même fermé. Option coupée, Nautilus reprend ces demandes, sans redémarrage.

#### Tes fichiers d'abord
Chaque opération destructrice est testée sur des arborescences jetables, à côté d'un dossier « précieux » qui ne doit jamais changer : sur des partages Samba et NFS et des clés FAT, exFAT et NTFS, avec le noyau d'Ubuntu ; avec des archives piégées ; et pendant qu'un autre programme change les mêmes fichiers.
- **Remplacer un fichier ne le fait jamais perdre** : l'ancien reste en place tant que le nouveau n'est pas entièrement copié. Si quelque chose tourne mal en cours de route (disque plein, clé USB arrachée, coupure de courant), tu as toujours ton ancien fichier — jamais un fichier à moitié copié.
- **Un déplacement ne supprime que ce qui a été copié** : les éléments ignorés, en échec ou annulés restent à la source, entre deux disques aussi.
- **Une question ne vaut que pour ce qu'elle montre** : si le fichier change pendant que « Remplacer ? » est ouverte, elle est posée de nouveau ; « Appliquer à tous » ne vaut que pour des éléments pareils à celui montré.
- **NAS partagés compris** : un fichier que quelqu'un enregistre depuis un autre PC pendant que tu copies, remplaces ou supprimes est vu, pas écrasé. Un NAS éteint ou endormi ne fige pas la fenêtre, même derrière un raccourci.
- **Clés USB comprises** : FAT, exFAT, NTFS — caractères interdits nettoyés, conflits de casse renommés, fichiers de plus de 4 Go refusés avant d'écrire. « Terminé » veut dire écrit sur la clé elle-même : retirée la seconde d'après, elle a tout.
- **Un NAS qui perd le courant n'emporte pas tes fichiers** : il garde un moment en mémoire ce qu'il vient de recevoir. Odysseus le lui fait écrire sur son disque avant de retirer tes originaux ; à un NAS ouvert par la barre latérale, rien ne sait le demander : les originaux attendent deux minutes à la corbeille, et en sortent tout seuls une fois les copies confirmées.
- **Une clé qui ment est démasquée** : les fausses clés USB (vendues 64 Go, qui en tiennent 8) et celles en fin de vie répondent « écrit » et ne gardent rien. Ce que tu y déplaces est relu sur la clé elle-même avant qu'un seul original soit retiré ; une différence, et ils restent tous. Une simple copie, une archive, une photo pivotée : une demi-seconde de contrôle.
- **Rien d'oublié, rien de caché** : une opération coupée net (courant, clé arrachée, session fermée) est rangée au démarrage suivant : le morceau inachevé va à la corbeille, un fichier complet retrouve son nom.
- **Rien n'est écrasé en silence** : archives, PDF produits, sauvegardes reçoivent « nom (2) ».
- **Archives piégées désamorcées** : chemins `../`, chemins absolus et liens vers l'extérieur ne sortent jamais du dossier de destination.
- **Annuler sans risque** : annuler et rétablir n'écrasent jamais un fichier créé entre-temps. Les outils s'annulent aussi : archives, PDF, images, texte remplacé dans des fichiers, annotations, permissions.
- **Renommage multiple sans dégâts** : les noms échangés en chaîne ou en boucle passent par un nom caché, un fichier existant n'est jamais écrasé, un élément en erreur garde son nom.

#### PDF (réécrits et améliorés)
- **Compresser** avec Ghostscript : vraie progression page par page, tailles avant / après, original conservé s'il est plus petit.
- **Fusionner** dans l'ordre voulu, avec des plages de pages par fichier (`1-3,7,10-`).
- **Filigrane** : texte vectoriel ou image, neuf positions ou mosaïque, opacité, angle, pages, aperçu en direct, aplatissement facultatif pour qu'il ne puisse pas être retiré.
- **Pages** : extraire, supprimer, faire pivoter ou éclater les pages, avec miniatures.

#### Multimédia et système
- **Vidéo vers audio** : MP3, M4A, OGG, OPUS, FLAC, WAV.
- **Étiquettes audio** : clic droit sur des fichiers audio → Modifier les étiquettes… — titre, artiste, album, artiste de l'album, année, genre, commentaire, numéros de piste et de disque, pochette (choisie, glissée ou retirée). Plusieurs fichiers d'un coup : les valeurs communes s'affichent, celles qui diffèrent restent telles quelles, seul ce que tu modifies est écrit ; « Numéroter dans l'ordre des noms » numérote un album entier, et titres et numéros de piste se remplissent d'après les noms de fichiers (« 03 - Monospace.mp3 »). MP3, FLAC, Ogg, Opus, M4A, WAV, AIFF. Un fichier n'est jamais réécrit sur place (un plantage ne peut pas abîmer un morceau), et Ctrl+Z remet les anciennes étiquettes.
- **Métadonnées des photos** : clic droit sur des photos → Métadonnées des photos… montre ce qu'elles révèlent (position GPS, lieu, appareil, numéro de série, date, auteur) et **retire la position** — ou toutes les métadonnées, orientation gardée — sans réencoder l'image (identique au pixel près). Modifie aussi auteur, copyright et description, et décale l'heure de prise de vue (horloge de l'appareil, autre fuseau). Remplacer les originaux (Ctrl+Z les remet) ou créer des copies. JPEG, PNG, WebP, TIFF.
- **Listes de lecture** : clic droit sur des morceaux ou des dossiers de musique → Liste de lecture → créer un .m3u (ordre naturel, chemins relatifs, titres et durées), puis y ajouter des morceaux d'autres dossiers — ou des résultats d'une recherche — pour faire un medley.
- **Ithaca et Nausicaa** : clic droit sur des morceaux ou des dossiers de musique → « Ajouter à la file d'Ithaca », sur des vidéos → « Ajouter à la file de Nausicaa » (seulement si le lecteur est installé) : ils vont au bout de la file du lecteur sans couper ce qui joue, sans créer de liste de lecture.
- **Outils image** (repris de nautilus-image-converter, plus la conversion) : redimensionner, pivoter, convertir en JPEG, PNG, WebP, TIFF, BMP ou GIF — combinables en une passe (photos HEIC du téléphone → JPEG de 1920 px). Les nouvelles images reçoivent un suffixe, ou remplacent les originaux sans risque.
- **Annotation d'images** : flèches, cadres, texte, surligneur, main levée.
- **Installateur .deb** avec contrôle des dépendances et journal en direct (pkexec).

Les doublons des extensions d'origine ont été fusionnés : Archive Browser + Extract Here, Hidden Dim icon/all (devenu une option), le gestionnaire d'extensions (devenu Préférences → Fonctionnalités), Progress Mirror (devenu la fenêtre de progression).

### Installation

Ubuntu 24.04, 26.04 et 26.10 / Zorin OS 18, depuis le PPA (les mises à jour arrivent avec celles du système). Fonctionne sous X11 et Wayland.

```sh
sudo add-apt-repository ppa:nourpon/odysseus
sudo apt update && sudo apt install odysseus
```

Autres distributions basées sur Debian (Debian 13, PCLinuxOS Debian…) : téléchargez `odysseus_<version>_all.deb` sur la [page Releases](https://github.com/ToFpon/Odysseus/releases), puis `sudo apt install ./odysseus_<version>_all.deb` (les dépendances suivent).

Arch Linux et Manjaro : ajoutez ceci à la fin de `/etc/pacman.conf`, les mises à jour arrivent alors avec celles du système :

```ini
[odysseus]
SigLevel = Optional TrustAll
Server = https://github.com/ToFpon/Odysseus/releases/latest/download
```

```sh
sudo pacman -Syu odysseus-file-manager
```

Ou, sans rien ajouter, téléchargez `odysseus-file-manager-<version>-1-any.pkg.tar.zst` sur la [page Releases](https://github.com/ToFpon/Odysseus/releases), puis `sudo pacman -U ./odysseus-file-manager-<version>-1-any.pkg.tar.zst`. Le paquet n'apporte que l'indispensable : **Préférences → Composants** donne la liste du reste (PDF, vidéo, images…), avec la commande qui l'installe. Chaque version est essayée sur un Arch à jour, avec GNOME et Wayland.

Pour faire d'Odysseus le gestionnaire de fichiers par défaut, activez **Préférences → Général → Gestionnaire de fichiers par défaut** : les dossiers ouverts depuis le bureau, le dock et les autres applications, et « Afficher dans le dossier » (Firefox, téléchargements…) ouvrent alors Odysseus ; coupé, Nautilus reprend la main. Pour les dossiers, c'est l'équivalent de :

```sh
xdg-mime default io.github.odysseus.Odysseus.desktop inode/directory
```

> ⚠️ **Avant de désinstaller le paquet** (`sudo apt remove odysseus`, `sudo pacman -Rs odysseus-file-manager`), coupez d'abord **Gestionnaire de fichiers par défaut**. Un paquet ne peut pas faire le ménage dans votre dossier personnel : le petit fichier qui fait répondre Odysseus à « Afficher dans le dossier » resterait, et « Afficher dans le dossier » (Firefox, le dock…) ne ferait plus rien tant qu'il est là. Déjà désinstallé ? Lancez :
>
> ```sh
> rm ~/.local/share/dbus-1/services/org.freedesktop.FileManager1.service
> xdg-mime default org.gnome.Nautilus.desktop inode/directory
> ```
>
> (`./install.sh --uninstall`, lui, fait ce ménage tout seul.)

Ou à la main, depuis les sources (Debian 13 signalé fonctionnel ainsi aussi, avec GNOME). Prérequis : Python 3.10+, PyGObject, GTK ≥ 4.14, libadwaita ≥ 1.5. Tous les autres programmes sont facultatifs : une fonctionnalité dont l'outil manque indique le paquet à installer.

```sh
# Debian / Ubuntu 24.04+ / Zorin OS 18
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1
# facultatif
sudo apt install 7zip lbzip2 pigz ghostscript qpdf python3-pypdf ffmpeg ffmpegthumbnailer ripgrep gir1.2-poppler-0.18 python3-mutagen gir1.2-gexiv2-0.10
```

```sh
wget https://github.com/ToFpon/Odysseus/archive/refs/heads/main.tar.gz -O odysseus.tar.gz
tar -xzf odysseus.tar.gz && cd Odysseus-main
./install.sh              # installe dans ~/.local (sans sudo)
./install.sh --default    # idem, et fait d'Odysseus le gestionnaire de fichiers par défaut
./install.sh --uninstall
./install.sh --help       # ces options
```

Pour essayer sans installer : `./bin/odysseus`.

#### Ligne de commande

```sh
odysseus [DOSSIERS…]      # ouvrir des dossiers (un onglet chacun)
odysseus --new-window     # nouvelle fenêtre
odysseus --dual A B       # double panneau, A à gauche et B à droite
odysseus --search-content DOSSIER
```

### Langues

Français (langue source), anglais, allemand, portugais du Brésil et portugais du Portugal. Odysseus utilise la première langue disponible dans la liste `LANGUAGE`. Vous pouvez aussi choisir la langue dans les Préférences.

### Architecture

- `odysseus/backend/` : sans GTK — lecture des dossiers (`scanner.py`), opérations sur les fichiers, corbeille, signets, miniatures, couleurs de dossiers, archives (7-Zip), PDF, recherche dans le contenu, multimédia, .deb.
- `odysseus/ui/` : modèle virtuel et sélection (`model.py`), vues liste/grille, colonnes de Miller, panneaux, espace de travail (double panneau), fenêtre, barre latérale, fil d'Ariane, dialogues.
- `odysseus/features.py` : la liste des fonctionnalités, leurs outils nécessaires et leur état activé / désactivé.

### Tests

```sh
python3 -m unittest discover -s tests       # moteur, opérations destructrices, archives piégées
xvfb-run -a python3 tests/ui_smoke.py       # interface
xvfb-run -a -s "-screen 0 1600x1000x24" python3 tests/ui_mouse.py   # vrais clics (xdotool)
```

### Contribuer

Les signalements de bugs, les traductions et les pull requests sont les bienvenus. Une règle pour les nouvelles
fonctions : ce qui améliore une fonction déjà présente avec ce que fournit le système (par exemple les miniatures
par les générateurs installés, comme Nautilus) est bienvenu. Ce qui ferait dépendre Odysseus d'un service ou d'un
logiciel tiers à suivre en continu (clients de synchronisation, état d'un gestionnaire de versions…) sera refusé
poliment : Odysseus a déjà beaucoup d'options et doit rester simple.

### Licence

GPL-3.0-or-later.
