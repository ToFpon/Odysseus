"""Tests du panneau d'aperçu F4 : sélecteur de page PDF (< 1 / N >) et métadonnées Office / ODF."""

import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from collections import OrderedDict
from unittest import mock

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus import i18n  # noqa: E402
from odysseus.backend import scanner, thumbnails  # noqa: E402
from odysseus.ui import preview  # noqa: E402


def _make_pdf(path: str, pages: list[tuple[tuple[float, float], tuple[float, float, float]]]):
    """Crée un vrai PDF multipage via Cairo (tailles et couleurs distinctes par page)."""
    surf = cairo.PDFSurface(path, pages[0][0][0], pages[0][0][1])
    ctx = cairo.Context(surf)
    for (w, h), (r, g, b) in pages:
        surf.set_size(w, h)
        ctx.set_source_rgb(r, g, b)
        ctx.paint()
        surf.show_page()
    surf.finish()


def _pump_until(pred, limit: float = 3.0) -> bool:
    ctx = GLib.MainContext.default()
    end = time.monotonic() + limit
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def _pixbuf(w: int, h: int, rgb: int) -> GdkPixbuf.Pixbuf:
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, w, h)
    pb.fill(rgb)
    return pb


class PreviewDocsTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="odysseus-preview-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_ooxml_metadata_pptx_docx_xlsx(self):
        # 1. PPTX : 3 diapositives dans ppt/slides/ (_rels, slideMasters et slideLayouts ignorés)
        pptx = os.path.join(self.d, "bilan.pptx")
        with zipfile.ZipFile(pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("ppt/slides/slide1.xml", "<p:sld/>")
            zf.writestr("ppt/slides/slide2.xml", "<p:sld/>")
            zf.writestr("ppt/slides/slide3.xml", "<p:sld/>")
            zf.writestr("ppt/slides/_rels/slide1.xml.rels", "<Relationships/>")
            zf.writestr("ppt/slideMasters/slideMaster1.xml", "<p:sldMaster/>")
            zf.writestr("ppt/slideLayouts/slideLayout1.xml", "<p:sldLayout/>")
            zf.writestr(
                "docProps/core.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>  Présentation\n2026  </dc:title>"
                "<dc:creator>Alice Martin</dc:creator>"
                "<dc:subject>Architecture</dc:subject>"
                "</cp:coreProperties>",
            )
        self.assertEqual(
            preview.office_metadata(pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
            [
                (i18n.tr("Diapositives"), "3"),
                (i18n.tr("Titre"), "Présentation 2026"),
                (i18n.tr("Auteur"), "Alice Martin"),
                (i18n.tr("Sujet"), "Architecture"),
            ],
        )

        # 2. DOCX : Pages depuis docProps/app.xml + repli lastModifiedBy si dc:creator est vide (cas LibreOffice)
        docx = os.path.join(self.d, "rapport.docx")
        with zipfile.ZipFile(docx, "w") as zf:
            zf.writestr(
                "docProps/app.xml",
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                "<Pages>12</Pages></Properties>",
            )
            zf.writestr(
                "docProps/core.xml",
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Rapport annuel</dc:title>"
                "<dc:creator></dc:creator>"
                "<cp:lastModifiedBy>Bob Dupont</cp:lastModifiedBy>"
                "</cp:coreProperties>",
            )
        self.assertEqual(
            preview.office_metadata(docx, name="rapport.docx"),
            [
                (i18n.tr("Pages"), "12"),
                (i18n.tr("Titre"), "Rapport annuel"),
                (i18n.tr("Auteur"), "Bob Dupont"),
            ],
        )

        # 3. XLSX : nombre de feuilles depuis xl/workbook.xml
        xlsx = os.path.join(self.d, "comptes.xlsx")
        with zipfile.ZipFile(xlsx, "w") as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr(
                "xl/workbook.xml",
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheets><sheet name="Jan"/><sheet name="Fév"/></sheets></workbook>',
            )
        self.assertEqual(preview.office_metadata(xlsx, name="comptes.xlsx"), [(i18n.tr("Feuilles"), "2")])

    def test_odf_metadata_odt_odp_ods_odg(self):
        # 1. ODP : LibreOffice n'écrit pas meta:page-count dans meta.xml -> lecture en flux de content.xml
        # (sans compter style:master-page ni presentation:notes)
        odp = os.path.join(self.d, "expose.odp")
        with zipfile.ZipFile(odp, "w") as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
            zf.writestr(
                "meta.xml",
                '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<office:meta><dc:title>Exposé</dc:title><meta:initial-creator>Claire</meta:initial-creator>"
                '<meta:document-statistic meta:object-count="15"/></office:meta></office:document-meta>',
            )
            zf.writestr(
                "content.xml",
                '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"'
                ' xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"'
                ' xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0">'
                "<office:master-styles><style:master-page/></office:master-styles>"
                "<office:body><office:presentation>"
                '<draw:page draw:name="p1"><presentation:notes><draw:page draw:name="n1"/></presentation:notes></draw:page>'
                '<draw:page draw:name="p2"/>'
                "</office:presentation></office:body></office:document-content>",
            )
        self.assertEqual(
            preview.office_metadata(odp),
            [(i18n.tr("Diapositives"), "2"), (i18n.tr("Titre"), "Exposé"), (i18n.tr("Auteur"), "Claire")],
        )

        # 2. ODT + ODS (sous-tableaux imbriqués dans une cellule exclus du compte des feuilles)
        odt = os.path.join(self.d, "texte.odt")
        with zipfile.ZipFile(odt, "w") as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            zf.writestr(
                "meta.xml",
                '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<office:meta><dc:title>Mémoire</dc:title><dc:creator>Denis</dc:creator><dc:subject>GTK4</dc:subject>"
                '<meta:document-statistic meta:page-count="7"/></office:meta></office:document-meta>',
            )
        self.assertEqual(
            preview.office_metadata(odt),
            [
                (i18n.tr("Pages"), "7"),
                (i18n.tr("Titre"), "Mémoire"),
                (i18n.tr("Auteur"), "Denis"),
                (i18n.tr("Sujet"), "GTK4"),
            ],
        )

        ods = os.path.join(self.d, "budget.ods")
        with zipfile.ZipFile(ods, "w") as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
            zf.writestr(
                "content.xml",
                '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">'
                "<office:body><office:spreadsheet>"
                "<table:table><table:table-row><table:table-cell><table:table/></table:table-cell></table:table-row></table:table>"
                "<table:table/>"
                "<table:table/>"
                "</office:spreadsheet></office:body></office:document-content>",
            )
        self.assertEqual(preview.office_metadata(ods), [(i18n.tr("Feuilles"), "3")])

    def test_zip_bomb_spoofed_header_entity_and_corrupt_office_files(self):
        # 1. Bombe ZIP : core.xml dépasse OFFICE_XML_LIMIT à la décompression, même si l'en-tête ment sur file_size.
        bomb = os.path.join(self.d, "bombe.docx")
        oversized = b"<coreProperties><title>" + (b"A" * (preview.OFFICE_XML_LIMIT + 4096)) + b"</title></coreProperties>"
        with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("docProps/core.xml", oversized)
        # Falsifie la taille non compressée dans le répertoire central (64 octets annoncés au lieu de > 256 Ko).
        raw = bytearray(open(bomb, "rb").read())
        uncomp_bytes = struct.pack("<I", len(oversized))
        idx = raw.rfind(uncomp_bytes)
        self.assertGreaterEqual(idx, 0)
        raw[idx:idx + 4] = struct.pack("<I", 64)
        with open(bomb, "wb") as fh:
            fh.write(raw)
        self.assertEqual(preview.office_metadata(bomb, name="bombe.docx"), [])

        # 2. Déclaration DTD <!ENTITY ("billion laughs") refusée avant analyse XML.
        dtd = os.path.join(self.d, "entite.odt")
        with zipfile.ZipFile(dtd, "w") as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            zf.writestr(
                "meta.xml",
                '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
                '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<office:meta><dc:title>&lol;</dc:title></office:meta></office:document-meta>",
            )
        self.assertEqual(preview.office_metadata(dtd, name="entite.odt"), [])

        # 3. Fichier non-ZIP (ex. document chiffré OLE2 ou tronqué) -> liste vide sans erreur.
        corrupt = os.path.join(self.d, "chiffre.docx")
        with open(corrupt, "wb") as fh:
            fh.write(b"\xd0\xcf\x11\xe0not-a-zip")
        rec = scanner.rec_for_path(corrupt)
        out = preview.build_preview(rec, False)
        self.assertNotIn(i18n.tr("Aperçu"), dict(out["rows"]))

    def test_build_preview_for_pdf_and_office(self):
        pdf_path = os.path.join(self.d, "multi.pdf")
        _make_pdf(pdf_path, [((200, 300), (0.9, 0.2, 0.2)), ((300, 200), (0.2, 0.4, 0.9)), ((200, 300), (0.2, 0.8, 0.3))])
        rec = scanner.rec_for_path(pdf_path)
        data = preview.build_preview(rec, False)
        self.assertEqual(data.get("pdf_pages"), 3)
        self.assertIn((i18n.tr("Pages"), "3"), data["rows"])
        self.assertIsNotNone(data["texture"])

        pptx = os.path.join(self.d, "deck.pptx")
        with zipfile.ZipFile(pptx, "w") as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("ppt/slides/slide1.xml", "<p:sld/>")
            zf.writestr("ppt/slides/slide2.xml", "<p:sld/>")
            zf.writestr(
                "docProps/core.xml",
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Deck</dc:title></cp:coreProperties>',
            )
        orec = scanner.rec_for_path(pptx)
        odata = preview.build_preview(orec, False)
        self.assertIn((i18n.tr("Diapositives"), "2"), odata["rows"])
        self.assertIn((i18n.tr("Titre"), "Deck"), odata["rows"])

    # Vrais widgets GTK : sans écran (suite du moteur lancée sans xvfb), GTK plante tout le processus.
    @unittest.skipIf(Gdk.Display.get_default() is None, "widgets GTK : écran requis (xvfb-run)")
    def test_pdf_stepper_navigation_cache_and_coalescing(self):
        # 1 PDF d'une seule page -> aucun sélecteur ajouté.
        box1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pic1 = Gtk.Picture(paintable=Gdk.Texture.new_for_pixbuf(_pixbuf(100, 140, 0xFF0000FF)))
        box1.append(pic1)
        self.assertIsNone(preview.attach_pdf_stepper(box1, pic1, "/tmp/one.pdf", 1))

        # 2. PDF de 5 pages : navigation < / >, cache de la page 0 et regroupement des clics rapides.
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        tex0 = Gdk.Texture.new_for_pixbuf(_pixbuf(100, 200, 0x112233FF))
        pic = Gtk.Picture(paintable=tex0)
        box.append(pic)
        cache = OrderedDict()

        rendered_pages: list[int] = []
        hold_page1 = threading.Event()
        entered_page1 = threading.Event()

        def fake_render(_path: str, _px: int, page: int = 0):
            rendered_pages.append(page)
            if page == 1:
                entered_page1.set()
                hold_page1.wait(timeout=2.0)
            # Alterne portrait (100x200) et paysage (200x100) pour vérifier l'ajustement de hauteur.
            w, h = (200, 100) if page % 2 else (100, 200)
            return _pixbuf(w, h, 0x202020FF + page)

        with mock.patch.object(thumbnails, "pdf_page_pixbuf", side_effect=fake_render):
            bar = preview.attach_pdf_stepper(
                box, pic, "/tmp/cinq.pdf", 5, page_cache=cache, avail_width=lambda: 300
            )
            self.assertIsNotNone(bar)
            prev_btn = bar.get_first_child()
            lbl = prev_btn.get_next_sibling()
            next_btn = lbl.get_next_sibling()

            self.assertEqual(lbl.get_label(), "1 / 5")
            self.assertFalse(prev_btn.get_sensitive())
            self.assertTrue(next_btn.get_sensitive())

            # Premier clic vers la page 2 (indice 1), puis 3 clics rapides jusqu'à la page 5 (indice 4)
            # pendant que la page 2 est en cours de rendu : les pages 3 et 4 (indices 2 et 3) sont sautées !
            next_btn.emit("clicked")
            self.assertTrue(entered_page1.wait(timeout=2.0))
            next_btn.emit("clicked")
            next_btn.emit("clicked")
            next_btn.emit("clicked")
            self.assertEqual(lbl.get_label(), "5 / 5")
            self.assertTrue(prev_btn.get_sensitive())
            self.assertFalse(next_btn.get_sensitive())

            hold_page1.set()
            self.assertTrue(_pump_until(lambda: 4 in cache and pic.get_paintable() is cache[4]))
            self.assertEqual(rendered_pages, [1, 4])

            # Retour à la page 2 (déjà en cache) puis à la page 1 (tex0 initial en cache) : 0 rendu supplémentaire.
            prev_btn.emit("clicked")   # -> page 4 (indice 3)
            self.assertTrue(_pump_until(lambda: 3 in cache and pic.get_paintable() is cache[3]))
            before = list(rendered_pages)
            prev_btn.emit("clicked")   # -> page 3 (indice 2)
            self.assertTrue(_pump_until(lambda: 2 in cache))
            count_after_p3 = len(rendered_pages)
            prev_btn.emit("clicked")   # -> page 2 (indice 1, déjà en cache !)
            prev_btn.emit("clicked")   # -> page 1 (indice 0, déjà en cache !)
            self.assertEqual(lbl.get_label(), "1 / 5")
            self.assertIs(pic.get_paintable(), tex0)
            self.assertEqual(len(rendered_pages), count_after_p3)
            self.assertNotIn(2, before)

    def test_locale_catalogs_cover_new_preview_labels(self):
        for lang, expected in (
            ("en", {
                "Diapositives": "Slides",
                "Feuilles": "Sheets",
                "Page précédente": "Previous page",
                "Page suivante": "Next page",
            }),
            ("de", {
                "Diapositives": "Folien",
                "Feuilles": "Tabellen",
                "Page précédente": "Vorherige Seite",
                "Page suivante": "Nächste Seite",
            }),
            ("pt", {
                "Diapositives": "Slides",
                "Feuilles": "Planilhas",
                "Page précédente": "Página anterior",
                "Page suivante": "Próxima página",
            }),
        ):
            cat = i18n.parse_po(os.path.join(i18n.LOCALE_DIR, f"{lang}.po"))
            for k, v in expected.items():
                self.assertEqual(cat.get(k), v, f"{lang}.po[{k!r}]")


if __name__ == "__main__":
    unittest.main()
