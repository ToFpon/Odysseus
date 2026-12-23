"""Panneau d'aperçu (fonctionnalité Preview Panel, touche F4).

L'extension d'origine était une fenêtre séparée recollée à Nautilus par xdotool/wmctrl ; ici
c'est un vrai panneau de la fenêtre. Images, vidéos (miniature), PDF (première page), textes,
audio, dossiers, avec les informations détaillées. Préparé hors du fil principal, mis en cache.
"""

from __future__ import annotations

import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from typing import Optional

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

from ..backend import fsinfo, media, pdf, scanner, thumbnails
from ..backend.engine import human_size
from ..backend.scanner import Rec
from ..i18n import ntr, tr
from . import icons
from .common import clear_box, full_date, perms_label

TEXT_LIMIT = 64 * 1024
TEXT_LINES = 200
IMAGE_PX = 900
CACHE = 15
PDF_PAGE_CACHE = 6
OFFICE_XML_LIMIT = 256 * 1024
OFFICE_CONTENT_LIMIT = 4 * 1024 * 1024
OFFICE_MAX_ENTRIES = 20_000
META_TEXT_MAX = 500
OFFICE_EXTS = {
    ".docx": "text", ".docm": "text", ".dotx": "text", ".dotm": "text",
    ".odt": "text", ".ott": "text",
    ".pptx": "presentation", ".pptm": "presentation", ".potx": "presentation", ".potm": "presentation",
    ".ppsx": "presentation", ".ppsm": "presentation", ".odp": "presentation", ".otp": "presentation",
    ".xlsx": "spreadsheet", ".xlsm": "spreadsheet", ".xltx": "spreadsheet", ".xltm": "spreadsheet",
    ".ods": "spreadsheet", ".ots": "spreadsheet",
    ".odg": "graphics", ".otg": "graphics",
}
_SLIDE_XML_RE = re.compile(r"ppt/slides/slide\d+\.xml")
_SHEET_XML_RE = re.compile(r"xl/worksheets/sheet\d+\.xml")
TEXT_EXTS = {".py", ".js", ".ts", ".sh", ".md", ".txt", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini",
             ".cfg", ".conf", ".css", ".html", ".htm", ".c", ".cpp", ".h", ".rs", ".go", ".rb", ".php", ".java",
             ".kt", ".swift", ".bash", ".zsh", ".fish", ".sql", ".log", ".csv", ".desktop", ".service"}


def _exif(path: str) -> list:
    try:
        from PIL import ExifTags, Image
    except ImportError:
        return []
    rows = []
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            if not ex:
                return []
            tags = {ExifTags.TAGS.get(k, k): v for k, v in ex.items()}
            try:
                sub = ex.get_ifd(0x8769)
                tags.update({ExifTags.TAGS.get(k, k): v for k, v in sub.items()})
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        return []
    # Traducteurs : « Appareil » : la marque de l'appareil photo (EXIF Make)
    # Traducteurs : « Vitesse » : la vitesse d'obturation (temps de pose), pas une vitesse de déplacement
    for key, label in (("Make", tr("Appareil")), ("Model", tr("Modèle")), ("DateTimeOriginal", tr("Date de prise")),
                       ("FocalLength", tr("Focale")), ("ISOSpeedRatings", tr("ISO")),
                       ("ExposureTime", tr("Vitesse")), ("FNumber", tr("Ouverture"))):
        v = tags.get(key)
        if v not in (None, ""):
            if key == "ExposureTime":
                try:
                    v = f"1/{round(1 / float(v))} s" if float(v) < 1 else f"{float(v):g} s"
                except (ValueError, ZeroDivisionError):
                    pass
            elif key == "FNumber":
                try:
                    v = f"f/{float(v):g}"
                except ValueError:
                    pass
            elif key == "FocalLength":
                try:
                    v = f"{float(v):g} mm"
                except ValueError:
                    pass
            rows.append((label, str(v).strip("\x00 ")))
    return rows


class _ZipBomb(Exception):
    pass


class _CappedReader:
    """Flux borné : arrête la décompression dès que limit octets sont dépassés ou qu'une entité DTD apparaît."""

    def __init__(self, fh, limit: int):
        self._fh = fh
        self._left = limit
        self._tail = b""

    def read(self, size: int = -1) -> bytes:
        want = self._left + 1 if size is None or size < 0 else min(size, self._left + 1)
        chunk = self._fh.read(want)
        if not chunk:
            return b""
        self._left -= len(chunk)
        if self._left < 0:
            raise _ZipBomb
        if b"<!ENTITY" in (self._tail + chunk).upper():
            raise _ZipBomb
        self._tail = chunk[-16:]
        return chunk


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_meta(value: Optional[str]) -> str:
    if not value:
        return ""
    cleaned = " ".join(value.replace("\x00", " ").split())
    return cleaned[:META_TEXT_MAX]


def _office_kind_from_type(ctype: str, name: str) -> str:
    low = (ctype or "").lower()
    if "presentationml" in low or "opendocument.presentation" in low or "ms-powerpoint." in low:
        return "presentation"
    if "spreadsheetml" in low or "opendocument.spreadsheet" in low or "ms-excel." in low:
        return "spreadsheet"
    if "opendocument.graphics" in low:
        return "graphics"
    if "wordprocessingml" in low or "opendocument.text" in low or "ms-word." in low:
        return "text"
    return OFFICE_EXTS.get(os.path.splitext(name)[1].lower(), "")


def is_office_document(ctype: str, name: str) -> bool:
    """Vrai pour les documents OOXML (.docx, .pptx, .xlsx…) et OpenDocument (.odt, .odp, .ods, .odg…)."""
    return bool(_office_kind_from_type(ctype, name))


def _read_zip_xml(zf: zipfile.ZipFile, member: str, limit: int = OFFICE_XML_LIMIT) -> Optional[ET.Element]:
    try:
        info = zf.getinfo(member)
    except KeyError:
        return None
    if (info.flag_bits & 0x1) or info.file_size > limit:
        return None
    try:
        with zf.open(info) as raw:
            data = _CappedReader(raw, limit).read(limit + 1)
        return ET.fromstring(data)
    except (OSError, zipfile.BadZipFile, ET.ParseError, _ZipBomb):
        return None


def _count_odf_children(zf: zipfile.ZipFile, member: str, containers: tuple[str, ...], child_tag: str) -> int:
    try:
        info = zf.getinfo(member)
    except KeyError:
        return 0
    if (info.flag_bits & 0x1) or info.file_size > OFFICE_CONTENT_LIMIT:
        return 0
    count = 0
    stack: list[str] = []
    try:
        with zf.open(info) as raw:
            reader = _CappedReader(raw, OFFICE_CONTENT_LIMIT)
            for event, elem in ET.iterparse(reader, events=("start", "end")):
                name = _local_tag(elem.tag)
                if event == "start":
                    if stack and stack[-1] in containers and name == child_tag:
                        count += 1
                    stack.append(name)
                else:
                    if stack:
                        stack.pop()
                    elem.clear()
    except (OSError, zipfile.BadZipFile, ET.ParseError, _ZipBomb):
        return 0
    return count


def office_metadata(path: str, ctype: str = "", name: str = "") -> list[tuple[str, str]]:
    """Extrait le nombre de pages / diapositives / feuilles ainsi que le titre, l'auteur et le sujet
    d'un document OOXML ou OpenDocument, avec lecture bornée contre les archives piégées."""
    rows: list[tuple[str, str]] = []
    kind = _office_kind_from_type(ctype, name or os.path.basename(path))
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > OFFICE_MAX_ENTRIES:
                return rows
            names = [i.filename for i in infos]
            name_set = set(names)
            if "mimetype" in name_set:
                try:
                    info = zf.getinfo("mimetype")
                    if not (info.flag_bits & 0x1) and info.file_size <= 256:
                        with zf.open(info) as fh:
                            mt = fh.read(256).decode("ascii", "ignore").strip()
                        kind = _office_kind_from_type(mt, "") or kind
                except (OSError, zipfile.BadZipFile):
                    pass

            count_label = {
                "presentation": tr("Diapositives"),
                "spreadsheet": tr("Feuilles"),
            }.get(kind, tr("Pages"))
            count = 0

            if "docProps/core.xml" in name_set or "docProps/app.xml" in name_set or "[Content_Types].xml" in name_set:
                if kind == "presentation":
                    count = sum(1 for n in names if _SLIDE_XML_RE.fullmatch(n))
                elif kind == "spreadsheet":
                    wb = _read_zip_xml(zf, "xl/workbook.xml")
                    if wb is not None:
                        count = sum(1 for el in wb.iter() if _local_tag(el.tag) == "sheet")
                    if not count:
                        count = sum(1 for n in names if _SHEET_XML_RE.fullmatch(n))
                if not count and "docProps/app.xml" in name_set:
                    app_root = _read_zip_xml(zf, "docProps/app.xml")
                    want_tag = {"presentation": "Slides", "spreadsheet": "Sheets"}.get(kind, "Pages")
                    if app_root is not None:
                        for el in app_root.iter():
                            if _local_tag(el.tag) == want_tag and el.text and el.text.strip().isdigit():
                                val = int(el.text.strip())
                                if val > 0:
                                    count = val
                                    break
                if count > 0:
                    rows.append((count_label, str(count)))

                core = _read_zip_xml(zf, "docProps/core.xml")
                if core is not None:
                    found: dict[str, str] = {}
                    for el in core.iter():
                        tag = _local_tag(el.tag)
                        if tag in ("title", "creator", "lastModifiedBy", "subject"):
                            txt = _clean_meta(el.text)
                            if txt:
                                found.setdefault(tag, txt)
                    author = found.get("creator") or found.get("lastModifiedBy")
                    if found.get("title"):
                        rows.append((tr("Titre"), found["title"]))
                    if author:
                        rows.append((tr("Auteur"), author))
                    if found.get("subject"):
                        # Traducteurs : sujet d'un document (métadonnée Subject), pas un sujet de photo
                        rows.append((tr("Sujet"), found["subject"]))
            elif "meta.xml" in name_set or "content.xml" in name_set:
                meta = _read_zip_xml(zf, "meta.xml")
                stat_attrs: dict[str, int] = {}
                found = {}
                if meta is not None:
                    for el in meta.iter():
                        tag = _local_tag(el.tag)
                        if tag == "document-statistic":
                            for ak, av in el.attrib.items():
                                k = _local_tag(ak)
                                if k in ("page-count", "table-count") and av.strip().isdigit():
                                    stat_attrs[k] = int(av.strip())
                        elif tag in ("title", "creator", "initial-creator", "subject"):
                            txt = _clean_meta(el.text)
                            if txt:
                                found.setdefault(tag, txt)
                if kind == "presentation":
                    count = _count_odf_children(zf, "content.xml", ("presentation",), "page") \
                        or stat_attrs.get("page-count", 0)
                elif kind == "graphics":
                    count = _count_odf_children(zf, "content.xml", ("drawing",), "page") \
                        or stat_attrs.get("page-count", 0)
                elif kind == "spreadsheet":
                    count = _count_odf_children(zf, "content.xml", ("spreadsheet",), "table") \
                        or stat_attrs.get("table-count", 0)
                else:
                    count = stat_attrs.get("page-count", 0)
                if count > 0:
                    rows.append((count_label, str(count)))
                author = found.get("creator") or found.get("initial-creator")
                if found.get("title"):
                    rows.append((tr("Titre"), found["title"]))
                if author:
                    rows.append((tr("Auteur"), author))
                if found.get("subject"):
                    # Traducteurs : sujet d'un document (métadonnée Subject), pas un sujet de photo
                    rows.append((tr("Sujet"), found["subject"]))
    except (OSError, zipfile.BadZipFile):
        pass
    return rows


def build_preview(rec: Rec, show_hidden: bool) -> dict:
    """Prépare l'aperçu (fil secondaire) : {'texture', 'text', 'rows'}."""
    out: dict = {"rows": [], "texture": None, "text": None}
    rows = out["rows"]
    path = rec.path
    if rec.is_dir:
        rows.append((tr("Type"), tr("Dossier")))
        if path:
            try:
                with os.scandir(path) as it:
                    entries = list(it)
                visible = [e for e in entries if show_hidden or not e.name.startswith(".")]
                ndirs = size = 0
                for e in visible:
                    try:
                        if fsinfo.shows_folder(e):
                            ndirs += 1
                        else:
                            size += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
                rows.append((tr("Contenu"), ntr("{0} élément", "{0} éléments", len(visible)).format(len(visible))
                             + (" · " + ntr("{0} dossier", "{0} dossiers", ndirs).format(ndirs) if ndirs else "")))
                rows.append((tr("Fichiers (ce niveau)"), human_size(size)))
            except OSError as e:
                rows.append((tr("Contenu"), e.strerror or str(e)))
    else:
        ctype = rec.content_type
        rows.append((tr("Type"), scanner.type_description(ctype)))
        rows.append((tr("Taille"), human_size(rec.size) if rec.stat_ok else ""))
        if rec.get("packed") is not None:
            rows.append((tr("Compressé"), human_size(rec.get("packed"))))
    if rec.stat_ok and rec.mtime:
        rows.append((tr("Modifié"), full_date(rec.mtime)))
    if rec.mode:
        rows.append((tr("Droits"), perms_label(rec.mode)))
    if rec.is_link and path:
        try:
            rows.append((tr("Lien vers"), os.readlink(path)))
        except OSError:
            pass
    if rec.is_dir or not path:
        return out

    ctype = rec.content_type
    ext = os.path.splitext(rec.name)[1].lower()
    try:
        if ctype.startswith("image/"):
            info = GdkPixbuf.Pixbuf.get_file_info(path)
            if info and info[0] is not None:
                rows.append((tr("Dimensions"), f"{info[1]} × {info[2]} px"))
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, IMAGE_PX, IMAGE_PX, True)
                pb = pb.apply_embedded_orientation() or pb
                out["texture"] = Gdk.Texture.new_for_pixbuf(pb)
                rows.extend(_exif(path))
            except GLib.Error:
                png = thumbnails.lookup(path, rec.mtime, 512, smaller=False)
                if (not png and not fsinfo.is_network(path) and thumbnails.can_thumbnail(ctype, path)
                        and not thumbnails.failed(path, rec.mtime)):
                    png = thumbnails.generate(path, ctype, rec.mtime, 512)
                if not png:
                    png = thumbnails.lookup(path, rec.mtime, 512)
                if png:
                    out["texture"] = Gdk.Texture.new_from_filename(png)
        elif ctype.startswith(("video/", "audio/")):
            info = media.probe(path)
            fmt = info.get("format", {})
            if fmt.get("duration"):
                rows.append((tr("Durée"), media.fmt_duration(float(fmt["duration"]))))
            if fmt.get("bit_rate"):
                rows.append((tr("Débit"), f"{int(fmt['bit_rate']) // 1000} kb/s"))
            for s in info.get("streams", []):
                if s.get("codec_type") == "video" and s.get("width"):
                    rows.append((tr("Vidéo"), f"{s.get('codec_name', '')} · {s['width']} × {s['height']}"))
                elif s.get("codec_type") == "audio":
                    ch = s.get("channels")
                    rows.append((tr("Audio"), f"{s.get('codec_name', '')}" + (f" · {ch} canaux" if ch else "")))
            tags = {k.lower(): v for k, v in fmt.get("tags", {}).items()}
            for key, label in (("title", tr("Titre")), ("artist", tr("Artiste")), ("album", tr("Album")),
                               ("date", tr("Date"))):
                if tags.get(key):
                    rows.append((label, tags[key]))
            if ctype.startswith("video/"):
                png = thumbnails.lookup(path, rec.mtime, 512) or thumbnails.generate(path, ctype, rec.mtime, 512)
                if png:
                    out["texture"] = Gdk.Texture.new_from_filename(png)
        elif ctype == "application/pdf":
            n_pages = 0
            try:
                import gi
                gi.require_version("Poppler", "0.18")
                from gi.repository import Poppler
                with thumbnails.POPPLER_LOCK:
                    doc = Poppler.Document.new_from_file(thumbnails.uri_for(path), None)
                    n_pages = doc.get_n_pages()
                    rows.append((tr("Pages"), str(n_pages)))
                    for getter, label in ((doc.get_title, tr("Titre")), (doc.get_author, tr("Auteur")),
                                          (doc.get_subject, tr("Sujet"))):
                        v = getter()
                        if v:
                            rows.append((label, v))
                    del doc, getter
            except Exception:  # noqa: BLE001
                pass
            if not n_pages:
                n_pages = pdf.page_count(path)
                if n_pages > 0:
                    rows.append((tr("Pages"), str(n_pages)))
            if n_pages > 0:
                out["pdf_pages"] = n_pages
            pb = thumbnails.pdf_page_pixbuf(path, IMAGE_PX)
            if pb is not None:
                out["texture"] = Gdk.Texture.new_for_pixbuf(pb)
        else:
            if is_office_document(ctype, rec.name):
                rows.extend(office_metadata(path, ctype, rec.name))
            png = thumbnails.lookup(path, rec.mtime, 512, smaller=False)
            if (not png and not fsinfo.is_network(path) and thumbnails.can_thumbnail(ctype, path)
                    and not thumbnails.failed(path, rec.mtime)):
                png = thumbnails.generate(path, ctype, rec.mtime, 512)
            if not png:
                png = thumbnails.lookup(path, rec.mtime, 512)
            if png:
                out["texture"] = Gdk.Texture.new_from_filename(png)
        if out["texture"] is None and (ctype.startswith("text/") or ext in TEXT_EXTS or
                                       ctype in ("application/json", "application/xml", "application/x-shellscript")):
            with open(path, "rb") as fh:
                data = fh.read(TEXT_LIMIT)
            if b"\x00" not in data[:4096]:
                text = data.decode("utf-8", "replace")
                lines = text.splitlines()
                more = len(lines) > TEXT_LINES or len(data) == TEXT_LIMIT
                out["text"] = "\n".join(lines[:TEXT_LINES]) + ("\n…" if more else "")
                if not more:
                    rows.append((tr("Lignes"), str(len(lines))))
    except Exception as e:  # noqa: BLE001
        rows.append((tr("Aperçu"), str(e)))
    return out


def attach_pdf_stepper(container: Gtk.Box, pic: Gtk.Picture, path: str, n_pages: int,
                       page_cache: Optional[OrderedDict] = None, is_alive=None, avail_width=None) -> Optional[Gtk.Box]:
    """Ajoute un sélecteur de page (< 1 / N >) sous l'aperçu d'un PDF multipage, avec au plus un rendu
    en vol à la fois (les clics rapides sautent directement à la page demandée)."""
    if not path or n_pages <= 1:
        return None
    cache = page_cache if page_cache is not None else OrderedDict()
    initial = pic.get_paintable()
    if initial is not None and 0 not in cache:
        cache[0] = initial
    alive = is_alive or (lambda: pic.get_parent() is not None)
    state = {"page": 0, "busy": False}

    bar = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=2, css_classes=["linked"])
    prev_btn = Gtk.Button(icon_name="go-previous-symbolic", sensitive=False, tooltip_text=tr("Page précédente"))
    lbl = Gtk.Label(label=f"1 / {n_pages}", width_chars=9, css_classes=["numeric", "caption"])
    next_btn = Gtk.Button(icon_name="go-next-symbolic", sensitive=True, tooltip_text=tr("Page suivante"))

    def apply_texture(tex: Gdk.Texture):
        pic.set_paintable(tex)
        if avail_width is not None:
            tw, th = tex.get_width(), tex.get_height()
            pic.set_size_request(-1, int(min(520, avail_width() * th / max(tw, 1))))

    def done_render(target: int, pb):
        state["busy"] = False
        if not alive():
            return False
        if pb is not None:
            tex = Gdk.Texture.new_for_pixbuf(pb)
            cache[target] = tex
            cache.move_to_end(target)
            while len(cache) > PDF_PAGE_CACHE:
                cache.popitem(last=False)
            if state["page"] == target:
                apply_texture(tex)
        cur = state["page"]
        if cur != target:
            if cur in cache:
                cache.move_to_end(cur)
                apply_texture(cache[cur])
            else:
                request_render()
        return False

    def request_render():
        if state["busy"] or not alive():
            return
        target = state["page"]
        if target in cache:
            cache.move_to_end(target)
            apply_texture(cache[target])
            return
        state["busy"] = True

        def work():
            pb = thumbnails.pdf_page_pixbuf(path, IMAGE_PX, page=target)
            GLib.idle_add(done_render, target, pb)

        threading.Thread(target=work, daemon=True).start()

    def go(delta: int):
        new_p = max(0, min(n_pages - 1, state["page"] + delta))
        if new_p == state["page"]:
            return
        state["page"] = new_p
        lbl.set_text(f"{new_p + 1} / {n_pages}")
        prev_btn.set_sensitive(new_p > 0)
        next_btn.set_sensitive(new_p < n_pages - 1)
        if new_p in cache:
            cache.move_to_end(new_p)
            apply_texture(cache[new_p])
        else:
            request_render()

    prev_btn.connect("clicked", lambda *_: go(-1))
    next_btn.connect("clicked", lambda *_: go(1))
    for w in (prev_btn, lbl, next_btn):
        bar.append(w)
    container.append(bar)
    return bar


class PreviewPanel(Gtk.Box):
    __gtype_name__ = "OdysseusPreviewPanel"

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, css_classes=["preview-panel"], width_request=240)
        self.window = window
        head = Gtk.Box(spacing=6, margin_start=12, margin_end=6, margin_top=6, margin_bottom=6)
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE,
                               css_classes=["preview-title"])
        head.append(self.title)
        close = Gtk.Button(icon_name="window-close-symbolic", css_classes=["flat", "circular"],
                           tooltip_text=tr("Fermer l'aperçu (F4)"), action_name="win.preview")
        head.append(close)
        self.append(head)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12, margin_end=12,
                               margin_bottom=12)
        self.append(Gtk.ScrolledWindow(child=self.content, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self._token = 0
        self._debounce = 0
        self._current = None
        self._cache: "OrderedDict[tuple, dict]" = OrderedDict()

    def show_selection(self, pane):
        if self._debounce:
            GLib.source_remove(self._debounce)
        self._debounce = GLib.timeout_add(180, self._update, pane)

    def _update(self, pane):
        self._debounce = 0
        sel = pane.selected_recs()
        if len(sel) == 1:
            self._show_rec(sel[0])
        elif sel:
            self._show_many(sel)
        else:
            self._show_folder(pane)
        return False

    def _show_folder(self, pane):
        d = pane.current_dir()
        # partage réseau : pas de stat sur le fil principal (serveur muet = fenêtre figée), résumé simple
        rec = scanner.rec_for_path(d) if d and pane.mode == "fs" and not fsinfo.is_network(d) else None
        if rec is None:
            self._token += 1
            self._current = None
            self.title.set_text(pane.title())
            clear_box(self.content)
            self._big_icon("folder")
            n = len(pane.model.items)
            self._rows([(tr("Contenu"), ntr("{0} élément", "{0} éléments", n).format(n))])
            return
        rec.name = pane.title()
        self._show_rec(rec)

    def _show_many(self, sel):
        self._token += 1
        self._current = None
        n = len(sel)
        self.title.set_text(ntr("{0} élément sélectionné", "{0} éléments sélectionnés", n).format(n))
        clear_box(self.content)
        self._big_icon("edit-select-all-symbolic")
        size = sum(r.size for r in sel if not r.is_dir)
        dirs = sum(1 for r in sel if r.is_dir)
        rows = [(tr("Fichiers"), str(n - dirs)), (tr("Dossiers"), str(dirs)), (tr("Taille des fichiers"), human_size(size))]
        self._rows(rows)

    def _show_rec(self, rec: Rec):
        key = (rec.path or rec.uri or rec.name, rec.mtime, rec.size)
        if key == self._current:
            return
        self._current = key
        self._token += 1
        token = self._token
        self.title.set_text(rec.name)
        self.title.set_tooltip_text(rec.path or rec.name)
        clear_box(self.content)
        if key in self._cache:
            self._apply(token, rec, self._cache[key])
            return
        icon = Gtk.Image(gicon=icons.gicon_for(rec), pixel_size=96, margin_top=24, margin_bottom=12)
        self.content.append(icon)
        spinner = Gtk.Spinner(spinning=True)
        self.content.append(spinner)
        from ..settings import settings
        hidden = settings["show_hidden"]

        def work():
            data = build_preview(rec, hidden)
            GLib.idle_add(self._done, token, rec, key, data)
        threading.Thread(target=work, daemon=True).start()

    def _done(self, token, rec, key, data):
        self._cache[key] = data
        while len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        if token == self._token:
            clear_box(self.content)
            self._apply(token, rec, data)
        return False

    def _apply(self, token, rec, data):
        tex = data.get("texture")
        if tex is not None:
            pic = Gtk.Picture(paintable=tex, can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN,
                              css_classes=["preview-image"], margin_top=6)
            w, h = tex.get_width(), tex.get_height()
            avail = max(200, self.get_width() - 24)
            pic.set_size_request(-1, int(min(520, avail * h / max(w, 1))))
            self.content.append(pic)
            if data.get("pdf_pages", 0) > 1 and rec.path:
                attach_pdf_stepper(
                    self.content,
                    pic,
                    rec.path,
                    data["pdf_pages"],
                    page_cache=data.setdefault("pdf_cache", OrderedDict()),
                    is_alive=lambda: self._token == token and pic.get_parent() is not None,
                    avail_width=lambda: max(200, self.get_width() - 24),
                )
        elif data.get("text"):
            tv = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.NONE,
                              top_margin=8, bottom_margin=8, left_margin=8, right_margin=8,
                              css_classes=["preview-text"])
            tv.get_buffer().set_text(data["text"])
            sw = Gtk.ScrolledWindow(child=tv, height_request=320, css_classes=["card"])
            self.content.append(sw)
        else:
            self._big_icon(None, rec)
        self._rows(data.get("rows", []))

    def _big_icon(self, name: Optional[str], rec: Optional[Rec] = None):
        img = Gtk.Image(pixel_size=96, margin_top=24, margin_bottom=12)
        if rec is not None:
            img.set_from_gicon(icons.gicon_for(rec))
        else:
            img.set_from_icon_name(name)
        self.content.append(img)

    def _rows(self, rows):
        grid = Gtk.Grid(column_spacing=12, row_spacing=4, margin_top=8)
        for i, (k, v) in enumerate(rows):
            kl = Gtk.Label(label=k, xalign=1, valign=Gtk.Align.START, css_classes=["info-key"])
            vl = Gtk.Label(label=str(v), xalign=0, wrap=True, selectable=True, hexpand=True,
                           wrap_mode=Pango.WrapMode.WORD_CHAR)
            grid.attach(kl, 0, i, 1, 1)
            grid.attach(vl, 1, i, 1, 1)
        self.content.append(grid)
