"""Archives : parcourir, extraire, compresser, modifier (moteur 7-Zip).

Remplace Archive Browser et Extract Here : les deux extensions faisaient en partie la même chose,
elles sont fusionnées ici.
"""

from __future__ import annotations

import os
from typing import Optional

from .. import features
from ..backend import archive, formats
from ..backend.engine import human_size
from ..i18n import ntr, tr
from ..settings import session_passwords, settings
from .common import (alert, ask_password, choose_files, describe_paths, open_folder, open_with_default, shown,
                     toast)
from .jobs import finished_toast, manager

PREVIEW_LIMIT = 512 * 1024 * 1024


def _batch_warnings(warnings, delete_after):
    """Un seul message pour le lot, avec le nom réellement attribué à chaque archive."""
    sections = []
    for path, skipped, kept, reason in warnings[:15]:
        lines = [os.path.basename(path)]
        if skipped:
            lines.append(ntr("{0} fichier n'a pas pu être lu", "{0} fichiers n'ont pas pu être lus",
                             len(skipped)).format(len(skipped)))
            lines.extend(f"{name} : {why}" for name, why in skipped[:15])
            if len(skipped) > 15:
                lines.append(ntr("… et {0} autre", "… et {0} autres", len(skipped) - 15).format(len(skipped) - 15))
        if reason:
            lines.append(reason)
        elif kept:
            lines.append(tr("Rien n'a été supprimé."))
        elif delete_after and skipped:
            lines.append(tr("Ils n'ont pas été supprimés."))
        sections.append("\n".join(lines))
    if len(warnings) > 15:
        sections.append(ntr("… et {0} autre", "… et {0} autres", len(warnings) - 15).format(len(warnings) - 15))
    return "\n\n".join(sections)


class _Batch:
    """Extractions lancées ensemble : un seul toast quand la dernière se termine, au lieu d'un
    par archive. Erreurs et mots de passe restent traités archive par archive."""

    def __init__(self, window, count: int):
        self.window = window
        self.pending = count
        self.done: list[tuple[str, str]] = []        # (archive, dossier de sortie)

    def finish(self, arch: str = "", dest: str = ""):
        if arch:
            self.done.append((arch, dest))
        self.pending -= 1
        if self.pending > 0 or not self.done:
            return
        if len(self.done) == 1:
            arch, dest = self.done[0]
            # Traducteurs : {0} = nom d'une archive (féminin en français : « archive extraite »)
            text = tr("{0} extraite").format(os.path.basename(arch))
            folder = dest
        else:
            n = len(self.done)
            text = ntr("{0} archive extraite", "{0} archives extraites", n).format(n)
            # même dossier pour toutes (« Extraire ici ») : bouton « Ouvrir » sur ce dossier
            parents = {os.path.dirname(d.rstrip("/")) for _a, d in self.done if d}
            folder = parents.pop() if len(parents) == 1 else ""
        if folder:
            toast(self.window, text, tr("Ouvrir"), lambda: open_folder(self.window, folder), timeout=6)
        else:
            toast(self.window, text)


class ArchiveActions:
    def setup_archive_actions(self):
        acts = {
            "compress": self.compress, "extract-here": lambda: self.extract_quick("smart"),
            "extract-folder": lambda: self.extract_quick("always"), "extract": self.extract_dialog,
            "extract-all": self.extract_dialog, "extract-selected": self.extract_selected,
            "archive-info": self.archive_info, "archive-test": self.archive_test,
            "archive-add": lambda: self.add_to_open_archive(self.pane), "close-archive": self.close_archive,
            "open-archive": self.open_archive_key,
        }
        for name, cb in acts.items():
            self._add(name, cb)

    def archive_accels(self) -> dict:
        return {"win.extract-here": ["<Ctrl><Shift>e"], "win.extract": ["<Ctrl>e"], "win.open-archive": ["F7"],
                "win.archive-info": ["<Ctrl><Alt>Return"]}

    # ------------------------------------------------------------------
    def _selected_archives(self) -> list[str]:
        p = self.pane
        if p.mode == "archive":
            return [p.archive_path]
        return [r.path for r in p.selected_recs() if r.path and not r.is_dir and formats.readable(r.name)]

    def open_archive_key(self):
        """F7 : parcourir l'archive sélectionnée (raccourci d'Archive Browser)."""
        if not features.available("archives"):
            return
        arcs = self._selected_archives()
        if arcs and self.pane.mode != "archive":
            self.browse_archive_path(arcs[0])

    def compress(self, sources: Optional[list] = None):
        if not features.available("archives"):
            return
        p = self.pane
        if sources is None:
            sources = p.selected_paths() if p.mode in ("fs", "search", "starred") else []
        if not sources:
            choose_files(self, tr("Choisir les fichiers à compresser"), p.current_dir(),
                         lambda paths: self.compress(paths))
            return
        from .archive_dialogs import CreateDialog
        CreateDialog(self, sources, self._run_create).present(self)

    def _run_create(self, sources, out, o: archive.CreateOptions, each: bool):
        name = os.path.basename(out)
        if each:
            func = lambda j: archive.create_each(j, sources, os.path.dirname(out), o)  # noqa: E731
            title = tr("Compression de {0} archives").format(len(sources))
        else:
            func = lambda j: archive.create(j, sources, out, o)  # noqa: E731
            title = tr("Compression de {name}").format(name=name)

        def done(job):
            folder = os.path.dirname(out)
            warnings = _batch_warnings(getattr(job, "archive_warnings", []), o.delete_after)
            if job.state == "done":
                # nom réellement créé : « projet (2).tar.gz » si l'archive existait déjà
                made = job.result if (not each and isinstance(job.result, str)) else out
                size = f" ({human_size(os.path.getsize(made))})" if not each and os.path.exists(made) else ""
                # Traducteurs : « {name} créée{size} » : {name} = nom de l'archive créée, {size} = « (12 Mo) » ou rien ; « créée » s'accorde avec « archive »
                finished_toast(self, job, tr("{name} créée{size}").format(name=os.path.basename(made), size=size)
                               if not each else tr("Archives créées"), folder)
                if o.password and settings["remember_passwords"]:
                    session_passwords[os.path.abspath(made)] = o.password
                skipped = getattr(job, "skipped_files", [])
                if skipped:
                    text = "\n".join(f"{path} : {why}" for path, why in skipped[:15])
                    if len(skipped) > 15:
                        text += "\n" + ntr("… et {0} autre", "… et {0} autres", len(skipped) - 15).format(len(skipped) - 15)
                    alert(self, ntr("{0} fichier n'a pas pu être lu", "{0} fichiers n'ont pas pu être lus",
                                    len(skipped)).format(len(skipped)),
                          tr("L'archive a été créée sans eux.")
                          + ("\n" + (tr("Rien n'a été supprimé.") if getattr(job, "sources_kept", False)
                                      else tr("Ils n'ont pas été supprimés.")) if o.delete_after else "")
                          + "\n\n" + text)
                elif getattr(job, "sources_kept_reason", ""):
                    alert(self, tr("Originaux conservés"), job.sources_kept_reason)
            elif job.state == "failed" and warnings:
                alert(self, tr("{0} a échoué").format(job.title), job.error + "\n\n" + warnings)
                return
            else:
                finished_toast(self, job, "")
            if warnings:
                alert(self, tr("Avertissements de compression"), warnings)
        self._watch_progress(manager.submit(title, func, done))

    # -- extraction ------------------------------------------------------
    def extract_dialog(self):
        if not features.available("archives"):      # désactivée : les raccourcis aussi (Ctrl+E)
            return
        arcs = self._selected_archives()
        if not arcs:
            return
        p = self.pane
        pw = p.password if p.mode == "archive" else session_passwords.get(arcs[0], "")
        from .archive_dialogs import ExtractDialog
        ExtractDialog(self, arcs, self.run_extract, password=pw).present(self)

    def extract_selected(self):
        if not features.available("archives"):
            return
        p = self.pane
        if p.mode != "archive":
            return self.extract_dialog()
        files = [r.get("inner", r.name) for r in p.selected_recs()]
        if not files:
            return self.extract_dialog()
        from .archive_dialogs import ExtractDialog
        ExtractDialog(self, [p.archive_path], self.run_extract, files=files, password=p.password).present(self)

    def extract_quick(self, subfolder: str):
        """« Extraire ici » : dossier intelligent à côté de l'archive (comme Extract Here)."""
        if not features.available("archives"):      # désactivée : Ctrl+Maj+E aussi
            return
        p = self.pane
        arcs = self._selected_archives()
        files = [r.get("inner", r.name) for r in p.selected_recs()] if p.mode == "archive" else []
        batch = _Batch(self, len(arcs))
        for a in arcs:
            o = archive.ExtractOptions(dest=os.path.dirname(a), subfolder="never" if files else subfolder,
                                       overwrite=settings["extract_overwrite"], files=files,
                                       password=(p.password if p.mode == "archive" else "")
                                       or session_passwords.get(a, ""),
                                       open_after=settings["open_after_extract"])
            self._extract_one(a, o, batch)

    def run_extract(self, archives: list[str], o: archive.ExtractOptions):
        batch = _Batch(self, len(archives))
        for a in archives:
            self._extract_one(a, o, batch)

    def _extract_one(self, arch: str, o: archive.ExtractOptions, batch: Optional[_Batch] = None):
        if batch is None:
            batch = _Batch(self, 1)
        o = archive.ExtractOptions(**{**o.__dict__})
        if o.overwrite == "ask" and o.ask is None:
            o.ask = self._ask_conflict           # la question des copies (Remplacer / Fusionner…)
        if not o.password:
            o.password = session_passwords.get(arch, "")

        def done(job):
            # arrêtée ou en échec aussi : ce qui a déjà été posé s'annule (avant, Ctrl+Z défaisait l'opération d'AVANT)
            r = getattr(job, "extracted", None)
            if r is not None and (r.new_items or r.replaced or r.new_moves):
                self._push_undo(("extract", r.new_items, r.replaced, r.new_moves))
            self._refresh_devices()
            self.sidebar.refresh_trash_count()
            if job.state == "done":
                dest = job.result
                if o.password and settings["remember_passwords"]:
                    session_passwords[arch] = o.password
                batch.finish(arch, dest)
                links = getattr(job, "skipped_links", [])
                kept = getattr(job, "archive_kept", False)
                if links or kept:
                    title = tr("L'archive n'a pas été supprimée")
                    details = []
                    if links:
                        count = ntr("{0} lien ignoré", "{0} liens ignorés", len(links)).format(len(links))
                        if kept:
                            details.append(count)
                        else:
                            title = count
                        if not getattr(job, "extract_skipped", False):
                            # sans cible : refusé par la destination (partage réseau, clé), pas par nous
                            details.append(tr("Ces liens de l'archive pointaient hors du dossier d'extraction ; "
                                              "tout le reste a été extrait.") if all(t for _n, t in links) else
                                           tr("La destination n'accepte pas les liens symboliques ; "
                                              "tout le reste a été extrait."))
                        text = "\n".join(f"{name} → {target}" if target else name for name, target in links[:15])
                        if len(links) > 15:
                            text += "\n" + ntr("… et {0} autre", "… et {0} autres", len(links) - 15).format(len(links) - 15)
                        details.append(text)
                    if getattr(job, "extract_skipped", False):
                        details.append(tr("Des éléments déjà présents ont été ignorés : l'archive en garde la seule copie."))
                    alert(self, title, "\n\n".join(details))
                if o.open_after and dest:
                    self.open_location(dest, "tab")
            else:
                batch.finish()           # erreur, annulation ou mot de passe : signalé à part
                def retry(pw):
                    o.password = pw
                    self._extract_one(arch, o)
                self._handle_job_error(job, arch, retry)
        self._watch_progress(manager.submit(tr("Extraction de {0}").format(os.path.basename(arch)),
                                            lambda j: archive.extract(j, arch, o), done))

    def _handle_job_error(self, job, arch: str, retry):
        if job.state == "cancelled":
            toast(self, tr("{0} : annulé").format(job.title))
            return
        if job.needs_password:
            had = bool(session_passwords.get(arch)) or bool(self.pane and self.pane.password)

            def got(pw):
                if pw:
                    retry(pw)
            ask_password(self, arch, got, wrong=had)
            return
        finished_toast(self, job, "")

    def archive_test(self):
        p = self.pane
        for a in self._selected_archives():
            self._test_one(a, (p.password if p.mode == "archive" else "") or session_passwords.get(a, ""))

    def _test_one(self, arch: str, pw: str):
        def done(job):
            if job.state == "done":
                out = job.result or ""
                summary = "\n".join(l for l in out.splitlines()
                                    if l.split(":")[0].strip() in ("Files", "Folders", "Size", "Compressed"))
                summary = (summary.replace("Files", tr("Fichiers")).replace("Folders", tr("Dossiers"))
                           .replace("Compressed", tr("Compressé")).replace("Size", tr("Taille")))
                alert(self, tr("Archive intègre ✔"),
                      tr("{0}\nAucune erreur détectée.\n\n{summary}").format(os.path.basename(arch), summary=summary))
            else:
                self._handle_job_error(job, arch, lambda p2: self._test_one(arch, p2))
        manager.submit(tr("Test de {0}").format(os.path.basename(arch)), lambda j: archive.test(j, arch, pw), done)

    def archive_info(self):
        from .archive_dialogs import show_archive_info
        p = self.pane
        if p.mode == "archive" and p.listing:
            show_archive_info(self, p.listing)
            return
        arcs = self._selected_archives()
        if not arcs:
            return
        arch = arcs[0]

        def done(job):
            if job.state == "done":
                show_archive_info(self, job.result)
            else:
                self._handle_job_error(job, arch, lambda pw: (session_passwords.__setitem__(arch, pw),
                                                              self.archive_info()))
        manager.submit(tr("Lecture de {0}").format(os.path.basename(arch)),
                       lambda j: archive.list_archive(arch, session_passwords.get(arch, ""), j), done)

    def close_archive(self):
        p = self.pane
        if p.mode == "archive":
            name = os.path.basename(p.archive_path)
            p.open(os.path.dirname(p.archive_path), select=[name])

    def preview_archive_item(self, pane, rec, external: bool = False):
        """Extrait un élément dans un dossier temporaire puis l'ouvre (archive imbriquée incluse)."""
        if rec.size and rec.size > PREVIEW_LIMIT:
            toast(self, tr("Fichier volumineux : utilisez « Extraire »"))
            return
        arch, pw = pane.archive_path, pane.password
        inner = rec.get("inner", rec.name)

        def done(job):
            if job.state != "done":
                def retry(pw2):
                    pane.password = pw2
                    session_passwords[arch] = pw2
                    self.preview_archive_item(pane, rec, external)
                self._handle_job_error(job, arch, retry)
                return
            target = os.path.join(job.result, os.path.basename(inner.rstrip("/")))
            if not external and formats.looks_like_archive(rec.name):
                pane.open_archive(target)
            else:
                open_with_default(self, target)
        manager.submit(tr("Ouverture de {0}").format(rec.name),
                       lambda j: archive.extract_to_temp(j, arch, [inner], pw), done)

    # -- modification de l'archive ouverte ---------------------------------
    def add_to_open_archive(self, pane, paths: Optional[list] = None):
        if pane.mode != "archive":
            return
        if not archive.modifiable(pane.archive_path):
            toast(self, tr("Archive ouverte depuis une autre archive : en lecture seule") if
                  archive.opened_from_archive(pane.archive_path) else tr("Ce format d'archive ne peut pas être modifié"))
            return
        if paths is None:
            choose_files(self, tr("Ajouter à l'archive"), os.path.dirname(pane.archive_path),
                         lambda ps: self.add_to_open_archive(pane, ps))
            return
        arch, inner, pw = pane.archive_path, pane.inner, pane.password

        def retry(pw2):                         # archive protégée, mot de passe pas encore donné (ou faux)
            pane.password = session_passwords[arch] = pw2
            manager.submit(tr("Ajout dans {0}").format(os.path.basename(arch)),
                           lambda j: archive.add_to_archive(j, arch, paths, inner, pw2), done)

        def done(job):
            if job.needs_password:
                self._handle_job_error(job, arch, retry)
                return
            finished_toast(self, job, ntr("{0} élément ajouté", "{0} éléments ajoutés", len(paths)).format(len(paths)))
            if job.state == "done":
                pane.refresh()

        def go(r):
            if r in ("add", "replace"):
                manager.submit(tr("Ajout dans {0}").format(os.path.basename(arch)),
                               lambda j: archive.add_to_archive(j, arch, paths, inner, pw), done)
        target = f"{describe_paths(paths)} → {os.path.basename(arch)}" + (f"/{inner}" if inner else "")
        # 7-Zip remplace sans prévenir une entrée du même nom dans l'archive : on demande d'abord
        taken = {r.name for r in pane.model.all}
        clash = [os.path.basename(p.rstrip("/")) for p in paths if os.path.basename(p.rstrip("/")) in taken]
        if clash:
            names = "\n".join(shown(n) for n in clash[:10]) + ("\n…" if len(clash) > 10 else "")
            alert(self, ntr("Remplacer {0} élément dans l'archive ?", "Remplacer {0} éléments dans l'archive ?",
                            len(clash)).format(len(clash)),
                  tr("L'archive contient déjà des éléments du même nom ; ils seront remplacés.") + "\n\n" + names,
                  responses=(("cancel", tr("Annuler")), ("replace", tr("Remplacer"))), destructive="replace",
                  default="cancel", callback=go)
            return
        alert(self, tr("Ajouter à l'archive ?"), target,
              responses=(("cancel", tr("Annuler")), ("add", tr("Ajouter"))), suggested="add", default="add",
              callback=go)

    def rename_in_archive(self, pane, rec):
        if not archive.modifiable(pane.archive_path):
            return
        old = rec.get("inner", rec.name)
        parent = old.rsplit("/", 1)[0] + "/" if "/" in old else ""
        arch, pw = pane.archive_path, pane.password

        def apply(new):
            def done(job):
                finished_toast(self, job, tr("Élément renommé"))
                if job.state == "done":
                    pane.refresh()
            manager.submit(tr("Renommage dans l'archive"),
                           lambda j: archive.rename_in_archive(j, arch, old, parent + new, pw), done)
        # 7-Zip accepte un nom déjà pris et crée un doublon dans l'archive : refusé dès la saisie
        taken = {r.name for r in pane.model.all}
        self.ask_name(tr("Renommer"), rec.name, tr("Renommer"), apply, current=rec.name, taken=taken)

    def delete_in_archive(self, pane):
        if not archive.modifiable(pane.archive_path):
            return
        paths = [r.get("inner", r.name) for r in pane.selected_recs()]
        if not paths:
            return
        arch, pw = pane.archive_path, pane.password

        def go(r):
            if r != "delete":
                return

            def done(job):
                finished_toast(self, job, ntr("{0} élément supprimé de l'archive", "{0} éléments supprimés de l'archive", len(paths)).format(len(paths)))
                if job.state != "cancelled":
                    pane.refresh()          # en erreur aussi : l'archive affichée telle qu'elle est
            manager.submit(tr("Suppression dans {0}").format(os.path.basename(arch)),
                           lambda j: archive.delete_from_archive(j, arch, paths, pw), done)
        alert(self, tr("Supprimer de l'archive ?"),
              tr("{0} sera retiré de {1}. Cette action est définitive.").format(describe_paths(paths),
                                                                                 os.path.basename(arch)),
              responses=(("cancel", tr("Annuler")), ("delete", tr("Supprimer"))), destructive="delete",
              default="cancel", callback=go)

    def new_folder_in_archive(self, pane):
        if not archive.modifiable(pane.archive_path):
            return
        arch, pw = pane.archive_path, pane.password

        def make(name):
            inner = (pane.inner + "/" if pane.inner else "") + name
            manager.submit(tr("Nouveau dossier dans l'archive"),
                           lambda j: archive.new_folder_in_archive(j, arch, inner, pw),
                           lambda j: (finished_toast(self, j, tr("Dossier créé")), j.state == "done" and pane.refresh()))
        self.ask_name(tr("Nouveau dossier"), tr("Nouveau dossier"), tr("Créer"), make, select_stem=False)
