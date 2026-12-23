"""Outils issus des extensions : recherche de contenu, PDF, audio, annotation, paquets .deb."""

from __future__ import annotations

import os

from gi.repository import Gio, GLib, Gtk

from .. import features
from ..backend import fileops, media
from ..backend.engine import ToolError
from ..i18n import ntr, tr
from ..settings import settings
from .common import alert, refuse_drive, toast
from .jobs import finished_toast, manager


class ToolActions:
    def setup_tool_actions(self):
        acts = {
            "content-search": self.content_search, "content-search-selected": self.content_search_selected,
            "pdf-compress": lambda: self._pdf("compress"), "pdf-merge": lambda: self._pdf("merge"),
            "pdf-watermark": lambda: self._pdf("watermark"), "pdf-pages": lambda: self._pdf("pages"),
            "video-to-audio": self.video_to_audio, "annotate": self.annotate, "deb-install": self.deb_install,
            "image-resize": lambda: self.image_tools("resize"), "image-rotate": lambda: self.image_tools("rotate"),
            "image-convert": lambda: self.image_tools("convert"),
            "verify-checksums": self.verify_checksums, "checksums": self.checksums,
            "playlist-create": self.playlist_create, "playlist-add": self.playlist_add,
            "playlist-add-other": self.playlist_add_other, "edit-tags": self.edit_tags,
            "photo-metadata": self.photo_metadata,
        }
        for name, cb in acts.items():
            self._add(name, cb)

    def tool_accels(self) -> dict:
        return {"win.content-search": ["F8"]}

    def _need(self, fid: str) -> bool:
        if not features.enabled(fid):
            return False
        missing = features.missing_tools(fid)
        if missing and not features.available(fid):
            f = features.BY_ID[fid]
            alert(self, tr("Programme manquant"),
                  tr("« {0} » a besoin de : {1}.\nInstallez-le avec :\n{2}").format(
                      f.title, ", ".join(missing), features.install_command(fid)))
            return False
        return True

    def content_search(self, folder: str = ""):
        if not self._need("content_search"):
            return
        from .search_dialog import ContentSearchWindow
        ContentSearchWindow(self, folder or self.pane.current_dir() or "").present()

    def content_search_selected(self):
        dirs = [r.path for r in self.pane.selected_recs() if r.is_dir and r.path]
        self.content_search(dirs[0] if dirs else "")

    def _pdf(self, tool: str):
        if not self._need("pdf_" + tool):
            return
        paths = [r.path for r in self.pane.selected_recs() if r.path and r.name.lower().endswith(".pdf")]
        if not paths and tool != "merge":
            return
        from . import pdf_dialogs
        from ..backend import pdf as pdfmod
        if tool in ("watermark", "pages"):
            # faux PDF ou PDF abîmé : le dialogue ne s'ouvrait pas et rien n'était dit
            for p in paths:
                try:
                    ok = pdfmod.is_pdf(p) and pdfmod.page_count(p) > 0
                except Exception:  # noqa: BLE001 — pypdf / qpdf lèvent des erreurs variées
                    ok = False
                if not ok:
                    alert(self, tr("PDF illisible"),
                          tr("« {0} » n'est pas un PDF valide ou il est endommagé.").format(os.path.basename(p)))
                    return
        try:
            {"compress": pdf_dialogs.CompressDialog, "merge": pdf_dialogs.MergeDialog,
             "watermark": pdf_dialogs.WatermarkDialog, "pages": pdf_dialogs.PagesDialog}[tool](self, paths).present(self)
        except Exception as e:  # noqa: BLE001
            alert(self, tr("PDF illisible"), str(e))

    def video_to_audio(self):
        if not self._need("video_to_audio"):
            return
        paths = [r.path for r in self.pane.selected_recs() if r.path and media.is_video(r.name)]
        if paths:
            from .audio_dialog import VideoToAudioDialog
            VideoToAudioDialog(self, paths).present(self)

    def image_tools(self, mode: str):
        if not self._need("image_tools"):
            return
        from ..backend import images
        paths = [r.path for r in self.pane.selected_recs() if r.path and not r.is_dir and images.is_image(r.name)]
        if paths:
            from .image_dialog import ImageToolsDialog
            ImageToolsDialog(self, paths, mode).present(self)

    def edit_tags(self):
        if not self._need("tag_editor"):
            return
        from ..backend import tags
        paths = [r.path for r in self.pane.selected_recs() if r.path and not r.is_dir and tags.supported(r.name)]
        if paths:
            from .tag_dialog import TagDialog
            TagDialog(self, paths).present(self)

    def write_tags(self, paths: list, common: dict, cover, numbered: bool, from_names: bool = False):
        """Écrit les étiquettes (fil, progression) ; une entrée d'annulation avec les valeurs d'avant."""
        from ..backend import tags
        n = len(paths)

        from ..backend import keep

        def work(job):
            res = fileops.Result("tags")
            res.count = 0
            res.kept = []
            res.no_undo = 0
            job.partial = res
            backups = keep.Backups("tags")
            for i, p in enumerate(paths):
                job.check_cancel()
                job.progress(i / max(n, 1), os.path.basename(p))
                changes = dict(common)
                if numbered:
                    changes["tracknumber"] = [str(i + 1)]
                if from_names:
                    changes.update(tags.from_filename(p))      # titre (et piste si le nom en a une)
                try:
                    if tags.in_place(p):
                        # MKV modifié SUR PLACE (mkvpropedit) : un lien dur suivrait la modification → Ctrl+Z
                        # remet les anciennes VALEURS
                        before = ("values", tags.values_of(p))
                        tags.write(p, changes, cover)
                        res.kept.append((p, before, ("values", tags.values_of(p)), keep.Backups.stamp(p)))
                        res.count += 1
                        continue
                    # Ctrl+Z remet l'ORIGINAL tel quel (pochettes secondaires, étiquettes inconnues comprises)
                    before = backups.keep(p)
                    tags.write(p, changes, cover, job.part(i / max(n, 1), 0))
                    after = backups.keep(p) if before else None
                    if before and after:
                        res.kept.append((p, before, after, keep.Backups.stamp(p)))
                    else:
                        res.no_undo += 1
                    res.count += 1
                except Exception as e:  # noqa: BLE001 — un fichier en échec n'arrête pas les autres
                    res.errors.append((p, getattr(e, "strerror", None) or str(e)))
            job.progress(1.0, "")
            return res
        self._run(ntr("Étiquettes de {0} fichier", "Étiquettes de {0} fichiers", n).format(n), work,
                  undo=lambda r: ("tags", r.kept) if getattr(r, "kept", None) else None,
                  on_done=self._warn_no_undo)

    def photo_metadata(self):
        if not self._need("photo_metadata"):
            return
        from ..backend import photometa
        paths = [r.path for r in self.pane.selected_recs() if r.path and not r.is_dir and photometa.supported(r.name)]
        if paths:
            from .photo_meta_dialog import PhotoMetaDialog
            PhotoMetaDialog(self, paths).present(self)

    def write_photo_meta(self, paths: list, opts: dict, copy_suffix):
        """Métadonnées des photos (fil, progression). Originaux remplacés : gardés pour Ctrl+Z (lien dur
        dans le cache) ; copies : l'annulation les met à la corbeille, comme toute création."""
        from ..backend import photometa
        n = len(paths)

        from ..backend import keep

        def work(job):
            res = fileops.Result("photo")
            res.count = 0
            res.kept = []
            res.no_undo = 0
            job.partial = res
            backups = keep.Backups("photo")
            for i, p in enumerate(paths):
                job.check_cancel()
                job.progress(i / max(n, 1), os.path.basename(p))
                try:
                    if copy_suffix:
                        out = photometa.write(p, dest=photometa.copy_name(p, copy_suffix),
                                              job=job.part(i / max(n, 1), 0), **opts)
                        res.created.append(out)
                    else:
                        before = backups.keep(p)
                        # fichiers XMP posés à côté : ils perdent aussi la position, Ctrl+Z doit les rendre
                        sides = photometa.all_sidecars(p) if opts.get("strip_gps") or opts.get("strip_all") else []
                        sides = [(s, backups.keep(s), keep.Backups.stamp(s)) for s in sides]
                        photometa.write(p, job=job.part(i / max(n, 1), 0), **opts)
                        after = backups.keep(p) if before else None
                        for s, old, stamp in sides:
                            if old and keep.Backups.stamp(s) != stamp and (new := backups.keep(s)):
                                res.kept.append((s, old, new, keep.Backups.stamp(s)))
                        if before and after:
                            res.kept.append((p, before, after, keep.Backups.stamp(p)))
                        else:
                            res.no_undo += 1
                    res.count += 1
                except Exception as e:  # noqa: BLE001 — une photo en échec n'arrête pas les autres
                    res.errors.append((p, getattr(e, "strerror", None) or str(e)))
            job.progress(1.0, "")
            return res

        def undo(r):
            if r.created:
                return ("create", list(r.created))
            return ("photo-meta", r.kept) if getattr(r, "kept", None) else None
        self._run(ntr("Métadonnées de {0} photo", "Métadonnées de {0} photos", n).format(n), work, undo=undo,
                  on_done=self._warn_no_undo)

    def _warn_no_undo(self, job):
        """Fichiers modifiés sans possibilité d'annuler (trop gros pour être gardés, sur un autre disque) :
        on le dit, plutôt que de le découvrir au Ctrl+Z."""
        n = getattr(job.result, "no_undo", 0)
        if n:
            alert(self, tr("Annulation impossible"),
                  ntr("{0} fichier a été modifié sans pouvoir être gardé pour Ctrl+Z (trop volumineux, sur un "
                      "autre disque que le dossier personnel).",
                      "{0} fichiers ont été modifiés sans pouvoir être gardés pour Ctrl+Z (trop volumineux, sur un "
                      "autre disque que le dossier personnel).", n).format(n))

    def annotate(self):
        if not self._need("annotate"):
            return
        sel = [r for r in self.pane.selected_recs() if r.path and r.content_type.startswith("image/")]
        if sel:
            from .annotate import AnnotateWindow
            AnnotateWindow(self, sel[0].path).present()

    def checksums(self):
        """Empreintes du fichier sélectionné et comparaison avec celle publiée, dans une fenêtre
        à part (non modale) : on peut continuer à naviguer pendant le calcul."""
        if not features.enabled("checksums"):
            return
        sel = [r for r in self.pane.selected_recs() if r.path and not r.is_dir]
        if len(sel) == 1 and os.path.isfile(sel[0].path):
            from .checksum_window import ChecksumWindow
            ChecksumWindow(self, sel[0].path).present()

    def verify_checksums(self):
        """Fichier .sha256 / .md5 / .sfv / SHA256SUMS… : vérifie chaque fichier qu'il liste, en
        arrière-plan (progression dans les opérations), puis montre le résultat ligne par ligne."""
        if not features.enabled("checksums"):
            return
        from ..backend import tools
        sel = [r for r in self.pane.selected_recs() if r.path and tools.is_checksum_file(r.name)]
        if not sel:
            return
        path = sel[0].path

        def done(job):
            if job.state != "done":
                finished_toast(self, job, "")
                return
            from .checksum_dialog import ChecksumResults
            ChecksumResults(path, job.result).present(self)
        job = manager.submit(tr("Vérification de {0}").format(os.path.basename(path)),
                             lambda j: tools.verify_hash_file(j, path), done)
        self._watch_progress(job)

    def deb_install(self):
        if not self._need("deb_installer"):
            return
        sel = [r for r in self.pane.selected_recs() if r.path and r.name.lower().endswith(".deb")]
        if sel:
            from .deb_dialog import DebInstallerDialog
            DebInstallerDialog(self, sel[0].path).present(self)

    # -- listes de lecture (fonctionnalité playlists, backend/playlist.py) ----------------------------
    def _playlist_sources(self) -> list[str]:
        return [r.path for r in self.pane.selected_recs() if r.path]

    def playlist_create(self):
        """Nouvelle liste .m3u dans le dossier affiché (dossier de départ d'une recherche), avec les
        morceaux sélectionnés ou ceux des dossiers sélectionnés."""
        if not features.enabled("playlists"):
            return
        from ..backend import fsinfo, playlist
        from .common import ask_text
        sources = self._playlist_sources()
        if not sources:
            return
        dest = self.pane.current_dir() or os.path.dirname(sources[0])
        dirs = [p for p in sources if os.path.isdir(p)]
        initial = os.path.basename(dirs[0].rstrip("/")) if len(dirs) == 1 and len(sources) == 1 else \
            (os.path.basename(dest.rstrip("/")) or tr("Liste de lecture"))

        def go(name: str):
            name = name.replace("/", "_").strip()
            if not playlist.is_playlist(name):
                name += ".m3u"
            if fsinfo.is_windows_like(dest):
                name = fsinfo.safe_name(name)
            target = os.path.join(dest, name)

            def work(job):
                tracks = playlist.collect(sources, job)
                return playlist.create(job, tracks, target)

            def done(job):
                if job.state == "done":
                    settings["last_playlist"] = job.result
                    toast(self, tr("Liste de lecture créée : {0}").format(os.path.basename(job.result)))
                else:
                    finished_toast(self, job, "")
            self.run_tool("create", tr("Liste de lecture {0}").format(name), work, done, watch=False)
        ask_text(self, tr("Créer une liste de lecture"), tr("Nom de la liste"), initial, go, tr("Créer"))

    def playlist_add(self, target: str = ""):
        """Ajoute la sélection à la fin d'une liste existante (par défaut la dernière utilisée)."""
        if not features.enabled("playlists"):
            return
        from ..backend import keep, playlist
        sources = self._playlist_sources()
        target = target or settings["last_playlist"]
        if not sources or not target:
            return
        kept = []

        def work(job):
            if not os.path.isfile(target):
                raise ToolError(tr("La liste de lecture n'existe plus : {0}").format(target))
            tracks = playlist.collect(sources, job)
            if not tracks:
                raise ToolError(tr("Aucun morceau de musique dans la sélection"))
            backups = keep.Backups("liste")
            before = backups.keep(target)
            res = playlist.append(job, target, tracks)
            if res[0] and before:
                kept.append((target, before, backups.keep(target), keep.Backups.stamp(target)))
            return res

        def done(job):
            if kept:
                self._push_undo(("kept", kept))
            if job.state == "done":
                settings["last_playlist"] = target
                added, already = job.result
                msg = ntr("{0} morceau ajouté à {1}", "{0} morceaux ajoutés à {1}", added).format(
                    added, os.path.basename(target))
                if already:
                    msg += " — " + ntr("{0} déjà dans la liste", "{0} déjà dans la liste", already).format(already)
                toast(self, msg)
            else:
                finished_toast(self, job, "")
        self.run_tool("edit", tr("Liste de lecture {0}").format(os.path.basename(target)), work, done, watch=False)

    def playlist_add_other(self):
        """Choisir la liste (.m3u / .m3u8) à compléter."""
        if not features.enabled("playlists") or not self._playlist_sources():
            return
        dlg = Gtk.FileDialog(title=tr("Ajouter à une liste de lecture"), modal=True)
        flt = Gtk.FileFilter(name=tr("Listes de lecture"))
        for pat in ("*.m3u", "*.m3u8", "*.M3U", "*.M3U8"):
            flt.add_pattern(pat)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dlg.set_filters(filters)
        last = settings["last_playlist"]
        start = os.path.dirname(last) if last else (self.pane.current_dir() or "")
        if start and os.path.isdir(start):
            dlg.set_initial_folder(Gio.File.new_for_path(start))

        def chosen(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            if f is not None and not refuse_drive(self, [f]) and f.get_path():
                self.playlist_add(f.get_path())
        dlg.open(self, None, chosen)
