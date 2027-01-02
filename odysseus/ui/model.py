"""Modèle de liste « virtuel » des vues de fichiers.

Implémente Gio.ListModel en Python au-dessus d'une simple liste d'enregistrements (Rec).
GTK ne demande que les éléments affichés : un objet GObject n'est fabriqué que pour ces
lignes-là (environ 200 sur 100 000), ce qui rend l'ouverture des dossiers très peuplés
quasi instantanée. Tri, filtre et fichiers cachés sont gérés ici, à vitesse C (list.sort).
"""

from __future__ import annotations

import bisect
import contextlib
import os
import threading
import traceback
import unicodedata
from typing import Optional

from gi.repository import Gio, GLib, GObject, Gtk

from ..backend import fsinfo, scanner
from ..backend.scanner import Rec
from ..settings import settings

_NET_CHANGES = threading.Lock()      # changements d'un dossier réseau lus dans un fil, un lot à la fois

# En dessous de ce nombre d'éléments, tailles et dates sont lues avant le premier affichage.
STAT_INLINE = 4000


class Entry(GObject.Object):
    """Objet présenté à GTK pour une ligne affichée ; « changed » rafraîchit ses cellules."""
    __gtype_name__ = "OdysseusEntry"
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, rec: Rec):
        super().__init__()
        self.rec = rec


class _Rev:
    """Inverse l'ordre d'une clé (insertion par dichotomie en ordre décroissant)."""
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k


def fold(text: str) -> str:
    """Minuscules sans accents : « Été » trouve « ete »."""
    t = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in t if not unicodedata.combining(c))


def query_words(text: str) -> tuple:
    """Recherche comme Nautilus (nautilus_query_matches_string) : le texte est coupé en mots,
    « fol sy » trouve « kfoldersync.svg » et « folder-symbolic.svg »."""
    return tuple(fold(text).split())


def matches(words: tuple, folded_name: str) -> bool:
    """Chaque mot dans le nom (déjà passé par fold), dans n'importe quel ordre."""
    return all(w in folded_name for w in words)


class DirModel(GObject.Object, Gio.ListModel):
    __gtype_name__ = "OdysseusDirModel"
    __gsignals__ = {
        # state : "loading", "ready", "error"
        "state": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "reset": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "gone": (GObject.SignalFlags.RUN_FIRST, None, ()),     # le dossier affiché a disparu
    }

    def __init__(self):
        super().__init__()
        self.all: list[Rec] = []         # trié, cachés compris
        self.items: list[Rec] = []       # visible, dans l'ordre affiché
        self.location: Optional[str] = None   # chemin local ou URI
        self.static = False              # archive, recherche : pas de surveillance
        self.filter_text = ""
        self._filter_words: tuple = ()
        self.show_hidden = settings["show_hidden"]
        self.sort_key = settings["sort_key"]
        self.sort_reverse = settings["sort_reverse"]
        self.folders_first = settings["folders_first"]
        self.selection: Optional[Gtk.MultiSelection] = None
        # En colonnes, restaurer la sélection après surveillance ne doit pas ouvrir un dossier.
        self.selection_update = contextlib.nullcontext
        self.error: Optional[str] = None
        self.error_code = None
        self.loading = False
        self._gen = 0
        self._cancel = threading.Event()
        self._monitor = None
        self._monitor_after_load = False
        self._pending: dict = {}
        self._pending_id = 0
        self._resort_id = 0             # valeurs arrivées (taille, durée) : retri regroupé
        self._resort_key = ""
        self._quiet_again = False       # relecture demandée pendant une autre : faite à sa fin
        self._quiet_scan = False        # relecture silencieuse en cours (_rescan_quiet)
        self._quiet_seq = 0             # relectures GIO : la plus récente gagne
        self._index: Optional[dict] = None

    # -- Gio.ListModel -----------------------------------------------------
    def do_get_item_type(self):
        return Entry.__gtype__

    def do_get_n_items(self):
        return len(self.items)

    def do_get_item(self, i):
        if 0 <= i < len(self.items):
            r = self.items[i]
            if r.obj is None:
                r.obj = Entry(r)
            return r.obj
        return None

    # -- accès -------------------------------------------------------------
    def rec_at(self, i: int) -> Optional[Rec]:
        return self.items[i] if 0 <= i < len(self.items) else None

    def index_of(self, rec: Rec) -> int:
        if self._index is None:
            self._index = {id(r): i for i, r in enumerate(self.items)}
        return self._index.get(id(rec), -1)

    def find_name(self, name: str) -> int:
        for i, r in enumerate(self.items):
            if r.name == name:
                return i
        return -1

    def notify_rec(self, rec: Rec):
        """Une donnée paresseuse est arrivée (miniature, durée…) : rafraîchir la ligne."""
        if rec.obj is not None:
            rec.obj.emit("changed")

    def refresh_rows(self):
        for r in self.items:
            if r.obj is not None:
                r.obj.emit("changed")

    # -- chargement --------------------------------------------------------
    def cancel(self):
        self._gen += 1
        if self._resort_id:
            GLib.source_remove(self._resort_id)
            self._resort_id = 0
        self._quiet_scan = False
        self._quiet_again = False       # autre dossier : la demande ne le concerne pas
        self._cancel.set()
        self._cancel = threading.Event()
        self._stop_monitor()

    def load(self, location: str, *, keep_selection: bool = False):
        """Charge un dossier (chemin local ou URI GIO) dans un fil d'exécution."""
        self.cancel()
        self._keep_selection = keep_selection
        self.static = False
        self.location = location
        self.error = None
        self.error_code = None
        self.loading = True
        gen, cancel = self._gen, self._cancel
        local = not _is_uri(location)
        network = local and fsinfo.is_network(location)

        def work():
            # GIO (réseau, corbeille, admin://) se lit en C sans le verrou de l'interpréteur : pas de
            # convoi possible, et un serveur lent ne doit pas faire attendre les dossiers locaux
            # disque réseau (chemin local) : pas de tour non plus, un serveur mort le garderait
            with (scanner.scan_slot() if local and not network else contextlib.nullcontext()):
                if cancel.is_set():
                    return
                try:
                    uri = scanner.gvfs_uri(location) if network else None
                    if uri:
                        # partage GVfs (smb…) : lu par GIO, chemins FUSE gardés (scanner.scan_gvfs)
                        recs = scanner.scan_gvfs(location, uri, cancel)
                        GLib.idle_add(self._loaded, gen, recs, None, True)
                    elif local:
                        recs = scanner.scan_local(location, cancel, with_stat=False)
                        if len(recs) <= STAT_INLINE or self.sort_key != "name":
                            scanner.stat_all(recs, cancel)
                            GLib.idle_add(self._loaded, gen, recs, None, True)
                        else:
                            # très gros dossier : les noms d'abord, tailles et dates ensuite
                            GLib.idle_add(self._loaded, gen, recs, None, False)
                            scanner.stat_all(recs, cancel)
                            GLib.idle_add(self._stats_done, gen)
                    else:
                        recs = scanner.scan_gio(Gio.File.new_for_uri(location), cancel)
                        GLib.idle_add(self._loaded, gen, recs, None, True)
                except OSError as e:
                    GLib.idle_add(self._loaded, gen, [], (e.strerror or str(e), e.errno), True)
                except GLib.Error as e:
                    GLib.idle_add(self._loaded, gen, [], (e.message, e.code), True)
                except Exception as e:     # jamais de chargement sans fin : toute erreur s'affiche
                    traceback.print_exc()
                    GLib.idle_add(self._loaded, gen, [], (str(e), None), True)
        threading.Thread(target=work, daemon=True).start()
        GLib.timeout_add(150, self._maybe_spinner, gen)
        # disque réseau : la surveillance (inotify_add_watch) parcourt le chemin et bloque si le serveur
        # ne répond plus — vu sur un montage FUSE gelé. Posée une fois la lecture réussie (_loaded),
        # quand le serveur vient de répondre, jamais avant.
        self._monitor_after_load = network and not fsinfo.is_gvfs_device(location + "/")
        # téléphone / appareil photo (MTP, PTP, iPhone) : jamais de surveillance. inotify sur leur chemin FUSE ne
        # voit de toute façon aucun changement venu de l'appareil, et le poser interroge l'appareil, qui ne traite
        # qu'UNE demande à la fois : derrière le comptage des milliers de photos de DCIM/Camera, le fil principal
        # attendait — fenêtre figée, « Forcer à quitter ou attendre » (retour d'un utilisateur, Pixel 7). Nos
        # propres copies relisent le dossier ; F5 aussi.
        if local and not network:
            self._start_monitor(location)
        elif not local:
            self._start_uri_monitor(location)

    def _maybe_spinner(self, gen):
        if gen == self._gen and self.loading:
            self.emit("state", "loading")
        return False

    def _loaded(self, gen, recs, error, complete):
        if gen != self._gen:
            return False
        self.loading = False
        if error:
            self.error, self.error_code = error
            self.all = []
        else:
            self.all = scanner.sort_recs(recs, self.sort_key, self.sort_reverse, self.folders_first)
        # Reprendre la sélection au moment de publier, pas celle du début de la lecture.
        with self.selection_update() if self._keep_selection else contextlib.nullcontext():
            self._publish(keep_selection=self._keep_selection)
        if error:
            self.emit("state", "error")
            return False
        self.emit("state", "ready")
        if self._monitor_after_load and self._monitor is None:
            self._start_monitor(self.location)
        self._quiet_followup()
        return False

    def _stats_done(self, gen):
        if gen == self._gen:
            if self.sort_key != "name":
                self.resort()               # tri par taille / date demandé pendant la lecture des tailles
            else:
                self.refresh_rows()
        return False

    def refresh_quiet(self):
        """Relecture discrète (sans chargement visible, défilement et sélection gardés) : dossiers que personne ne
        surveille pour nous — partage réseau, smb://… — après nos propres opérations."""
        if not self.location or self.static:
            return
        if self.loading or self._quiet_scan:
            # une lecture tourne déjà : elle a peut-être déjà passé l'endroit changé — UNE relecture de plus à
            # sa fin (demandes regroupées), sinon la dernière copie vers un téléphone / NAS restait invisible
            # jusqu'à F5 (relevé par Codex, décembre 2026)
            self._quiet_again = True
            return
        self._rescan_quiet()

    @property
    def rereading(self) -> bool:
        """Une relecture discrète est en cours."""
        return self._quiet_scan or self._quiet_again

    def _quiet_followup(self):
        if self._quiet_again and not self.loading and not self._quiet_scan and self.location and not self.static:
            self._quiet_again = False
            self._rescan_quiet()

    def _rescan_quiet(self):
        """Relit le dossier dans un fil (local, partage réseau ou URI GIO) et fusionne le résultat sans changer
        d'état."""
        location, gen, cancel = self.location, self._gen, self._cancel
        self._quiet_scan = True
        local = not _is_uri(location)
        network = local and fsinfo.is_network(location)

        def work():
            recs = None
            try:
                uri = scanner.gvfs_uri(location) if network else None
                if not local:
                    recs = scanner.scan_gio(Gio.File.new_for_uri(location), cancel)
                elif uri:
                    recs = scanner.scan_gvfs(location, uri, cancel)
                else:
                    # disque réseau : pas de tour (un serveur mort le garderait)
                    with (scanner.scan_slot() if not network else contextlib.nullcontext()):
                        if not cancel.is_set():
                            recs = scanner.scan_local(location, cancel, with_stat=False)
                            scanner.stat_all(recs, cancel)
            except Exception:  # noqa: BLE001 — dossier disparu entre-temps : la surveillance le dira
                recs = None
            GLib.idle_add(self._rescanned, gen, recs)
        threading.Thread(target=work, daemon=True).start()

    def _rescanned(self, gen, recs):
        if gen != self._gen:
            # relecture d'un AUTRE dossier (on a navigué entre-temps) : surtout ne pas toucher au drapeau de
            # celle qui tourne peut-être pour le dossier affiché (audit 2026 : relectures en double, et un
            # élément tout juste arrivé effacé par une liste plus ancienne)
            return False
        self._quiet_scan = False
        if recs is None:
            self._quiet_again = False        # dossier illisible : pas de relecture en boucle
            return False
        if self.error:
            self.load(self.location)        # « Accès impossible » affiché et le partage répond de nouveau
            return False
        self._merge(recs)
        self._quiet_followup()
        return False

    def _merge(self, recs: list):
        """Remplace le contenu par recs en gardant les objets des éléments inchangés (miniatures,
        lignes) et en ne signalant à GTK que la plage qui diffère : le défilement ne saute pas."""
        sel = self.selected_recs()
        old_by = {rec_ident(r): r for r in self.all}
        merged, touched = [], []
        for n in recs:
            o = old_by.get(rec_ident(n))
            if o is not None and n.uri and not _same_gio_info(o, n):
                # Même identifiant, mais autre nom, origine ou cible : reprendre la ligne
                # du relevé avec sa clé de tri neuve et sans le filtre de l'ancien nom.
                o = None
            if o is not None and o.is_dir == n.is_dir:
                content = (o.size, o.mtime, o.ctype) != (n.size, n.mtime, n.ctype)
                # propriétaire, groupe, droits, lien, « .hidden » : changés seuls, ils étaient ignorés (colonnes,
                # emblèmes, tri par propriétaire, visibilité périmés — relevé par Codex) ; les miniatures et
                # valeurs calculées ne sont jetées que si le CONTENU change
                meta = (o.mode, o.uid, o.gid, o.is_link, o.hidden) != (n.mode, n.uid, n.gid, n.is_link, n.hidden)
                if content or meta:
                    o.ctype, o.is_link, o.hidden = n.ctype, n.is_link, n.hidden
                    o.size, o.mtime, o.mode, o.uid, o.gid = n.size, n.mtime, n.mode, n.uid, n.gid
                    if content and o.extra:
                        for k in ("thumb", "thumb_cls", "thumb_pending", "thumb_fallback", "thumb_fail",
                                  "duration", "count", "meta", "count_pending", "duration_pending"):
                            o.extra.pop(k, None)
                    touched.append(o)
                o.stat_ok = True
                merged.append(o)
            else:
                merged.append(n)
        self.all = scanner.sort_recs(merged, self.sort_key, self.sort_reverse, self.folders_first)
        self._publish_diff(sel)
        for r in touched:
            self.notify_rec(r)

    def _publish_diff(self, sel: list):
        """Recalcule les lignes visibles depuis self.all et ne signale à GTK qu'UNE plage (préfixe et
        suffixe communs gardés). GTK 4.14 refait le bind de toutes les cases visibles à chaque
        insertion / retrait au-dessus d'elles (~200 binds, 60 à 80 ms) : un signal par élément figeait
        la fenêtre (250 fichiers supprimés en tête : 21 s)."""
        old_items = self.items
        items = [r for r in self.all if self._visible(r)]
        a = 0
        while a < len(old_items) and a < len(items) and old_items[a] is items[a]:
            a += 1
        b = 0
        while b < len(old_items) - a and b < len(items) - a and old_items[-1 - b] is items[-1 - b]:
            b += 1
        self.items = items
        self._index = None
        removed, added = len(old_items) - a - b, len(items) - a - b
        if removed or added:
            with self.selection_update():
                self.items_changed(a, removed, added)
                if sel:
                    wanted = {rec_ident(r) for r in sel}
                    self.select_recs([r for r in items if rec_ident(r) in wanted])

    def set_static(self, location: str, recs: list[Rec]):
        """Contenu fourni de l'extérieur : archive, résultats de recherche."""
        self.cancel()
        self.static = True
        self.location = location
        self.error = None
        self.loading = False
        self.all = scanner.sort_recs(recs, self.sort_key, self.sort_reverse, self.folders_first)
        self._publish(keep_selection=False)
        self.emit("state", "ready")

    def append_static(self, recs: list[Rec]):
        """Ajout au fil de l'eau (recherche récursive) ; trié à la fin par finish_static()."""
        if not recs:
            return
        self.all.extend(recs)
        vis = [r for r in recs if self._visible(r)]
        if vis:
            pos = len(self.items)
            self.items.extend(vis)
            self._index = None
            self.items_changed(pos, 0, len(vis))

    def finish_static(self):
        self.resort()

    def static_follow(self, gone=(), moved=()):
        """Résultats de recherche (contenu statique, pas de surveillance) après NOS opérations : éléments jetés,
        supprimés ou déplacés hors de leur place retirés, renommés suivis (audit 2026 : ils restaient affichés,
        resélectionnables, et Suppr / F2 dessus finissaient en « introuvable »)."""
        if not self.static or not (gone or moved):
            return
        gone = {g.rstrip("/") for g in gone}
        heads = tuple(g + "/" for g in gone)
        renamed = {s.rstrip("/"): d.rstrip("/") for s, d in moved}
        arrivals = {}
        keep, changed = [], False
        for r in self.all:
            p = r.path
            if p and (p in gone or p.startswith(heads)):
                changed = True
                continue
            if p in renamed:
                r.path, r.name = renamed[p], os.path.basename(renamed[p])
                r.set("fold", None)
                changed = True
            elif p and renamed:
                # Les destinations sont finales. Si plusieurs parents changent de nom,
                # seul le plus proche suit le bon fichier, même en cas de permutation.
                parent = os.path.dirname(p).rstrip("/")
                while parent:
                    if parent in renamed:
                        r.path = renamed[parent] + p[len(parent):]
                        changed = True
                        break
                    parent = os.path.dirname(parent).rstrip("/")
            if r.path != p:
                arrivals[r.path] = r
            keep.append(r)
        if changed:
            # La source déplacée prime sur l’ancienne cible, quel que soit l’ordre des lignes.
            # Ne pas resélectionner la source par le chemin d’une cible qui a disparu.
            self.all = [r for r in keep if arrivals.get(r.path, r) is r] if arrivals else keep
            if len(self.all) == len(keep):
                self._publish(keep_selection=True)
            else:
                selected = set(self.selected_recs())
                self._publish(keep_selection=False)
                self.select_recs([r for r in self.all if r in selected])

    def set_error(self, message: str):
        self.cancel()
        self.error = message
        self.all = []
        self._publish(keep_selection=False)
        self.emit("state", "error")

    def clear(self):
        self.cancel()
        self.all = []
        self._publish(keep_selection=False)

    # -- tri / filtre ------------------------------------------------------
    @staticmethod
    def folded(r: Rec) -> str:
        """Nom sans accents ni casse, calculé une fois par élément (taper pour aller au fichier, meilleur
        résultat : à chaque touche, 100 500 noms repliés prenaient 0,4 s — audit 2026)."""
        f = r.get("fold")
        if f is None:
            f = fold(r.name)
            r.set("fold", f)
        return f

    def _visible(self, r: Rec) -> bool:
        if r.hidden and not self.show_hidden:
            return False
        if self.filter_text:
            f = r.get("fold")
            if f is None:
                f = fold(r.name)
                r.set("fold", f)
            return matches(self._filter_words, f)
        return True

    def set_sort(self, key: str, reverse: bool, folders_first: Optional[bool] = None):
        self.sort_key, self.sort_reverse = key, reverse
        if folders_first is not None:
            self.folders_first = folders_first
        self.resort()

    def resort(self):
        self.all = scanner.sort_recs(self.all, self.sort_key, self.sort_reverse, self.folders_first)
        with self.selection_update():
            self._publish(keep_selection=True)

    def set_filter(self, text: str, *, publish: bool = True):
        text = fold(text.strip())
        if text == self.filter_text:
            return
        self.filter_text = text
        self._filter_words = query_words(text)
        if publish:
            self._publish(keep_selection=True)

    def set_show_hidden(self, value: bool):
        if value != self.show_hidden:
            self.show_hidden = value
            # Les lignes sont réutilisées, mais leur comptage dépend des cachés.
            for r in self.all:
                if r.is_dir and (r.get("count") is not None or r.get("count_pending")):
                    r.extra.pop("count", None)
                    r.extra.pop("count_pending", None)
                    if value or not r.hidden:
                        self.notify_rec(r)  # GTK peut garder la ligne sans la relier
            self._publish(keep_selection=True)

    def _publish(self, keep_selection: bool):
        selected = self.selected_recs() if keep_selection and self.selection else []
        old = len(self.items)
        items = [r for r in self.all if self._visible(r)]
        self._index = None
        if old and len(items) > 2000:
            # Remplacer en une fois ferait chercher à GTK l'élément qui avait le focus parmi
            # tous les nouveaux éléments (100 000 objets créés pour rien) : vider, puis remplir.
            # Le contenu doit rester cohérent avec chaque signal.
            self.items = []
            self.items_changed(0, old, 0)
            self.items = items
            self.items_changed(0, 0, len(items))
        else:
            self.items = items
            self.items_changed(0, old, len(items))
        if selected:
            self.select_recs(selected)
        self.emit("reset")

    # -- sélection ---------------------------------------------------------
    def selected_recs(self) -> list[Rec]:
        if not self.selection:
            return []
        bits = self.selection.get_selection()
        n = bits.get_size()
        if n == len(self.items) and n:
            return list(self.items)
        ok, it, pos = Gtk.BitsetIter.init_first(bits)
        out = []
        while ok:
            if pos < len(self.items):
                out.append(self.items[pos])
            ok, pos = it.next()
        return out

    def select_recs(self, recs: list[Rec]):
        if not self.selection:
            return
        bits = Gtk.Bitset.new_empty()
        ids = {id(r) for r in recs}
        # l'élément relu est un nouvel objet : reconnu par son chemin (ou URI, chemin dans l'archive),
        # jamais par le seul nom — dans une recherche, la Corbeille ou les Favoris, des homonymes
        # étaient sélectionnés avec lui (Suppr les jetait tous ; audit de novembre 2026)
        keys = {rec_ident(r) for r in recs}
        for i, r in enumerate(self.items):
            if id(r) in ids or rec_ident(r) in keys:
                bits.add(i)
        mask = Gtk.Bitset.new_range(0, len(self.items)) if self.items else Gtk.Bitset.new_empty()
        self.selection.set_selection(bits, mask)

    # -- surveillance du dossier -------------------------------------------
    def _start_monitor(self, path: str):
        try:
            m = Gio.File.new_for_path(path).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error:
            return
        m.set_rate_limit(300)
        m.connect("changed", self._on_changed)
        self._monitor = m

    def _start_uri_monitor(self, uri: str):
        """Corbeille, réseau… : GVfs signale les changements (élément jeté, Freebox découverte sur le
        réseau quelques secondes après l'ouverture) ; on relit alors l'emplacement sans spinner."""
        try:
            m = Gio.File.new_for_uri(uri).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error:
            return
        m.set_rate_limit(500)
        m.connect("changed", self._on_uri_changed)
        self._monitor = m

    def _on_uri_changed(self, *_):
        if not self._pending_id:
            self._pending_id = GLib.timeout_add(400, self._reload_quiet)

    def _reload_quiet(self):
        """Relit un emplacement GIO sans spinner ni nouvelle surveillance (la recréer fait protester
        GVfs : « MonitorClient.Changed… Object does not exist »)."""
        self._pending_id = 0
        location, gen, cancel = self.location, self._gen, self._cancel
        if not location or self.static or self.loading:
            return False
        self._quiet_seq += 1
        seq = self._quiet_seq

        def work():
            try:
                recs = scanner.scan_gio(Gio.File.new_for_uri(location), cancel)
            except Exception:
                return
            GLib.idle_add(self._reloaded, gen, recs, seq)
        threading.Thread(target=work, daemon=True).start()
        return False

    def _reloaded(self, gen, recs, seq=None):
        # deux relectures superposées : celle qui finit la dernière n'est pas forcément la plus récente
        if gen == self._gen and (seq is None or seq == self._quiet_seq):
            # comme un dossier local : objets inchangés gardés (miniatures, valeurs calculées), seule la plage
            # qui diffère est signalée ; rien du tout si rien n'a changé (avant : toute la liste refaite)
            self._merge(recs)
            self.emit("state", "ready")
        return False

    def _stop_monitor(self):
        if self._monitor:
            self._monitor.cancel()
            self._monitor = None
        if self._pending_id:
            GLib.source_remove(self._pending_id)
            self._pending_id = 0
        self._pending.clear()

    def _on_changed(self, _m, f, other, event):
        E = Gio.FileMonitorEvent
        if event in (E.CHANGES_DONE_HINT, E.PRE_UNMOUNT):
            return
        if event == E.UNMOUNTED:
            return
        if f.get_path():
            self._pending[f.get_path()] = True
        if other is not None and other.get_path():
            self._pending[other.get_path()] = True
        if event in (E.DELETED, E.MOVED_OUT) and f.get_path() == self.location:
            # dossier affiché supprimé, jeté ou déplacé ailleurs : le panneau remonte (comme Nautilus)
            # au lieu d'afficher une erreur
            self.emit("gone")
            return
        if not self._pending_id:
            self._pending_id = GLib.timeout_add(150, self._flush_changes)

    def _flush_changes(self):
        self._pending_id = 0
        if not self.location or self.static:
            self._pending.clear()
            return False
        if self.loading or self._quiet_scan:
            # lecture en cours : appliqués à l'ANCIENNE liste, ils étaient écrasés par le résultat du
            # scan (fichier arrivé pendant l'ouverture absent jusqu'à F5) — on les garde pour après
            self._pending_id = GLib.timeout_add(150, self._flush_changes)
            return False
        paths = list(self._pending)
        self._pending.clear()
        if len(paths) > 300 and not fsinfo.is_network(self.location):
            # rafale (copie massive vers ce dossier) : relecture SILENCIEUSE, sans page « Chargement… »,
            # défilement et sélection gardés (avant : un chargement complet par lot de 150 ms)
            self._rescan_quiet()
            return False
        paths = [p for p in paths if os.path.dirname(p) == self.location]
        if any(os.path.basename(p) == ".hidden" for p in paths):
            # « .hidden » de Nautilus créé / modifié / retiré : la visibilité d'AUTRES fichiers change — relecture
            # discrète (relit .hidden, `_merge` reprend l'attribut) ; avant, seul « .hidden » lui-même suivait
            self.refresh_quiet()
            return False
        if fsinfo.is_network(self.location):
            # partage réseau : un stat (et la lecture de .hidden) par élément changé, sur le fil principal,
            # figeait la fenêtre le temps des allers-retours — ou pour de bon si le serveur tombe
            gen, location = self._gen, self.location

            def work():
                # un lot à la fois, appliqués dans l'ordre (idle_add garde l'ordre) : un « créé » lu
                # après le « supprimé » qui le suit laisserait un fantôme
                with _NET_CHANGES:
                    hidden = scanner.read_hidden_file(location)
                    news = {p: scanner.rec_for_path(p, hidden) for p in paths}
                    GLib.idle_add(lambda: (gen == self._gen and self.location == location
                                           and self._apply_changes(news), False)[1])
            threading.Thread(target=work, daemon=True).start()
            return False
        hidden = scanner.read_hidden_file(self.location)
        self._apply_changes({p: scanner.rec_for_path(p, hidden) for p in paths})
        return False

    def _apply_changes(self, news: dict):
        if len(news) > 2:
            return self._apply_many(news)
        by_name = {r.name: r for r in self.all}
        for p, new in news.items():
            name = os.path.basename(p)
            old = by_name.get(name)
            if old is not None and new is not None:
                self._update_rec(old, new)
            elif old is not None:
                with self.selection_update():
                    self._remove_rec(old)
                del by_name[name]
            elif new is not None:
                self._insert_rec(new)
                by_name[name] = new
        return False

    def _apply_many(self, news: dict):
        """Plusieurs changements d'un coup : self.all modifié en Python, retrié, UNE plage signalée."""
        sel = self.selected_recs()
        by_name = {r.name: r for r in self.all}
        kf = scanner._key_func(self.sort_key)
        drop, add, touched = set(), [], []
        for p, new in news.items():
            name = os.path.basename(p)
            old = by_name.get(name)
            if old is not None and new is not None:
                if old.is_dir != new.is_dir or kf(old) != kf(new):
                    drop.add(id(old))
                    add.append(new)
                    by_name[name] = new
                else:
                    self._copy_stat(old, new)
                    touched.append(old)
            elif old is not None:
                drop.add(id(old))
                del by_name[name]
            elif new is not None:
                add.append(new)
                by_name[name] = new
        if drop or add:
            recs = [r for r in self.all if id(r) not in drop] + add
            self.all = scanner.sort_recs(recs, self.sort_key, self.sort_reverse, self.folders_first)
            self._publish_diff(sel)
        for r in touched:
            self.notify_rec(r)
        return False

    @staticmethod
    def _copy_stat(old: Rec, new: Rec):
        old.ctype, old.is_link, old.hidden = new.ctype, new.is_link, new.hidden
        old.size, old.mtime, old.mode, old.uid, old.gid = new.size, new.mtime, new.mode, new.uid, new.gid
        old.stat_ok = True
        if old.extra:
            for k in ("thumb", "thumb_cls", "thumb_pending", "thumb_fallback", "thumb_fail",
                      "duration", "count", "meta", "count_pending", "duration_pending"):
                old.extra.pop(k, None)

    def connect_once_ready(self, cb):
        holder = {}

        def on_state(_m, state):
            if state in ("ready", "error"):
                self.disconnect(holder["id"])
                if state == "ready":
                    cb()
        holder["id"] = self.connect("state", on_state)

    def select_names(self, names: list[str]):
        wanted = set(names)
        self.select_recs([r for r in self.items if r.name in wanted])

    def _sort_tuple(self, r: Rec):
        kf = scanner._key_func(self.sort_key)
        group = 0 if (self.folders_first and r.is_dir) else 1
        k = kf(r)
        return (group, _Rev(k) if self.sort_reverse else k)

    def _insert_rec(self, r: Rec):
        k = self._sort_tuple(r)
        i = bisect.bisect_right(self.all, k, key=self._sort_tuple)
        self.all.insert(i, r)
        if self._visible(r):
            j = bisect.bisect_right(self.items, k, key=self._sort_tuple)
            self.items.insert(j, r)
            self._index = None
            self.items_changed(j, 0, 1)

    def value_arrived(self, r: Rec, sort_key: str):
        """Valeur calculée après coup (nombre d'éléments d'un dossier, durée) : si la liste est triée
        dessus, la ligne prend sa place — sinon la liste n'était plus triée et les insertions suivantes
        (dichotomie) tombaient au mauvais endroit."""
        self.notify_rec(r)
        if self.sort_key != sort_key or self.static:
            return
        # Regroupées : un déplacement par valeur arrivée (retrait + insertion, ~200 binds chacun)
        # figeait la fenêtre — 1500 dossiers triés par taille, 17 s d'affilée — et chaque ligne
        # déplacée faisait entrer dans la vue une ligne pas encore comptée, en cascade.
        self._resort_key = sort_key
        if not self._resort_id:
            self._resort_id = GLib.timeout_add(250, self._resort_arrived)

    def _resort_arrived(self):
        self._resort_id = 0
        if self.sort_key != self._resort_key or self.static:
            return False
        sel = self.selected_recs()
        self.all = scanner.sort_recs(self.all, self.sort_key, self.sort_reverse, self.folders_first)
        self._publish_diff(sel)
        return False

    def _remove_rec(self, r: Rec):
        try:
            self.all.remove(r)
        except ValueError:
            pass
        i = self.index_of(r)
        if i >= 0:
            del self.items[i]
            self._index = None
            self.items_changed(i, 1, 0)

    def _update_rec(self, old: Rec, new: Rec):
        # type changé (fichier vide remplacé par le vrai, ex. « x.zip » de Firefox écrasé par
        # « x.zip.part ») : l'icône suit ; trié par type, la ligne change de place. Même chose pour
        # toute clé de tri qui change (date, taille : fichier réécrit), sinon la liste n'était plus
        # triée et les insertions suivantes (dichotomie) tombaient au mauvais endroit
        kf = scanner._key_func(self.sort_key)
        if old.is_dir != new.is_dir or kf(old) != kf(new):
            with self.selection_update():
                sel = old in self.selected_recs()
                self._remove_rec(old)
                self._insert_rec(new)
                if sel:
                    self.select_recs(self.selected_recs() + [new])
            return
        self._copy_stat(old, new)
        self.notify_rec(old)


def _same_gio_info(old: Rec, new: Rec) -> bool:
    """Informations de rec_from_info absentes du relevé local. Ignorer les caches ajoutés par la vue."""
    if old.uri != new.uri or old.name != new.name:
        return False
    for key in ("orig_path", "location", "deletion_date", "trashed", "target_uri", "mountable"):
        if old.get(key) != new.get(key):
            return False
    a, b = old.get("gicon"), new.get("gicon")
    return a is b or (a is not None and b is not None and a.equal(b))


def rec_ident(r: Rec):
    """Identité d'un élément d'un relevé à l'autre : chemin, URI, chemin dans l'archive, sinon nom."""
    return r.path or r.uri or r.get("inner") or r.name


def _is_uri(location: str) -> bool:
    return "://" in location and not location.startswith("/")


class Selection(GObject.Object, Gio.ListModel, Gtk.SelectionModel):
    """Sélection multiple par simple ensemble de bits.

    Gtk.MultiSelection garde chaque élément sélectionné dans une table : « tout sélectionner »
    dans un dossier de 100 000 fichiers créait 100 000 objets (2 s). Ici, seules des positions
    sont mémorisées.
    """
    __gtype_name__ = "OdysseusSelection"

    def __init__(self, model: DirModel):
        super().__init__()
        self.model = model
        self.bits = Gtk.Bitset.new_empty()
        model.connect("items-changed", self._on_items_changed)
        # clic simple sur un élément déjà sélectionné parmi d'autres : comme Nautilus, la sélection
        # n'est réduite à lui qu'une fois sûr que ce n'est pas un double-clic (qui ouvre TOUTE la
        # sélection) ni le début d'un glisser. Piloté par Pane (clic) et la vue (glisser).
        self.clicking = False       # clic gauche simple en cours (GTK 4.14 sélectionne au relâchement)
        self.activated = False      # ce clic a ouvert la sélection (double-clic)
        self._pending = None
        self._pending_timer = 0

    def finish_click(self, delay_ms: int):
        """Bouton relâché : réduire la sélection différée, sauf si un 2e clic arrive avant."""
        if self._pending is not None and not self._pending_timer:
            self._pending_timer = GLib.timeout_add(delay_ms, self._collapse)

    def cancel_pending(self):
        """Double-clic (ouverture de la sélection) ou glisser : la sélection reste entière."""
        self._pending = None
        if self._pending_timer:
            GLib.source_remove(self._pending_timer)
            self._pending_timer = 0

    def _collapse(self):
        self._pending_timer = 0
        pos, self._pending = self._pending, None
        if pos is not None and pos < self.model.get_n_items():
            self.do_set_selection(Gtk.Bitset.new_range(pos, 1), Gtk.Bitset.new_range(0, self.model.get_n_items()))
        return False

    # -- Gio.ListModel -----------------------------------------------------
    def do_get_item_type(self):
        return Entry.__gtype__

    def do_get_n_items(self):
        return self.model.get_n_items()

    def do_get_item(self, i):
        return self.model.get_item(i)

    def _on_items_changed(self, _m, pos, removed, added):
        # clic différé (« lui seul ») : la position suit l'élément, abandonnée s'il est retiré
        p = self._pending
        if p is not None and p >= pos:
            if p < pos + removed:
                self.cancel_pending()
            else:
                self._pending = p + added - removed
        self.bits.splice(pos, removed, added)
        self.items_changed(pos, removed, added)

    # -- Gtk.SelectionModel ------------------------------------------------
    def do_is_selected(self, pos):
        return self.bits.contains(pos)

    def do_get_selection_in_range(self, pos, n):
        out = self.bits.copy()
        if n:
            out.intersect(Gtk.Bitset.new_range(pos, n))
        return out

    def do_set_selection(self, selected, mask):
        if self.clicking and selected.get_size() == 1 and self.bits.get_size() > 1 \
                and mask.get_size() >= self.model.get_n_items() and self.bits.contains(selected.get_minimum()):
            # « lui seul » sur un élément déjà sélectionné parmi d'autres : différé (voir __init__)
            if self._pending_timer:
                GLib.source_remove(self._pending_timer)
                self._pending_timer = 0
            self._pending = None if self.activated else selected.get_minimum()
            return True
        self.cancel_pending()
        # attention : Gtk.Bitset.difference() est la différence symétrique, subtract() la différence
        new = self.bits.copy()
        new.subtract(mask)
        sel = selected.copy()
        sel.intersect(mask)
        new.union(sel)
        changed = new.copy()
        changed.difference(self.bits)
        self.bits = new
        if not changed.is_empty():
            first = changed.get_minimum()
            self.selection_changed(first, changed.get_maximum() - first + 1)
        return True

    def do_select_item(self, pos, unselect_rest):
        n = self.model.get_n_items()
        mask = Gtk.Bitset.new_range(0, n) if unselect_rest else Gtk.Bitset.new_range(pos, 1)
        return self.do_set_selection(Gtk.Bitset.new_range(pos, 1), mask)

    def do_unselect_item(self, pos):
        return self.do_set_selection(Gtk.Bitset.new_empty(), Gtk.Bitset.new_range(pos, 1))

    def do_select_range(self, pos, n, unselect_rest):
        total = self.model.get_n_items()
        mask = Gtk.Bitset.new_range(0, total) if unselect_rest else Gtk.Bitset.new_range(pos, n)
        return self.do_set_selection(Gtk.Bitset.new_range(pos, n), mask)

    def do_unselect_range(self, pos, n):
        return self.do_set_selection(Gtk.Bitset.new_empty(), Gtk.Bitset.new_range(pos, n))

    def do_select_all(self):
        n = self.model.get_n_items()
        return self.do_set_selection(Gtk.Bitset.new_range(0, n), Gtk.Bitset.new_range(0, n))

    def do_unselect_all(self):
        n = self.model.get_n_items()
        return self.do_set_selection(Gtk.Bitset.new_empty(), Gtk.Bitset.new_range(0, n))
